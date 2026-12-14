"""
motionq_config.py — Lightweight configuration & .env loader for MotionQ.

Loads optional environment variables cleanly from:
  1. <executable dir>/.env   (when packaged as MotionQ.exe / MotionQ_Wake.exe)
  2. <project root>/.env     (when running from Python source)
  3. %LOCALAPPDATA%/MotionQ/.env

Never overwrites already-set OS environment variables.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

_ENV_LOADED = False


def _candidate_env_paths() -> list[str]:
    paths: list[str] = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        paths.append(os.path.join(exe_dir, ".env"))
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    paths.append(os.path.join(repo_dir, ".env"))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        paths.append(os.path.join(local_app_data, "MotionQ", ".env"))
    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for p in paths:
        norm = os.path.normcase(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            unique.append(p)
    return unique


def load_motionq_env(force: bool = False) -> list[str]:
    """Parse key=value pairs from .env files into os.environ without external deps."""
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return []

    loaded_from: list[str] = []
    for path in _candidate_env_paths():
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    if line.startswith("export "):
                        line = line[7:].strip()
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    if len(val) >= 2 and (
                        (val[0] == '"' and val[-1] == '"')
                        or (val[0] == "'" and val[-1] == "'")
                    ):
                        val = val[1:-1]
                    if key:
                        os.environ.setdefault(key, val)
            loaded_from.append(path)
        except OSError as exc:
            print(f"⚠️  Could not read .env file '{path}': {exc}")

    _ENV_LOADED = True
    return loaded_from


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class MotionQConfig:
    sarvam_api_key: str
    sarvam_timeout_sec: float
    sarvam_language_code: str
    groq_api_key: str
    groq_stt_model: str
    groq_llm_model: str
    voice_engine: str
    wispr_cleanup: bool
    intent_ai: bool
    stt_timeout_sec: float
    llm_timeout_sec: float


def get_config() -> MotionQConfig:
    """Load .env if needed and return typed MotionQ runtime configuration."""
    load_motionq_env()
    engine = os.environ.get("MOTIONQ_VOICE_ENGINE", "hybrid").strip().lower()
    if engine not in ("hybrid", "sarvam", "vosk", "auto", "groq"):
        engine = "hybrid"

    return MotionQConfig(
        sarvam_api_key=os.environ.get("SARVAM_API_KEY", "").strip(),
        sarvam_timeout_sec=max(1.0, _env_float("SARVAM_TIMEOUT", 4.5)),
        sarvam_language_code=(
            os.environ.get("SARVAM_LANGUAGE_CODE", "unknown").strip() or "unknown"
        ),
        groq_api_key=os.environ.get("GROQ_API_KEY", "").strip(),
        groq_stt_model=os.environ.get(
            "GROQ_STT_MODEL", "whisper-large-v3-turbo"
        ).strip(),
        groq_llm_model=os.environ.get(
            "GROQ_LLM_MODEL", "llama-3.1-8b-instant"
        ).strip(),
        voice_engine=engine,
        wispr_cleanup=_env_bool("MOTIONQ_WISPR_CLEANUP", True),
        intent_ai=_env_bool("MOTIONQ_INTENT_AI", True),
        stt_timeout_sec=max(1.0, _env_float("MOTIONQ_STT_TIMEOUT", 4.5)),
        llm_timeout_sec=max(1.0, _env_float("MOTIONQ_LLM_TIMEOUT", 2.5)),
    )
