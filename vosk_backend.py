"""
vosk_backend.py — Two-mode cross-platform Vosk engine.

MODE 1: StrictListener  — grammar-constrained, zero false positives.
        Used by mainController.py for mode switching (eye/smile/head/voice/keyboard).

MODE 2: SmartListener   — free-form + prefix validation, handles dynamic commands.
        Used by voice_commands.py where commands have variable arguments
        e.g. "search for cats", "open notepad", "type hello world".

Both modes:
  • Indian-accent Vosk model (vosk-model-small-en-in-0.4)
  • Dynamic RMS noise floor  (adapts to the room)
  • Pre-speech buffer        (no clipped first syllables)
  • sounddevice backend      (stable on Windows / Linux / macOS)
  • Auto-downloads model on first run
"""
import sys
import os
import json
import time
import queue
import threading
import zipfile
import urllib.request
from collections import deque

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except ImportError:
    np = None
    NUMPY_AVAILABLE = False
    print("⚠️  numpy not installed — run: pip install numpy")

try:
    import sounddevice as sd
    SD_AVAILABLE = True
except ImportError:
    SD_AVAILABLE = False
    print("⚠️  sounddevice not installed — run: pip install sounddevice")

try:
    from vosk import Model, KaldiRecognizer
    VOSK_AVAILABLE = True
except ImportError:
    VOSK_AVAILABLE = False
    print("⚠️  vosk not installed — run: pip install vosk")

# ── Resource & Model paths ────────────────────────────────────────────────────

def resolve_resource_path(relative_path: str) -> str:
    """
    Resolve a resource path independently of the current working directory.

    Supports:
      1. Running directly from Python source.
      2. Running inside a PyInstaller bundle (sys._MEIPASS).
      3. Running alongside a frozen PyInstaller executable.
    """
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, relative_path))
    if getattr(sys, "frozen", False):
        candidates.append(
            os.path.join(os.path.dirname(os.path.abspath(sys.executable)), relative_path)
        )
    candidates.append(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)
    )

    for path in candidates:
        if os.path.exists(path):
            return path

    return candidates[0]


def validate_vosk_model(model_dir: str) -> tuple[bool, str]:
    """Verify that model_dir exists and contains the required Vosk files."""
    if not os.path.isdir(model_dir):
        return False, f"Vosk model directory missing at expected path: {model_dir}"

    required_files = [
        os.path.join("am", "final.mdl"),
        os.path.join("conf", "model.conf"),
    ]
    missing = [
        rel for rel in required_files
        if not os.path.isfile(os.path.join(model_dir, rel))
    ]
    graph_dir = os.path.join(model_dir, "graph")
    if not os.path.isdir(graph_dir) or not os.listdir(graph_dir):
        missing.append("graph/")

    if missing:
        return (
            False,
            f"Vosk model at '{model_dir}' is incomplete (missing: {', '.join(missing)})",
        )
    return True, ""


MODEL_URL   = "https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip"
MODEL_DIR   = resolve_resource_path("model-en-in")
SAMPLE_RATE = 16000

# Tuned real-time audio & endpoint parameters (benchmarked at 16 kHz mono):
#   50 ms block (800 samples) + 500 ms silence timeout + 500 ms pre-speech ring buffer
#   with a bounded queue (128 items ≈ 6.4 s) to avoid unbounded lag accumulation.
DEFAULT_BLOCKSIZE                   = 800
DEFAULT_SILENCE_TIMEOUT_SEC         = 0.50
DEFAULT_PRE_BUFFER_CHUNKS           = 10
DEFAULT_QUEUE_MAXSIZE               = 128
DEFAULT_MODE_CONFIDENCE             = 0.70

# Tuned real-time parameters for SmartListener (benchmarked across 450/400/375/350 ms):
#   25 ms block (400 samples) + 400 ms silence timeout + 500 ms pre-speech ring buffer (20 chunks)
#   + 256-item bounded queue (6.4 s headroom) + 2.5 s pending incomplete-command window
#   + 200 ms reactive free-text settle window (prevents hesitation fragmentation).
DEFAULT_COMMAND_BLOCKSIZE           = 400
DEFAULT_COMMAND_SILENCE_TIMEOUT_SEC = 0.400
DEFAULT_COMMAND_PRE_BUFFER_CHUNKS   = 20
DEFAULT_COMMAND_QUEUE_MAXSIZE       = 256
DEFAULT_MAX_UTTERANCE_SEC           = 6.0
DEFAULT_PENDING_COMMAND_TIMEOUT_SEC = 2.5
DEFAULT_FREE_TEXT_SETTLE_SEC        = 0.20

_MODEL_CACHE: dict[str, "Model"] = {}
_MODEL_CACHE_LOCK = threading.Lock()


def get_cached_vosk_model(model_name: str, allow_download: bool = False):
    """
    Validate, load once, and cache a Vosk Model by resolved directory path.
    Prevents repeated multi-megabyte model reloads across mode switches.
    """
    if not VOSK_AVAILABLE:
        return None
    if allow_download and model_name == "model-en-in":
        if not _download_model():
            return None

    model_dir = resolve_resource_path(model_name)
    valid, err = validate_vosk_model(model_dir)
    if not valid:
        print(f"❌ {err}")
        return None

    cache_key = os.path.normcase(os.path.abspath(model_dir))
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(cache_key)
        if cached is not None:
            return cached
        try:
            loaded = Model(model_dir)
        except Exception as e:
            print(f"❌ Vosk model load error ({model_dir}): {e}")
            return None
        _MODEL_CACHE[cache_key] = loaded
        return loaded

# ── MODE 1: Strict grammar (mainController mode-switch words) ─────────────────
STRICT_GRAMMAR = ["eye", "smile", "head", "voice", "keyboard", "[unk]"]

# ── MODE 2: Smart prefixes (voice_commands.py) ───────────────────────────────
# A command is VALID if its first word(s) match one of these prefixes.
# Everything after the prefix is accepted as the dynamic argument.
# This allows "search for cats", "open notepad", "type hello world" etc.
# ── Known valid arguments per prefix (for fuzzy correction) ──────────────────
# When Vosk mishears "notepad" as "northward", fuzzy matching snaps it back.
KNOWN_ARGS = {
    "open": [
        # apps
        "notepad", "calculator", "terminal", "files", "spotify", "vscode",
        "vlc", "zoom", "discord", "slack", "settings", "chrome", "firefox",
        "edge", "word", "excel", "powerpoint", "paint", "explorer",
        "task manager",
        # websites
        "google", "youtube", "gmail", "maps", "github", "netflix",
        "whatsapp", "telegram", "linkedin", "instagram", "twitter",
        "reddit", "amazon", "facebook", "meet", "drive", "calendar",
        "photos", "docs", "sheets", "slides", "notion", "figma",
        "chatgpt", "claude", "translate", "weather", "news", "keep",
        # folders
        "downloads", "documents", "pictures", "desktop", "music", "videos",
        # misc
        "keyboard", "magnifier", "bookmarks", "trash", "recycle bin",
        "inbox", "find",
    ],
    "search": [
        # free-form — keep as-is, no correction
    ],
    "youtube": [],
    "switch to": [
        "chrome", "firefox", "edge", "notepad", "explorer", "terminal",
        "vscode", "spotify", "zoom", "discord", "slack", "word", "excel",
        "powerpoint", "paint", "calculator", "settings", "task manager",
    ],
    "go to tab": ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
    "whatsapp": ["mom", "dad", "boss", "friend"],
    "message":  ["mom", "dad", "boss", "friend"],
    "email":    ["mom", "dad", "boss", "friend"],
    "call":     ["mom", "dad", "boss", "friend"],
    "quick reply": ["yes", "no", "busy", "later", "thanks", "welcome",
                    "on my way", "sorry", "ok", "done"],
    "run macro":    [],
    "play macro":   [],
    "delete macro": [],
}

COMMAND_PREFIXES = {
    # ── single-word fixed commands (no argument needed) ───────────────────────
    "click", "copy", "paste", "cut", "undo", "redo", "find",
    "save", "print", "rename", "refresh", "reload", "bookmark",
    "minimize", "maximize", "dictate", "mute", "unmute",
    "play", "pause", "next", "previous", "screenshot",
    "battery", "time", "date", "help", "commands", "weather", "news",
    "calculator", "escape", "enter",

    # ── two-word fixed commands ───────────────────────────────────────────────
    "stop voice", "exit voice", "quit voice", "face control", "back to face",
    "switch to eye", "switch to eye mode", "eye mode", "activate eye mode",
    "switch to smile", "switch to smile mode", "smile mode", "activate smile mode",
    "switch to head", "switch to head mode", "head mode", "activate head mode",
    "switch to keyboard", "switch to keyboard mode", "keyboard mode", "activate keyboard mode",
    "show captions", "hide captions", "show subtitles", "hide subtitles",
    "open keyboard", "virtual keyboard", "on screen keyboard",
    "stop dictating", "stop dictation", "exit dictation", "dictation mode",
    "read page", "read screen", "read this", "read aloud",
    "new tab", "close tab", "next tab", "previous tab",
    "go back", "go forward", "hard refresh", "force refresh",
    "open bookmarks", "full screen", "fullscreen",
    "zoom in", "zoom out", "reset zoom", "default zoom",
    "clear history", "developer tools", "inspect element",
    "last closed tab", "reopen tab", "restore tab",
    "pin tab", "duplicate tab", "mute tab", "list tabs", "show tabs",
    "clear clipboard", "empty clipboard", "show clipboard",
    "clipboard history", "copy all",
    "scroll up", "scroll down", "page up", "page down",
    "scroll top", "go top", "scroll bottom", "go bottom",
    "left click", "right click", "double click", "middle click",
    "mouse center",
    "select all", "save as", "save file",
    "press enter", "hit enter", "press escape", "press esc",
    "press space", "press spacebar", "press tab",
    "press backspace", "delete word", "press delete",
    "volume up", "volume down",
    "next song", "next track", "previous song", "previous track",
    "new folder", "create folder", "new file",
    "empty trash", "empty recycle bin", "open recycle bin", "open trash",
    "switch window", "alt tab", "show desktop", "snap left", "snap right",
    "close window", "close app",
    "compose email", "new email", "write email",
    "check inbox", "check email", "open inbox",
    "reply email", "zoom meeting", "google meet",
    "lock screen", "lock computer",
    "wifi on", "wifi off", "turn on wifi", "turn off wifi",
    "disk usage", "disk space", "task manager",
    "open magnifier", "narrator on", "narrator off",
    "turn on narrator", "turn off narrator",
    "high contrast", "toggle contrast",
    "bigger text", "increase text size", "larger font",
    "sticky keys",
    "list quick replies", "show quick replies",
    "list macros", "show macros",
    "record macro", "start recording", "start macro",
    "stop recording", "stop macro",
    "quick reply", "send quick",
    "add quick reply", "save reply",
    "run macro", "play macro", "delete macro",
    "window left", "window right",
    "new doc", "new sheet", "new presentation",
    "new google doc", "new google sheet", "new google slide",
    # ── universal hands-free workflows (YouTube, Docs, PPT, Tests, Overlays) ──
    "stop motionq", "stop motion q", "stop motion cue",
    "exit motionq", "exit motion q", "exit motion cue",
    "quit motionq", "quit motion q", "quit motion cue",
    "show numbers", "show labels", "hide numbers", "hide labels",
    "show grid", "hide grid", "close grid", "refresh apps",
    "next field", "previous field", "next question", "previous question", "check box",
    "skip ad", "theater mode", "miniplayer", "captions", "subtitles",
    "skip forward", "rewind", "next video", "previous video", "speed up", "slow down",
    "bold", "italic", "underline", "bullet list", "numbered list",
    "new paragraph", "new line", "align left", "align center", "align right",
    "new slide", "duplicate slide", "delete slide",
    "start slideshow", "next slide", "previous slide", "end slideshow",

    # ── variable-argument prefixes ────────────────────────────────────────────
    # Everything AFTER the prefix is the dynamic argument.
    "stop", "exit", "quit", "face", "back", "back to",  # held heads for two/three-word exit commands
    "open",           # open notepad / open youtube / open downloads / open any installed app
    "search",         # search for cats / search python tutorials
    "youtube",        # youtube lo-fi music
    "type",           # type hello world
    "write",          # write my address is
    "click on",       # click on search bar
    "select option",  # select option b
    "choose option",  # choose option a
    "grid",           # grid 5
    "number",         # number 4
    "switch to",      # switch to chrome / switch to notepad
    "focus",          # focus chrome
    "go to tab",      # go to tab 3
    "go to window",   # go to window explorer
    "translate",      # translate how are you in french
    "define",         # define entropy
    "definition of",  # definition of machine learning
    "meaning of",     # meaning of ephemeral
    "set timer",      # set timer 5 minutes
    "start timer",    # start timer 30 seconds
    "set alarm",      # set alarm 7 am
    "alarm at",       # alarm at 8 30
    "remind me",      # remind me to call mom
    "reminder",       # reminder team meeting
    "send email to",  # send email to boss
    "email",          # email dad
    "whatsapp",       # whatsapp friend
    "message",        # message mom
    "call",           # call dad
    "video call",     # video call sister
    "schedule meeting",  # schedule meeting tomorrow
    "zoom page",      # zoom page 150
    "add event",      # add event birthday
    "move mouse",     # move mouse left / right / up / down
}

# Prefixes that require a trailing argument to form an executable command.
INCOMPLETE_PREFIXES = {
    "stop",
    "exit",
    "quit",
    "stop motion",
    "exit motion",
    "quit motion",
    "face",
    "back",
    "back to",
    "open",
    "search",
    "search for",
    "youtube",
    "search youtube",
    "search youtube for",
    "type",
    "write",
    "click on",
    "select option",
    "choose option",
    "grid",
    "number",
    "switch to",
    "focus",
    "go to window",
    "go to tab",
    "translate",
    "define",
    "definition of",
    "meaning of",
    "set timer",
    "start timer",
    "set alarm",
    "alarm at",
    "remind me",
    "remind me to",
    "reminder",
    "send email to",
    "email",
    "whatsapp",
    "message",
    "call",
    "video call",
    "schedule meeting",
    "add event",
    "zoom page",
    "move mouse",
    "quick reply",
    "send quick",
    "add quick reply",
    "save reply",
    "run macro",
    "play macro",
    "delete macro",
}

# Compound command heads that accept only a closed set of completions.
CLOSED_COMPOUND_HEADS = {
    "stop":    {
        "stop voice", "stop dictation", "stop dictating", "stop recording", "stop macro",
        "stop motionq", "stop motion q", "stop motion cue",
    },
    "exit":    {"exit voice", "exit dictation", "exit motionq", "exit motion q", "exit motion cue"},
    "quit":    {"quit voice", "quit motionq", "quit motion q", "quit motion cue"},
    "stop motion": {"stop motion q", "stop motion cue"},
    "exit motion": {"exit motion q", "exit motion cue"},
    "quit motion": {"quit motion q", "quit motion cue"},
    "face":    {"face control"},
    "back":    {"back to face"},
    "back to": {"back to face"},
}

# Prefixes whose complete form pauses briefly to absorb mid-query hesitations
# (e.g. "search for that" + "for dogs" -> "search for dogs").
FREE_TEXT_SETTLE_PREFIXES = ("search for ", "search ", "type ", "write ", "translate ")
HESITATION_FILLERS = {"that", "the", "a", "an", "uh", "um", "it", "this"}
DICTATE_COMPOUND_EXIT_COMMANDS = {
    "stop dictation", "stop dictating", "exit dictation",
    "stop voice", "exit voice", "quit voice",
    "stop motionq", "stop motion q", "stop motion cue",
    "exit motionq", "exit motion q", "exit motion cue",
}

# Prefixes whose continuation text should stay literal (not app/command swapped).
FREE_TEXT_PREFIXES = {
    "search",
    "search for",
    "youtube",
    "search youtube",
    "search youtube for",
    "type",
    "write",
    "translate",
    "define",
    "definition of",
    "meaning of",
    "remind me",
    "remind me to",
    "reminder",
    "schedule meeting",
    "add event",
    "click on",
}

# Fixed commands that are complete with zero extra arguments.
FIXED_COMPLETE_COMMANDS = COMMAND_PREFIXES - INCOMPLETE_PREFIXES

# Ambiguous single words in PHONETIC_FIXES that should not override a pending phrase.
AMBIGUOUS_SINGLE_FIX_SOURCES = {
    "from", "goal", "file", "past", "mike", "male",
}

# Standalone single-word mode switches allowed ONLY with high token confidence
# and never triggered inside longer sentences or converted from "i"/"ai".
STANDALONE_MODE_WORDS = {"eye", "smile", "head", "keyboard"}


def normalize_command_text(text: str) -> str:
    """Lowercase and collapse redundant whitespace."""
    return " ".join((text or "").lower().split())


def is_incomplete_command(text: str) -> bool:
    """Return True when text is only a bare prefix that needs a continuation argument."""
    return normalize_command_text(text) in INCOMPLETE_PREFIXES


def is_valid_compound_completion(prefix: str, candidate: str) -> bool:
    """Return True if candidate is an allowed completion for closed compound heads."""
    allowed = CLOSED_COMPOUND_HEADS.get(normalize_command_text(prefix))
    if not allowed:
        return True
    norm = normalize_command_text(candidate)
    return norm in allowed or any(norm.startswith(comp + " ") for comp in allowed)


def is_independent_command(text: str) -> bool:
    """
    Return True when text is a self-contained complete command that should
    execute independently rather than being appended to a held incomplete prefix.
    """
    norm = normalize_command_text(text)
    if not norm or norm in INCOMPLETE_PREFIXES:
        return False
    if norm in FIXED_COMPLETE_COMMANDS:
        return True
    for prefix in sorted(INCOMPLETE_PREFIXES, key=len, reverse=True):
        if norm.startswith(prefix + " ") and len(norm) > len(prefix) + 1:
            if prefix in CLOSED_COMPOUND_HEADS:
                return is_valid_compound_completion(prefix, norm)
            return True
    for fixed in FIXED_COMPLETE_COMMANDS:
        if " " in fixed and norm.startswith(fixed + " "):
            return True
    return False


# ── Model downloader ──────────────────────────────────────────────────────────

def _download_model() -> bool:
    model_dir = resolve_resource_path("model-en-in")
    valid, err = validate_vosk_model(model_dir)
    if valid:
        return True

    print(f"❌ {err}")
    if getattr(sys, "frozen", False) or os.path.exists(model_dir):
        print(f"   Expected a valid Vosk model folder at: {model_dir}")
        return False

    zip_path = model_dir + ".zip"
    print(f"\n📥 Downloading Indian-accent Vosk model (~36 MB) …")
    print(f"   URL    : {MODEL_URL}")
    print(f"   Target : {model_dir}\n")

    def _progress(block, block_size, total):
        done = block * block_size
        if total > 0:
            pct = min(100, done * 100 // total)
            bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
            print(f"\r   [{bar}] {pct}%", end="", flush=True)

    try:
        urllib.request.urlretrieve(MODEL_URL, zip_path, reporthook=_progress)
        print("\n✅ Download complete — extracting …")

        parent = os.path.dirname(model_dir)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(parent)

        for name in os.listdir(parent):
            full = os.path.join(parent, name)
            if os.path.isdir(full) and "en-in" in name and full != model_dir:
                os.rename(full, model_dir)
                break

        os.remove(zip_path)
        valid, err = validate_vosk_model(model_dir)
        if not valid:
            print(f"❌ Downloaded model failed validation: {err}")
            return False
        print(f"✅ Model ready: {model_dir}\n")
        return True

    except Exception as e:
        print(f"\n❌ Download failed: {e}")
        print("   Download manually from:")
        print(f"   {MODEL_URL}")
        print(f"   Extract and rename folder to: {model_dir}\n")
        if os.path.exists(zip_path):
            try:
                os.remove(zip_path)
            except Exception:
                pass
        return False


# ── Shared audio mixin ────────────────────────────────────────────────────────

class _AudioMixin:
    def _init_audio(
        self,
        blocksize: int = DEFAULT_BLOCKSIZE,
        silence_timeout_sec: float = DEFAULT_SILENCE_TIMEOUT_SEC,
        pre_buffer_chunks: int = DEFAULT_PRE_BUFFER_CHUNKS,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
        max_utterance_sec: float = DEFAULT_MAX_UTTERANCE_SEC,
        is_muted_fn=None,
        diagnostics: bool = True,
    ):
        self._blocksize            = int(blocksize)
        self._silence_timeout      = int(SAMPLE_RATE * silence_timeout_sec)
        self._max_utterance_frames = int(SAMPLE_RATE * max_utterance_sec)
        self._pre_buffer_chunks    = int(pre_buffer_chunks)
        self._queue_maxsize        = int(queue_maxsize)
        self._is_muted_fn          = is_muted_fn
        self.diagnostics           = bool(diagnostics)

        self._audio_q              = queue.Queue(maxsize=self._queue_maxsize)
        self._noise_floor          = 0.005
        self._min_noise_floor      = 0.0015
        self._adapt_rate           = 0.05
        self._silence_factor       = 1.8
        self._pre_buffer           = deque(maxlen=self._pre_buffer_chunks)
        self._is_speaking          = False
        self._silent_frames        = 0
        self._speech_frames        = 0
        self._utterance_start_ts   = 0.0
        self._last_speech_ts       = 0.0
        self._overflow_count       = 0
        self._utterance_parts      = []
        self.last_metrics          = {}

    def _reset_audio_state(self):
        """Clear queued audio and VAD state so sessions never leak stale frames."""
        while not self._audio_q.empty():
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                break
        self._pre_buffer.clear()
        self._is_speaking        = False
        self._silent_frames      = 0
        self._speech_frames      = 0
        self._utterance_start_ts = 0.0
        self._last_speech_ts     = 0.0
        self._overflow_count     = 0
        self._utterance_parts    = []

    def _load_vosk_model(self, model_name: str = "model-en-in", allow_download: bool = True):
        """Validate, load once (cached), and return the requested Vosk model."""
        if not NUMPY_AVAILABLE or not SD_AVAILABLE or not VOSK_AVAILABLE:
            return None
        return get_cached_vosk_model(model_name, allow_download=allow_download)

    def _enqueue_safe(self, kind: str, payload, capture_ts: float):
        """
        Bounded non-blocking enqueue for the real-time audio callback.
        Never drops END/DISCARD markers; evicts oldest AUDIO chunk on overflow
        and records overflow count for consumer logging.
        """
        item = (kind, payload, capture_ts, time.perf_counter())
        try:
            self._audio_q.put_nowait(item)
        except queue.Full:
            self._overflow_count += 1
            if kind in ("END", "DISCARD"):
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._audio_q.put_nowait(item)
                except queue.Full:
                    pass

    def _consume_audio_pcm(self, chunk):
        """Feed one float32 chunk into KaldiRecognizer and preserve intermediate finals."""
        pcm = (np.clip(chunk, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        if self._rec.AcceptWaveform(pcm):
            part = json.loads(self._rec.Result())
            if part.get("text") or part.get("result"):
                self._utterance_parts.append(part)

    def _finalize_utterance(self) -> tuple[str, list[dict]]:
        """Collect all intermediate + final recognition parts and reset decoder state."""
        final_part = json.loads(self._rec.FinalResult())
        parts = list(self._utterance_parts)
        if final_part.get("text") or final_part.get("result"):
            parts.append(final_part)
        self._utterance_parts = []
        if hasattr(self._rec, "Reset"):
            self._rec.Reset()

        texts = []
        word_results = []
        for part in parts:
            t = part.get("text", "").strip()
            if t:
                texts.append(t)
            if part.get("result"):
                word_results.extend(part["result"])
        return " ".join(texts).strip().lower(), word_results

    def _discard_utterance(self):
        self._utterance_parts = []
        if hasattr(self._rec, "Reset"):
            self._rec.Reset()

    def mark_dispatched(self, label: str = ""):
        """Record command-dispatch timestamp and print optional latency diagnostics."""
        if not self.last_metrics:
            return
        dispatch_ts = time.perf_counter()
        eos_ts = self.last_metrics.get("eos_ts")
        eos_to_dispatch_ms = (
            (dispatch_ts - eos_ts) * 1000.0 if eos_ts else 0.0
        )
        self.last_metrics["eos_to_dispatch_ms"] = eos_to_dispatch_ms
        if self.diagnostics:
            print(
                f"⏱️  [Latency] {label} | "
                f"EOS->dispatch={eos_to_dispatch_ms:.1f}ms | "
                f"decode={self.last_metrics.get('decode_ms', 0.0):.1f}ms | "
                f"q_wait_max={self.last_metrics.get('max_queue_wait_ms', 0.0):.1f}ms | "
                f"q_backlog={self.last_metrics.get('queue_backlog', 0)}"
            )

    def calibrate(self, seconds: float = 1.5, stop_event=None) -> bool:
        if not SD_AVAILABLE or not NUMPY_AVAILABLE:
            return False
        if stop_event is not None and stop_event.is_set():
            return False
        print(f"🎤 Calibrating noise floor ({seconds:.1f}s — stay quiet) …")
        samples = []

        def _cb(indata, frames, ti, status):
            if self._is_muted_fn is not None and self._is_muted_fn():
                return
            samples.append(float(np.sqrt(np.mean(indata ** 2))))

        deadline = time.time() + seconds
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                            blocksize=self._blocksize, dtype="float32", callback=_cb):
            while time.time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    return False
                time.sleep(min(0.05, max(0.0, deadline - time.time())))

        if samples:
            self._noise_floor = max(float(np.mean(samples)), self._min_noise_floor)
            thr = self._noise_floor * self._silence_factor
            print(f"✅ Noise floor: {self._noise_floor:.4f} | Threshold: {thr:.4f}\n")
        else:
            print(f"ℹ️  Startup audio muted/silent — using adaptive noise floor {self._noise_floor:.4f}\n")
        return True

    def _audio_callback(self, indata, frames, time_info, status):
        if not NUMPY_AVAILABLE:
            return
        now = time.perf_counter()

        # Discard audio while TTS (or external mute) is active so MotionQ
        # cannot hear and execute its own spoken responses.
        if self._is_muted_fn is not None and self._is_muted_fn():
            if self._is_speaking:
                self._is_speaking   = False
                self._silent_frames = 0
                self._speech_frames = 0
                self._pre_buffer.clear()
                self._enqueue_safe("DISCARD", None, now)
            else:
                self._pre_buffer.clear()
            return

        rms = float(np.sqrt(np.mean(indata ** 2)))
        threshold = self._noise_floor * self._silence_factor

        if not self._is_speaking:
            self._noise_floor = max(
                self._min_noise_floor,
                (1 - self._adapt_rate) * self._noise_floor + self._adapt_rate * rms,
            )
            self._pre_buffer.append((indata.copy(), now))

        if rms > threshold:
            if not self._is_speaking:
                self._is_speaking = True
                self._speech_frames = 0
                for chunk, chunk_ts in self._pre_buffer:
                    self._enqueue_safe("AUDIO", chunk, chunk_ts)
                self._pre_buffer.clear()
            self._silent_frames = 0
            self._speech_frames += frames
            self._last_speech_ts = now
            self._enqueue_safe("AUDIO", indata.copy(), now)
            if self._max_utterance_frames > 0 and self._speech_frames >= self._max_utterance_frames:
                self._enqueue_safe("END", now, now)
                self._is_speaking   = False
                self._silent_frames = 0
                self._speech_frames = 0
                self._pre_buffer.clear()

        elif self._is_speaking:
            self._silent_frames += frames
            self._speech_frames += frames
            self._enqueue_safe("AUDIO", indata.copy(), now)
            if self._silent_frames >= self._silence_timeout or (
                self._max_utterance_frames > 0 and self._speech_frames >= self._max_utterance_frames
            ):
                eos_ts = self._last_speech_ts or now
                self._enqueue_safe("END", eos_ts, now)
                self._is_speaking   = False
                self._silent_frames = 0
                self._speech_frames = 0
                self._pre_buffer.clear()

    def _iter_audio_events(self, stop_event=None, emit_idle: bool = False):
        """
        Own the sounddevice InputStream exclusively while yielding
        (kind, payload, capture_ts, enqueue_ts, dequeue_ts),
        checking stop_event periodically and guaranteeing stream closure on exit.
        """
        try:
            with sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                                blocksize=self._blocksize, dtype="float32",
                                callback=self._audio_callback):
                while stop_event is None or not stop_event.is_set():
                    if self._overflow_count > 0:
                        dropped = self._overflow_count
                        self._overflow_count = 0
                        print(f"⚠️  Audio queue overflow: {dropped} chunk(s) could not be buffered in time")
                    try:
                        kind, payload, capture_ts, enqueue_ts = self._audio_q.get(timeout=0.05)
                    except queue.Empty:
                        if emit_idle and (stop_event is None or not stop_event.is_set()):
                            now = time.perf_counter()
                            yield "IDLE", None, now, now, now
                        continue
                    if stop_event is not None and stop_event.is_set():
                        break
                    yield kind, payload, capture_ts, enqueue_ts, time.perf_counter()
        finally:
            self._reset_audio_state()


# ── MODE 1: StrictListener ────────────────────────────────────────────────────

class StrictListener(_AudioMixin):
    """
    Grammar-constrained mode-switching listener (sounddevice + model/).

    Enforces:
      - Exact single-command match (no word scanning inside sentences)
      - Rejection of multi-word utterances and [unk] tokens
      - Vosk word confidence gating (default 0.70)
      - RMS speech-presence / dynamic noise-floor VAD
      - Cooldown debounce

    Example:
        listener = StrictListener(model_name="model")
        for word in listener.listen(stop_event=stop_flag):
            # word is always an exact single command: eye, smile, head, voice, keyboard
    """

    def __init__(
        self,
        grammar: list = None,
        cooldown: float = 2.5,
        model_name: str = "model",
        confidence_threshold: float = DEFAULT_MODE_CONFIDENCE,
        blocksize: int = DEFAULT_BLOCKSIZE,
        silence_timeout_sec: float = DEFAULT_SILENCE_TIMEOUT_SEC,
        diagnostics: bool = True,
        exact_phrases: dict[str, str] | None = None,
        exact_phrase_thresholds: dict[str, float] | None = None,
    ):
        self.ready                = False
        self.cooldown             = cooldown
        self.model_name           = model_name
        self.confidence_threshold = float(confidence_threshold)
        self._init_audio(
            blocksize=blocksize,
            silence_timeout_sec=silence_timeout_sec,
            diagnostics=diagnostics,
        )
        self._exact_phrases = (
            {
                normalize_command_text(k): v
                for k, v in exact_phrases.items()
                if normalize_command_text(k)
            }
            if exact_phrases
            else {}
        )
        self._exact_phrase_thresholds = (
            {
                normalize_command_text(k): float(v)
                for k, v in exact_phrase_thresholds.items()
                if normalize_command_text(k)
            }
            if exact_phrase_thresholds
            else {}
        )
        base_grammar = list(grammar) if grammar is not None else list(STRICT_GRAMMAR)
        for phrase in self._exact_phrases:
            if phrase not in base_grammar:
                if "[unk]" in base_grammar:
                    base_grammar.insert(base_grammar.index("[unk]"), phrase)
                else:
                    base_grammar.append(phrase)
        self._grammar = base_grammar
        self._valid   = {w for w in self._grammar if w != "[unk]"}
        self._model   = self._load_vosk_model(
            model_name=self.model_name,
            allow_download=(self.model_name == "model-en-in"),
        )
        if self._model is None:
            return

        self._rec   = self._create_recognizer()
        self.ready  = True
        phrase_info = ""
        if self._exact_phrase_thresholds:
            min_pt = min(self._exact_phrase_thresholds.values())
            phrase_info = f", exact_phrase_conf>={min_pt:.2f}"
        print(
            f"✅ StrictListener ready (model='{self.model_name}', "
            f"conf>={self.confidence_threshold:.2f}{phrase_info}, block={self._blocksize}, "
            f"silence={int(self._silence_timeout * 1000 / SAMPLE_RATE)}ms) "
            f"— grammar: {sorted(self._valid)}"
        )

    def _create_recognizer(self):
        rec = KaldiRecognizer(self._model, SAMPLE_RATE, json.dumps(self._grammar))
        rec.SetWords(True)
        return rec

    def _reset_recognizer(self):
        if self._model is not None:
            if hasattr(self, "_rec") and self._rec is not None and hasattr(self._rec, "Reset"):
                self._rec.Reset()
            else:
                self._rec = self._create_recognizer()

    @staticmethod
    def _format_token_confs(word_results: list[dict] | None) -> str:
        if not word_results:
            return ""
        parts = []
        for w in word_results:
            word = str(w.get("word", "")).strip()
            if "conf" in w:
                parts.append(f"{word}:{float(w['conf']):.2f}")
            elif word:
                parts.append(word)
        return f" tokens=[{', '.join(parts)}]" if parts else ""

    def _evaluate_mode_candidate(self, text: str, word_results: list[dict], had_speech: bool):
        """
        Validate a completed mode/wake utterance against strict rules:
          1. VAD detected active speech frames.
          2. Exact configured multi-word phrase (if in exact_phrases) OR exact
             single normalized command word (reject other multi-word & [unk]).
          3. Word confidence meets phrase-specific or listener confidence_threshold.
        Returns (accepted_word_or_None, conf_or_None, rejection_reason).
        """
        if not had_speech:
            return None, None, "no active speech"

        normalized = " ".join(text.lower().split())
        if not normalized:
            return None, None, "empty transcript"

        if normalized in self._exact_phrases:
            expected_words = normalized.split()
            phrase_threshold = self._exact_phrase_thresholds.get(
                normalized, self.confidence_threshold
            )
            conf = None
            if word_results:
                got_words = [str(w.get("word", "")).strip().lower() for w in word_results]
                if got_words != expected_words:
                    return None, None, f"phrase token mismatch ({got_words!r})"
                confs = [float(w["conf"]) for w in word_results if "conf" in w]
                if confs:
                    conf = min(confs)
                    if conf < phrase_threshold:
                        return None, conf, f"low confidence ({conf:.2f} < {phrase_threshold:.2f})"
            return self._exact_phrases[normalized], conf, ""

        words = normalized.split()
        if len(words) != 1:
            return None, None, f"multi-word utterance rejected ({normalized!r})"

        candidate = words[0]
        if candidate == "[unk]" or candidate not in self._valid:
            return None, None, f"not a valid mode command ({normalized!r})"

        conf = None
        if word_results:
            if len(word_results) != 1:
                return None, None, f"multiple word tokens ({len(word_results)})"
            token_word = str(word_results[0].get("word", "")).strip().lower()
            if token_word == "[unk]" or token_word not in self._valid or token_word != candidate:
                return None, None, f"word token mismatch ({token_word!r})"
            if "conf" in word_results[0]:
                conf = float(word_results[0]["conf"])
                if conf < self.confidence_threshold:
                    return None, conf, f"low confidence ({conf:.2f} < {self.confidence_threshold:.2f})"

        return candidate, conf, ""

    def listen(self, stop_event=None, calibrate_first: bool = True):
        if not self.ready:
            return
        if stop_event is not None and stop_event.is_set():
            return
        self._reset_audio_state()
        self._reset_recognizer()
        if calibrate_first and not self.calibrate(stop_event=stop_event):
            return
        if stop_event is not None and stop_event.is_set():
            return

        last_yield = 0.0
        had_speech = False
        max_q_wait_ms = 0.0

        for kind, payload, capture_ts, enqueue_ts, dequeue_ts in self._iter_audio_events(stop_event=stop_event):
            q_wait_ms = (dequeue_ts - enqueue_ts) * 1000.0
            if q_wait_ms > max_q_wait_ms:
                max_q_wait_ms = q_wait_ms

            if kind == "DISCARD":
                self._discard_utterance()
                had_speech = False
                max_q_wait_ms = 0.0
                continue

            if kind == "AUDIO":
                had_speech = True
                self._consume_audio_pcm(payload)

            elif kind == "END":
                decode_t0 = time.perf_counter()
                text, word_results = self._finalize_utterance()
                candidate, conf, reason = self._evaluate_mode_candidate(text, word_results, had_speech)
                tokens_str = self._format_token_confs(word_results)
                decode_done_ts = time.perf_counter()
                had_speech = False
                q_wait_snapshot = max_q_wait_ms
                max_q_wait_ms = 0.0

                if not candidate:
                    if text and self.diagnostics:
                        conf_str = f"{conf:.2f}" if conf is not None else "N/A"
                        print(f"🚫 Rejected mode [{reason}] text={text!r} conf={conf_str}{tokens_str}")
                    continue

                now = time.time()
                if now - last_yield < self.cooldown:
                    if self.diagnostics:
                        print(f"⏳ Debounced mode '{candidate.upper()}' (cooldown){tokens_str}")
                    continue

                if stop_event is not None and stop_event.is_set():
                    break

                self.last_metrics = {
                    "eos_ts": float(payload) if payload else capture_ts,
                    "decode_ms": (decode_done_ts - decode_t0) * 1000.0,
                    "max_queue_wait_ms": q_wait_snapshot,
                    "queue_backlog": self._audio_q.qsize(),
                    "token_confs": [
                        {
                            "word": str(w.get("word", "")).strip(),
                            "conf": float(w["conf"]),
                        }
                        for w in (word_results or [])
                        if "conf" in w
                    ],
                }
                last_yield = now
                conf_str = f"{conf:.2f}" if conf is not None else "N/A"
                print(f"✅ MODE ACCEPTED: {candidate.upper()} (conf={conf_str}{tokens_str})")
                self.mark_dispatched(f"MODE:{candidate.upper()}")
                yield candidate


# ── MODE 2: SmartListener ─────────────────────────────────────────────────────

class SmartListener(_AudioMixin):
    """
    Free-form Vosk + prefix validation (sounddevice + model-en-in/).
    Accepts any phrase that STARTS WITH a known command prefix.
    Handles dynamic arguments: "search for cats", "open notepad",
    "type hello world", "go to tab 3", "translate hello in french", etc.
    Rejects noise, gibberish, and unrecognised phrases.

    Example:
        listener = SmartListener()
        for text in listener.listen(stop_event=stop_flag):
            # text = "open notepad" / "search for cats" / "scroll up" …
    """

    def __init__(
        self,
        cooldown: float = 0.25,
        model_name: str = "model-en-in",
        blocksize: int = DEFAULT_COMMAND_BLOCKSIZE,
        silence_timeout_sec: float = DEFAULT_COMMAND_SILENCE_TIMEOUT_SEC,
        pre_buffer_chunks: int | None = None,
        queue_maxsize: int | None = None,
        max_utterance_sec: float = DEFAULT_MAX_UTTERANCE_SEC,
        pending_timeout_sec: float = DEFAULT_PENDING_COMMAND_TIMEOUT_SEC,
        free_text_settle_sec: float = DEFAULT_FREE_TEXT_SETTLE_SEC,
        is_muted_fn=None,
        is_dictating_fn=None,
        diagnostics: bool = True,
    ):
        self.ready                = False
        self.cooldown             = cooldown
        self.model_name           = model_name
        self._is_dictating_fn     = is_dictating_fn
        self._pending_timeout_sec = float(pending_timeout_sec)
        self._settle_sec          = float(free_text_settle_sec)
        self._pending_command     = None
        self._pending_deadline    = 0.0
        self._settling_command    = None
        self._settle_deadline     = 0.0
        self._settle_merges       = 0
        self._settle_metrics      = {}
        self._dictate_pending     = None
        self._dictate_deadline    = 0.0
        self._dictate_metrics     = {}
        self._session_t0          = time.perf_counter()
        self.utterance_log        = deque(maxlen=50)
        self.last_diagnostics     = None

        bs = int(blocksize)
        if pre_buffer_chunks is None:
            pre_buffer_chunks = max(1, int(round(0.50 * SAMPLE_RATE / bs)))
        if queue_maxsize is None:
            queue_maxsize = DEFAULT_COMMAND_QUEUE_MAXSIZE if bs <= 400 else DEFAULT_QUEUE_MAXSIZE

        self._init_audio(
            blocksize=bs,
            silence_timeout_sec=silence_timeout_sec,
            pre_buffer_chunks=pre_buffer_chunks,
            queue_maxsize=queue_maxsize,
            max_utterance_sec=max_utterance_sec,
            is_muted_fn=is_muted_fn,
            diagnostics=diagnostics,
        )
        self._single = {p for p in COMMAND_PREFIXES if len(p.split()) == 1}
        self._multi  = sorted(
            [p for p in COMMAND_PREFIXES if len(p.split()) > 1],
            key=len, reverse=True   # check longer prefixes first
        )

        self._model = self._load_vosk_model(
            model_name=self.model_name,
            allow_download=(self.model_name == "model-en-in"),
        )
        if self._model is None:
            return

        self._rec  = KaldiRecognizer(self._model, SAMPLE_RATE)
        self._rec.SetWords(True)
        # Warm up decoder buffers on silent PCM so the first spoken command isn't delayed.
        self._rec.AcceptWaveform(b"\x00" * (self._blocksize * 2))
        if hasattr(self._rec, "Reset"):
            self._rec.Reset()
        self.ready = True
        print(
            f"✅ SmartListener ready (model='{self.model_name}', "
            f"block={self._blocksize}, silence={int(self._silence_timeout * 1000 / SAMPLE_RATE)}ms) "
            f"— {len(COMMAND_PREFIXES)} command prefixes loaded"
        )

    def _reset_recognizer(self):
        if self._model is not None:
            if hasattr(self, "_rec") and self._rec is not None and hasattr(self._rec, "Reset"):
                self._rec.Reset()
            else:
                self._rec = KaldiRecognizer(self._model, SAMPLE_RATE)
                self._rec.SetWords(True)

    def _fuzzy_correct(self, text: str) -> str:
        """
        Try to snap misheard argument words to the closest known valid word.
        e.g. "open northward" → "open notepad"
             "open go will"   → "open google"
        Uses difflib — no extra dependencies.
        Returns corrected text, or original if no good match found.
        """
        import difflib

        words = text.split()
        if not words:
            return text

        # Find which prefix matched
        matched_prefix = None
        for prefix in self._multi:
            if text == prefix or text.startswith(prefix + " "):
                matched_prefix = prefix
                break
        if matched_prefix is None and words[0] in self._single:
            matched_prefix = words[0]

        if matched_prefix is None:
            return text

        # Get the argument (everything after the prefix)
        arg = text[len(matched_prefix):].strip()
        if not arg:
            return text

        # Look up known args for this prefix
        known = KNOWN_ARGS.get(matched_prefix, [])
        if not known:
            return text  # free-form argument (e.g. "search for cats") — keep as-is

        matches = difflib.get_close_matches(arg, known, n=1, cutoff=0.45)
        if matches:
            corrected = matched_prefix + " " + matches[0]
            if corrected != text:
                print(f"🔧 Corrected: '{text}' → '{corrected}'")
            return corrected

        return text

    def _is_valid(self, text: str) -> bool:
        if not text:
            return False
        words = text.split()
        if not words:
            return False

        # Closed two/three-word heads ("stop", "exit", "quit", "face", "back", "back to")
        # only accept bare heads (to hold for continuation) or valid full completions.
        if words[0] in CLOSED_COMPOUND_HEADS:
            if is_incomplete_command(text):
                return True
            return is_valid_compound_completion(words[0], text)

        # Single-word commands
        if len(words) == 1 and words[0] in self._single:
            return True

        # Multi-word prefixes (checked longest first)
        for prefix in self._multi:
            if text == prefix or text.startswith(prefix + " "):
                return True

        # Single-word prefix with arguments (e.g. "open notepad")
        if words[0] in self._single and len(words) >= 2:
            return True

        return False

    def _clear_pending_command(self):
        self._pending_command = None
        self._pending_deadline = 0.0
        self._settling_command = None
        self._settle_deadline = 0.0
        self._settle_merges = 0
        self._settle_metrics = {}
        self._dictate_pending = None
        self._dictate_deadline = 0.0
        self._dictate_metrics = {}

    def _record_utterance(
        self,
        raw: str,
        outcome: str,
        merged: bool = False,
        dispatched: str | None = None,
        ts: float | None = None,
    ):
        now_mono = ts if ts is not None else time.perf_counter()
        entry = {
            "raw": raw,
            "timestamp": round(now_mono, 4),
            "wall_ts": time.time(),
            "outcome": outcome,
            "merged": bool(merged),
            "dispatched": dispatched,
        }
        self.last_diagnostics = entry
        self.utterance_log.append(entry)
        if self.diagnostics:
            rel_s = now_mono - self._session_t0
            print(
                f"🔎 [DIAG t=+{rel_s:.2f}s] raw={raw!r} | "
                f"status={outcome} | merged={bool(merged)} | dispatched={dispatched!r}"
            )

    def _expire_pending_if_needed(self, check_ts: float | None = None):
        if self._pending_command is None:
            return
        now = check_ts if (check_ts is not None and check_ts > 0.0) else time.perf_counter()
        if now > self._pending_deadline:
            expired = self._pending_command
            self._pending_command = None
            self._pending_deadline = 0.0
            print(f"⏳ Incomplete command expired — discarded: '{expired}'")
            self._record_utterance(expired, "expired_pending", merged=False, dispatched=None, ts=now)

    @staticmethod
    def _is_free_text_settle_candidate(cmd: str) -> bool:
        return bool(cmd) and cmd.startswith(FREE_TEXT_SETTLE_PREFIXES)

    @staticmethod
    def _merge_free_text_continuation(base_cmd: str, extra: str) -> str:
        """
        Merge a held free-text command with a trailing continuation fragment,
        cleaning hesitation fillers like 'search for that' + 'for dogs' -> 'search for dogs'.
        """
        base = normalize_command_text(base_cmd)
        frag = normalize_command_text(extra)
        if not frag:
            return base
        if base.startswith("search for "):
            tail = base[len("search for "):].strip()
            if tail in HESITATION_FILLERS and frag.startswith("for ") and len(frag) > 4:
                return f"search for {frag[4:]}"
        if frag.startswith(base + " "):
            return frag
        return f"{base} {frag}"

    def _probe_new_command_start(self, raw_norm: str) -> tuple[str | None, str | None]:
        """
        Check whether raw_norm begins a self-contained command or a new incomplete head.
        Returns (new_incomplete_head, independent_complete_cmd).
        """
        is_ambig = raw_norm in AMBIGUOUS_SINGLE_FIX_SOURCES
        fixed_candidate = raw_norm if is_ambig else _apply_phonetic_fixes(raw_norm, verbose=False)
        if is_incomplete_command(fixed_candidate):
            return fixed_candidate, None
        if is_independent_command(raw_norm):
            return None, self._fuzzy_correct(raw_norm)
        if fixed_candidate != raw_norm and is_independent_command(fixed_candidate):
            return None, self._fuzzy_correct(fixed_candidate)
        return None, None

    def _resolve_command_utterance(
        self,
        raw_text: str,
        utterance_start_ts: float = 0.0,
        word_results: list[dict] | None = None,
    ) -> tuple[str | None, bool]:
        """
        Resolve one finalized non-dictation utterance, holding incomplete prefixes
        briefly for continuation while allowing independent commands to override.
        Returns (resolved_command_or_None, was_merged_with_pending).
        """
        self._expire_pending_if_needed(utterance_start_ts)
        raw_norm = normalize_command_text(raw_text)
        if not raw_norm:
            return None, False

        if self._pending_command is None:
            if raw_norm in STANDALONE_MODE_WORDS:
                if word_results:
                    if (
                        len(word_results) != 1
                        or str(word_results[0].get("word", "")).strip().lower() != raw_norm
                    ):
                        print(f"🚫 Rejected mode word (token mismatch): {raw_norm!r}")
                        self._record_utterance(raw_norm, "ignored_mode_mismatch", merged=False, dispatched=None)
                        return None, False
                    if "conf" in word_results[0]:
                        conf = float(word_results[0]["conf"])
                        if conf < DEFAULT_MODE_CONFIDENCE:
                            print(
                                f"🚫 Rejected low-confidence mode word '{raw_norm}' "
                                f"(conf={conf:.2f} < {DEFAULT_MODE_CONFIDENCE:.2f})"
                            )
                            self._record_utterance(raw_norm, "ignored_low_conf_mode", merged=False, dispatched=None)
                            return None, False
                return raw_norm, False

            cmd = _apply_phonetic_fixes(raw_norm)
            if not self._is_valid(cmd):
                print(f"🚫 Ignored (no prefix match): '{cmd}'")
                self._record_utterance(raw_norm, "ignored", merged=False, dispatched=None)
                return None, False
            if is_incomplete_command(cmd):
                self._pending_command = cmd
                self._pending_deadline = time.perf_counter() + self._pending_timeout_sec
                print(
                    f"⏳ Incomplete command held: '{cmd}' "
                    f"(speak argument within {self._pending_timeout_sec:.1f}s)"
                )
                self._record_utterance(raw_norm, "held_pending", merged=False, dispatched=None)
                return None, False
            return self._fuzzy_correct(cmd), False

        pending = self._pending_command
        remaining_deadline = self._pending_deadline

        # Allow repeating full phrase (e.g. "search for" then "search for cats")
        if raw_norm.startswith(pending + " ") and not is_incomplete_command(raw_norm):
            self._pending_command = None
            self._pending_deadline = 0.0
            cmd = _apply_phonetic_fixes(raw_norm) if pending not in FREE_TEXT_PREFIXES else raw_norm
            cmd = self._fuzzy_correct(cmd) if pending not in FREE_TEXT_PREFIXES else cmd
            if not self._is_valid(cmd):
                print(f"🚫 Ignored (no prefix match): '{cmd}'")
                self._record_utterance(raw_norm, "ignored", merged=False, dispatched=None)
                return None, False
            print(f"🔗 Completed pending command: '{pending}' → '{cmd}'")
            return cmd, True

        # Known direct target for "open" (e.g. "open" then "youtube" or "calculator")
        if pending == "open" and raw_norm in KNOWN_ARGS.get("open", ()):
            self._pending_command = None
            self._pending_deadline = 0.0
            combined = f"open {raw_norm}"
            print(f"🔗 Completed pending command: 'open' + '{raw_norm}' → '{combined}'")
            return combined, True

        # Two-part prefix completion (e.g. "search" + "for", "back" + "to") stays within original window
        staged = f"{pending} {raw_norm}"
        if is_incomplete_command(staged):
            self._pending_command = staged
            self._pending_deadline = remaining_deadline
            print(f"⏳ Incomplete command extended: '{staged}'")
            self._record_utterance(raw_norm, "extended_pending", merged=True, dispatched=None)
            return None, True

        new_head, indep = self._probe_new_command_start(raw_norm)
        if new_head is not None:
            # Special case: "back" + "to face" forms valid "back to face" directly
            if pending in CLOSED_COMPOUND_HEADS and is_valid_compound_completion(pending, staged):
                self._pending_command = None
                self._pending_deadline = 0.0
                print(f"🔗 Completed pending command: '{pending}' + '{raw_norm}' → '{staged}'")
                return staged, True
            self._pending_command = new_head
            self._pending_deadline = time.perf_counter() + self._pending_timeout_sec
            print(
                f"🔄 Replaced incomplete '{pending}' with new incomplete '{new_head}'"
            )
            self._record_utterance(raw_norm, "replaced_pending", merged=False, dispatched=None)
            return None, False

        if indep is not None:
            self._pending_command = None
            self._pending_deadline = 0.0
            print(f"🔄 Replaced incomplete '{pending}' with independent command: '{indep}'")
            return indep, False

        # Otherwise complete the held incomplete prefix with this continuation argument
        self._pending_command = None
        self._pending_deadline = 0.0
        if pending in FREE_TEXT_PREFIXES:
            combined = staged
        elif pending in CLOSED_COMPOUND_HEADS:
            combined = _apply_phonetic_fixes(staged, verbose=False)
        else:
            combined = self._fuzzy_correct(_apply_phonetic_fixes(staged))

        if not self._is_valid(combined) or is_incomplete_command(combined):
            print(f"🚫 Ignored incomplete combination: '{combined}'")
            self._record_utterance(raw_norm, "ignored", merged=False, dispatched=None)
            return None, False

        print(f"🔗 Completed pending command: '{pending}' + '{raw_norm}' → '{combined}'")
        return combined, True

    def _emit_ready_command(
        self,
        text: str,
        metrics: dict,
        last_yield_ref: list[float],
        stop_event,
        raw_for_diag: str,
        outcome: str,
        merged: bool,
    ) -> str | None:
        now = time.time()
        if now - last_yield_ref[0] < self.cooldown:
            print(f"⏳ Cooldown — ignored: '{text}'")
            self._record_utterance(raw_for_diag, "cooldown_ignored", merged=merged, dispatched=None)
            return None
        if stop_event is not None and stop_event.is_set():
            return None
        self.last_metrics = metrics
        last_yield_ref[0] = now
        self._record_utterance(raw_for_diag, outcome, merged=merged, dispatched=text)
        print(f"✅ COMMAND: '{text}'")
        return text

    def listen(self, stop_event=None, calibrate_first: bool = True, on_partial_fn=None):
        if not self.ready:
            return
        if stop_event is not None and stop_event.is_set():
            return
        self._reset_audio_state()
        self._reset_recognizer()
        self._clear_pending_command()
        self._session_t0 = time.perf_counter()
        if calibrate_first and not self.calibrate(stop_event=stop_event):
            return
        if stop_event is not None and stop_event.is_set():
            return
        last_yield_ref = [0.0]
        max_q_wait_ms = 0.0
        utterance_start_ts = 0.0
        last_partial = ""

        print("🔊 Listening for voice commands …\n")

        def _flush_settling(force: bool = False):
            if self._settling_command is None:
                return None
            now_mono = time.perf_counter()
            if not force and (self._is_speaking or now_mono < self._settle_deadline):
                return None
            settled = self._settling_command
            metrics = dict(self._settle_metrics)
            merged_flag = self._settle_merges > 0
            self._settling_command = None
            self._settle_deadline = 0.0
            self._settle_merges = 0
            self._settle_metrics = {}
            outcome = "merged_continuation" if merged_flag else "accepted"
            return self._emit_ready_command(
                settled, metrics, last_yield_ref, stop_event, settled, outcome, merged_flag
            )

        def _flush_dictate_pending(force: bool = False):
            if self._dictate_pending is None:
                return None
            now_mono = time.perf_counter()
            if not force and (self._is_speaking or now_mono < self._dictate_deadline):
                return None
            word = self._dictate_pending
            metrics = dict(self._dictate_metrics)
            self._dictate_pending = None
            self._dictate_deadline = 0.0
            self._dictate_metrics = {}
            return self._emit_ready_command(
                word, metrics, last_yield_ref, stop_event, word, "dictation", False
            )

        try:
            for kind, payload, capture_ts, enqueue_ts, dequeue_ts in self._iter_audio_events(
                stop_event=stop_event, emit_idle=True
            ):
                if kind == "IDLE":
                    self._expire_pending_if_needed(time.perf_counter())
                    flushed_d = _flush_dictate_pending(force=False)
                    if flushed_d is not None:
                        yield flushed_d
                    flushed_s = _flush_settling(force=False)
                    if flushed_s is not None:
                        yield flushed_s
                    continue

                q_wait_ms = (dequeue_ts - enqueue_ts) * 1000.0
                if q_wait_ms > max_q_wait_ms:
                    max_q_wait_ms = q_wait_ms

                if kind == "DISCARD":
                    self._discard_utterance()
                    self._clear_pending_command()
                    max_q_wait_ms = 0.0
                    utterance_start_ts = 0.0
                    last_partial = ""
                    continue

                if kind == "AUDIO":
                    if utterance_start_ts == 0.0:
                        utterance_start_ts = capture_ts
                        self._expire_pending_if_needed(utterance_start_ts)
                    self._consume_audio_pcm(payload)
                    if on_partial_fn is not None:
                        try:
                            pt = json.loads(self._rec.PartialResult()).get("partial", "").strip()
                            if pt and pt != last_partial:
                                last_partial = pt
                                on_partial_fn(pt)
                        except Exception:
                            pass

                elif kind == "END":
                    last_partial = ""
                    decode_t0 = time.perf_counter()
                    raw_text, word_results = self._finalize_utterance()
                    decode_done_ts = time.perf_counter()
                    start_ts_snapshot = utterance_start_ts or capture_ts
                    utterance_start_ts = 0.0
                    q_wait_snapshot = max_q_wait_ms
                    max_q_wait_ms = 0.0
                    base_metrics = {
                        "eos_ts": float(payload) if payload else capture_ts,
                        "decode_ms": (decode_done_ts - decode_t0) * 1000.0,
                        "max_queue_wait_ms": q_wait_snapshot,
                        "queue_backlog": self._audio_q.qsize(),
                    }

                    dictating = (
                        self._is_dictating_fn is not None and self._is_dictating_fn()
                    )

                    if dictating:
                        self._pending_command = None
                        self._pending_deadline = 0.0
                        self._settling_command = None
                        raw_norm = normalize_command_text(raw_text)
                        if not raw_norm:
                            continue

                        if self._dictate_pending is not None:
                            head = self._dictate_pending
                            self._dictate_pending = None
                            self._dictate_deadline = 0.0
                            self._dictate_metrics = {}
                            combo = f"{head} {raw_norm}"
                            if combo in DICTATE_COMPOUND_EXIT_COMMANDS:
                                out = self._emit_ready_command(
                                    combo, base_metrics, last_yield_ref, stop_event, raw_norm, "merged_pending", True
                                )
                                if out is not None:
                                    yield out
                            else:
                                out = self._emit_ready_command(
                                    combo, base_metrics, last_yield_ref, stop_event, raw_norm, "dictation", True
                                )
                                if out is not None:
                                    yield out
                            continue

                        if raw_norm in {"stop", "exit", "quit"}:
                            self._dictate_pending = raw_norm
                            self._dictate_deadline = time.perf_counter() + min(1.2, self._pending_timeout_sec)
                            self._dictate_metrics = base_metrics
                            self._record_utterance(raw_norm, "held_pending", merged=False, dispatched=None)
                            continue

                        out = self._emit_ready_command(
                            raw_norm, base_metrics, last_yield_ref, stop_event, raw_norm, "dictation", False
                        )
                        if out is not None:
                            yield out
                        continue

                    # Non-dictation path
                    self._dictate_pending = None
                    raw_norm = normalize_command_text(raw_text)
                    if not raw_norm:
                        continue

                    # If a free-text command is currently settling, inspect incoming fragment
                    if self._settling_command is not None:
                        new_head, indep = self._probe_new_command_start(raw_norm)
                        if new_head is not None or indep is not None:
                            # Unrelated command / new head arrived: flush settled command first cleanly!
                            flushed_s = _flush_settling(force=True)
                            if flushed_s is not None:
                                yield flushed_s
                            # Fall through below so raw_norm runs cleanly on its own
                        else:
                            merged_text = self._merge_free_text_continuation(self._settling_command, raw_norm)
                            self._settling_command = merged_text
                            self._settle_metrics = base_metrics
                            self._settle_merges += 1
                            self._record_utterance(raw_norm, "merged_continuation", merged=True, dispatched=None)
                            if self._settle_merges < 2 and self._settle_sec > 0:
                                self._settle_deadline = time.perf_counter() + min(0.15, self._settle_sec)
                            else:
                                flushed_s = _flush_settling(force=True)
                                if flushed_s is not None:
                                    yield flushed_s
                            continue

                    resolved, was_merged = self._resolve_command_utterance(
                        raw_text, start_ts_snapshot, word_results=word_results
                    )
                    if not resolved:
                        continue

                    if self._settle_sec > 0 and self._is_free_text_settle_candidate(resolved):
                        self._settling_command = resolved
                        self._settle_deadline = time.perf_counter() + self._settle_sec
                        self._settle_merges = 1 if was_merged else 0
                        self._settle_metrics = base_metrics
                        self._record_utterance(raw_norm, "settling", merged=was_merged, dispatched=None)
                        continue

                    outcome = "merged_pending" if was_merged else "accepted"
                    out = self._emit_ready_command(
                        resolved, base_metrics, last_yield_ref, stop_event, raw_norm, outcome, was_merged
                    )
                    if out is not None:
                        yield out
        finally:
            self._clear_pending_command()


# ── Phonetic correction dictionary ───────────────────────────────────────────
# Maps what the small Indian-accent Vosk model commonly mishears
# → to the correct command word.
# Add more entries here as you discover new misheard words.
PHONETIC_FIXES = {
    # App names
    "note pad":     "notepad",
    "northward":    "notepad",
    "north pad":    "notepad",
    "note bad":     "notepad",
    "no bad":       "notepad",
    "not bad":      "notepad",
    "no pad":       "notepad",
    "go will":      "google",
    "go well":      "google",
    "goal":         "google",
    "gogol":        "google",
    "google will":  "google",
    "you too":      "youtube",
    "you tube":     "youtube",
    "you to":       "youtube",
    "from":         "chrome",
    "crom":         "chrome",
    "crome":        "chrome",
    "exam":         "excel",
    "excell":       "excel",
    "note paid":    "notepad",
    "file":         "files",
    "file manager": "files",
    "dis cord":     "discord",
    "fire fox":     "firefox",
    "face book":    "facebook",
    "linked in":    "linkedin",
    "what's app":   "whatsapp",
    "what sap":     "whatsapp",
    "insta":        "instagram",
    "you tube search": "youtube",
    "git hub":      "github",
    "net fix":      "netflix",
    "amazon in":    "amazon",

    # Commands
    "school up":    "scroll up",
    "school down":  "scroll down",
    "screw up":     "scroll up",
    "screw down":   "scroll down",
    "scroll of":    "scroll up",
    "clique":       "click",
    "clip":         "click",
    "left clique":  "left click",
    "right clique": "right click",
    "double clique":"double click",
    "muted":        "mute",
    "un mute":      "unmute",
    "un do":        "undo",
    "re do":        "redo",
    "cop e":        "copy",
    "past":         "paste",
    "screen shot":  "screenshot",
    "screen shut":  "screenshot",
    "mike":         "mute",
    "mike off":     "mute",
    "full-screen":  "fullscreen",
    "full screen":  "fullscreen",
    "book mark":    "bookmark",
    "tab switch":   "next tab",
    "next step":    "next tab",
    "previous step":"previous tab",
    "volume of":    "volume off",
    "volume app":   "volume up",
    "loud her":     "louder",
    "quit her":     "quieter",

    # Websites
    "male":         "gmail",
    "g mail":       "gmail",
    "meet":         "meet",
    "cal":          "calendar",
    "cali":         "calendar",
    "dr. eve":      "drive",
    "clause":       "claude",
    "chat g p t":   "chatgpt",
    "chat gpt":     "chatgpt",
    "notion":       "notion",
    "fig ma":       "figma",

    # Mode switching & Indian-English voice phrasing fixes
    # NOTE: Do NOT map standalone "i" or "ai" to "eye" (prevents false switches).
    "stop points":  "stop voice",
    "stop boys":    "stop voice",
    "stop wise":    "stop voice",
    "stop twice":   "stop voice",
    "stop choice":  "stop voice",
    "stop voice mode": "stop voice",
    "exit points":  "exit voice",
    "exit boys":    "exit voice",
    "quit points":  "quit voice",
    "switch to i":  "switch to eye",
    "switch to high": "switch to eye",
    "switch to had": "switch to head",
    "switch to hat": "switch to head",
    "switch to hit": "switch to head",
    "switch to small": "switch to smile",
    "switch to virtual keyboard": "switch to keyboard",
    "switch to visual keyboard": "switch to keyboard",
    "show caption": "show captions",
    "hide caption": "hide captions",
    "smile mode":   "smile mode",
    "head mode":    "head mode",
    "voice mode":   "voice",
    "keyboard mode":"keyboard mode",
}


def _apply_phonetic_fixes(text: str, verbose: bool = True) -> str:
    """
    Replace misheard words/phrases with their correct equivalents.
    Checks multi-word fixes first (longest match wins),
    then falls back to single-word replacement.
    """
    if not text:
        return text

    # Direct full-phrase match
    if text in PHONETIC_FIXES:
        corrected = PHONETIC_FIXES[text]
        if verbose:
            print(f"🔧 Corrected: '{text}' → '{corrected}'")
        return corrected

    # Check all multi-word fixes as substrings
    result = text
    for wrong, right in sorted(PHONETIC_FIXES.items(),
                                key=lambda x: len(x[0]), reverse=True):
        if " " in wrong and wrong in result:
            result = result.replace(wrong, right)

    # Single-word token replacement
    tokens = result.split()
    corrected_tokens = []
    for token in tokens:
        fix = PHONETIC_FIXES.get(token)
        corrected_tokens.append(fix if fix else token)
    result = " ".join(corrected_tokens)

    if verbose and result != text:
        print(f"🔧 Corrected: '{text}' → '{result}'")

    return result


# ── Backwards-compatible alias ────────────────────────────────────────────────
RobustVoskListener = SmartListener