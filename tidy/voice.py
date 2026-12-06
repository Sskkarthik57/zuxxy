"""Voice input: record from the microphone with Qt, turn speech into text offline with faster-whisper.

Click the mic (or Ctrl+M), talk, and stop talking: recording ends by itself after a short pause, the
words are transcribed on this laptop (no internet) and sent like a typed message.
"""
import logging
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

from .config import VOICE_CPU_THREADS, VOICE_IDLE_UNLOAD_MIN, VOICE_MODEL

log = logging.getLogger("tidy")

RATE = 16000              # whisper wants 16 kHz mono
MAX_SECONDS = 20          # hard stop for one recording
NO_SPEECH_SECONDS = 7     # give up if nothing was said in this long
END_SILENCE_SECONDS = 1.3 # this much quiet after speaking ends the recording
PROMPT = ("Zuxxy, find my files. Sort Downloads, Desktop, Documents, Pictures. Rename, move, copy, delete, "
          "open the folder. PDF, PowerShell script, Excel sheet.")


def available():
    try:
        import faster_whisper  # noqa: F401
        from PySide6.QtMultimedia import QAudioSource  # noqa: F401
        return True
    except Exception:
        return False


class _Transcriber:
    """Loads the whisper model on first use and unloads it after some idle minutes to give the RAM back."""

    def __init__(self):
        self._model = None
        self._lock = threading.Lock()
        self._unload_timer = None

    def preload(self):
        threading.Thread(target=self._get, name="tidy-voice-load", daemon=True).start()

    def _get(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                t0 = time.time()
                try:      # the model is normally already in the Hugging Face cache: don't touch the network
                    self._model = WhisperModel(VOICE_MODEL, device="cpu", compute_type="int8",
                                               cpu_threads=VOICE_CPU_THREADS, local_files_only=True)
                except Exception:
                    log.info("voice model %s not cached yet, downloading it once", VOICE_MODEL)
                    self._model = WhisperModel(VOICE_MODEL, device="cpu", compute_type="int8",
                                               cpu_threads=VOICE_CPU_THREADS)
                log.info("voice model %s loaded in %.1fs", VOICE_MODEL, time.time() - t0)
            self._arm_unload()
            return self._model

    def _arm_unload(self):
        if self._unload_timer:
            self._unload_timer.cancel()
        self._unload_timer = threading.Timer(VOICE_IDLE_UNLOAD_MIN * 60, self._unload)
        self._unload_timer.daemon = True
        self._unload_timer.start()

    def _unload(self):
        with self._lock:
            if self._model is not None:
                self._model = None
                log.info("voice model unloaded after %d idle minutes", VOICE_IDLE_UNLOAD_MIN)

    def transcribe(self, audio):
        model = self._get()
        t0 = time.time()
        segments, _info = model.transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                           condition_on_previous_text=False, initial_prompt=PROMPT)
        text = " ".join(s.text.strip() for s in segments).strip()
        log.info("voice: %.1fs of audio -> %r in %.1fs", len(audio) / RATE, text[:120], time.time() - t0)
        return text


class VoiceInput(QObject):
    state = Signal(str)     # "listening" | "transcribing" | "idle"
    level = Signal(float)   # 0..1 loudness while listening
    text = Signal(str)      # recognised words
    error = Signal(str)     # friendly message for the chat

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ok = available()
        self._tr = _Transcriber() if self.ok else None
        self._source = self._io = None
        self._fmt = None
        self._chunks = []
        self._busy = False
        self._poll = QTimer(self)
        self._poll.setInterval(50)
        self._poll.timeout.connect(self._read)

    @property
    def listening(self):
        return self._source is not None

    def toggle(self):
        if self.listening:
            self.stop()
        else:
            self.start()

    # ---------------------------------------------------------------- recording
    def start(self):
        if not self.ok:
            self.error.emit("Voice needs the speech add-on. Run setup_tidy.ps1 once to install it.")
            return
        if self._busy or self.listening:
            return
        from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
        dev = QMediaDevices.defaultAudioInput()
        if dev.isNull():
            self.error.emit("I can't find a microphone. Plug one in, or check Windows Sound settings.")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
        self._fmt = fmt
        self._tr.preload()                       # load whisper while the user is still talking
        self._source = QAudioSource(dev, fmt, self)
        self._io = self._source.start()
        if self._io is None:
            self._source = None
            self.error.emit("I couldn't open the microphone. Check Settings > Privacy & security > Microphone, "
                            "and turn on \"Let desktop apps access your microphone\".")
            return
        self._chunks, self._t0 = [], time.monotonic()
        self._speech_t = self._last_loud = None
        self._floor = None
        self._peak = 0.0
        self._poll.start()
        self.state.emit("listening")
        log.info("voice: listening (%d Hz, %d ch, %s)", fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat())

    def _to_float(self, raw):
        import numpy as np
        f = self._fmt.sampleFormat()
        from PySide6.QtMultimedia import QAudioFormat
        SF = QAudioFormat.SampleFormat
        if f == SF.Int16:
            a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif f == SF.Int32:
            a = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif f == SF.Float:
            a = np.frombuffer(raw, dtype=np.float32).copy()
        else:   # UInt8
            a = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        ch = max(1, self._fmt.channelCount())
        if ch > 1:
            a = a[: len(a) // ch * ch].reshape(-1, ch).mean(axis=1)
        return a

    def _read(self):
        if self._io is None:
            return
        raw = bytes(self._io.readAll().data())
        now = time.monotonic()
        if raw:
            import numpy as np
            a = self._to_float(raw)
            self._chunks.append(a)
            rms = float(np.sqrt(np.mean(a * a))) if len(a) else 0.0
            self._peak = max(self._peak, float(np.max(np.abs(a))) if len(a) else 0.0)
            if self._floor is None or now - self._t0 < 0.4:      # learn the room's background noise first
                self._floor = min(rms if self._floor is None else max(self._floor, rms), 0.015)
            loud = rms > max(0.012, (self._floor or 0) * 3.0)
            if loud:
                self._last_loud = now
                if self._speech_t is None:
                    self._speech_t = now
            self.level.emit(min(1.0, rms * 12))
        elapsed = now - self._t0
        if self._speech_t is None and elapsed > NO_SPEECH_SECONDS:
            self.stop(silent_reason="nothing")
        elif self._speech_t is not None and now - (self._last_loud or now) > END_SILENCE_SECONDS:
            self.stop()
        elif elapsed > MAX_SECONDS:
            self.stop()

    def stop(self, silent_reason=None):
        if not self.listening:
            return
        self._read()
        self._poll.stop()
        self._source.stop()
        self._source.deleteLater()
        self._source = self._io = None
        import numpy as np
        audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype=np.float32)
        self._chunks = []
        rate = self._fmt.sampleRate()
        if rate != RATE and len(audio):
            n = int(len(audio) * RATE / rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
        if self._peak == 0.0 and len(audio):
            self.state.emit("idle")
            self.error.emit("The microphone is sending pure silence. Windows may be blocking it: open Settings > "
                            "Privacy & security > Microphone and turn on \"Let desktop apps access your microphone\".")
            return
        if silent_reason == "nothing" or len(audio) < RATE * 0.3:
            self.state.emit("idle")
            self.error.emit("I didn't hear anything. Click the mic and talk a little louder or closer. 🎙️")
            return
        self._busy = True
        self.state.emit("transcribing")
        threading.Thread(target=self._transcribe, args=(audio,), name="tidy-voice", daemon=True).start()

    def cancel(self):
        if self.listening:
            self._poll.stop()
            self._source.stop()
            self._source.deleteLater()
            self._source = self._io = None
            self._chunks = []
            self.state.emit("idle")

    def _transcribe(self, audio):
        try:
            text = self._tr.transcribe(audio)
            if text and text.strip(" .!?") and text.strip(" .!?").lower() not in {"you", "thank you", "thanks"}:
                self.text.emit(text)
            else:
                self.error.emit("Sorry, I couldn't make out any words. Try again? 🎙️")
        except Exception as ex:
            log.exception("voice transcription failed")
            self.error.emit(f"My ears glitched: {ex}")
        finally:
            self._busy = False
            self.state.emit("idle")
