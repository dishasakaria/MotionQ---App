"""Hinglish speech-to-text (Sarvam AI saaras:v4) + command normaliser for MotionQ.

API key lookup order:
  1. Environment variable SARVAM_API_KEY
  2. File ~/.motionq/sarvam_key.txt (%USERPROFILE%\\.motionq\\sarvam_key.txt)
Never hardcode, print, commit, or bundle the API key.
"""
import io
import os
import re
import wave
from pathlib import Path

import numpy as np

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    requests = None
    REQUESTS_AVAILABLE = False

URL = "https://api.sarvam.ai/speech-to-text"
MODEL = "saaras:v4"
MODE = "translit"
MAX_AUDIO_SECONDS = 30.0
DEFAULT_TIMEOUT_SEC = 8.0


def get_api_key() -> str | None:
    """Read Sarvam API key from SARVAM_API_KEY env var or ~/.motionq/sarvam_key.txt."""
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


def transcribe(chunks, rate: int = 16000, timeout: float = DEFAULT_TIMEOUT_SEC) -> str | None:
    """Transcribe one utterance (list of float32 mono arrays) via Sarvam REST API.

    Enforces Sarvam's 30-second REST limit. Returns Roman-script text, or None on
    missing key, network failure, timeout, or API error so callers fall back to Vosk.
    """
    if not REQUESTS_AVAILABLE or not chunks:
        return None

    key = get_api_key()
    if not key:
        return None

    try:
        audio = np.concatenate([np.asarray(c, dtype=np.float32).reshape(-1) for c in chunks])
    except ValueError:
        return None

    if audio.size == 0:
        return None

    max_samples = int(MAX_AUDIO_SECONDS * rate)
    if audio.size > max_samples:
        print(f"⚠️  Utterance exceeded {MAX_AUDIO_SECONDS:.0f}s Sarvam limit; truncating to {MAX_AUDIO_SECONDS:.0f}s.")
        audio = audio[:max_samples]

    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(rate))
        wf.writeframes(pcm.tobytes())

    language_code = os.getenv("SARVAM_LANGUAGE_CODE", "unknown").strip() or "unknown"

    try:
        resp = requests.post(
            URL,
            headers={"api-subscription-key": key},
            files={"file": ("speech.wav", buf.getvalue(), "audio/wav")},
            data={
                "model": MODEL,
                "mode": MODE,
                "language_code": language_code,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        transcript = (payload.get("transcript") or "").strip()
        return transcript or None
    except (requests.RequestException, ValueError, KeyError) as exc:
        print(f"⚠️  Sarvam STT failed, using Vosk fallback: {type(exc).__name__}")
        return None


# Hinglish -> canonical MotionQ English commands.
# Order matters: more specific multi-word patterns come before generic patterns.
_KARO = r"(?: (?:karo|kar do|kardo|karna|kijiye))?"
_JAO = r"(?: (?:jao|jaao|chalo|karo|kar do|kardo))?"
_POLITE = r"(?:(?:please|zara|ab|ek kaam karo) )?"

RULES = [
    # ── Quit MotionQ (whole app) & exit voice mode ────────────────────────────
    (rf"{_POLITE}(?:quit|exit|close|band) motion.*", "quit motion"),
    (rf"{_POLITE}(?:motion|motionq|motion q|motion kyon|app|sab)(?: ko)? band{_KARO}", "quit motion"),
    (rf"{_POLITE}(?:voice(?: mode)?|awaaz command)(?: ko)? band{_KARO}", "stop voice"),
    (rf"{_POLITE}(?:face control(?: pe| par)? wapas|wapas face control){_JAO}", "stop voice"),

    # ── Dictation start / stop ────────────────────────────────────────────────
    (rf"{_POLITE}(?:dictation|likhna) (?:band|roko|stop|off){_KARO}", "stop dictation"),
    (rf"{_POLITE}(?:stop|exit) (?:dictation|dictating)", "stop dictation"),
    (rf"{_POLITE}(?:start|begin|enable|turn on) (?:dictation|dictating)", "dictate"),
    (rf"{_POLITE}dictation (?:on|start)", "dictate"),
    (rf"{_POLITE}(?:dictation|likhna) (?:shuru|chalu|start|on){_KARO}", "dictate"),
    (rf"{_POLITE}dictate{_KARO}", "dictate"),

    # ── Cancel / recalibrate (Phase 2 helpers) ────────────────────────────────
    (rf"{_POLITE}(?:shutdown |restart )?(?:cancel|roko|mat karo|abort){_KARO}", "cancel"),
    (rf"{_POLITE}(?:dobara |phir se |fir se )?(?:re)?calibrate{_KARO}", "recalibrate"),

    # ── Tabs ──────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:naya|new) tab(?: kholo| khol do| open{_KARO})?", "new tab"),
    (rf"{_POLITE}(?:ye |current )?tab (?:band|close){_KARO}", "close tab"),
    (rf"{_POLITE}(?:close|band) tab{_KARO}", "close tab"),
    (rf"{_POLITE}(?:agla|next) tab(?: pe| par)?{_JAO}", "next tab"),
    (rf"{_POLITE}(?:pichla|pichhla|previous) tab(?: pe| par)?{_JAO}", "previous tab"),
    (rf"{_POLITE}tab (\d+)(?: pe| par)?(?: jao| jaao| kholo| khol do)?", r"go to tab \1"),

    # ── Volume & Mute ─────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:awaaz|awaz|volume|sound) (?:badhao|badha do|tez|up|zyada|jada){_KARO}", "volume up"),
    (rf"{_POLITE}(?:awaaz|awaz|volume|sound) (?:kam|dheema|dheemi|dhima|down){_KARO}", "volume down"),
    (rf"{_POLITE}(?:awaaz|awaz|sound) (?:band|mute){_KARO}", "mute"),
    (rf"{_POLITE}(?:mute|chup){_KARO}", "mute"),
    (rf"{_POLITE}(?:awaaz|awaz|sound) (?:chalu|on|kholo){_KARO}", "unmute"),
    (rf"{_POLITE}unmute{_KARO}", "unmute"),

    # ── Browser Back / Forward ────────────────────────────────────────────────
    (rf"{_POLITE}(?:peeche|piche|pichhe|wapas|back)(?: page)?{_JAO}", "go back"),
    (rf"{_POLITE}(?:aage|forward)(?: page)?{_JAO}", "go forward"),

    # ── Scroll ────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:sabse upar|top pe|top par){_JAO}", "scroll top"),
    (rf"{_POLITE}(?:sabse neeche|sabse niche|bottom pe|bottom par){_JAO}", "scroll bottom"),
    (rf"{_POLITE}(?:neeche|niche|down)(?: scroll)?{_JAO}", "scroll down"),
    (rf"{_POLITE}scroll (?:neeche|niche){_KARO}", "scroll down"),
    (rf"{_POLITE}(?:upar|uppar|up)(?: scroll)?{_JAO}", "scroll up"),
    (rf"{_POLITE}scroll (?:upar|uppar){_KARO}", "scroll up"),

    # ── Click ─────────────────────────────────────────────────────────────────
    (rf"{_POLITE}right click{_KARO}", "right click"),
    (rf"{_POLITE}double click{_KARO}", "double click"),
    (rf"{_POLITE}(?:yahan |ispe |is par )?click(?: karo| kar do| kardo| karna| dabao)?", "click"),
    (rf"{_POLITE}(.+?) (?:pe|par|ko) click{_KARO}", r"click on \1"),
    (rf"{_POLITE}(.+?) click{_KARO}", r"click on \1"),

    # ── Typing ────────────────────────────────────────────────────────────────
    (rf"{_POLITE}(?:type|likho)(?: karo| kar do)? (.+)", r"type \1"),
    (rf"{_POLITE}(.+?) (?:type karo|type kar do|likho|likh do)", r"type \1"),

    # ── Direct mode switching from inside Voice mode ──────────────────────────
    (rf"{_POLITE}(?:switch to |open |start )?(?:eye|aay)(?: mode| tracking| control)?", "eye mode"),
    (rf"{_POLITE}(?:eye)(?: mode| tracking| control)? (?:chalu|shuru|on|start){_KARO}", "eye mode"),
    (rf"{_POLITE}(?:switch to )?i", "eye mode"),
    (rf"{_POLITE}(?:switch to |open |start )?smile(?: mode| control)?", "smile mode"),
    (rf"{_POLITE}smile(?: mode)? (?:chalu|shuru|on|start){_KARO}", "smile mode"),
    (rf"{_POLITE}(?:switch to |open |start )?head(?: mode| scroll| control)?", "head mode"),
    (rf"{_POLITE}head(?: mode)? (?:chalu|shuru|on|start){_KARO}", "head mode"),
    (rf"{_POLITE}(?:switch to )?(?:virtual |on screen )?keyboard(?: mode)?", "open keyboard"),

    # ── YouTube & Search ──────────────────────────────────────────────────────
    (rf"{_POLITE}(?:youtube (?:pe|par) )(.+?) (?:chalao|chala do|lagao|search{_KARO}|dhoondo|dhundo)", r"youtube \1"),
    (rf"{_POLITE}(.+?) youtube (?:pe|par) (?:chalao|chala do|lagao)", r"youtube \1"),
    (rf"{_POLITE}(?:google (?:pe |par )?)?(?:search|surch|serch) (?:for |about )?(.+)", r"search \1"),
    (rf"{_POLITE}(?:google (?:pe|par) )(.+?) (?:search|dhoondo|dhundo|khojo){_KARO}", r"search \1"),
    (rf"{_POLITE}(.+?) (?:search|dhoondo|dhundo|khojo){_KARO}", r"search \1"),

    # ── Close Window / App ────────────────────────────────────────────────────
    (rf"{_POLITE}(?:ye |is |current )?(?:window|app)? ?(?:band karo|band kar do|band kardo|close karo|close kar do)", "close window"),
    (rf"{_POLITE}(.+?) (?:band karo|band kar do|band kardo)", r"close \1"),

    # ── Open App / Website / Folder ───────────────────────────────────────────
    (rf"{_POLITE}(?:kholo|khol do|open karo) (.+)", r"open \1"),
    (rf"{_POLITE}(.+?) (?:kholo|khol do|open karo|open kar do|chalu karo|chalu kar do|start karo)", r"open \1"),
]


def to_command(text: str) -> str:
    """Normalise Hinglish/English voice transcript to canonical MotionQ command text.

    Use for command matching only. In dictation mode, type the Sarvam transcript as it is.
    """
    cleaned = (text or "").lower().replace("'", "")
    t = " ".join(re.sub(r"[^\w\s]", " ", cleaned).split())
    if not t:
        return ""
    for pattern, replacement in RULES:
        if re.fullmatch(pattern, t):
            return " ".join(re.sub(pattern, replacement, t, count=1).split())
    return t
