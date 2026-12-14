"""Multilingual speech-to-text (Sarvam AI saaras:v4) + command normaliser for MotionQ.

Supports English, Hindi (Hinglish), Marathi, and mixed-language speech.

API key lookup order (never hardcoded or logged):
  1. Environment / .env variable SARVAM_API_KEY (via motionq_config)
  2. File ~/.motionq/sarvam_key.txt (%USERPROFILE%\\.motionq\\sarvam_key.txt)
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    requests = None
    REQUESTS_AVAILABLE = False

try:
    from motionq_config import get_config, load_motionq_env
except ImportError:
    def load_motionq_env(force: bool = False):
        return []

    def get_config():
        return None


URL = "https://api.sarvam.ai/speech-to-text"
MODEL = "saaras:v4"
MODE = "translit"
MAX_AUDIO_SECONDS = 30.0
DEFAULT_TIMEOUT_SEC = 4.5
_CONNECT_TIMEOUT_SEC = 2.0
_CIRCUIT_COOLDOWN_SEC = 20.0
_RATE_LIMIT_COOLDOWN_SEC = 25.0
_FAILURE_THRESHOLD = 2
_LOW_CONFIDENCE_THRESHOLD = 0.35

_STATE_LOCK = threading.Lock()
_SESSION = None
_CONSECUTIVE_FAILURES = 0
_COOLDOWN_UNTIL = 0.0
_AUTH_FAILED = False


def _get_session():
    global _SESSION
    if not REQUESTS_AVAILABLE:
        return None
    with _STATE_LOCK:
        if _SESSION is None:
            _SESSION = requests.Session()
        return _SESSION


def reset_circuit_breaker() -> None:
    """Reset transient Sarvam failure counters and cooldown state."""
    global _CONSECUTIVE_FAILURES, _COOLDOWN_UNTIL, _AUTH_FAILED
    with _STATE_LOCK:
        _CONSECUTIVE_FAILURES = 0
        _COOLDOWN_UNTIL = 0.0
        _AUTH_FAILED = False


def get_api_key() -> str | None:
    """Read Sarvam API key from .env / SARVAM_API_KEY or ~/.motionq/sarvam_key.txt."""
    load_motionq_env()
    env_key = os.getenv("SARVAM_API_KEY", "").strip()
    if env_key:
        return env_key

    key_file = Path.home() / ".motionq" / "sarvam_key.txt"
    try:
        if key_file.is_file():
            file_key = key_file.read_text(encoding="utf-8").strip()
            if file_key:
                return file_key
    except OSError:
        pass
    return None


def get_voice_engine_mode() -> str:
    """Return normalized MOTIONQ_VOICE_ENGINE ('hybrid', 'sarvam', 'vosk', etc.)."""
    cfg = get_config()
    if cfg is not None:
        return cfg.voice_engine
    raw = os.getenv("MOTIONQ_VOICE_ENGINE", "hybrid").strip().lower()
    if raw in ("hybrid", "sarvam", "vosk", "auto", "groq"):
        return raw
    return "hybrid"


def is_sarvam_enabled() -> bool:
    """True when Sarvam is configured, permitted by MOTIONQ_VOICE_ENGINE, and healthy."""
    if not REQUESTS_AVAILABLE:
        return False
    mode = get_voice_engine_mode()
    if mode in ("vosk", "groq"):
        return False
    if not get_api_key():
        return False
    with _STATE_LOCK:
        if _AUTH_FAILED:
            return False
        if time.monotonic() < _COOLDOWN_UNTIL:
            return False
    return True


def _record_success() -> None:
    global _CONSECUTIVE_FAILURES, _COOLDOWN_UNTIL
    with _STATE_LOCK:
        _CONSECUTIVE_FAILURES = 0
        _COOLDOWN_UNTIL = 0.0


def _record_failure(cooldown_sec: float = _CIRCUIT_COOLDOWN_SEC, immediate: bool = False) -> bool:
    """Increment failure count; return True when circuit breaker opens."""
    global _CONSECUTIVE_FAILURES, _COOLDOWN_UNTIL
    with _STATE_LOCK:
        _CONSECUTIVE_FAILURES += 1
        if immediate or _CONSECUTIVE_FAILURES >= _FAILURE_THRESHOLD:
            _COOLDOWN_UNTIL = time.monotonic() + cooldown_sec
            return True
    return False


def _prepare_wav_bytes(chunks, rate: int) -> bytes | None:
    """Concatenate float32 chunks, gently lift low voice, and encode 16-bit mono WAV."""
    try:
        audio = np.concatenate(
            [np.asarray(c, dtype=np.float32).reshape(-1) for c in chunks]
        )
    except ValueError:
        return None

    if audio.size == 0:
        return None

    max_samples = int(MAX_AUDIO_SECONDS * rate)
    if audio.size > max_samples:
        print(
            f"⚠️  Utterance exceeded {MAX_AUDIO_SECONDS:.0f}s Sarvam limit; "
            f"truncating to {MAX_AUDIO_SECONDS:.0f}s."
        )
        audio = audio[:max_samples]

    peak = float(np.max(np.abs(audio)))
    if 0.005 < peak < 0.22:
        audio = audio * min(4.0, 0.25 / peak)

    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(rate))
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _extract_confidence(payload: dict[str, Any]) -> float | None:
    """Read explicit confidence metadata if Sarvam returns it; never invent scores."""
    for key in ("confidence", "language_probability"):
        val = payload.get(key)
        if isinstance(val, (int, float)):
            # Only treat 'confidence' as transcript confidence; language_probability is metadata
            if key == "confidence":
                return float(val)
    return None


def transcribe_with_status(
    chunks,
    rate: int = 16000,
    timeout: float | None = None,
) -> tuple[str | None, str, dict[str, Any]]:
    """Transcribe one utterance via Sarvam REST API.

    Returns (transcript_or_None, status, metadata):
      status in {'ok', 'disabled', 'no_key', 'circuit_open', 'empty',
                 'low_confidence', 'auth_failed', 'rate_limited',
                 'http_error', 'timeout', 'network_error', 'bad_response'}
    """
    global _AUTH_FAILED

    if not REQUESTS_AVAILABLE or not chunks:
        return None, "disabled", {}

    mode = get_voice_engine_mode()
    if mode in ("vosk", "groq"):
        return None, "disabled", {}

    key = get_api_key()
    if not key:
        return None, "no_key", {}

    with _STATE_LOCK:
        if _AUTH_FAILED:
            return None, "auth_failed", {}
        remaining = _COOLDOWN_UNTIL - time.monotonic()
        if remaining > 0:
            return None, "circuit_open", {"retry_in_sec": round(remaining, 1)}

    wav_bytes = _prepare_wav_bytes(chunks, rate)
    if not wav_bytes:
        return None, "empty", {}

    cfg = get_config()
    req_timeout = float(
        timeout if timeout is not None else (cfg.sarvam_timeout_sec if cfg else DEFAULT_TIMEOUT_SEC)
    )
    req_timeout = max(1.0, req_timeout)
    language_code = (
        cfg.sarvam_language_code
        if cfg is not None
        else (os.getenv("SARVAM_LANGUAGE_CODE", "unknown").strip() or "unknown")
    )

    session = _get_session()
    if session is None:
        return None, "disabled", {}

    try:
        resp = session.post(
            URL,
            headers={"api-subscription-key": key},
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            data={
                "model": MODEL,
                "mode": MODE,
                "language_code": language_code,
            },
            timeout=(min(_CONNECT_TIMEOUT_SEC, req_timeout), req_timeout),
        )
    except requests.Timeout:
        opened = _record_failure(_CIRCUIT_COOLDOWN_SEC, immediate=False)
        print(
            "⚠️  Sarvam STT timed out"
            + (" — pausing Sarvam briefly and using Vosk fallback." if opened else " — using Vosk fallback.")
        )
        return None, "timeout", {}
    except requests.RequestException as exc:
        opened = _record_failure(_CIRCUIT_COOLDOWN_SEC, immediate=True)
        print(
            f"⚠️  Sarvam STT unreachable ({type(exc).__name__})"
            + (" — pausing Sarvam and using Vosk fallback." if opened else " — using Vosk fallback.")
        )
        return None, "network_error", {}

    if resp.status_code in (401, 403):
        with _STATE_LOCK:
            _AUTH_FAILED = True
        print("⚠️  SARVAM_API_KEY unauthorized — falling back to offline Vosk.")
        return None, "auth_failed", {"status_code": resp.status_code}

    if resp.status_code == 429:
        _record_failure(_RATE_LIMIT_COOLDOWN_SEC, immediate=True)
        print("⚠️  Sarvam rate limit reached (429) — pausing Sarvam and using Vosk fallback.")
        return None, "rate_limited", {"status_code": 429}

    if resp.status_code >= 500:
        _record_failure(_CIRCUIT_COOLDOWN_SEC, immediate=False)
        print(f"⚠️  Sarvam server error ({resp.status_code}) — using Vosk fallback.")
        return None, "http_error", {"status_code": resp.status_code}

    if resp.status_code != 200:
        print(f"⚠️  Sarvam HTTP {resp.status_code} — using Vosk fallback.")
        return None, "http_error", {"status_code": resp.status_code}

    try:
        payload = resp.json()
    except ValueError:
        return None, "bad_response", {}

    _record_success()
    transcript = str(payload.get("transcript") or "").strip()
    meta: dict[str, Any] = {}
    if payload.get("language_code"):
        meta["language_code"] = payload.get("language_code")
    conf = _extract_confidence(payload)
    if conf is not None:
        meta["confidence"] = conf
        if conf < _LOW_CONFIDENCE_THRESHOLD:
            return None, "low_confidence", meta

    if not transcript:
        return None, "empty", meta

    return transcript, "ok", meta


def transcribe(chunks, rate: int = 16000, timeout: float | None = None) -> str | None:
    """Transcribe one utterance via Sarvam REST API; return Roman-script text or None."""
    text, _status, _meta = transcribe_with_status(chunks, rate=rate, timeout=timeout)
    return text


# Multilingual (English / Hinglish / Marathi) -> canonical MotionQ command text.
# Order matters: more specific multi-word patterns come before generic patterns.
_KARO = r"(?: (?:karo|kar do|kardo|karna|kijiye|kara|kar|krupaya kara))?"
_JAO = r"(?: (?:jao|jaao|chalo|karo|kar do|kardo|ja|ya|kara))?"
_POLITE = (
    r"(?:(?:please|kindly|zara|jara|ab|aata|ata|ek kaam karo|ek kaam kara|"
    r"hey motionq|hey motion q|ok motionq|okay motionq|ok|okay|"
    r"could you(?: please)?|can you(?: please)?|would you(?: please)?|just) )*"
)
_POLITE_TAIL = r"(?: (?:please|kindly|for me))?"
_BAND_WORDS = r"(?:band|roko|stop|off|thamba|thambva)"
_CHALU_WORDS = r"(?:shuru|chalu|start|on|ughda|khola|kholo)"

RULES = [
    # ── Quit MotionQ (whole app) & exit voice mode ────────────────────────────
    (rf"{_POLITE}(?:quit|exit|close|stop|band) motion.*", "stop motionq"),
    (rf"{_POLITE}(?:motion|motionq|motion q|motion kyon|app|sab)(?: ko| la)? {_BAND_WORDS}{_KARO}", "stop motionq"),
    (rf"{_POLITE}(?:voice(?: mode)?|awaaz command|aawaj command)(?: ko| la)? {_BAND_WORDS}{_KARO}", "stop voice"),
    (rf"{_POLITE}(?:face control(?: pe| par| var| war)? wapas|wapas face control|face control){_JAO}", "stop voice"),

    # ── Dictation start / stop ────────────────────────────────────────────────
    (rf"{_POLITE}(?:dictation|likhna|likhne|bolayla) {_BAND_WORDS}{_KARO}", "stop dictation"),
    (rf"{_POLITE}(?:stop|exit|quit|end) (?:dictation|dictating){_POLITE_TAIL}", "stop dictation"),
    (rf"{_POLITE}(?:start|begin|enable|turn on) (?:dictation|dictating){_POLITE_TAIL}", "dictate"),
    (rf"{_POLITE}dictation (?:on|start){_POLITE_TAIL}", "dictate"),
    (rf"{_POLITE}(?:dictation|likhna|likhne|bolayla) {_CHALU_WORDS}{_KARO}", "dictate"),
    (rf"{_POLITE}dictate{_KARO}{_POLITE_TAIL}", "dictate"),

    # ── Confirm / Cancel ──────────────────────────────────────────────────────
    (rf"{_POLITE}(?:confirm|haan|ha|ho|yes|proceed|ok confirm){_KARO}", "confirm"),
    (rf"{_POLITE}(?:shutdown |restart )?(?:cancel|roko|mat karo|nako|abort|rahne do){_KARO}", "cancel"),

    # ── Tabs ──────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:naya|navin|naveen|new) tab(?: kholo| khol do| ughda| khola| open{_KARO})?", "new tab"),
    (rf"{_POLITE}(?:ye |ha |current )?tab (?:band|close){_KARO}", "close tab"),
    (rf"{_POLITE}(?:close|band) tab{_KARO}", "close tab"),
    (rf"{_POLITE}(?:agla|pudcha|pudhcha|next) tab(?: pe| par| var| war)?{_JAO}", "next tab"),
    (rf"{_POLITE}(?:pichla|pichhla|magcha|maagcha|previous) tab(?: pe| par| var| war)?{_JAO}", "previous tab"),
    (rf"{_POLITE}tab (\d+)(?: pe| par| var| war)?(?: jao| jaao| kholo| khol do| ughda)?", r"go to tab \1"),

    # ── Volume & Mute ─────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:awaaz|awaz|aawaj|volume|sound) (?:badhao|badha do|vadhva|vadhwa|tez|up|zyada|jada){_KARO}", "volume up"),
    (rf"{_POLITE}(?:awaaz|awaz|aawaj|volume|sound) (?:kam|kami|dheema|dheemi|dhima|down){_KARO}", "volume down"),
    (rf"{_POLITE}(?:awaaz|awaz|aawaj|sound) (?:band|mute){_KARO}", "mute"),
    (rf"{_POLITE}(?:mute|chup){_KARO}", "mute"),
    (rf"{_POLITE}(?:awaaz|awaz|aawaj|sound) (?:chalu|on|kholo){_KARO}", "unmute"),
    (rf"{_POLITE}unmute{_KARO}", "unmute"),

    # ── Browser Back / Forward ────────────────────────────────────────────────
    (rf"{_POLITE}(?:peeche|piche|pichhe|mage|maage|wapas|back)(?: page)?{_JAO}", "go back"),
    (rf"{_POLITE}(?:aage|pudhe|forward)(?: page)?{_JAO}", "go forward"),

    # ── Scroll ────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:sabse upar|top pe|top par|sarvat var|varati)(?: scroll)?{_JAO}", "scroll top"),
    (rf"{_POLITE}(?:sabse neeche|sabse niche|bottom pe|bottom par|sarvat khali)(?: scroll)?{_JAO}", "scroll bottom"),
    (rf"{_POLITE}(?:neeche|niche|khali|down)(?: scroll)?{_JAO}", "scroll down"),
    (rf"{_POLITE}scroll (?:neeche|niche|khali|down){_KARO}", "scroll down"),
    (rf"{_POLITE}(?:upar|uppar|var|up)(?: scroll)?{_JAO}", "scroll up"),
    (rf"{_POLITE}scroll (?:upar|uppar|var|up){_KARO}", "scroll up"),

    # ── Click & Overlays ──────────────────────────────────────────────────────
    (rf"{_POLITE}(?:numbers|labels) (?:dikhao|dakhva|show{_KARO})", "show numbers"),
    (rf"{_POLITE}(?:grid) (?:dikhao|dakhva|show{_KARO})", "show grid"),
    (rf"{_POLITE}right click{_KARO}", "right click"),
    (rf"{_POLITE}double click{_KARO}", "double click"),
    (rf"{_POLITE}(?:yahan |ithe |ispe |is par |yavar )?click(?: karo| kar do| kardo| karna| dabao| kara)?", "click"),
    (rf"{_POLITE}(.+?) (?:pe|par|ko|var|war) click{_KARO}", r"click on \1"),
    (rf"{_POLITE}(.+?) click{_KARO}", r"click on \1"),

    # ── Clipboard / Editing shortcuts (English, Hinglish, Marathi) ────────────
    (rf"{_POLITE}copy (?:this|that|it|selected|text|the text|selected text){_KARO}", "copy"),
    (rf"{_POLITE}(copy|paste|cut|undo|redo|save){_KARO}", r"\1"),

    # ── Presentation controls ─────────────────────────────────────────────────
    (rf"{_POLITE}(?:start|begin|open|play) (?:the )?(?:presentation|slideshow|slides){_POLITE_TAIL}", "start presentation"),
    (rf"{_POLITE}(?:presentation|slideshow) {_CHALU_WORDS}{_KARO}", "start presentation"),
    (rf"{_POLITE}(?:stop|end|exit|close) (?:the )?(?:presentation|slideshow){_POLITE_TAIL}", "end presentation"),
    (rf"{_POLITE}(?:presentation|slideshow) {_BAND_WORDS}{_KARO}", "end presentation"),

    # ── Email writing workflow (before generic 'write ...' typing rule) ───────
    (rf"{_POLITE}(?:write|compose|draft|send|new) (?:an )?(?:e ?mail|mail)(?: please)?", "compose email"),
    (rf"{_POLITE}(?:email|mail) (?:likho|likha|bhejo|pathva|kholo|ughda){_KARO}", "compose email"),

    # ── Typing ────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:type|likho|likha)(?: karo| kar do| kara)? (.+)", r"type \1"),
    (rf"{_POLITE}(.+?) (?:type karo|type kar do|type kara|likho|likh do|likha)", r"type \1"),

    # ── Direct mode switching from inside Voice mode ──────────────────────────
    (rf"{_POLITE}(?:switch to |open |start |activate |go to )?(?:eye|aay)(?: mode| tracking| control)?", "eye mode"),
    (rf"{_POLITE}(?:eye)(?: mode| tracking| control)? {_CHALU_WORDS}{_KARO}", "eye mode"),
    (rf"{_POLITE}switch to i", "eye mode"),
    (rf"{_POLITE}(?:switch to |open |start |activate |go to )?smile(?: mode| control)?", "smile mode"),
    (rf"{_POLITE}smile(?: mode)? {_CHALU_WORDS}{_KARO}", "smile mode"),
    (rf"{_POLITE}(?:switch to |open |start |activate |go to )?head(?: mode| scroll| control)?", "head mode"),
    (rf"{_POLITE}head(?: mode)? {_CHALU_WORDS}{_KARO}", "head mode"),
    (rf"{_POLITE}(?:switch to |open |start |activate |go to )?(?:virtual |on screen )?keyboard(?: mode)?", "open keyboard"),
    (rf"{_POLITE}(?:virtual |on screen )?keyboard(?: mode)? {_CHALU_WORDS}{_KARO}", "open keyboard"),

    # ── YouTube & Web Search ──────────────────────────────────────────────────
    (rf"{_POLITE}(?:youtube (?:pe|par|var|war) )(.+?) (?:chalao|chala do|chalva|lagao|lava|search{_KARO}|dhoondo|dhundo|shodha)", r"youtube \1"),
    (rf"{_POLITE}(.+?) youtube (?:pe|par|var|war) (?:chalao|chala do|chalva|lagao|lava)", r"youtube \1"),
    (rf"{_POLITE}(?:search|find|show) (.+?) on youtube{_POLITE_TAIL}", r"youtube \1"),
    (rf"{_POLITE}(?:play|watch) (?!video$|music$|song$|pause$|macro )(.+?)(?: on youtube| in youtube| youtube pe| youtube par)?{_POLITE_TAIL}", r"youtube \1"),
    (rf"{_POLITE}(.+?) (?:video|gaana|song) (?:chalao|chala do|chalva|lagao|lava){_POLITE_TAIL}", r"youtube \1"),
    (rf"{_POLITE}(?:search|surch|serch) (?:for |about )?(.+?) on google{_POLITE_TAIL}", r"search for \1"),
    (rf"{_POLITE}(?:google (?:pe |par |var |war )?)?(?:search|surch|serch) (?:for |about )?(.+)", r"search for \1"),
    (rf"{_POLITE}(?:google (?:pe|par|var|war) )(.+?) (?:search|dhoondo|dhundo|khojo|shodha){_KARO}", r"search for \1"),
    (rf"{_POLITE}(.+?) (?:search|dhoondo|dhundo|khojo|shodha){_KARO}", r"search for \1"),

    # ── Close Window / App ────────────────────────────────────────────────────
    (rf"{_POLITE}(?:ye |ha |is |current )?(?:window|app)? ?(?:band karo|band kar do|band kardo|band kara|close karo|close kar do|close kara)", "close window"),
    (rf"{_POLITE}(?:close|band) (?!tab$|window$|app$|grid$)(.+){_POLITE_TAIL}", r"close \1"),
    (rf"{_POLITE}(.+?) (?:band karo|band kar do|band kardo|band kara|close karo|close kara)", r"close \1"),

    # ── Open App / Website / Folder ───────────────────────────────────────────
    (rf"{_POLITE}(?:kholo|khol do|open karo|open kara|ughda|khola) (.+)", r"open \1"),
    (rf"{_POLITE}(.+?) (?:kholo|khol do|open karo|open kar do|open kara|chalu karo|chalu kar do|chalu kara|start karo|start kara|ughda|khola)", r"open \1"),
]


def to_command(text: str) -> str:
    """Normalise English / Hinglish / Marathi voice transcript to canonical MotionQ command text.

    Use for command matching only. In dictation mode, preserve the Sarvam transcript verbatim.
    """
    cleaned = (text or "").lower().replace("'", "")
    t = " ".join(re.sub(r"[^\w\s]", " ", cleaned).split())
    if not t:
        return ""
    for pattern, replacement in RULES:
        if re.fullmatch(pattern, t):
            return " ".join(re.sub(pattern, replacement, t, count=1).split())
    return t
