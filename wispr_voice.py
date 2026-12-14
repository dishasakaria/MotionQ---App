"""
wispr_voice.py — Wispr-Flow-style Speech Recognition, Text Cleanup, and Natural
Intent Engine for MotionQ (tuned for Indian-English accents on CPU-only laptops).

3-stage pipeline:
  1. Local sounddevice VAD + pre-speech ring buffer capture (_AudioMixin)
  2. Groq Speech-to-Text (whisper-large-v3-turbo) over persistent HTTPS keep-alive
     with automatic offline fallback to Indian-English Vosk (model-en-in/)
  3. Wispr-Flow text cleanup (filler removal, punctuation, self-corrections)
     + natural-language conversational command router
"""

from __future__ import annotations

import io
import json
import os
import queue
import re
import threading
import time
import traceback
import wave
from typing import Any

import numpy as np
import requests

from motionq_config import get_config
from vosk_backend import (
    DEFAULT_MODE_CONFIDENCE,
    NUMPY_AVAILABLE,
    SAMPLE_RATE,
    SD_AVAILABLE,
    STANDALONE_MODE_WORDS,
    SmartListener,
    _AudioMixin,
    normalize_command_text,
)

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

DEFAULT_WHISPER_PROMPT = (
    "Voice commands and dictation in Indian English on Windows: "
    "MotionQ, stop motionq, stop voice, YouTube, Google Docs, PowerPoint, "
    "Chrome, VS Code, Notepad, Excel, WhatsApp, option A, option B, "
    "option C, option D, submit, next slide, show numbers, show grid, click."
)

# Phrases commonly emitted by Whisper on near-silent clips
_HALLUCINATION_PHRASES = {
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "subtitles by",
    "amara org",
    "mbc news",
    "you",
    "bye",
}

_DICTATION_EXIT_RE = re.compile(
    r"^(stop dictating|stop dictation|exit dictation|stop voice|exit voice|"
    r"quit voice|stop motion(?:\s*(?:q|cue|queue))*|exit motion(?:\s*(?:q|cue|queue))*|"
    r"quit motion(?:\s*(?:q|cue|queue))*|close motion\s*q|shut down motion\s*q)[\.\!\?]*$",
    re.IGNORECASE,
)

_STOP_MOTIONQ_RE = re.compile(
    r"^(stop|exit|quit|close|shut down|turn off)\s+motion(?:\s*(?:q|cue|queue))*[\.\!\?]*$",
    re.IGNORECASE,
)

_CONVERSATIONAL_LEADS = (
    "hey motionq ",
    "hey motion q ",
    "hey motion cue ",
    "ok motionq ",
    "okay motionq ",
    "motionq ",
    "motion q ",
    "could you please ",
    "can you please ",
    "would you please ",
    "can you ",
    "could you ",
    "would you ",
    "will you ",
    "please ",
    "kindly ",
    "just ",
    "go ahead and ",
    "i want to ",
    "i want you to ",
    "help me ",
)

_SPOKEN_PUNCTUATION = (
    (r"\s*\b(new paragraph|next paragraph)\b\s*", "\n\n"),
    (r"\s*\b(new line|next line)\b\s*", "\n"),
    (r"\s*\b(bullet point|next bullet|new bullet)\b\s*", "\n- "),
    (r"\s+\b(full stop|period)\b", "."),
    (r"\s+\bcomma\b", ","),
    (r"\s+\bquestion mark\b", "?"),
    (r"\s+\bexclamation mark\b", "!"),
    (r"\s+\bcolon\b", ":"),
    (r"\s+\bsemicolon\b", ";"),
)

_FILLER_TOKEN_RE = re.compile(r"\b(?:um+|uh+|uhh+|erm+|ahh+)\b[,]?\s*", re.IGNORECASE)


def normalize_motionq_phrases(text: str) -> str:
    """Normalize spoken variants like 'stop motion cue' -> 'stop motionq'."""
    cleaned = " ".join(text.strip().split())
    if _STOP_MOTIONQ_RE.match(cleaned.rstrip(".!?,")):
        return "stop motionq"
    cleaned = re.sub(
        r"\bmotion\s+(?:q|cue|queue)\b",
        "motionq",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned


def is_stop_motionq_phrase(text: str) -> bool:
    norm = normalize_command_text(text)
    if norm in (
        "stop motion", "stop motionq", "stop motionq q", "exit motion", "exit motionq",
        "exit motionq q", "quit motion", "quit motionq", "quit motionq q",
        "close motionq", "shut down motionq",
    ):
        return True
    return bool(_STOP_MOTIONQ_RE.match(norm))


def _encode_wav_bytes(float_chunks: list[np.ndarray], sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode captured float32 mono PCM chunks into an in-memory 16-bit WAV buffer."""
    audio = np.concatenate(float_chunks, axis=0).reshape(-1)
    pcm16 = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _deterministic_cleanup(raw_text: str) -> str:
    """Instant offline Wispr-style filler removal, punctuation, and scratch-that cleanup."""
    text = " ".join(raw_text.strip().split())
    if not text:
        return ""
    if _DICTATION_EXIT_RE.match(text):
        return normalize_motionq_phrases(text.lower().rstrip(".!?"))

    # Handle explicit "scratch that" / "cancel that" self-corrections locally
    lower = text.lower()
    for marker in ("scratch that", "cancel that"):
        idx = lower.rfind(marker)
        if idx != -1:
            after = text[idx + len(marker):].strip(" ,.")
            text = after if after else ""
            lower = text.lower()
            if not text:
                return ""

    text = _FILLER_TOKEN_RE.sub("", text)
    for pattern, repl in _SPOKEN_PUNCTUATION:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = re.sub(r"\n{2,}- ", "\n- ", text)
    text = re.sub(r"\s+([.,?!:;])", r"\1", text)
    text = text.strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    return text


def wispr_cleanup_text(
    raw_text: str,
    session: requests.Session | None = None,
    use_llm: bool = True,
) -> str:
    """
    Replicate Wispr Flow's auto-formatting:
      - Strips speech fillers ('um', 'uh', 'er')
      - Applies spoken punctuation & newlines
      - Fixes Indian-English phrasing & self-corrections via fast LLM when configured
    """
    base = _deterministic_cleanup(raw_text)
    if not base:
        return ""
    if _DICTATION_EXIT_RE.match(base):
        return base

    cfg = get_config()
    if not (use_llm and cfg.wispr_cleanup and cfg.groq_api_key):
        return base
    if len(base.split()) < 3:
        return base

    sess = session or requests.Session()
    payload = {
        "model": cfg.groq_llm_model,
        "temperature": 0.0,
        "max_tokens": 220,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You clean up raw dictated speech-to-text transcripts cleanly like Wispr Flow. "
                    "Remove filler hesitations (um, uh, er, ah, like when filler), resolve spoken "
                    "self-corrections (e.g. 'meet at 3 actually make it 4' -> 'Meet at 4.'), "
                    "fix punctuation, capitalization, and natural Indian-English phrasing. "
                    "Preserve newlines/bullet formatting if present. "
                    "Output ONLY the cleaned text with zero commentary or quotes."
                ),
            },
            {"role": "user", "content": base},
        ],
    }
    headers = {
        "Authorization": f"Bearer {cfg.groq_api_key}",
        "Content-Type": "application/json",
    }
    try:
        resp = sess.post(
            GROQ_CHAT_URL,
            headers=headers,
            json=payload,
            timeout=(1.5, cfg.llm_timeout_sec),
        )
        if resp.status_code != 200:
            return base
        data = resp.json()
        cleaned = (
            data.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        if not cleaned:
            return base
        # Guard against conversational assistant prefixes or hallucinated expansion
        lower_c = cleaned.lower()
        if lower_c.startswith(("here is", "sure,", "cleaned:", "output:")):
            return base
        if len(cleaned.split()) > max(8, len(base.split()) * 2):
            return base
        return cleaned
    except Exception:
        return base


def normalize_conversational_command(raw_text: str) -> str:
    """
    Strip polite filler phrases and translate common natural speech idioms
    into canonical MotionQ command strings deterministically (0 ms overhead).
    """
    text = normalize_motionq_phrases(raw_text)
    if not text:
        return ""
    norm = normalize_command_text(text)
    norm = norm.replace(",", " ")
    norm = re.sub(r'^[.!?;:"\']+|[.!?;:"\']+$', "", norm).strip()
    norm = " ".join(norm.split())

    if is_stop_motionq_phrase(norm):
        return "stop motionq"

    # Correct common Indian-English Vosk/Whisper confusions for voice exit & mode switch
    norm = re.sub(
        r"\b(stop|exit|quit)\s+(?:points|boys|wise|twice|choice)\b",
        r"\1 voice",
        norm,
    )
    norm = re.sub(r"^switch to (?:i|high)\b", "switch to eye", norm)
    norm = re.sub(r"^switch to (?:had|hat|hit)\b", "switch to head", norm)
    norm = re.sub(r"^switch to small\b", "switch to smile", norm)

    changed = True
    while changed:
        changed = False
        for lead in _CONVERSATIONAL_LEADS:
            if norm.startswith(lead) and len(norm) > len(lead):
                norm = norm[len(lead):].strip()
                changed = True
                break
        for tail in (" please", " kindly", " for me"):
            if norm.endswith(tail) and len(norm) > len(tail):
                norm = norm[:-len(tail)].strip()
                changed = True
                break

    if is_stop_motionq_phrase(norm):
        return "stop motionq"

    # Natural launcher aliases ("launch spotify", "start chrome app", "open up notepad")
    m = re.match(r"^(?:open up|launch|start app|run app)\s+(.+)$", norm)
    if m:
        return f"open {m.group(1).strip()}"

    # YouTube natural requests ("play lo fi beats on youtube", "play anime video", "watch python tutorial on youtube")
    m = re.match(r"^(?:play|watch|open|find)\s+(.+?)\s+on youtube$", norm)
    if m:
        return f"youtube {m.group(1).strip()}"
    m = re.match(r"^play\s+(.+)$", norm)
    if m:
        play_arg = m.group(1).strip()
        if play_arg not in ("video", "music", "song", "pause", "next", "previous") and not play_arg.startswith("macro "):
            return f"youtube {play_arg}"

    # Search idioms ("google climate change", "look up neural networks")
    m = re.match(r"^(?:google|look up|search about|search web for|find online)\s+(.+)$", norm)
    if m:
        return f"search for {m.group(1).strip()}"

    # UI click idioms ("click on submit button", "tap skip ad", "press the next button")
    m = re.match(r"^(?:click on|tap on|tap|press the|hit the)\s+(.+?)(?:\s+button)?$", norm)
    if m:
        target = m.group(1).strip()
        if target not in ("enter", "escape", "esc", "space", "spacebar", "tab", "backspace", "delete"):
            return f"click {target}"

    # Option selection for online tests ("choose option b", "pick answer a", "mark option 2")
    m = re.match(r"^(?:choose|pick|mark|select)\s+(?:option|choice|answer)?\s*([a-d1-4])$", norm)
    if m:
        return f"select option {m.group(1)}"

    # Scroll & slideshow conversational phrasing
    if norm in ("scroll down a bit", "scroll down little", "go down a bit"):
        return "scroll down"
    if norm in ("scroll up a bit", "scroll up little", "go up a bit"):
        return "scroll up"
    if norm in ("move to next slide", "go to next slide", "advance slide"):
        return "next slide"
    if norm in ("go to previous slide", "previous slide please", "last slide"):
        return "previous slide"
    if norm in ("add a new slide", "insert a slide", "create new slide", "add slide"):
        return "new slide"
    if norm in ("make it bold", "bold text", "bold this"):
        return "bold"
    if norm in ("make it italic", "italicize", "italic this"):
        return "italic"
    if norm in ("underline this", "underline text"):
        return "underline"
    if norm in ("save my work", "save this", "save document", "save file"):
        return "save"

    return norm


def resolve_natural_intent_ai(
    spoken_text: str,
    active_window_title: str = "",
    visible_labels: list[str] | None = None,
    session: requests.Session | None = None,
) -> list[dict[str, str]]:
    """
    When deterministic rules don't recognize natural conversational speech, ask Groq's
    fast LLM to map the sentence to 1..3 safe whitelisted MotionQ actions.
    """
    cfg = get_config()
    if not (cfg.intent_ai and cfg.groq_api_key and spoken_text.strip()):
        return []

    labels_preview = ", ".join(visible_labels[:25]) if visible_labels else "(none)"
    sys_prompt = (
        "You convert a user's hands-free Windows voice request into 1-3 safe JSON actions "
        "for the MotionQ desktop assistant.\n"
        "Allowed action formats (return JSON object {\"actions\": [...]}):\n"
        "- {\"cmd\": \"open <app_or_site>\"} (open any Windows app or website)\n"
        "- {\"cmd\": \"search for <query>\"}\n"
        "- {\"cmd\": \"youtube <query>\"} (search/play YouTube)\n"
        "- {\"cmd\": \"click <button_or_link_label>\"}\n"
        "- {\"cmd\": \"select option <a|b|c|d|1|2|3|4|text>\"}\n"
        "- {\"cmd\": \"show numbers\"} | {\"cmd\": \"show grid\"} | {\"cmd\": \"click <number>\"}\n"
        "- {\"cmd\": \"switch to <app>\"} | {\"cmd\": \"new slide\"} | {\"cmd\": \"next slide\"} | "
        "{\"cmd\": \"previous slide\"} | {\"cmd\": \"start slideshow\"}\n"
        "- {\"cmd\": \"bold\"} | {\"cmd\": \"italic\"} | {\"cmd\": \"bullet list\"} | "
        "{\"cmd\": \"numbered list\"} | {\"cmd\": \"save\"} | {\"cmd\": \"undo\"}\n"
        "- {\"cmd\": \"play\"} | {\"cmd\": \"pause\"} | {\"cmd\": \"fullscreen\"} | "
        "{\"cmd\": \"skip forward\"} | {\"cmd\": \"rewind\"} | {\"cmd\": \"next video\"} | "
        "{\"cmd\": \"skip ad\"} | {\"cmd\": \"captions\"}\n"
        "- {\"cmd\": \"scroll down\"} | {\"cmd\": \"scroll up\"} | {\"cmd\": \"read screen\"}\n"
        "- {\"cmd\": \"type <exact cleaned text>\"}\n"
        "- {\"cmd\": \"switch to eye\"} | {\"cmd\": \"switch to smile\"} | "
        "{\"cmd\": \"switch to head\"} | {\"cmd\": \"switch to keyboard\"}\n"
        "- {\"cmd\": \"show captions\"} | {\"cmd\": \"hide captions\"}\n"
        "- {\"cmd\": \"stop voice\"} | {\"cmd\": \"stop motionq\"}\n"
        "If the speech is unclear noise or unrelated background chatter, return {\"actions\": []}."
    )
    user_msg = (
        f"Active window: {active_window_title or 'Unknown'}\n"
        f"Visible clickable UI labels: {labels_preview}\n"
        f"User said: {spoken_text}"
    )

    sess = session or requests.Session()
    headers = {
        "Authorization": f"Bearer {cfg.groq_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": cfg.groq_llm_model,
        "temperature": 0.0,
        "max_tokens": 180,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
    }
    try:
        resp = sess.post(
            GROQ_CHAT_URL,
            headers=headers,
            json=payload,
            timeout=(1.5, cfg.llm_timeout_sec),
        )
        if resp.status_code != 200:
            return []
        raw = (
            resp.json()
            .get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        parsed = json.loads(raw)
        actions = parsed.get("actions", [])
        if not isinstance(actions, list):
            return []
        valid: list[dict[str, str]] = []
        for item in actions[:3]:
            if isinstance(item, dict) and isinstance(item.get("cmd"), str):
                c = item["cmd"].strip()
                if c:
                    valid.append({"cmd": c})
        return valid
    except Exception:
        return []


class _CompositeStopEvent:
    """Thread-safe stop event combining caller stop_event and internal listener stop."""

    def __init__(self, external, internal: threading.Event):
        self._ext = external
        self._int = internal

    def is_set(self) -> bool:
        return self._int.is_set() or (self._ext is not None and self._ext.is_set())


class WisprGroqListener(_AudioMixin):
    """
    Wispr-Flow-style voice listener:
      - Captures speech locally via sounddevice VAD & pre-speech buffer
      - Runs incremental non-blocking offline Vosk decoding + live partials
      - Transcribes speech via Groq whisper-large-v3-turbo (Indian English)
      - Seamlessly falls back to already-decoded offline Indian-English Vosk
        (model-en-in) with zero stall when Groq is unconfigured or offline
    """

    def __init__(
        self,
        cooldown: float = 0.25,
        silence_timeout_sec: float = 0.45,
        max_utterance_sec: float = 12.0,
        is_muted_fn=None,
        is_dictating_fn=None,
        diagnostics: bool = True,
    ):
        self.ready = False
        self.cooldown = cooldown
        self._is_dictating_fn = is_dictating_fn
        self._cfg = get_config()
        self._session = requests.Session()
        self._groq_auth_failed = False
        self._groq_retry_at = 0.0
        self.last_utterance_meta: dict[str, Any] = {}

        self._init_audio(
            blocksize=400,
            silence_timeout_sec=silence_timeout_sec,
            pre_buffer_chunks=20,
            queue_maxsize=256,
            max_utterance_sec=max_utterance_sec,
            is_muted_fn=is_muted_fn,
            diagnostics=diagnostics,
        )

        # Keep cached offline Indian-English SmartListener ready as seamless fallback
        self._offline_listener = SmartListener(
            cooldown=cooldown,
            model_name="model-en-in",
            is_muted_fn=is_muted_fn,
            is_dictating_fn=is_dictating_fn,
            diagnostics=diagnostics,
        )
        self._offline_rec = getattr(self._offline_listener, "_rec", None)
        if self._offline_rec is not None and hasattr(self._offline_rec, "SetWords"):
            self._offline_rec.SetWords(True)

        if not (SD_AVAILABLE and NUMPY_AVAILABLE):
            return
        if self._groq_enabled() or self._offline_listener.ready:
            self.ready = True
            mode_label = (
                f"Groq {self._cfg.groq_stt_model} + incremental offline Vosk fallback"
                if self._groq_enabled()
                else "Incremental Offline Indian-English Vosk (model-en-in)"
            )
            print(f"✅ WisprGroqListener ready ({mode_label})")

    def _groq_enabled(self) -> bool:
        self._cfg = get_config()
        if self._cfg.voice_engine == "vosk":
            return False
        if self._groq_auth_failed or time.monotonic() < self._groq_retry_at:
            return False
        return bool(self._cfg.groq_api_key)

    def _transcribe_groq(
        self, chunks: list[np.ndarray]
    ) -> tuple[str | None, str, dict[str, float]]:
        """Send captured PCM WAV to Groq STT; return (transcript_or_None, status, meta)."""
        wav_bytes = _encode_wav_bytes(chunks, SAMPLE_RATE)
        headers = {"Authorization": f"Bearer {self._cfg.groq_api_key}"}
        files = {"file": ("speech.wav", wav_bytes, "audio/wav")}
        data = {
            "model": self._cfg.groq_stt_model,
            "language": "en",
            "temperature": "0",
            "response_format": "verbose_json",
            "prompt": DEFAULT_WHISPER_PROMPT,
        }
        try:
            resp = self._session.post(
                GROQ_STT_URL,
                headers=headers,
                files=files,
                data=data,
                timeout=(1.2, self._cfg.stt_timeout_sec),
            )
        except requests.RequestException as exc:
            self._groq_retry_at = time.monotonic() + 30.0
            return None, f"network fallback ({exc.__class__.__name__})", {}

        if resp.status_code in (401, 403):
            self._groq_auth_failed = True
            print("⚠️  GROQ_API_KEY unauthorized — switching automatically to offline Vosk.")
            return None, "auth_failed", {}

        if resp.status_code >= 500 or resp.status_code == 429:
            self._groq_retry_at = time.monotonic() + 20.0
            return None, f"http_{resp.status_code}", {}

        if resp.status_code != 200:
            return None, f"http_{resp.status_code}", {}

        try:
            body: dict[str, Any] = resp.json()
        except Exception:
            return None, "bad_json", {}

        text = str(body.get("text", "")).strip()
        if not text:
            return "", "empty", {}

        segments = body.get("segments") or []
        avg_no_speech = 0.0
        avg_logprob = 0.0
        if segments:
            probs = [float(s.get("no_speech_prob", 0.0)) for s in segments]
            lps = [float(s.get("avg_logprob", 0.0)) for s in segments]
            avg_no_speech = sum(probs) / max(1, len(probs))
            avg_logprob = sum(lps) / max(1, len(lps))
            if avg_no_speech > 0.75:
                return "", f"no_speech ({avg_no_speech:.2f})", {"no_speech_prob": avg_no_speech}

        norm_plain = normalize_command_text(text)
        if norm_plain in _HALLUCINATION_PHRASES:
            return "", "hallucination_filtered", {}
        if norm_plain == "thank you" and avg_no_speech > 0.45:
            return "", "hallucination_filtered", {}

        return text, "ok", {"no_speech_prob": avg_no_speech, "avg_logprob": avg_logprob}

    def _consume_offline_chunk(self, chunk: np.ndarray, offline_parts: list[dict]) -> str | None:
        """Feed one float32 chunk incrementally into cached Vosk and return current partial if any."""
        rec = self._offline_rec
        if rec is None:
            return None
        pcm = (np.clip(chunk, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        if rec.AcceptWaveform(pcm):
            part = json.loads(rec.Result())
            if part.get("text") or part.get("result"):
                offline_parts.append(part)
            return None
        partial = json.loads(rec.PartialResult()).get("partial", "").strip()
        return partial or None

    def _finalize_offline_incremental(self, offline_parts: list[dict]) -> tuple[str, list[dict]]:
        """Collect intermediate + final incremental Vosk results cleanly (~10-25ms)."""
        rec = self._offline_rec
        if rec is None:
            return "", []
        final_part = json.loads(rec.FinalResult())
        parts = list(offline_parts)
        if final_part.get("text") or final_part.get("result"):
            parts.append(final_part)
        if hasattr(rec, "Reset"):
            rec.Reset()
        texts: list[str] = []
        word_results: list[dict] = []
        for part in parts:
            t = part.get("text", "").strip()
            if t:
                texts.append(t)
            if part.get("result"):
                word_results.extend(part["result"])
        return " ".join(texts).strip().lower(), word_results

    def _transcribe_offline_vosk(self, chunks: list[np.ndarray], dictating: bool) -> str | None:
        """Batch offline Vosk helper (preserved for direct API tests/calls)."""
        if not self._offline_listener.ready or self._offline_rec is None:
            return None
        if hasattr(self._offline_rec, "Reset"):
            self._offline_rec.Reset()
        parts: list[dict] = []
        for chunk in chunks:
            self._consume_offline_chunk(chunk, parts)
        raw, word_results = self._finalize_offline_incremental(parts)
        if not raw:
            return None
        if dictating:
            return normalize_motionq_phrases(raw)
        resolved, _ = self._offline_listener._resolve_command_utterance(
            raw, word_results=word_results
        )
        return resolved

    @staticmethod
    def _validate_standalone_mode(
        candidate: str,
        raw_text: str,
        backend_used: str,
        word_results: list[dict] | None = None,
        seg_meta: dict[str, float] | None = None,
    ) -> tuple[bool, float | None]:
        """
        Ensure single-word mode switches ('eye', 'smile', 'head', 'keyboard') ONLY
        pass when spoken cleanly standalone with sufficient confidence.
        """
        if candidate not in STANDALONE_MODE_WORDS:
            return True, None

        raw_words = normalize_command_text(re.sub(r"[.!?,;:\"']+$", "", raw_text)).split()
        if raw_words != [candidate]:
            return False, None

        if backend_used == "vosk-offline" and word_results:
            if (
                len(word_results) != 1
                or str(word_results[0].get("word", "")).strip().lower() != candidate
            ):
                return False, None
            if "conf" in word_results[0]:
                conf = float(word_results[0]["conf"])
                return conf >= DEFAULT_MODE_CONFIDENCE, conf
            return True, None

        if backend_used.startswith("groq:") and seg_meta:
            nsp = float(seg_meta.get("no_speech_prob", 0.0))
            alp = float(seg_meta.get("avg_logprob", 0.0))
            if nsp > 0.35 or alp < -0.65:
                return False, max(0.0, 1.0 - nsp)
            return True, max(0.0, 1.0 - nsp)

        return True, None

    def _utterance_has_real_speech(self, chunks: list[np.ndarray]) -> bool:
        if not chunks:
            return False
        audio = np.concatenate(chunks, axis=0).reshape(-1)
        if audio.size < int(0.18 * SAMPLE_RATE):
            return False
        rms = float(np.sqrt(np.mean(audio ** 2)))
        peak = float(np.max(np.abs(audio)))
        return peak >= 0.015 and rms >= max(self._noise_floor * 1.35, 0.004)

    def listen(
        self,
        stop_event=None,
        calibrate_first: bool = True,
        on_partial_fn=None,
        on_state_fn=None,
    ):
        if not self.ready:
            return
        if stop_event is not None and stop_event.is_set():
            return
        self._reset_audio_state()
        if self._offline_listener.ready:
            self._offline_listener._clear_pending_command()
        if self._offline_rec is not None and hasattr(self._offline_rec, "Reset"):
            self._offline_rec.Reset()

        if calibrate_first and not self.calibrate(stop_event=stop_event):
            return
        if stop_event is not None and stop_event.is_set():
            return

        local_stop = threading.Event()
        combo_stop = _CompositeStopEvent(stop_event, local_stop)
        utterance_q: queue.Queue = queue.Queue(maxsize=8)
        ingest_done_sentinel = object()
        ingest_error: list[BaseException | None] = [None]
        last_yield = 0.0

        mode_tag = "Wispr Flow mode" if self._groq_enabled() else "Offline Vosk mode"
        print(f"🔊 Listening for voice commands ({mode_tag}) …\n")

        def _ingest_loop() -> None:
            utterance_chunks: list[np.ndarray] = []
            offline_parts: list[dict] = []
            max_q_wait_ms = 0.0
            last_partial = ""
            speech_started = False
            try:
                for kind, payload, capture_ts, enqueue_ts, dequeue_ts in self._iter_audio_events(
                    stop_event=combo_stop, emit_idle=True
                ):
                    if combo_stop.is_set():
                        break
                    if kind == "IDLE":
                        continue

                    q_wait_ms = (dequeue_ts - enqueue_ts) * 1000.0
                    if q_wait_ms > max_q_wait_ms:
                        max_q_wait_ms = q_wait_ms

                    if kind == "DISCARD":
                        utterance_chunks.clear()
                        offline_parts.clear()
                        if self._offline_rec is not None and hasattr(self._offline_rec, "Reset"):
                            self._offline_rec.Reset()
                        max_q_wait_ms = 0.0
                        last_partial = ""
                        speech_started = False
                        continue

                    if kind == "AUDIO":
                        utterance_chunks.append(payload)
                        if not speech_started:
                            speech_started = True
                            if on_state_fn is not None and self._groq_enabled():
                                on_state_fn("listening_speech")
                        # Feed Vosk incrementally while user speaks (prevents EOS batch lag & queue backlog)
                        partial = self._consume_offline_chunk(payload, offline_parts)
                        if (
                            partial
                            and partial != last_partial
                            and on_partial_fn is not None
                            and not self._groq_enabled()
                        ):
                            last_partial = partial
                            on_partial_fn(partial)

                    elif kind == "END":
                        chunks = utterance_chunks
                        utterance_chunks = []
                        parts_snap = offline_parts
                        offline_parts = []
                        q_wait_snapshot = max_q_wait_ms
                        max_q_wait_ms = 0.0
                        last_partial = ""
                        speech_started = False

                        v_t0 = time.perf_counter()
                        vosk_raw, vosk_words = self._finalize_offline_incremental(parts_snap)
                        vosk_ms = (time.perf_counter() - v_t0) * 1000.0

                        item = (
                            chunks,
                            vosk_raw,
                            vosk_words,
                            vosk_ms,
                            q_wait_snapshot,
                            float(payload) if payload else capture_ts,
                            self._audio_q.qsize(),
                        )
                        try:
                            utterance_q.put_nowait(item)
                        except queue.Full:
                            try:
                                utterance_q.get_nowait()
                            except queue.Empty:
                                pass
                            try:
                                utterance_q.put_nowait(item)
                            except queue.Full:
                                pass
            except Exception as exc:
                ingest_error[0] = exc
                print(f"❌ Audio ingestion error in WisprAudioIngestThread: {exc}")
                traceback.print_exc()
            finally:
                utterance_chunks.clear()
                offline_parts.clear()
                sentinel_queued = False
                deadline = time.monotonic() + 0.5
                while not sentinel_queued and not combo_stop.is_set():
                    try:
                        utterance_q.put(ingest_done_sentinel, timeout=0.05)
                        sentinel_queued = True
                    except queue.Full:
                        if time.monotonic() >= deadline:
                            break
                if not sentinel_queued:
                    try:
                        utterance_q.put_nowait(ingest_done_sentinel)
                    except queue.Full:
                        if combo_stop.is_set():
                            try:
                                utterance_q.get_nowait()
                                utterance_q.put_nowait(ingest_done_sentinel)
                            except (queue.Empty, queue.Full):
                                pass

        ingest_thread = threading.Thread(
            target=_ingest_loop,
            name="WisprAudioIngestThread",
            daemon=True,
        )
        ingest_thread.start()

        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                if local_stop.is_set():
                    break
                try:
                    item = utterance_q.get(timeout=0.05)
                except queue.Empty:
                    if combo_stop.is_set() or not ingest_thread.is_alive():
                        break
                    continue

                if item is ingest_done_sentinel:
                    break
                if stop_event is not None and stop_event.is_set():
                    break

                chunks, vosk_raw, vosk_words, vosk_ms, q_wait_snapshot, eos_ts, q_backlog = item
                if not self._utterance_has_real_speech(chunks):
                    continue

                dictating = (
                    self._is_dictating_fn is not None and self._is_dictating_fn()
                )
                decode_t0 = time.perf_counter()
                backend_used = "vosk-offline"
                raw_text: str | None = None
                seg_meta: dict[str, float] = {}
                used_word_results: list[dict] | None = None

                if self._groq_enabled():
                    if on_state_fn is not None:
                        on_state_fn("processing")
                    raw_text, st, seg_meta = self._transcribe_groq(chunks)
                    if raw_text is not None:
                        backend_used = f"groq:{self._cfg.groq_stt_model}"
                        decode_ms = (time.perf_counter() - decode_t0) * 1000.0
                    else:
                        if self.diagnostics:
                            print(f"↩️  Groq {st} — using incremental offline Vosk")
                        raw_text = (
                            normalize_motionq_phrases(vosk_raw)
                            if (dictating and vosk_raw)
                            else (
                                self._offline_listener._resolve_command_utterance(
                                    vosk_raw, word_results=vosk_words
                                )[0]
                                if vosk_raw
                                else None
                            )
                        )
                        used_word_results = vosk_words
                        decode_ms = vosk_ms
                else:
                    raw_text = (
                        normalize_motionq_phrases(vosk_raw)
                        if (dictating and vosk_raw)
                        else (
                            self._offline_listener._resolve_command_utterance(
                                vosk_raw, word_results=vosk_words
                            )[0]
                            if vosk_raw
                            else None
                        )
                    )
                    used_word_results = vosk_words
                    decode_ms = vosk_ms

                if not raw_text:
                    if vosk_raw and backend_used == "vosk-offline" and on_state_fn is not None:
                        on_state_fn("unrecognized")
                    continue

                now = time.time()
                if now - last_yield < self.cooldown:
                    continue

                if dictating:
                    if _DICTATION_EXIT_RE.match(raw_text.strip()):
                        final_text = normalize_motionq_phrases(
                            raw_text.strip().lower().rstrip(".!?")
                        )
                    else:
                        final_text = wispr_cleanup_text(
                            raw_text,
                            session=self._session,
                            use_llm=backend_used.startswith("groq:"),
                        )
                else:
                    final_text = normalize_conversational_command(raw_text)

                if not final_text:
                    continue

                if not dictating:
                    ok_mode, mode_conf = self._validate_standalone_mode(
                        final_text,
                        raw_text,
                        backend_used,
                        word_results=used_word_results,
                        seg_meta=seg_meta,
                    )
                    if not ok_mode:
                        print(f"🚫 Rejected uncertain mode word {final_text!r} (conf={mode_conf})")
                        if on_state_fn is not None:
                            on_state_fn("unrecognized")
                        continue
                else:
                    mode_conf = None

                self.last_metrics = {
                    "eos_ts": eos_ts,
                    "decode_ms": decode_ms,
                    "max_queue_wait_ms": q_wait_snapshot,
                    "queue_backlog": q_backlog,
                    "backend": backend_used,
                }
                self.last_utterance_meta = {
                    "raw": raw_text,
                    "final": final_text,
                    "backend": backend_used,
                    "conf": mode_conf,
                    "decode_ms": decode_ms,
                    "queue_backlog": q_backlog,
                }
                last_yield = now
                print(
                    f"🗣️  [{backend_used} | {decode_ms:.0f}ms | q_backlog={q_backlog}] "
                    f"{final_text!r}"
                )
                yield final_text
        finally:
            local_stop.set()
            ingest_thread.join(timeout=1.5)
            while not utterance_q.empty():
                try:
                    utterance_q.get_nowait()
                except queue.Empty:
                    break
            if self._offline_listener.ready:
                self._offline_listener._clear_pending_command()

        if ingest_error[0] is not None and not (stop_event is not None and stop_event.is_set()):
            raise RuntimeError(
                f"Audio ingestion terminated unexpectedly: {ingest_error[0]}"
            ) from ingest_error[0]
