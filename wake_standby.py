"""Always-on offline standby listener: say "start motion" to launch MotionQ.

When MotionQ quits ("quit motion"), this resumes listening automatically.
Enforces single-instance execution for both standby and MotionQ.
Model choice can be changed via MODEL_NAME below or env var MOTIONQ_WAKE_MODEL.
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import sounddevice as sd
from vosk import KaldiRecognizer, Model

WAKE_PHRASES = (
    "start motion",
    "start motion q",
    "start motion queue",
    "start motion cue",
    "start motion you",
)
WAKE = WAKE_PHRASES[0]
MODEL_NAME = os.getenv("MOTIONQ_WAKE_MODEL", "model").strip() or "model"
FALLBACK_MODEL_NAME = "model-en-in"
CONFIDENCE_THRESHOLD = 0.55

FROZEN = getattr(sys, "frozen", False)
HERE = Path(__file__).resolve().parent
RES = Path(getattr(sys, "_MEIPASS", HERE))

_STANDBY_LOCK_HANDLE = None


def _log(msg: str):
    if sys.stdout is not None:
        print(msg, flush=True)


def acquire_standby_lock() -> bool:
    """Allow only one copy of the standby listener."""
    global _STANDBY_LOCK_HANDLE
    if _STANDBY_LOCK_HANDLE is not None:
        return True

    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, "Local\\MotionQ_Standby")
            if handle:
                if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                    kernel32.CloseHandle(handle)
                    return False
                _STANDBY_LOCK_HANDLE = handle
                return True
        except Exception:
            pass

    lock_path = Path(tempfile.gettempdir()) / "motionq_standby.lock"
    try:
        fh = open(lock_path, "a+")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _STANDBY_LOCK_HANDLE = fh
        return True
    except OSError:
        return False


def is_motionq_running() -> bool:
    """Return True if a MotionQ instance already holds its Windows mutex."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        SYNCHRONIZE = 0x00100000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, "Local\\MotionQ_App")
        if handle:
            kernel32.CloseHandle(handle)
            return True
    except Exception:
        pass
    return False


def resolve_model_path(model_name: str = MODEL_NAME) -> Path:
    """Resolve the requested Vosk model directory, falling back to 'model' if absent."""
    candidates = [RES / model_name, HERE / model_name]
    if FROZEN:
        candidates.append(Path(sys.executable).resolve().parent / model_name)
    for path in candidates:
        if (path / "am" / "final.mdl").is_file() and (path / "conf" / "model.conf").is_file():
            return path

    if model_name != FALLBACK_MODEL_NAME:
        return resolve_model_path(FALLBACK_MODEL_NAME)
    return candidates[0]


def app_command():
    if FROZEN:
        exe = Path(sys.executable).resolve().parent.parent / "MotionQ" / "MotionQ.exe"
        return [str(exe)], exe.parent
    return [sys.executable, str(HERE / "mainController.py")], HERE


def _is_wake_match(result_json: dict, confidence_threshold: float = CONFIDENCE_THRESHOLD) -> bool:
    text = " ".join((result_json.get("text") or "").lower().split())
    words = text.split()
    toks = list(result_json.get("result") or [])

    if len(words) > 1 and words[0] == "[unk]":
        unk_dur = 0.0
        if toks and str(toks[0].get("word", "")).lower() == "[unk]":
            unk_dur = float(toks[0].get("end", 0.0)) - float(toks[0].get("start", 0.0))
        if unk_dur <= 0.30:
            words = words[1:]
            if toks and str(toks[0].get("word", "")).lower() == "[unk]":
                toks = toks[1:]
    if len(words) > 1 and words[-1] == "[unk]":
        unk_dur = 0.0
        if toks and str(toks[-1].get("word", "")).lower() == "[unk]":
            unk_dur = float(toks[-1].get("end", 0.0)) - float(toks[-1].get("start", 0.0))
        max_trailing = 0.90 if words[:2] == ["start", "motion"] else 0.30
        if unk_dur <= max_trailing:
            words = words[:-1]
            if toks and str(toks[-1].get("word", "")).lower() == "[unk]":
                toks = toks[:-1]

    matched_wake = " ".join(words)
    if matched_wake not in WAKE_PHRASES:
        return False
    # Only enforce full confidence on "start" and "motion" (trailing "Q" letter may have lower conf)
    wake_words = ["start", "motion"]
    if toks:
        if len(toks) < 2:
            return False
        for tok, expected in zip(toks[:2], wake_words):
            if str(tok.get("word", "")).lower() != expected:
                return False
            if "conf" in tok and float(tok["conf"]) < confidence_threshold:
                return False
    return True


def wait_for_wake(model):
    audio: queue.Queue[bytes] = queue.Queue(maxsize=128)
    grammar = list(WAKE_PHRASES) + ["[unk]"]
    rec = KaldiRecognizer(model, 16000, json.dumps(grammar))
    rec.SetWords(True)

    def _callback(data, frames, time_info, status):
        try:
            audio.put_nowait(bytes(data))
        except queue.Full:
            try:
                audio.get_nowait()
                audio.put_nowait(bytes(data))
            except queue.Empty:
                pass

    with sd.RawInputStream(
        samplerate=16000,
        blocksize=4000,
        dtype="int16",
        channels=1,
        callback=_callback,
    ):
        while True:
            chunk = audio.get()
            if rec.AcceptWaveform(chunk):
                res = json.loads(rec.Result())
                if hasattr(rec, "Reset"):
                    rec.Reset()
                if _is_wake_match(res):
                    return   # leaving the block frees the mic for MotionQ


def main():
    if not acquire_standby_lock():
        _log("MotionQ standby listener is already running.")
        return

    model_path = resolve_model_path(MODEL_NAME)
    _log(f"Standby listener loading Vosk model: {model_path}")
    model = Model(str(model_path))
    _log("Standby ready — say 'start motion' or 'start MotionQ' to launch MotionQ.")

    while True:
        try:
            if is_motionq_running():
                time.sleep(2.0)
                continue
            wait_for_wake(model)
            if is_motionq_running():
                time.sleep(2.0)
                continue
            cmd, cwd = app_command()
            _log("Wake phrase detected — launching MotionQ...")
            subprocess.run(cmd, cwd=cwd)   # blocks until MotionQ exits
            _log("MotionQ closed — standby listening again.")
            time.sleep(0.5)
        except KeyboardInterrupt:
            break
        except Exception as e:             # mic unplugged etc: retry, never die
            _log(f"Standby listener error: {e}")
            time.sleep(5)


if __name__ == "__main__":
    main()
