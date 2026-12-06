"""The agent loop: talks to the local LLM, runs tools, and talks to the UI through Qt signals."""
import json
import logging
import queue
import re
import threading
import time
from datetime import datetime

from PySide6.QtCore import QObject, Signal

from . import tools as T
from .config import HISTORY_TOKEN_BUDGET, IDLE_RESET_MIN, MAX_TOOL_ROUNDS, MODEL, TOOL_RESULT_CHARS
from .journal import JOURNAL
from .ollama_client import Ollama, OllamaError
from .quick import QuickHandler, parse as quick_parse
from .winpaths import KNOWN

log = logging.getLogger("tidy")


class Bridge(QObject):
    status = Signal(str)       # header status text
    mood = Signal(str)         # robot face: idle/thinking/working/happy/sad/waiting
    thinking = Signal()        # show typing dots
    partial = Signal(str)      # streaming reply text so far
    final = Signal(str)        # finished reply
    seal = Signal()            # stop the current live bubble (tools are about to run)
    note = Signal(str)         # small grey system line
    progress = Signal(str)     # update the last grey line
    card = Signal(object)      # result list
    confirm = Signal(object)   # {title, lines, danger}
    ask = Signal(object)       # {question, options}
    suggest = Signal(object)   # quick-reply chips (list of labels)
    say = Signal(str)          # a complete bot message in its own bubble (quick path; never touches the live bubble)
    busy = Signal(bool)
    ready = Signal(bool)
    hotkey = Signal()
    activate = Signal()


STATUS = {
    "list_folder": "Peeking into the folder…", "file_info": "Checking details…", "search_files": "Searching files…",
    "create_folder": "Creating folder…", "create_file": "Creating file…", "rename": "Renaming…", "move": "Moving…",
    "copy": "Copying…", "delete": "Cleaning up…", "organize_folder": "Organizing…", "bulk_rename": "Renaming files…",
    "find_large_files": "Hunting big files…", "find_duplicates": "Hunting duplicates…", "open_item": "Opening…",
    "undo_last": "Undoing…", "ask_user": "Waiting for you…",
}

ACTION_RE = re.compile(r"\b(delete|remove|trash|erase|move|cut|paste|copy|rename|sort|organi[sz]e|tidy|"
                       r"create|make|clean|find|search|show|list|open)\b", re.I)
NUDGE = ("(note from the app) You didn't call any tool, so nothing has happened yet. "
         "Call the right tool now to do what I asked. Do not claim it is done before a tool result says so.")
FAILED_MARKERS = ("ERROR", "BLOCKED", "The user didn't answer", "Stopped after")


VERB_TOOLS = {   # which tools actually fulfil each kind of request
    "sort": {"organize_folder"}, "organize": {"organize_folder"}, "organise": {"organize_folder"},
    "tidy": {"organize_folder"}, "clean": {"organize_folder", "delete", "find_duplicates", "find_large_files"},
    "rename": {"rename", "bulk_rename"}, "move": {"move"}, "cut": {"move"}, "paste": {"move", "copy"},
    "copy": {"copy"}, "delete": {"delete"}, "remove": {"delete"}, "trash": {"delete"}, "erase": {"delete"},
    "create": {"create_folder", "create_file"}, "make": {"create_folder", "create_file"},
    "open": {"open_item"},
}
READ_TOOLS = {"search_files", "list_folder", "find_large_files", "find_duplicates", "file_info", "open_item"}
for _v in ("find", "search", "show", "list"):
    VERB_TOOLS[_v] = READ_TOOLS


def request_done(text, results):
    """Did this round run the tool the request was actually about? ('move X into a new folder' -> needs move,
    not just the create_folder the model may do first.)"""
    verbs = {m.lower() for m in ACTION_RE.findall(text)}
    ran = {n for n, _ in results}
    if not verbs:
        return ran <= READ_TOOLS
    return all(ran & VERB_TOOLS.get(v, set()) for v in verbs)


def single_step(text):
    """True when the request asks for at most one kind of action ('sort my downloads', not 'find X and delete it')."""
    return len({m.lower() for m in ACTION_RE.findall(text)}) <= 1 and not re.search(r"\bthen\b", text, re.I)


def quick_reply(results):
    """Turn successful tool results into the chat reply, saving a whole extra AI call (~10-30 s on a CPU)."""
    out = []
    for name, res in results:
        if res.startswith("User declined"):
            out.append("Okay, I didn't change anything. 👍")
        elif name == "file_info":
            out.append(res)
        else:
            first = res.split("\n", 1)[0]
            listed = "(shown on screen)" in first
            first = re.sub(r"\s*\(shown on screen\)", "", first)
            first = re.sub(r"\s*Top \d+:?$", "", first).rstrip(":. ")
            first += "." if not first.endswith((".", "!", ")")) else ""
            out.append(first + (" They're listed above." if listed else ""))
    text = " ".join(out)
    text = re.sub(r"\b1 (match|group|file|folder|item)(?:es|s|\(s\))", r"1 \1", text)      # "1 matches" -> "1 match"
    text = re.sub(r"\b1 duplicate groups\b", "1 duplicate group", text)
    text = text.replace("item(s)", "items")
    return text + (" ✨" if not text.startswith("Okay, I didn't") else "")


GREETING_RE = re.compile(r"^\s*(hi+|hello|hey|yo|hola|good (morning|afternoon|evening)|help|"
                         r"what can you do|who are you)\b[\s\w,!?.']{0,30}$", re.I)
GREETING_REPLY = ("Hi! 👋 I can find files, sort messy folders by type or date, rename, move, copy and delete things, "
                  "and hunt down big files and duplicates. Try \"sort my Downloads\" or \"find big files\". "
                  "Say \"undo\" anytime to reverse my last change.")


UNDO_WORDS = {"undo", "undo that", "undo it", "undo last", "undo please", "please undo", "revert", "undo the last change"}
_TC_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def system_prompt():
    folders = "\n".join(f"- {k}: {v}" for k, v in KNOWN.items())
    return f"""You are Zuxxy, a small, cheerful robot that organizes files on the user's Windows laptop. You act ONLY through the provided tools.

User folders:
{folders}
Today is {datetime.now():%A, %d %B %Y}.

How to work:
- Use absolute Windows paths. Map words like "downloads" or "desktop" to the folders above.
- Never invent file paths. Get real paths from search_files, list_folder, find_large_files or find_duplicates first.
- If the request is unclear (which folder? which files? how to sort?), call ask_user with 2-4 short options. Ask one question at a time.
- "cut/paste" means move; "copy/paste" means copy. Remember what the user cut or copied earlier in this chat.
- To tidy or sort a folder use organize_folder. To rename many files use bulk_rename.
- The app itself asks the user to confirm risky actions and shows result lists on screen. So never ask "are you sure?" yourself and never repeat long file lists. Keep replies to 1-2 short, friendly sentences, without "anything else?" or "let me know" lines.
- For any request to find, sort, rename, move, copy, delete or create files, your FIRST step is always a tool call.
- If a tool result says BLOCKED or ERROR, explain simply and suggest what to do instead.
- If the user says undo, call undo_last.
- Nothing happens to any file unless you call a tool. Never say something is done (deleted, moved, renamed...) unless a tool result in this conversation says so."""


def parse_text_tool_calls(content):
    """Fallback for when the model writes a tool call as text instead of a structured call."""
    calls = []
    for m in _TC_RE.finditer(content or ""):
        try:
            obj = json.loads(m.group(1))
            calls.append({"function": {"name": obj["name"], "arguments": obj.get("arguments", {})}})
        except (ValueError, KeyError):
            pass
    if not calls:
        s = (content or "").strip()
        s = re.sub(r"^```(?:json)?|```$", "", s).strip()
        if s.startswith("{") and '"name"' in s:
            try:
                obj = json.loads(s)
                if obj.get("name") in T.TOOLS:
                    calls.append({"function": {"name": obj["name"], "arguments": obj.get("arguments") or obj.get("parameters") or {}}})
            except ValueError:
                pass
    return calls


class Ctx:
    """What tools can use to talk to the user during one request."""

    def __init__(self, agent):
        self.a = agent
        self.yes_to_all = False

    def confirm(self, title, lines, danger=False):
        if self.yes_to_all:
            return True
        v = self.a._wait_ui("confirm", {"title": title, "lines": lines, "danger": danger})
        if v == "all":
            self.yes_to_all = True
            return True
        return v == "yes"

    def ask(self, question, options):
        return self.a._wait_ui("ask", {"question": question, "options": options})

    def card(self, data):
        self.a.b.card.emit(data)

    def cancelled(self):
        return self.a._cancel.is_set()


class Agent:
    def __init__(self, bridge):
        self.b = bridge
        self.llm = Ollama()
        self.q = queue.Queue()
        self.history = []
        self.ready = False
        self._busy = self._warming = False
        self._clear = False
        self._stop = False
        self._cancel = threading.Event()
        self._resp_event = threading.Event()
        self._resp = None
        self._sys, self._sys_day = None, None
        self.last_active = time.time()
        self.tool_schemas = [t["schema"] for t in T.TOOLS.values()]
        self.thread = threading.Thread(target=self._run, name="tidy-agent", daemon=True)
        self.quick = QuickHandler(bridge)
        self._side = []                 # quick-path exchanges, merged into history by the agent thread
        self._side_lock = threading.Lock()

    # ------------------------------------------------------------ public (called from UI thread)
    def start(self):
        self.quick.start()
        self.thread.start()

    def _remember(self, text, reply):
        with self._side_lock:
            self._side += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]

    def submit(self, text):
        # instant path: "open X" / "find X" / a tapped choice: no AI, works even while the brain is loading
        choice = self.quick.pick(text)
        if choice is not None:
            self.quick.run_choice(choice)
            self._remember(text, f"(opened {choice[0]})")
            return
        self.quick.forget()
        intent = quick_parse(text)
        if intent is not None:
            self.quick.handle(text, intent)
            self._remember(text, f"(looked up '{' '.join(intent.words)}' and showed the results)")
            return
        if (not self.ready or self._warming) and not self._busy:
            self.b.note.emit("I'm still loading my brain. Your message is saved and I'll answer as soon as I'm ready "
                             "(the clock at the top shows how long it's been).")
        self.q.put(text)

    def _timed(self, label, fn):
        """Run a slow step (model load) while the header counts the seconds, so a wait never looks frozen."""
        t0, lock, done = time.time(), threading.Lock(), threading.Event()

        def tick():
            while not done.wait(1):
                with lock:
                    if not done.is_set():
                        s = int(time.time() - t0)
                        self.b.status.emit(f"{label} {s // 60}:{s % 60:02d}" if s >= 60 else f"{label} {s}s")
        threading.Thread(target=tick, name="tidy-tick", daemon=True).start()
        try:
            return fn()
        finally:
            with lock:
                done.set()

    def respond(self, value):
        self._resp = value
        self._resp_event.set()

    def cancel(self):
        self._cancel.set()
        self._resp = None
        self._resp_event.set()

    def new_chat(self):
        self._clear = True

    def prewarm(self):
        """Called when the chat opens: if the model was unloaded (idle timeout, or another app swapped it out),
        start loading it now so it's ready by the time the user has typed their request."""
        if not self.ready or self._busy or self._warming:
            return

        def work():
            try:
                if not self.llm.is_loaded():
                    t0 = time.time()
                    if self.llm.loaded_by_other():
                        log.info("model is loaded by another app with a different num_ctx: Ollama will reload it")
                    self._timed("Waking up my brain…", lambda: self.llm.warmup(self._system(), self.tool_schemas))
                    log.info("prewarm took %.1fs", time.time() - t0)
                    if not self._busy:
                        self.b.status.emit("Ready")
            except Exception:
                log.exception("prewarm failed")
            finally:
                self._warming = False
        self._warming = True
        threading.Thread(target=work, name="tidy-prewarm", daemon=True).start()

    def shutdown(self):
        self._stop = True
        self.cancel()
        self.q.put(None)
        self.llm.stop_server()

    # ------------------------------------------------------------ internals
    def _system(self):
        day = datetime.now().date()
        if self._sys_day != day:
            self._sys, self._sys_day = system_prompt(), day
        return self._sys

    def _wait_ui(self, kind, payload):
        self._resp = None
        self._resp_event.clear()
        self.b.mood.emit("waiting")
        self.b.status.emit("Waiting for you…")
        (self.b.confirm if kind == "confirm" else self.b.ask).emit(payload)
        while not self._resp_event.wait(0.25):
            if self._stop:
                return None
        self.b.mood.emit("working")
        self.b.status.emit("Working…")
        return self._resp

    def _startup(self):
        try:
            self.b.status.emit("Waking up…")
            self.b.mood.emit("thinking")
            if not self.llm.ensure_server():
                self.b.note.emit("I can't reach my brain (Ollama). Please install Ollama from ollama.com, then call me again.")
                self.b.status.emit("Brain offline")
                self.b.mood.emit("sad")
                return
            if not self.llm.has_model(MODEL):
                self.b.note.emit(f"Downloading my brain ({MODEL}, about 2.5 GB). This only happens once…")
                self.b.status.emit("Downloading brain…")
                self.llm.pull(MODEL, self.b.progress.emit)
                self.b.progress.emit("Brain downloaded!")
            t0 = time.time()
            if self.llm.loaded_by_other():
                log.info("model is loaded by another app with a different num_ctx: Ollama will reload it")
            self._timed("Warming up my brain…", lambda: self.llm.warmup(self._system(), self.tool_schemas))
            log.info("warmup took %.1fs", time.time() - t0)
            self.ready = True
            self.b.status.emit("Ready")
            self.b.mood.emit("idle")
            self.b.ready.emit(True)
        except Exception as ex:
            log.exception("startup failed")
            self.b.note.emit(f"My brain had trouble starting: {ex}")
            self.b.status.emit("Brain offline")
            self.b.mood.emit("sad")

    def _run(self):
        self._startup()
        while not self._stop:
            text = self.q.get()
            if text is None or self._stop:
                break
            self._busy = True
            self.b.busy.emit(True)
            try:
                if self._clear:
                    self.history, self._clear = [], False
                if not self.ready:
                    self._startup()
                    if not self.ready:
                        continue
                self._turn(text)
            except OllamaError as ex:
                log.exception("ollama error")
                self.b.final.emit(f"My brain hiccupped: {ex}")
                self.b.mood.emit("sad")
            except Exception as ex:
                log.exception("turn failed")
                self.b.final.emit(f"Oops, something went wrong: {ex}")
                self.b.mood.emit("sad")
            finally:
                self._busy = False
                self.b.busy.emit(False)
                if self.ready:
                    self.b.status.emit("Ready")

    def _messages(self):
        # keep the newest messages that fit the budget, always starting at a user message
        total, start = 0.0, None
        for i in range(len(self.history) - 1, -1, -1):
            total += len(json.dumps(self.history[i], ensure_ascii=False)) / 3.2
            if self.history[i]["role"] == "user":
                if start is not None and total > HISTORY_TOKEN_BUDGET:
                    break
                start = i
        if start:
            self.history = self.history[start:]
        return [{"role": "system", "content": self._system()}] + self.history

    def _on_text(self, content):
        s = content.lstrip()
        if s and not s.startswith(("<", "{", "`")):
            self.b.partial.emit(content)

    def _turn(self, text):
        self._cancel.clear()
        if time.time() - self.last_active > IDLE_RESET_MIN * 60:
            self.history = []
        self.last_active = time.time()
        with self._side_lock:
            self.history += self._side
            self._side = []

        if text.strip().lower().rstrip("!.? ") in UNDO_WORDS:      # instant, no AI needed
            self.b.mood.emit("working")
            result = JOURNAL.undo_last()
            self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": result}]
            self.b.final.emit(result)
            self.b.mood.emit("happy" if result.startswith("Undid") else "idle")
            return

        if GREETING_RE.match(text) and not ACTION_RE.search(text):      # instant, no AI needed
            self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": GREETING_REPLY}]
            self.b.final.emit(GREETING_REPLY)
            self.b.mood.emit("happy")
            return

        JOURNAL.begin(text)
        ctx = Ctx(self)
        self.history.append({"role": "user", "content": text})
        used_tools = nudged = False
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                if self._cancel.is_set():
                    self.b.final.emit("Okay, I stopped. ✋")
                    self.b.mood.emit("idle")
                    return
                self.b.thinking.emit()
                self.b.mood.emit("thinking")
                self.b.status.emit("Thinking…")
                content, calls = self.llm.chat(self._messages(), self.tool_schemas, self._on_text, self._cancel)
                if not calls:
                    calls = parse_text_tool_calls(content)
                    if calls:
                        content = ""
                msg = {"role": "assistant", "content": content}
                if calls:
                    msg["tool_calls"] = calls
                self.history.append(msg)
                if not calls and not used_tools and not nudged and not self._cancel.is_set() and ACTION_RE.search(text):
                    # the model answered an action request without acting (it sometimes "pretends" it's done):
                    # take back what it streamed and make it actually call a tool
                    nudged = True
                    log.info("no tool call for an action request; nudging. model said: %s", content[:200])
                    self.b.partial.emit("On it…")
                    self.b.seal.emit()
                    self.history.append({"role": "user", "content": NUDGE})
                    continue
                if not calls and not used_tools and nudged and ACTION_RE.search(text) and not self._cancel.is_set():
                    # still no tool after the nudge: never pass on a made-up "done"
                    log.warning("model would not call a tool for: %s | it said: %s", text[:200], content[:200])
                    self.history[-1]["content"] = "(I didn't do anything for that request.)"
                    self.b.final.emit("Hmm, I didn't actually do that one. 😅 Could you say it a bit differently? "
                                      "Naming the exact file or folder helps.")
                    self.b.mood.emit("sad")
                    return
                if not calls:
                    if self._cancel.is_set():
                        self.b.final.emit((content.strip() + " …") if content.strip() else "Okay, I stopped. ✋")
                        self.b.mood.emit("idle")
                    else:
                        self.b.final.emit(content.strip() or "Done! ✨")
                        self.b.mood.emit("happy")
                    return
                self.b.seal.emit()
                used_tools = True
                results = []
                for c in calls:
                    fn = c.get("function") or {}
                    name, args = fn.get("name", ""), fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    log.info("tool %s %s", name, json.dumps(args, ensure_ascii=False)[:500])
                    self.b.mood.emit("working")
                    self.b.status.emit(STATUS.get(name, "Working…"))
                    result = T.run_tool(name, args, ctx)
                    log.info("-> %s", result[:300].replace("\n", " | "))
                    if len(result) > TOOL_RESULT_CHARS:
                        result = result[:TOOL_RESULT_CHARS] + "\n…(truncated)"
                    self.history.append({"role": "tool", "content": result, "tool_name": name})
                    results.append((name, result))
                    if self._cancel.is_set():
                        break
                if (results and single_step(text) and request_done(text, results) and not self._cancel.is_set()
                        and all(n != "ask_user" and not r.startswith(FAILED_MARKERS) for n, r in results)):
                    reply = quick_reply(results)
                    self.history.append({"role": "assistant", "content": reply})
                    self.b.final.emit(reply)
                    self.b.mood.emit("happy")
                    return
            self.b.final.emit("Phew, that took a lot of steps! I paused here. Tell me what to do next.")
            self.b.mood.emit("idle")
        finally:
            JOURNAL.commit()
