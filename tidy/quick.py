"""Instant answers for "open X" / "find X" / "where is X": no AI involved, so they come back in about a second.

A background index of every file and folder name (same areas Zuxxy normally searches) makes the lookup
take milliseconds. Anything more complex (sorting, deleting, "the biggest...", dates, sizes) still goes
to the AI agent.
"""
import logging
import os
import re
import subprocess
import threading
import time

from .tools import Walker, _row
from .winpaths import KNOWN, drive_roots

log = logging.getLogger("tidy")

REFRESH_S = 600            # rebuild the name index every 10 minutes

LOOKUP_RE = re.compile(r"\b(open|opening|find|where|locate|show|search|launch|pull up|bring up|get me|look for)\b", re.I)
OPEN_RE = re.compile(r"\b(open|launch|pull up|bring up|start|run)\b", re.I)
# anything that changes files, or needs sizes/dates/counting, is a job for the AI agent
COMPLEX_RE = re.compile(
    r"\b(delete|remove|trash|erase|move|cut|paste|copy|rename|sort|organi[sz]e|tidy|create|make|clean|duplicates?|"
    r"dupes?|big|bigger|biggest|large|larger|largest|small|smaller|smallest|old|older|oldest|new|newer|newest|"
    r"latest|recent|recently|last|week|month|year|today|yesterday|mb|gb|kb|all|every|undo|how many|count|size|"
    r"zip it|compress|extract|unzip)\b", re.I)

STOP = set("""
zuxxy hey hi hello yo please pls plz kindly can could would will you u ur your yours me i i'm im my mine we our
find open opening opened show locate search look looking for launch pull bring get up give fetch
where wheres where's is are was it its it's this that these those the a an one some any file files document doc docs
folder folders directory dir called named name titled with in on at from of and or to then also too just quickly
quick fast now asap tell say let know whats what's what which want need like see check there here thing stuff
computer laptop pc drive system saved stored kept put somewhere located location path please? ok okay thanks thank
""".split())

TYPE_WORDS = {
    "pdf": {"pdf"}, "pdfs": {"pdf"},
    "word": {"doc", "docx"}, "docx": {"docx", "doc"},
    "excel": {"xls", "xlsx", "xlsm", "csv"}, "spreadsheet": {"xls", "xlsx", "xlsm", "csv", "ods"},
    "sheet": {"xls", "xlsx", "xlsm", "csv"}, "xlsx": {"xlsx", "xls"}, "csv": {"csv"},
    "ppt": {"ppt", "pptx"}, "pptx": {"pptx", "ppt"}, "powerpoint": {"ppt", "pptx"}, "presentation": {"ppt", "pptx"},
    "slides": {"ppt", "pptx"},
    "photo": {"jpg", "jpeg", "png", "heic", "webp"}, "image": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic"},
    "picture": {"jpg", "jpeg", "png", "heic", "webp"}, "pic": {"jpg", "jpeg", "png", "heic", "webp"},
    "screenshot": {"png", "jpg"}, "video": {"mp4", "mkv", "mov", "avi", "webm"}, "movie": {"mp4", "mkv", "mov", "avi"},
    "song": {"mp3", "m4a", "wav", "flac"}, "audio": {"mp3", "m4a", "wav", "flac", "ogg"},
    "script": {"ps1", "bat", "cmd", "py", "sh"}, "powershell": {"ps1"}, "python": {"py", "ipynb"},
    "notebook": {"ipynb"}, "zip": {"zip", "rar", "7z"}, "text": {"txt", "md"}, "txt": {"txt"},
}
FOLDER_WORDS = {"downloads": "Downloads", "download": "Downloads", "desktop": "Desktop", "documents": "Documents",
                "pictures": "Pictures", "photos": "Pictures", "music": "Music", "videos": "Videos",
                "onedrive": "OneDrive", "home": "Home"}
# opening these runs code: highlight them in Explorer instead, and offer "Run it" as a separate click
RUNNABLE = {"exe", "msi", "msix", "appx", "bat", "cmd", "ps1", "vbs", "vbe", "js", "jse", "wsf", "wsh", "scr", "com",
            "pif", "reg", "hta", "jar", "py", "pyw", "sh", "cpl"}
EDITABLE_SCRIPTS = {"bat", "cmd", "ps1", "vbs", "js", "py", "pyw", "sh", "reg"}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _ext(path):
    return os.path.splitext(path)[1].lower().lstrip(".")


class FileIndex:
    def __init__(self):
        self._entries = None        # list of (norm_name, norm_stem, path, is_dir, mtime)
        self._lock = threading.Lock()
        self._building = False
        self.built_at = 0.0

    def start(self):
        threading.Thread(target=self._loop, name="tidy-index", daemon=True).start()

    def _loop(self):
        while True:
            self.rebuild()
            time.sleep(REFRESH_S)

    def rebuild(self):
        if self._building:
            return
        self._building = True
        try:
            t0 = time.time()
            roots = drive_roots() or [KNOWN["Home"]]
            entries = []
            w = Walker(roots, 180)
            for e, st, is_dir in w.entries(want_dirs=True):
                name = e.name
                stem = name if is_dir else os.path.splitext(name)[0]
                entries.append((_norm(name), _norm(stem), e.path, is_dir, st.st_mtime))
            with self._lock:
                self._entries = entries
                self.built_at = time.time()
            log.info("quick index: %d names in %.1fs%s", len(entries), time.time() - t0,
                     " (partial)" if w.timed_out else "")
        except Exception:
            log.exception("quick index failed")
        finally:
            self._building = False

    def entries(self):
        with self._lock:
            return self._entries


class Intent:
    def __init__(self, open_it, words, exts, folder, want_dir, want_file):
        self.open_it, self.words, self.exts, self.folder = open_it, words, exts, folder
        self.want_dir, self.want_file = want_dir, want_file

    def __repr__(self):
        return f"Intent(open={self.open_it}, words={self.words}, exts={self.exts}, folder={self.folder})"


def parse(text):
    """Return an Intent for a simple find/open request, or None to let the AI agent handle it."""
    t = text.strip().lower()
    if not LOOKUP_RE.search(t) or COMPLEX_RE.search(t):
        return None
    open_it = bool(OPEN_RE.search(t))
    folder = None
    m = re.search(r"\b(?:in|from|on|inside|under)\s+(?:my\s+|the\s+)?(downloads?|desktop|documents|pictures|photos|"
                  r"music|videos|onedrive)\b", t)
    if m:
        folder = KNOWN.get(FOLDER_WORDS[m.group(1)])
        t = t[:m.start()] + " " + t[m.end():]
    want_dir = bool(re.search(r"\b(folder|directory|dir)\b", t))
    want_file = bool(re.search(r"\bfiles?\b", t))
    words, exts = [], set()
    for tok in re.findall(r"[a-z0-9][a-z0-9.+#&_\-']*", t):
        tok = tok.strip(".'-_")
        if not tok or tok in STOP:
            continue
        if tok in TYPE_WORDS or tok.rstrip("s") in TYPE_WORDS:
            exts |= TYPE_WORDS.get(tok) or TYPE_WORDS[tok.rstrip("s")]
            continue
        words.append(tok)
    if not words:
        # "open my downloads" / "open desktop": just the folder itself
        only = [w for w in re.findall(r"[a-z]+", text.lower()) if w in FOLDER_WORDS]
        if folder is None and only and not exts:
            return Intent(open_it, [], set(), KNOWN.get(FOLDER_WORDS[only[0]]), True, False)
        if folder is not None and not exts:
            return Intent(open_it, [], set(), folder, True, False)
        return None
    if len(words) == 1 and words[0] in FOLDER_WORDS and folder is None and not exts:
        return Intent(open_it, [], set(), KNOWN.get(FOLDER_WORDS[words[0]]), True, False)   # "open my downloads"
    if len(words) > 6:          # a long sentence, not a file name: let the AI read it
        return None
    return Intent(open_it, words, exts, folder, want_dir, want_file)


def search(index, intent):
    """Ranked list of (path, is_dir, mtime) for the intent's words."""
    entries = index.entries()
    if entries is None:         # index still building: scan live (a couple of seconds)
        roots = [intent.folder] if intent.folder else (drive_roots() or [KNOWN["Home"]])
        entries = []
        for e, st, is_dir in Walker(roots, 20).entries(want_dirs=True):
            stem = e.name if is_dir else os.path.splitext(e.name)[0]
            entries.append((_norm(e.name), _norm(stem), e.path, is_dir, st.st_mtime))
    if intent.folder:
        prefix = intent.folder.lower().rstrip("\\") + "\\"
        entries = [e for e in entries if e[2].lower().startswith(prefix)]
    words = list(dict.fromkeys(w for w in (_norm(x) for x in intent.words) if w))
    if not words:
        return []
    # Each word may match the name, or (weaker) a parent folder ("speaking agent readme" -> Speaking Agent\README.md).
    # Words that match nothing (typos, filler like "andd", "start") just count as missing.
    scored, best_count = [], 0
    for e in entries:
        in_name = [w for w in words if w in e[0]]
        if not in_name:
            continue
        parent = _norm(os.path.dirname(e[2]))
        in_path = [w for w in words if w not in in_name and w in parent]
        count = len(in_name) + len(in_path)
        if count < best_count:
            continue
        if count > best_count:
            best_count, scored = count, []
        scored.append((e, in_name, in_path))
    if not scored:
        return []
    if intent.exts:
        typed = [s for s in scored if not s[0][3] and _ext(s[0][2]) in intent.exts]
        scored = typed or scored
    missing = len(words) - best_count

    def rank(item):
        (norm, stem, path, is_dir, mtime), in_name, in_path = item
        q = "".join(in_name)
        s = 0 if stem == q else 1 if stem.startswith(q) else 2
        s += max(0, len(stem) - len(q)) / 100 + 0.3 * len(in_path)
        if intent.want_dir and not is_dir:
            s += 1
        if intent.want_file and is_dir:
            s += 1
        if len(words) >= 2 and best_count < 2:      # only one word of a longer name matched: never auto-open
            s += 1
        return (s, -mtime)
    scored.sort(key=rank)
    log.debug("quick search %s: best %d/%d words (%d missing)", words, best_count, len(words), missing)
    return [(it[0][2], it[0][3], it[0][4], rank(it)[0]) for it in scored]


def open_path(path, run=False, edit=False):
    """Open a file or folder. Programs and scripts are only run when run=True (an explicit click)."""
    ext = _ext(path)
    if edit:
        subprocess.Popen(["notepad.exe", path])
        return "edited"
    if os.path.isdir(path):
        os.startfile(path)
        return "opened"
    if ext in RUNNABLE and not run:
        subprocess.Popen(f'explorer /select,"{path}"')
        return "revealed"
    if run and ext == "ps1":
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path],
                         cwd=os.path.dirname(path), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return "ran"
    os.startfile(path)
    return "ran" if run else "opened"


def _short_dir(path):
    d = os.path.dirname(path)
    home = KNOWN["Home"]
    return "~" + d[len(home):] if d.lower().startswith(home.lower()) else d


class QuickHandler:
    """Runs on its own thread so it works even while the AI brain is still loading or busy."""

    def __init__(self, bridge):
        self.b = bridge
        self.index = FileIndex()
        self.choices = {}           # chip label -> (path, action)
        self.lock = threading.Lock()

    def start(self):
        self.index.start()

    # ------------------------------------------------------------ chip / "1", "2" replies
    def pick(self, text):
        t = text.strip()
        with self.lock:
            if not self.choices:
                return None
            if t in self.choices:
                return self.choices[t]
            m = re.fullmatch(r"(?:open\s+)?(?:no\.?\s*|number\s+|the\s+)?(\d|first|second|third|fourth)(?:\s+one)?", t.lower())
            if m:
                n = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(m.group(1)) or int(m.group(1))
                opens = [v for k, v in self.choices.items() if v[1] == "open"]
                if 1 <= n <= len(opens):
                    return opens[n - 1]
        return None

    def _offer(self, options):
        with self.lock:
            self.choices = dict(options)
        if options:
            self.b.suggest.emit([k for k, _ in options])

    def forget(self):
        with self.lock:
            self.choices = {}

    # ------------------------------------------------------------ running
    def run_choice(self, choice):
        threading.Thread(target=self._do_choice, args=(choice,), name="tidy-quick", daemon=True).start()

    def _do_choice(self, choice):
        path, action = choice
        self.forget()
        try:
            if not os.path.exists(path):
                self.b.say.emit("Hmm, that file isn't there anymore. 🤔")
                return
            if action == "reveal":
                subprocess.Popen(f'explorer /select,"{path}"')
                self.b.say.emit(f"Highlighted **{os.path.basename(path)}** in File Explorer 🔎")
                self.b.mood.emit("happy")
                return
            how = open_path(path, run=(action == "run"), edit=(action == "edit"))
            self._report(path, how)
        except OSError as ex:
            self.b.say.emit(f"Windows wouldn't open it: {ex}")

    def handle(self, text, intent):
        threading.Thread(target=self._handle, args=(text, intent), name="tidy-quick", daemon=True).start()

    def _report(self, path, how, extra=""):
        name = os.path.basename(path.rstrip("\\")) or path
        where = _short_dir(path)
        msg = {"opened": f"Opened **{name}** 📂",
               "revealed": f"Found **{name}** in `{where}`. It's a program/script, so I highlighted it in File "
                           f"Explorer instead of running it.",
               "ran": f"Started **{name}** ▶️",
               "edited": f"Opened **{name}** in Notepad ✏️"}[how]
        if how == "opened" and not os.path.isdir(path):
            msg += f"\nIt's in `{where}`."
        self.b.say.emit(msg + extra)
        self.b.mood.emit("happy")
        if how == "revealed":
            ext = _ext(path)
            opts = [("▶ Run it", (path, "run"))]
            if ext in EDITABLE_SCRIPTS:
                opts.append(("✏️ Edit in Notepad", (path, "edit")))
            self._offer(opts)

    def _handle(self, text, intent):
        t0 = time.time()
        self.forget()
        self.b.mood.emit("working")
        try:
            if not intent.words:               # a whole known folder ("open my downloads")
                os.startfile(intent.folder)
                self.b.say.emit(f"Opened **{os.path.basename(intent.folder)}** 📂")
                self.b.mood.emit("happy")
                return
            hits = search(self.index, intent)
            log.info("quick %r -> %s: %d hits in %.2fs", text[:80], intent, len(hits), time.time() - t0)
            if not hits:
                self.b.say.emit(f"I couldn't find anything named **{' '.join(intent.words)}**. 🤔 "
                                  f"Try another word from the file's name.")
                self.b.mood.emit("sad")
                return
            best = hits[0]
            unique_best = len(hits) == 1 or (best[3] < 1 and hits[1][3] >= 1)
            shown = hits[:8]
            if not (intent.open_it and unique_best):
                self.b.card.emit({"title": f"Found {len(hits)} match{'es' if len(hits) != 1 else ''}"
                                           + (f" · showing {len(shown)}" if len(hits) > len(shown) else ""),
                                  "sections": [{"items": [_row(p, None, m, d) for p, d, m, _ in shown]}]})
            if intent.open_it and unique_best:
                self._report(best[0], open_path(best[0]))
                return
            if len(hits) == 1 or unique_best:
                p = best[0]
                self.b.say.emit(f"Found it: **{os.path.basename(p)}** in `{_short_dir(p)}`.")
                self.b.mood.emit("happy")
                self._offer([("📂 Open it", (p, "open")), ("🔎 Show in folder", (p, "reveal"))])
                return
            self.b.say.emit("Which one should I open? Tap it below (or click a row to see it in File Explorer).")
            self.b.mood.emit("waiting")
            opts, seen = [], set()
            for p, d, m, _ in shown[:4]:
                label = os.path.basename(p)
                if label in seen:
                    label = f"{label} ({os.path.basename(os.path.dirname(p))})"
                seen.add(label)
                opts.append((label, (p, "open")))
            self._offer(opts)
        except Exception as ex:
            log.exception("quick lookup failed")
            self.b.say.emit(f"Oops, that didn't work: {ex}")
            self.b.mood.emit("sad")
