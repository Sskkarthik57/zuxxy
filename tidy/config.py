import os
from pathlib import Path

APP_NAME = "Zuxxy"
APP_DIR = Path(__file__).resolve().parent.parent          # the project folder (code)
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "TidyBot"
DATA_DIR.mkdir(parents=True, exist_ok=True)

JOURNAL_FILE = DATA_DIR / "journal.json"   # undo history
LOG_FILE = DATA_DIR / "tidy.log"
ICON_FILE = DATA_DIR / "tidy.ico"

# ---- local AI brain (Ollama) ----
OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "qwen3:4b-instruct"   # ~2.5 GB on disk, ~3.9 GB RAM while loaded. Benchmarked on this laptop
                              # against qwen2.5:7b: slightly faster replies, never faked an action, and it's
                              # the model the Weather Agent uses too, so the two apps share it instead of
                              # evicting each other (each reload costs ~100 s).
NUM_CTX = 8192                # context window (keeps RAM use well under 16 GB)
KEEP_ALIVE = "15m"            # unload the model from RAM after 15 idle minutes
TEMPERATURE = 0.2

# ---- agent behaviour ----
MAX_TOOL_ROUNDS = 10
TOOL_RESULT_CHARS = 3500
HISTORY_TOKEN_BUDGET = 4500
IDLE_RESET_MIN = 30           # start a fresh conversation after 30 idle minutes

# ---- voice input (offline speech-to-text with faster-whisper) ----
VOICE_MODEL = "base.en"       # ~150 MB RAM, ~1 s per sentence on this CPU. "small.en" = more accurate, ~3x slower
VOICE_CPU_THREADS = 4
VOICE_IDLE_UNLOAD_MIN = 10    # free the speech model's RAM after 10 minutes without voice use

HOTKEY_LABEL = "Win + O"
FALLBACK_HOTKEY_LABEL = "Ctrl + Alt + Space"
