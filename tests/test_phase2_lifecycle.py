import importlib
import json
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _ensure_stubs(monkeypatch):
    if "vosk" not in sys.modules:
        fake_vosk = types.ModuleType("vosk")

        class FakeModel:
            def __init__(self, path):
                self.path = path

        class FakeKaldiRecognizer:
            def __init__(self, *args):
                pass

            def AcceptWaveform(self, data):
                return False

            def Result(self):
                return '{"text": ""}'

            def FinalResult(self):
                return '{"text": ""}'

            def Reset(self):
                pass

            def SetWords(self, val):
                pass

            def SetGrammar(self, g):
                pass

        fake_vosk.Model = FakeModel
        fake_vosk.KaldiRecognizer = FakeKaldiRecognizer
        monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    for mod_name in ("pyaudio", "pyautogui", "pyttsx3", "pynput", "pygetwindow"):
        if mod_name not in sys.modules:
            fake = types.ModuleType(mod_name)
            monkeypatch.setitem(sys.modules, mod_name, fake)


def test_strict_listener_multiword_quit_and_recalibrate(monkeypatch):
    _ensure_stubs(monkeypatch)
    import vosk_backend as vb
    importlib.reload(vb)
    monkeypatch.setattr(vb, "validate_vosk_model", lambda p: (True, ""))
    monkeypatch.setattr(vb, "get_cached_vosk_model", lambda name, allow_download=False: object())

    sl = vb.StrictListener(diagnostics=False)
    assert sl.ready

    word, conf, reason = sl._evaluate_mode_candidate(
        "quit motion",
        [{"word": "quit", "conf": 0.91}, {"word": "motion", "conf": 0.85}],
        had_speech=True,
    )
    assert word == "quit motion"
    assert conf == pytest.approx(0.85)
    assert reason == ""

    word2, _, _ = sl._evaluate_mode_candidate(
        "recalibrate",
        [{"word": "recalibrate", "conf": 0.88}],
        had_speech=True,
    )
    assert word2 == "recalibrate"

    bad_word, _, _ = sl._evaluate_mode_candidate(
        "quit motion",
        [{"word": "quit", "conf": 0.91}, {"word": "motion", "conf": 0.40}],
        had_speech=True,
    )
    assert bad_word is None

    bad_phrase, _, _ = sl._evaluate_mode_candidate(
        "hello world",
        [{"word": "hello", "conf": 0.99}, {"word": "world", "conf": 0.99}],
        had_speech=True,
    )
    assert bad_phrase is None

    # Short leading [unk] noise click before valid command is tolerated
    unk_padded, unk_conf, _ = sl._evaluate_mode_candidate(
        "[unk] voice",
        [
            {"word": "[unk]", "start": 0.0, "end": 0.09, "conf": 0.59},
            {"word": "voice", "start": 0.10, "end": 0.57, "conf": 1.0},
        ],
        had_speech=True,
    )
    assert unk_padded == "voice"
    assert unk_conf == pytest.approx(1.0)

    # Long or multi-word [unk] sentences remain rejected
    unk_long, _, _ = sl._evaluate_mode_candidate(
        "[unk] voice",
        [
            {"word": "[unk]", "start": 0.0, "end": 0.80, "conf": 0.9},
            {"word": "voice", "start": 0.85, "end": 1.20, "conf": 1.0},
        ],
        had_speech=True,
    )
    assert unk_long is None

    # "quit MotionQ" where "Q" decodes as trailing [unk] or low-conf "q"
    qm_unk, _, _ = sl._evaluate_mode_candidate(
        "quit motion [unk]",
        [
            {"word": "quit", "start": 0.0, "end": 0.25, "conf": 0.95},
            {"word": "motion", "start": 0.26, "end": 0.60, "conf": 0.90},
            {"word": "[unk]", "start": 0.61, "end": 1.10, "conf": 0.50},
        ],
        had_speech=True,
    )
    assert qm_unk == "quit motion"

    qm_q, _, _ = sl._evaluate_mode_candidate(
        "quit motion q",
        [
            {"word": "quit", "start": 0.0, "end": 0.25, "conf": 0.95},
            {"word": "motion", "start": 0.26, "end": 0.60, "conf": 0.90},
            {"word": "q", "start": 0.61, "end": 0.95, "conf": 0.40},
        ],
        had_speech=True,
    )
    assert qm_q == "quit motion"


def test_eye_double_blink_realistic_ear_and_timing(monkeypatch):
    import numpy as np

    class FakeFaceMesh:
        def __init__(self, *a, **kw):
            self._next_ear = 0.24

        def process(self, rgb):
            # Build minimal 478 landmarks with controllable EAR
            class LM:
                def __init__(self, x, y):
                    self.x, self.y = x, y

            lms = [LM(0.5, 0.5) for _ in range(478)]
            # Left eye corners (33, 133) span 0.08; right eye (362, 263) span 0.08
            lms[33] = LM(0.30, 0.40)
            lms[133] = LM(0.38, 0.40)
            lms[362] = LM(0.60, 0.40)
            lms[263] = LM(0.68, 0.40)
            # EAR pairs vertical offset calibrated to frame aspect (480x640)
            # With w=640, h=480: dx*w = 0.08*640 = 51.2px; dy*h = ear * 51.2
            dy = (self._next_ear * 51.2) / 480.0
            for t, b in ((160, 144), (158, 153)):
                lms[t] = LM(0.34, 0.40 - dy / 2)
                lms[b] = LM(0.34, 0.40 + dy / 2)
            for t, b in ((385, 380), (387, 373)):
                lms[t] = LM(0.64, 0.40 - dy / 2)
                lms[b] = LM(0.64, 0.40 + dy / 2)

            face = types.SimpleNamespace(landmark=lms)
            return types.SimpleNamespace(multi_face_landmarks=[face])

    fake_mp = types.ModuleType("mediapipe")
    fake_mp.solutions = types.SimpleNamespace(
        face_mesh=types.SimpleNamespace(FaceMesh=FakeFaceMesh)
    )
    monkeypatch.setitem(sys.modules, "mediapipe", fake_mp)

    clicks = []
    fake_ag = types.ModuleType("pyautogui")
    fake_ag.FAILSAFE = False
    fake_ag.PAUSE = 0.001
    fake_ag.size = lambda: (1920, 1080)
    fake_ag.moveTo = lambda *a, **kw: None
    fake_ag.click = lambda *a, **kw: clicks.append(True)
    monkeypatch.setitem(sys.modules, "pyautogui", fake_ag)

    import eyefeature
    importlib.reload(eyefeature)

    clock = [10.0]
    monkeypatch.setattr(eyefeature.time, "monotonic", lambda: clock[0])

    eye = eyefeature.EyeTrackingMouse()
    frame = np.zeros((480, 640, 3), dtype=np.uint8)

    # Sequence: open (0.24) -> blink 1 (0.17 for 0.15s) -> open 0.90s -> blink 2 (0.17 for 0.15s) -> open
    seq = [
        (10.00, 0.24),
        (10.10, 0.17),
        (10.25, 0.24),
        (11.15, 0.17),
        (11.30, 0.24),
    ]
    for ts, ear_val in seq:
        clock[0] = ts
        eye.face_mesh._next_ear = ear_val
        eye.process_frame(frame)

    assert len(clicks) == 1


def test_voice_controller_quit_recalibrate_and_cancellable_power(monkeypatch):
    _ensure_stubs(monkeypatch)
    import voice_commands
    importlib.reload(voice_commands)

    vc = voice_commands.VoiceCommandController()
    called_cmds = []
    monkeypatch.setattr(vc, "_run", lambda *a, **kw: called_cmds.append(a))

    assert vc.execute("quit motion") == "QUIT_MOTION"
    vc.dictate_mode = True
    assert vc.execute("quit motion") == "QUIT_MOTION"
    assert vc.dictate_mode is False

    assert vc.execute("recalibrate") == "RECALIBRATE"

    # Cancellable shutdown: returns immediately and cancels cleanly
    assert vc.execute("shutdown") is True
    assert vc._power_cancel_event is not None
    assert vc.execute("cancel") is True
    assert vc._power_cancel_event is None
    assert called_cmds == []

    # Cancellable restart
    assert vc.execute("restart") is True
    assert vc._power_cancel_event is not None
    assert vc.execute("cancel restart") is True
    assert vc._power_cancel_event is None
    assert called_cmds == []

    # Start dictation & close <app>
    assert vc.execute("start dictation") is True
    assert vc.dictate_mode is True
    assert vc.execute("stop dictation") is True
    assert vc.dictate_mode is False

    closed = []
    monkeypatch.setattr(vc, "_close_window", lambda app: closed.append(app))
    assert vc.execute("close notepad") is True
    assert closed == ["notepad"]

    assert vc.execute("eye mode") == "EYE"
    assert vc.execute("smile mode") == "SMILE"
    assert vc.execute("head mode") == "HEAD"
    assert vc.execute("keyboard mode") == "KEYBOARD"


def test_wake_standby_model_and_wake_match(monkeypatch):
    _ensure_stubs(monkeypatch)
    import wake_standby as ws
    importlib.reload(ws)

    p = ws.resolve_model_path("model-en-in")
    assert p.name == "model-en-in"
    p_fallback = ws.resolve_model_path("nonexistent-model")
    assert p_fallback.name in ("model", "model-en-in")

    assert ws._is_wake_match({
        "text": "start motion",
        "result": [{"word": "start", "conf": 0.9}, {"word": "motion", "conf": 0.8}],
    })
    assert ws._is_wake_match({
        "text": "start motion queue",
        "result": [
            {"word": "start", "conf": 0.9},
            {"word": "motion", "conf": 0.8},
            {"word": "queue", "conf": 0.8},
        ],
    })
    assert ws._is_wake_match({
        "text": "start motion [unk]",
        "result": [
            {"word": "start", "start": 0.0, "end": 0.25, "conf": 0.9},
            {"word": "motion", "start": 0.26, "end": 0.60, "conf": 0.85},
            {"word": "[unk]", "start": 0.61, "end": 1.10, "conf": 0.45},
        ],
    })
    assert ws._is_wake_match({
        "text": "[unk] start motion",
        "result": [
            {"word": "[unk]", "start": 0.0, "end": 0.1, "conf": 0.5},
            {"word": "start", "start": 0.11, "end": 0.4, "conf": 0.9},
            {"word": "motion", "start": 0.41, "end": 0.8, "conf": 0.85},
        ],
    })
    assert not ws._is_wake_match({
        "text": "start motion",
        "result": [{"word": "start", "conf": 0.9}, {"word": "motion", "conf": 0.2}],
    })
    assert not ws._is_wake_match({"text": "start chrome"})


def test_single_instance_mutex_across_processes(monkeypatch):
    _ensure_stubs(monkeypatch)
    import vosk_backend as vb
    importlib.reload(vb)

    assert vb.acquire_single_instance("TestUniqueLock") is True

    # A second Python process trying to acquire the same lock must get False
    code = (
        "import sys; sys.path.insert(0, '.'); "
        "import vosk_backend as vb; "
        "sys.exit(0 if not vb.acquire_single_instance('TestUniqueLock') else 1)"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
