"""Tiny client for the local Ollama server (no extra dependencies)."""
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from .config import KEEP_ALIVE, MODEL, NUM_CTX, OLLAMA_URL, TEMPERATURE

log = logging.getLogger("tidy")
CREATE_NO_WINDOW = 0x08000000
STALL_SECONDS = 180      # restart a model download that hasn't gained a byte for this long


class OllamaError(Exception):
    pass


class Ollama:
    def __init__(self, model=MODEL):
        self.proc = None   # set only if *we* started the server
        self.model = model
        self.last_stats = {}

    # ---------------------------------------------------------------- server
    @staticmethod
    def exe():
        found = shutil.which("ollama")
        if found:
            return found
        p = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
        return p if os.path.exists(p) else None

    def _get(self, path, timeout=3):
        with urllib.request.urlopen(OLLAMA_URL + path, timeout=timeout) as r:
            return json.loads(r.read())

    def _post(self, path, body, timeout=900):
        req = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as ex:
            try:
                msg = json.loads(ex.read()).get("error", str(ex))
            except Exception:
                msg = str(ex)
            raise OllamaError(msg) from None

    def is_up(self):
        try:
            self._get("/api/version", timeout=1.5)
            return True
        except Exception:
            return False

    def ensure_server(self):
        if self.is_up():
            return True
        exe = self.exe()
        if not exe:
            return False
        env = os.environ.copy()
        env.update({"OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_KEEP_ALIVE": KEEP_ALIVE})
        log.info("starting ollama serve: %s", exe)
        self.proc = subprocess.Popen([exe, "serve"], env=env, creationflags=CREATE_NO_WINDOW,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        for _ in range(60):
            if self.is_up():
                return True
            time.sleep(0.5)
        return False

    def stop_server(self):
        if self.proc and self.proc.poll() is None:
            log.info("stopping ollama server we started")
            self.proc.terminate()

    # ---------------------------------------------------------------- models
    def is_loaded(self):
        """Is our model currently in RAM with our context size (so a reply can start right away)?
        Another app may have loaded the same model with a different num_ctx: then Ollama must reload it."""
        try:
            for m in self._get("/api/ps").get("models", []):
                if self.model in (m.get("name"), m.get("model")):
                    ctx = m.get("context_length")
                    return not ctx or ctx == NUM_CTX
            return False
        except Exception:
            return False

    def loaded_by_other(self):
        """Our model is loaded, but with another app's context size (a reload is needed)."""
        try:
            return any(self.model in (m.get("name"), m.get("model")) and m.get("context_length")
                       and m.get("context_length") != NUM_CTX for m in self._get("/api/ps").get("models", []))
        except Exception:
            return False

    def has_model(self, model=MODEL):
        try:
            names = [m.get("name", "") for m in self._get("/api/tags").get("models", [])]
        except Exception:
            return False
        want = model if ":" in model else model + ":latest"
        return any(n == want for n in names)

    def pull(self, model=MODEL, on_progress=None, attempts=8):
        """Download the model. Ollama keeps partial downloads, so after a dropped connection we just resume."""
        for attempt in range(1, attempts + 1):
            try:
                if self._pull_once(model, on_progress) or self.has_model(model):
                    return
                raise OllamaError("download finished but the model isn't listed")
            except (OllamaError, OSError, ValueError) as ex:      # URLError/timeouts/resets are OSErrors
                log.warning("pull attempt %d/%d failed: %s", attempt, attempts, ex)
                if attempt == attempts:
                    raise OllamaError(f"download kept failing ({ex}). Check the internet connection, then message me to try again.")
                wait = min(10 * attempt, 60)
                if on_progress:
                    on_progress(f"Connection hiccup, resuming the download in {wait} s… (try {attempt + 1} of {attempts})")
                time.sleep(wait)
                self.ensure_server()

    def _pull_once(self, model, on_progress):
        last, seen, moved_t = -1, {}, time.monotonic()
        with self._post("/api/pull", {"model": model, "stream": True}, timeout=300) as r:
            for raw in r:
                if not raw.strip():
                    continue
                obj = json.loads(raw)
                if obj.get("error"):
                    raise OllamaError(obj["error"])
                if obj.get("status") == "success":
                    return True
                total, done = obj.get("total"), obj.get("completed")
                # Ollama keeps sending status lines even when its download is stuck (e.g. after sleep or a
                # network drop), so watch the byte count: closing the request cancels the stuck download.
                sig = (obj.get("status"), obj.get("digest"))
                now = time.monotonic()
                if (done is not None and done > seen.get(sig, -1)) or (done is None and sig not in seen):
                    seen[sig] = done if done is not None else 0
                    moved_t = now
                elif now - moved_t > STALL_SECONDS:
                    raise OllamaError(f"download stalled (no progress for {STALL_SECONDS // 60} min)")
                if on_progress and total and done:
                    pct = int(done * 100 / total)
                    if pct != last:
                        last = pct
                        on_progress(f"Downloading my brain… {pct}%  ({done / 1e9:.1f} / {total / 1e9:.1f} GB)")

    # ---------------------------------------------------------------- chat
    def _body(self, messages, tools, stream, **opts):
        options = {"num_ctx": NUM_CTX, "temperature": TEMPERATURE}
        options.update(opts)
        body = {"model": self.model, "messages": messages, "stream": stream, "keep_alive": KEEP_ALIVE,
                "options": options, "think": False}      # no hidden "reasoning" text: it only costs time here
        if tools:
            body["tools"] = tools
        return body

    def _record(self, obj, t0):
        """Keep timing numbers from Ollama's last message (they explain where a slow reply spent its time)."""
        ns = 1e9
        self.last_stats = s = {
            "load_s": obj.get("load_duration", 0) / ns,
            "prompt_tokens": obj.get("prompt_eval_count", 0), "prompt_s": obj.get("prompt_eval_duration", 0) / ns,
            "out_tokens": obj.get("eval_count", 0), "out_s": obj.get("eval_duration", 0) / ns,
            "total_s": time.monotonic() - t0,
        }
        log.info("llm %.1fs: load %.1fs, read %d tok in %.1fs, wrote %d tok in %.1fs", s["total_s"], s["load_s"],
                 s["prompt_tokens"], s["prompt_s"], s["out_tokens"], s["out_s"])

    def warmup(self, system_prompt, tools):
        """Load the model and pre-compute the (long) system prompt + tool list so the first reply is fast."""
        msgs = [{"role": "system", "content": system_prompt}, {"role": "user", "content": "hi"}]
        with self._post("/api/chat", self._body(msgs, tools, False, num_predict=1)) as r:
            r.read()

    def chat(self, messages, tools, on_text=None, cancel=None):
        content, calls, t0 = "", [], time.monotonic()
        with self._post("/api/chat", self._body(messages, tools, True)) as r:
            for raw in r:
                if cancel is not None and cancel.is_set():
                    break
                if not raw.strip():
                    continue
                obj = json.loads(raw)
                if obj.get("error"):
                    raise OllamaError(obj["error"])
                msg = obj.get("message") or {}
                if msg.get("content"):
                    content += msg["content"]
                    if on_text:
                        on_text(content)
                if msg.get("tool_calls"):
                    calls.extend(msg["tool_calls"])
                if obj.get("done"):
                    self._record(obj, t0)
                    break
        return content, calls
