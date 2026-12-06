"""The file tools Tidy's brain can call. Each returns a short text result for the model.

`ctx` gives tools access to the UI:  ctx.confirm(title, lines, danger) -> bool,  ctx.ask(question, options) -> str,
ctx.card(dict) shows a clickable result list,  ctx.cancelled() -> bool.
"""
import fnmatch
import hashlib
import heapq
import json
import logging
import os
import re
import shutil
import subprocess
import time
from collections import defaultdict
from datetime import datetime

from send2trash import send2trash

from .fsutil import human_size, unique_path
from .journal import JOURNAL
from .safety import SafetyError, check_destination, check_modify
from .winpaths import EVERYWHERE_WORDS, HOME, drive_roots, has_recycle_bin, resolve_path

log = logging.getLogger("tidy")

HIDDEN, SYSTEM = 0x2, 0x4
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000   # OneDrive "online-only" placeholders (reading would download them)

KINDS = {
    "Images": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "heic", "heif", "tif", "tiff", "svg", "ico", "raw", "cr2", "nef", "arw", "psd"},
    "Videos": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "3gp", "mpg", "mpeg"},
    "Audio": {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus", "mid", "midi"},
    "PDFs": {"pdf"},
    "Documents": {"doc", "docx", "odt", "rtf", "txt", "md", "tex", "epub", "pages"},
    "Spreadsheets": {"xls", "xlsx", "xlsm", "ods", "csv", "tsv", "numbers"},
    "Presentations": {"ppt", "pptx", "odp", "key"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "iso", "cab"},
    "Code": {"py", "ipynb", "js", "ts", "jsx", "tsx", "java", "c", "cpp", "h", "hpp", "cs", "go", "rs", "rb", "php",
             "html", "css", "json", "xml", "yaml", "yml", "sh", "ps1", "bat", "sql", "m", "r", "kt", "swift", "dart", "lua"},
    "Installers": {"exe", "msi", "msix", "appx", "apk", "dmg", "deb", "rpm"},
    "Shortcuts": {"lnk", "url"},
}
KIND_ALIASES = {
    "image": "Images", "images": "Images", "photo": "Images", "photos": "Images", "picture": "Images", "pictures": "Images",
    "video": "Videos", "videos": "Videos", "movie": "Videos", "movies": "Videos",
    "audio": "Audio", "music": "Audio", "song": "Audio", "songs": "Audio",
    "pdf": "PDFs", "pdfs": "PDFs",
    "document": "Documents", "documents": "Documents", "doc": "Documents", "docs": "Documents", "text": "Documents", "word": "Documents",
    "spreadsheet": "Spreadsheets", "spreadsheets": "Spreadsheets", "excel": "Spreadsheets", "sheets": "Spreadsheets",
    "presentation": "Presentations", "presentations": "Presentations", "slides": "Presentations", "powerpoint": "Presentations",
    "archive": "Archives", "archives": "Archives", "zip": "Archives", "compressed": "Archives",
    "code": "Code", "installer": "Installers", "installers": "Installers", "setup": "Installers",
    "shortcut": "Shortcuts", "shortcuts": "Shortcuts",
}
SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "appdata", "system volume information",
             "recovery", "perflogs", "node_modules", "__pycache__", "site-packages", "venv", ".venv", "msocache"}
JUNK_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}


def category_of(name):
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    for cat, exts in KINDS.items():
        if ext in exts:
            return cat
    return "Others"


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%d %b %Y")


def _row(path, size=None, mtime=None, is_dir=False, tag=None):
    bits = []
    if is_dir:
        bits.append("folder")
    elif size is not None:
        bits.append(human_size(size))
    if mtime:
        bits.append(fmt_time(mtime))
    bits.append(os.path.dirname(path))
    return {"path": path, "name": os.path.basename(path) or path, "detail": " · ".join(bits), "tag": tag}


def _line(path, size=None, mtime=None, is_dir=False):
    extra = "folder" if is_dir else human_size(size)
    return f"- {path} | {extra}" + (f" | {fmt_time(mtime)}" if mtime else "")


# --------------------------------------------------------------------------- walking
class Walker:
    def __init__(self, roots, budget_s):
        self.roots = roots
        self.deadline = time.monotonic() + budget_s
        self.timed_out = False
        self.scanned = 0

    def entries(self, ctx=None, want_dirs=False):
        stack = list(reversed(self.roots))
        while stack:
            if time.monotonic() > self.deadline or (ctx and ctx.cancelled()):
                self.timed_out = True
                return
            d = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        is_dir = e.is_dir(follow_symlinks=False)
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    attrs = getattr(st, "st_file_attributes", 0)
                    if attrs & HIDDEN and attrs & SYSTEM:
                        continue
                    if is_dir:
                        name = e.name.lower()
                        if e.is_junction() or e.is_symlink() or name in SKIP_DIRS or name.startswith(("$", ".")):
                            continue
                        stack.append(e.path)
                        if want_dirs:
                            yield e, st, True
                    else:
                        self.scanned += 1
                        yield e, st, False


def roots_for(folder):
    if not folder:
        return [HOME]
    if str(folder).strip().lower() in EVERYWHERE_WORDS:
        return drive_roots()
    p = resolve_path(folder)
    if not os.path.isdir(p):
        raise FileNotFoundError(p)
    return [p]


def _where(roots):
    return "all drives" if len(roots) > 1 else roots[0]


# --------------------------------------------------------------------------- registry
TOOLS = {}


def tool(name, description, params, required=()):
    def deco(fn):
        TOOLS[name] = {"fn": fn, "schema": {"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": params, "required": list(required)}}}}
        return fn
    return deco


def S(d): return {"type": "string", "description": d}
def I(d): return {"type": "integer", "description": d}
def N(d): return {"type": "number", "description": d}
def B(d): return {"type": "boolean", "description": d}
def A(d): return {"type": "array", "items": {"type": "string"}, "description": d}


def _coerce(params, args):
    props = params.get("properties", {})
    out = {}
    for k, v in (args or {}).items():
        if k not in props or v is None:
            continue
        typ = props[k].get("type")
        if typ == "string":
            if isinstance(v, (list, tuple)):
                v = ", ".join(map(str, v))
            v = str(v)
            if not v.strip():
                continue
        elif typ == "integer":
            v = int(float(v))
        elif typ == "number":
            v = float(v)
        elif typ == "boolean":
            v = v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1", "y")
        elif typ == "array":
            if isinstance(v, str):
                s = v.strip()
                if s.startswith("["):
                    try:
                        v = json.loads(s)
                    except ValueError:
                        v = [s]
                else:
                    seps = r"[\n;|,]+" if k in ("extensions", "options") else r"[\n;|]+"
                    v = [x.strip() for x in re.split(seps, s) if x.strip()]
            if not isinstance(v, (list, tuple)):
                v = [v]
            v = [str(x) for x in v if str(x).strip()]
            if not v:
                continue
        out[k] = v
    return out


def run_tool(name, args, ctx):
    t = TOOLS.get(name)
    if not t:
        return f"ERROR: unknown tool '{name}'. Available tools: {', '.join(TOOLS)}"
    try:
        kwargs = _coerce(t["schema"]["function"]["parameters"], args)
    except Exception as ex:
        return f"ERROR: bad arguments for {name}: {ex}"
    try:
        return t["fn"](ctx, **kwargs) or "Done."
    except SafetyError as ex:
        return f"BLOCKED: {ex}"
    except PermissionError as ex:
        return f"ERROR: Windows denied access to {ex.filename or 'that item'}. It may be open in another app or need admin rights."
    except FileNotFoundError as ex:
        return f"ERROR: not found: {ex.filename or ex}. Use search_files to find the right path."
    except TypeError as ex:
        return f"ERROR: {ex}"
    except Exception as ex:
        log.exception("tool %s failed", name)
        return f"ERROR: {type(ex).__name__}: {ex}"


def _exists(path):
    p = resolve_path(path)
    if not os.path.exists(p):
        raise FileNotFoundError(p)
    return p


def _ensure_dir(path):
    if os.path.isdir(path):
        return False
    check_destination(path)
    top = path
    while not os.path.exists(os.path.dirname(top)):
        top = os.path.dirname(top)
    os.makedirs(path)
    JOURNAL.record({"op": "create", "kind": "dir", "path": top})
    return True


def _move_one(src, dest_dir, new_name=None):
    target = unique_path(dest_dir, new_name or os.path.basename(src))
    shutil.move(src, target)
    JOURNAL.record({"op": "move", "src": src, "dst": target})
    return target


def _preview(names, n=8):
    lines = [f"• {x}" for x in names[:n]]
    if len(names) > n:
        lines.append(f"…and {len(names) - n} more")
    return lines


# --------------------------------------------------------------------------- tools
@tool("list_folder", "List the files and subfolders inside a folder.",
      {"path": S("Folder path"), "sort_by": S("name | size | newest | oldest"), "limit": I("Max items (default 50)"),
       "show_hidden": B("Include hidden items")}, ["path"])
def list_folder(ctx, path, sort_by="name", limit=50, show_hidden=False):
    p = _exists(path)
    if not os.path.isdir(p):
        return f"ERROR: {p} is a file, not a folder."
    items = []
    with os.scandir(p) as it:
        for e in it:
            try:
                st = e.stat(follow_symlinks=False)
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if not show_hidden and (attrs & HIDDEN or e.name.lower() in JUNK_FILES):
                continue
            items.append((e.path, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
    key = {"size": lambda x: -x[2], "newest": lambda x: -x[3], "oldest": lambda x: x[3]}.get(
        sort_by, lambda x: (not x[1], os.path.basename(x[0]).lower()))
    items.sort(key=key)
    limit = max(1, min(limit, 200))
    shown = items[:limit]
    n_dirs = sum(1 for x in items if x[1])
    ctx.card({"title": f"{os.path.basename(p) or p} · {n_dirs} folders, {len(items) - n_dirs} files",
              "sections": [{"items": [_row(a, c, d, b) for a, b, c, d in shown]}]})
    lines = [_line(a, c, d, b) for a, b, c, d in shown]
    more = f"\n(+{len(items) - limit} more not shown)" if len(items) > limit else ""
    return f"{p} has {n_dirs} folders and {len(items) - n_dirs} files (shown on screen):\n" + "\n".join(lines) + more


@tool("file_info", "Get details (size, dates, item count) about one file or folder.", {"path": S("Path")}, ["path"])
def file_info(ctx, path):
    p = _exists(path)
    st = os.stat(p)
    info = [f"Path: {p}", f"Created: {datetime.fromtimestamp(st.st_ctime):%d %b %Y %H:%M}",
            f"Modified: {datetime.fromtimestamp(st.st_mtime):%d %b %Y %H:%M}"]
    if os.path.isdir(p):
        w = Walker([p], 10)
        total = files = 0
        for e, s, _ in w.entries(ctx):
            total += s.st_size
            files += 1
        info.insert(1, f"Type: folder with {files} files, total {human_size(total)}" + (" (partial count)" if w.timed_out else ""))
    else:
        info.insert(1, f"Type: {category_of(p)} file, {human_size(st.st_size)}")
    return "\n".join(info)


@tool("search_files", "Find files (or folders) by name, type, size or date. Searches the user's home folder by default.",
      {"query": S("Words in the name, or a wildcard like *.pdf"), "folder": S("Where to search; 'everywhere' = all drives"),
       "kind": S("Only if the user named a type: images | videos | audio | pdf | documents | spreadsheets | "
                 "presentations | archives | code | installers. Leave empty when searching by name"),
       "extensions": A("File extensions, e.g. ['pdf','docx']"), "min_size_mb": N("Minimum size in MB"),
       "max_size_mb": N("Maximum size in MB"), "modified_within_days": I("Only files changed in the last N days"),
       "older_than_days": I("Only files not changed for N days"), "include_folders": B("Match folder names too"),
       "sort": S("newest | oldest | largest | smallest | name"), "limit": I("Max results (default 25)")})
def search_files(ctx, query="", folder="", kind="", extensions=None, min_size_mb=None, max_size_mb=None,
                 modified_within_days=None, older_than_days=None, include_folders=False, sort="newest", limit=25):
    roots = roots_for(folder)
    exts = set()
    if kind:
        exts |= KINDS.get(KIND_ALIASES.get(kind.lower().strip(), kind.title()), set())
    for x in extensions or []:
        exts.add(x.lower().strip().lstrip("*").lstrip("."))
    q = query.strip().lower()
    pattern = q if any(c in q for c in "*?") else None
    words = [] if pattern else [w for w in re.split(r"[\s_\-]+", q) if w]
    now = time.time()
    min_b = min_size_mb * 1048576 if min_size_mb else None
    max_b = max_size_mb * 1048576 if max_size_mb else None
    walker = Walker(roots, 40 if len(roots) > 1 else 25)
    hits = []
    other_type = []     # name matched but the type filter excluded it (the model often guesses the wrong kind)
    for e, st, is_dir in walker.entries(ctx, want_dirs=include_folders):
        name = e.name.lower()
        if pattern:
            if not fnmatch.fnmatch(name, pattern):
                continue
        elif words and not all(w in name for w in words):
            continue
        if is_dir:
            if not q:
                continue
        else:
            if exts and os.path.splitext(name)[1].lstrip(".") not in exts:
                if q and len(other_type) < 5000:
                    other_type.append((e.path, st.st_size, st.st_mtime, False))
                continue
            if min_b and st.st_size < min_b or max_b and st.st_size > max_b:
                continue
        if modified_within_days and now - st.st_mtime > modified_within_days * 86400:
            continue
        if older_than_days and now - st.st_mtime < older_than_days * 86400:
            continue
        hits.append((e.path, 0 if is_dir else st.st_size, st.st_mtime, is_dir))
        if len(hits) >= 5000:
            break
    type_note = ""
    if not hits and other_type:
        # nothing of the requested type, but files with that name exist: show those instead of "no matches"
        # (saves the model another ~20 s round of guessing a different kind)
        hits = other_type
        what = kind or ", ".join(sorted(exts))
        type_note = f" (none were {what}, so showing every file with that name)"
    key = {"oldest": lambda h: h[2], "largest": lambda h: -h[1], "smallest": lambda h: h[1],
           "name": lambda h: os.path.basename(h[0]).lower()}.get(sort, lambda h: -h[2])
    hits.sort(key=key)
    limit = max(1, min(limit, 100))
    shown = hits[:limit]
    note = " (stopped early - that's a big area, try a narrower folder)" if walker.timed_out else ""
    if not hits:
        return f"No matches in {_where(roots)}{note}. Scanned {walker.scanned} files."
    ctx.card({"title": f"Found {len(hits)} match{'es' if len(hits) != 1 else ''}" + (" · showing " + str(limit) if len(hits) > limit else ""),
              "sections": [{"items": [_row(p, s, m, d) for p, s, m, d in shown]}]})
    return (f"Found {len(hits)} matches in {_where(roots)}{type_note}{note} (shown on screen). Top {len(shown)}:\n"
            + "\n".join(_line(p, s, m, d) for p, s, m, d in shown))


@tool("create_folder", "Create a new folder (parents are created too).", {"path": S("Full path of the new folder")}, ["path"])
def create_folder(ctx, path):
    p = resolve_path(path)
    if os.path.exists(p):
        return f"Already exists: {p}"
    _ensure_dir(p)
    return f"Created folder {p}"


@tool("create_file", "Create a new file, optionally with text content.",
      {"path": S("Full path of the new file"), "content": S("Text to put inside")}, ["path"])
def create_file(ctx, path, content=""):
    p = resolve_path(path)
    if os.path.exists(p):
        return f"ERROR: {p} already exists. Pick another name."
    parent = os.path.dirname(p)
    check_destination(parent)
    _ensure_dir(parent)
    with open(p, "x", encoding="utf-8") as f:
        f.write(content)
    JOURNAL.record({"op": "create", "kind": "file", "path": p})
    return f"Created file {p}"


@tool("rename", "Rename one file or folder (stays in the same place).",
      {"path": S("Current full path"), "new_name": S("New name only, not a path")}, ["path", "new_name"])
def rename(ctx, path, new_name):
    p = _exists(path)
    check_modify(p)
    new_name = os.path.basename(new_name.strip().replace("/", "\\"))
    if not new_name or re.search(r'[<>:"|?*]', new_name):
        return f"ERROR: '{new_name}' is not a valid file name."
    old_ext = os.path.splitext(p)[1]
    if os.path.isfile(p) and old_ext and not os.path.splitext(new_name)[1]:
        new_name += old_ext
    target = os.path.join(os.path.dirname(p), new_name)
    if os.path.exists(target) and os.path.normcase(target) != os.path.normcase(p):
        return f"ERROR: something named {new_name} already exists there."
    if not ctx.confirm("Rename this?", [f"{os.path.basename(p)}  →  {new_name}"]):
        return "User declined. Nothing was renamed."
    os.rename(p, target)
    JOURNAL.record({"op": "move", "src": p, "dst": target})
    return f"Renamed to {target}"


def _sources(paths):
    out, missing = [], []
    for s in paths:
        p = resolve_path(s)
        (out if os.path.exists(p) else missing).append(p)
    return out, missing


def _dest_folder(destination, srcs):
    d = resolve_path(destination)
    # "move x.pdf to D:\\docs\\y.pdf" -> treat as a full target path
    if len(srcs) == 1 and not os.path.isdir(d) and os.path.isfile(srcs[0]) and \
            os.path.splitext(d)[1].lower() == os.path.splitext(srcs[0])[1].lower() != "":
        return os.path.dirname(d), os.path.basename(d)
    return d, None


@tool("move", "Move (cut & paste) files or folders into a destination folder.",
      {"sources": A("Full paths to move"), "destination_folder": S("Folder to move them into (created if missing)")},
      ["sources", "destination_folder"])
def move(ctx, sources, destination_folder):
    srcs, missing = _sources(sources)
    if not srcs:
        return "ERROR: none of those paths exist: " + "; ".join(missing)
    dest, new_name = _dest_folder(destination_folder, srcs)
    check_destination(dest)
    todo = []
    for s in srcs:
        check_modify(s)
        if os.path.normcase(os.path.dirname(s)) == os.path.normcase(dest) and not new_name:
            continue
        if os.path.isdir(s) and os.path.normcase(dest + "\\").startswith(os.path.normcase(s + "\\")):
            return f"ERROR: can't move a folder into itself ({s})."
        todo.append(s)
    if not todo:
        return "Everything is already in that folder."
    title = f"Move {len(todo)} item{'s' if len(todo) > 1 else ''} to “{os.path.basename(dest) or dest}”?"
    lines = _preview([os.path.basename(s) for s in todo]) + [f"→ {dest}" + ("  (new folder)" if not os.path.isdir(dest) else "")]
    if not ctx.confirm(title, lines):
        return "User declined. Nothing was moved."
    _ensure_dir(dest)
    moved = [_move_one(s, dest, new_name) for s in todo]
    renamed = [m for s, m in zip(todo, moved) if os.path.basename(m) != (new_name or os.path.basename(s))]
    msg = f"Moved {len(moved)} item(s) to {dest}."
    if renamed:
        msg += f" {len(renamed)} got a ' (1)' suffix because a same-named item was already there."
    if missing:
        msg += " Not found: " + "; ".join(missing)
    return msg


@tool("copy", "Copy files or folders into a destination folder.",
      {"sources": A("Full paths to copy"), "destination_folder": S("Folder to copy into (created if missing)")},
      ["sources", "destination_folder"])
def copy(ctx, sources, destination_folder):
    srcs, missing = _sources(sources)
    if not srcs:
        return "ERROR: none of those paths exist: " + "; ".join(missing)
    dest, new_name = _dest_folder(destination_folder, srcs)
    check_destination(dest)
    _ensure_dir(dest)
    done = []
    for s in srcs:
        if os.path.isdir(s) and os.path.normcase(dest + "\\").startswith(os.path.normcase(s + "\\")):
            return f"ERROR: can't copy a folder into itself ({s})."
        target = unique_path(dest, new_name or os.path.basename(s))
        if os.path.isdir(s):
            shutil.copytree(s, target)
        else:
            shutil.copy2(s, target)
        JOURNAL.record({"op": "copy", "path": target})
        done.append(target)
    msg = f"Copied {len(done)} item(s) to {dest}."
    if missing:
        msg += " Not found: " + "; ".join(missing)
    return msg


@tool("delete", "Delete files or folders (they go to the Recycle Bin, so they can be restored).",
      {"paths": A("Full paths to delete")}, ["paths"])
def delete(ctx, paths):
    srcs, missing = _sources(paths)
    if not srcs:
        return "ERROR: none of those paths exist: " + "; ".join(missing)
    for s in srcs:
        check_modify(s)
    permanent = [s for s in srcs if not has_recycle_bin(s)]
    title = f"Move {len(srcs)} item{'s' if len(srcs) > 1 else ''} to the Recycle Bin?"
    lines = _preview([os.path.basename(s) + ("  (folder)" if os.path.isdir(s) else "") for s in srcs])
    if permanent:
        title = f"Delete {len(srcs)} item{'s' if len(srcs) > 1 else ''}?"
        lines.append(f"⚠ {len(permanent)} item(s) are on a USB/network drive with no Recycle Bin. They'll be gone for good.")
    if not ctx.confirm(title, lines, danger=True):
        return "User declined. Nothing was deleted."
    done = 0
    for s in srcs:
        send2trash(s)
        JOURNAL.record({"op": "trash", "path": s})
        done += 1
    msg = f"Moved {done} item(s) to the Recycle Bin."
    if missing:
        msg += " Not found: " + "; ".join(missing)
    return msg


@tool("organize_folder", "Tidy up a folder by sorting its loose files into subfolders.",
      {"folder": S("Folder to organize"), "mode": S("type (Images, PDFs, Videos...) | date (Year/Month) | extension")},
      ["folder"])
def organize_folder(ctx, folder, mode="type"):
    p = _exists(folder)
    check_destination(p)
    mode = (mode or "type").lower()
    plan = defaultdict(list)
    with os.scandir(p) as it:
        for e in it:
            try:
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat()
            except OSError:
                continue
            if getattr(st, "st_file_attributes", 0) & HIDDEN or e.name.lower() in JUNK_FILES:
                continue
            if mode.startswith("date"):
                dt = datetime.fromtimestamp(st.st_mtime)
                dest = os.path.join(f"{dt:%Y}", f"{dt:%m} - {dt:%B}")
            elif mode.startswith("ext"):
                ext = os.path.splitext(e.name)[1].lstrip(".").upper()
                dest = f"{ext} files" if ext else "No extension"
            else:
                dest = category_of(e.name)
            plan[dest].append(e.path)
    if not plan:
        return f"{p} has no loose files to organize."
    total = sum(len(v) for v in plan.values())
    lines = [f"{d}  ←  {len(v)} file{'s' if len(v) > 1 else ''}" for d, v in sorted(plan.items(), key=lambda kv: -len(kv[1]))]
    if not ctx.confirm(f"Sort {total} files in “{os.path.basename(p)}” by {mode.split()[0]}?", lines[:10] + (["…"] if len(lines) > 10 else [])):
        return "User declined. Nothing was moved."
    moved = 0
    for dest, files in plan.items():
        d = os.path.join(p, dest)
        _ensure_dir(d)
        for f in files:
            if ctx.cancelled():
                return f"Stopped after moving {moved} files."
            _move_one(f, d)
            moved += 1
    return f"Organized {moved} files into {len(plan)} folders inside {p}: " + ", ".join(sorted(plan))


@tool("bulk_rename", "Rename many files in a folder at once using a numbered template or find & replace.",
      {"folder": S("Folder containing the files"), "match": S("Which files, wildcard like *.jpg (default all)"),
       "template": S("New name pattern, e.g. 'Trip_{n}'. Placeholders: {n} number, {name} old name, {date} modified date"),
       "find": S("Text to find in names (for find & replace)"), "replace_with": S("Replacement text"),
       "start": I("First number (default 1)"), "sort_by": S("name | oldest | newest")}, ["folder"])
def bulk_rename(ctx, folder, match="*", template="", find="", replace_with="", start=1, sort_by="name"):
    p = _exists(folder)
    check_destination(p)
    if not template and not find:
        return "ERROR: give either a template (like 'Trip_{n}') or find/replace_with text."
    files = []
    with os.scandir(p) as it:
        for e in it:
            if e.is_file(follow_symlinks=False) and fnmatch.fnmatch(e.name.lower(), match.lower()) and e.name.lower() not in JUNK_FILES:
                files.append((e.path, e.stat().st_mtime))
    if not files:
        return f"No files matching {match} in {p}."
    files.sort(key={"oldest": lambda f: f[1], "newest": lambda f: -f[1]}.get(sort_by, lambda f: os.path.basename(f[0]).lower()))
    digits = max(2, len(str(start + len(files) - 1)))
    if template and "{n}" not in template and len(files) > 1:
        template += "_{n}"
    plan, seen = [], set()
    for i, (src, mtime) in enumerate(files):
        stem, ext = os.path.splitext(os.path.basename(src))
        if find:
            new_stem = re.sub(re.escape(find), replace_with.replace("\\", "\\\\"), stem, flags=re.I)
        else:
            new_stem = (template.replace("{n}", str(start + i).zfill(digits)).replace("{name}", stem)
                        .replace("{date}", datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")))
        new_stem = re.sub(r'[<>:"/\\|?*]', "_", new_stem).strip()
        new = new_stem + ext.lower()
        if not new_stem or new == os.path.basename(src):
            continue
        key = new.lower()
        if key in seen:
            continue
        seen.add(key)
        plan.append((src, os.path.join(p, new)))
    batch_srcs = {os.path.normcase(s) for s, _ in plan}
    conflicts = [d for s, d in plan if os.path.exists(d) and os.path.normcase(d) not in batch_srcs]
    plan = [(s, d) for s, d in plan if d not in conflicts]
    if not plan:
        return "Nothing to rename (names already match, or every new name is taken)."
    lines = _preview([f"{os.path.basename(s)}  →  {os.path.basename(d)}" for s, d in plan], 8)
    if not ctx.confirm(f"Rename {len(plan)} files?", lines):
        return "User declined. Nothing was renamed."
    temps = []
    for i, (s, d) in enumerate(plan):
        t = os.path.join(p, f".tidy_tmp_{os.getpid()}_{i}")
        os.rename(s, t)
        temps.append((s, t, d))
    for s, t, d in temps:
        os.rename(t, d)
        JOURNAL.record({"op": "move", "src": s, "dst": d})
    msg = f"Renamed {len(plan)} files in {p}."
    if conflicts:
        msg += f" Skipped {len(conflicts)} because the new name was already taken."
    return msg


@tool("find_large_files", "Find the biggest files that take up disk space.",
      {"folder": S("Where to look; 'everywhere' = all drives (default home folder)"),
       "min_size_mb": N("Only files at least this big (default 50)"), "top": I("How many to show (default 20)")})
def find_large_files(ctx, folder="", min_size_mb=50, top=20):
    roots = roots_for(folder)
    walker = Walker(roots, 60)
    heap = []
    min_b = (min_size_mb or 0) * 1048576
    top = max(1, min(top, 100))
    total = 0
    for e, st, _ in walker.entries(ctx):
        if st.st_size >= min_b:
            total += st.st_size
            item = (st.st_size, e.path, st.st_mtime)
            if len(heap) < top:
                heapq.heappush(heap, item)
            else:
                heapq.heappushpop(heap, item)
    big = sorted(heap, reverse=True)
    if not big:
        return f"No files over {min_size_mb} MB in {_where(roots)}."
    note = " (stopped early - big area)" if walker.timed_out else ""
    ctx.card({"title": f"Biggest files · {human_size(sum(b[0] for b in big))} total",
              "sections": [{"items": [_row(p, s, m) for s, p, m in big]}]})
    return (f"Top {len(big)} largest files in {_where(roots)}{note} (shown on screen):\n"
            + "\n".join(_line(p, s, m) for s, p, m in big))


def _hash(path, deadline, partial=False):
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        if partial:
            h.update(f.read(65536))
        else:
            while chunk := f.read(1048576):
                h.update(chunk)
                if time.monotonic() > deadline:
                    raise TimeoutError
    return h.hexdigest()


@tool("find_duplicates", "Find duplicate files (identical content) that waste space.",
      {"folder": S("Where to look (default home folder)"), "min_size_kb": I("Ignore files smaller than this (default 10)")})
def find_duplicates(ctx, folder="", min_size_kb=10):
    roots = roots_for(folder)
    walker = Walker(roots, 40)
    deadline = time.monotonic() + 120
    by_size = defaultdict(list)
    cloud = 0
    for e, st, _ in walker.entries(ctx):
        if st.st_size < (min_size_kb or 0) * 1024 or st.st_size == 0:
            continue
        if getattr(st, "st_file_attributes", 0) & CLOUD_ONLY:
            cloud += 1
            continue
        by_size[st.st_size].append((e.path, st.st_mtime))
    groups, timed_out = [], walker.timed_out
    try:
        for size, items in sorted(by_size.items(), reverse=True):
            if len(items) < 2:
                continue
            if ctx.cancelled():
                break
            by_part = defaultdict(list)
            for path, m in items:
                try:
                    by_part[_hash(path, deadline, partial=True)].append((path, m))
                except OSError:
                    pass
            for cands in by_part.values():
                if len(cands) < 2:
                    continue
                by_full = defaultdict(list)
                for path, m in cands:
                    try:
                        by_full[_hash(path, deadline) if size > 65536 else "same"].append((path, m))
                    except OSError:
                        pass
                for same in by_full.values():
                    if len(same) > 1:
                        same.sort(key=lambda x: x[1])
                        groups.append((size, same))
    except TimeoutError:
        timed_out = True
    if not groups:
        return f"No duplicate files found in {_where(roots)}." + (f" ({cloud} online-only OneDrive files were skipped.)" if cloud else "")
    groups.sort(key=lambda g: -g[0] * (len(g[1]) - 1))
    wasted = sum(s * (len(g) - 1) for s, g in groups)
    sections = []
    for i, (size, same) in enumerate(groups[:25], 1):
        sections.append({"heading": f"Group {i} · {len(same)} copies · {human_size(size)} each",
                         "items": [_row(p, size, m, tag="keep" if j == 0 else "copy") for j, (p, m) in enumerate(same)]})
    ctx.card({"title": f"{len(groups)} sets of duplicates · {human_size(wasted)} could be freed", "sections": sections})
    lines = []
    for i, (size, same) in enumerate(groups[:15], 1):
        lines.append(f"Group {i} ({human_size(size)} each): keep {same[0][0]}; extra copies: " + "; ".join(p for p, _ in same[1:]))
    note = " (stopped early - big area)" if timed_out else ""
    if cloud:
        note += f" ({cloud} online-only OneDrive files skipped)"
    return (f"Found {len(groups)} duplicate groups in {_where(roots)}{note}; deleting the extra copies would free {human_size(wasted)}. "
            "The oldest file in each group is marked 'keep'.\n" + "\n".join(lines))


@tool("open_item", "Open a file or folder for the user, or show it in File Explorer.",
      {"path": S("Path"), "show_in_folder": B("Highlight it in its folder instead of opening it")}, ["path"])
def open_item(ctx, path, show_in_folder=False):
    p = _exists(path)
    if show_in_folder and os.path.exists(p):
        subprocess.Popen(f'explorer /select,"{p}"')
        return f"Showed {p} in File Explorer."
    os.startfile(p)
    return f"Opened {p}."


@tool("undo_last", "Undo the most recent change Zuxxy made (moves back, restores deleted files, etc.).", {})
def undo_last(ctx):
    return JOURNAL.undo_last()


@tool("ask_user", "Ask the user a short question with 2-4 clickable answer options. Use this when the request is unclear.",
      {"question": S("Short question"), "options": A("2-4 short answer options")}, ["question", "options"])
def ask_user(ctx, question, options):
    answer = ctx.ask(question, options[:5])
    if answer is None:
        return "The user didn't answer (they cancelled)."
    return f"User answered: {answer}"
