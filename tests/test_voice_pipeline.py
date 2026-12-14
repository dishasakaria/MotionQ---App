import io
import os
import sys
import types
import wave
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cloud_stt


def test_get_api_key_env_and_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "  env-secret-123  ")
    assert cloud_stt.get_api_key() == "env-secret-123"

    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert cloud_stt.get_api_key() is None

    key_dir = tmp_path / ".motionq"
    key_dir.mkdir()
    (key_dir / "sarvam_key.txt").write_text("file-secret-456\n", encoding="utf-8")
    assert cloud_stt.get_api_key() == "file-secret-456"


def test_transcribe_sarvam_request_and_30s_limit(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"transcript": "Chrome kholo"}

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["data"] = data
        captured["timeout"] = timeout
        wav_bytes = files["file"][1]
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            captured["nframes"] = wf.getnframes()
            captured["rate"] = wf.getframerate()
        return FakeResp()

    monkeypatch.setattr(cloud_stt.requests, "post", fake_post)

    # 35 seconds of audio must be truncated to 30s
    chunks = [np.zeros(16000, dtype=np.float32) for _ in range(35)]
    out = cloud_stt.transcribe(chunks, rate=16000)
    assert out == "Chrome kholo"
    assert captured["url"] == "https://api.sarvam.ai/speech-to-text"
    assert captured["headers"] == {"api-subscription-key": "test-key"}
    assert captured["data"]["model"] == "saaras:v4"
    assert captured["data"]["mode"] == "translit"
    assert captured["rate"] == 16000
    assert captured["nframes"] == 30 * 16000


def test_transcribe_fallback_on_error_or_missing_key(monkeypatch, tmp_path):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert cloud_stt.transcribe([np.ones(400, dtype=np.float32)]) is None

    monkeypatch.setenv("SARVAM_API_KEY", "test-key")

    def failing_post(*args, **kwargs):
        raise cloud_stt.requests.Timeout("timed out")

    monkeypatch.setattr(cloud_stt.requests, "post", failing_post)
    assert cloud_stt.transcribe([np.ones(400, dtype=np.float32)]) is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Chrome kholo", "open chrome"),
        ("Notepad khol do!", "open notepad"),
        ("kholo calculator", "open calculator"),
        ("band karo", "close window"),
        ("tab band karo", "close tab"),
        ("python tutorials search karo", "search python tutorials"),
        ("Surch Lala Lajpat Rai College.", "search lala lajpat rai college"),
        ("Google search Lala Lajpat Rai College.", "search lala lajpat rai college"),
        ("eye", "eye mode"),
        ("Switch to I.", "eye mode"),
        ("head", "head mode"),
        ("smile", "smile mode"),
        ("YouTube pe lofi music chalao", "youtube lofi music"),
        ("neeche scroll karo", "scroll down"),
        ("upar jao", "scroll up"),
        ("click karo", "click"),
        ("right click karo", "right click"),
        ("search bar pe click karo", "click on search bar"),
        ("likho hello world", "type hello world"),
        ("peeche jao", "go back"),
        ("awaaz badhao", "volume up"),
        ("awaaz kam karo", "volume down"),
        ("awaaz band karo", "mute"),
        ("naya tab kholo", "new tab"),
        ("agla tab", "next tab"),
        ("pichla tab", "previous tab"),
        ("tab 3 pe jao", "go to tab 3"),
        ("dictation shuru karo", "dictate"),
        ("Start dictation.", "dictate"),
        ("dictation band karo", "stop dictation"),
        ("Close Notepad.", "close notepad"),
        ("Notepad band karo", "close notepad"),
        ("voice band karo", "stop voice"),
        ("quit motion", "quit motion"),
        ("Quit motion kyon?", "quit motion"),
        ("motion band karo", "quit motion"),
    ],
)
def test_to_command_hinglish(raw, expected):
    assert cloud_stt.to_command(raw) == expected


def _import_vosk_backend_with_stub(monkeypatch):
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
            return '{"text": "scroll down"}'

        def Reset(self):
            pass

        def SetWords(self, val):
            pass

        def SetGrammar(self, g):
            pass

    if "vosk" not in sys.modules:
        fake_vosk = types.ModuleType("vosk")
        fake_vosk.Model = FakeModel
        fake_vosk.KaldiRecognizer = FakeKaldiRecognizer
        monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    import importlib
    import vosk_backend
    vb = importlib.reload(vosk_backend)
    monkeypatch.setattr(vb, "Model", FakeModel, raising=False)
    monkeypatch.setattr(vb, "KaldiRecognizer", FakeKaldiRecognizer, raising=False)
    return vb


def test_smart_listener_sarvam_command_and_dictation_and_fallback(monkeypatch):
    vb = _import_vosk_backend_with_stub(monkeypatch)
    monkeypatch.setattr(vb, "validate_vosk_model", lambda p: (True, ""))
    monkeypatch.setattr(vb, "get_cached_vosk_model", lambda name, allow_download=False: object())

    dictating_flag = [False]
    listener = vb.SmartListener(
        cooldown=0.0,
        free_text_settle_sec=0.0,
        is_dictating_fn=lambda: dictating_flag[0],
        diagnostics=False,
    )
    assert listener.ready

    # Silence timeout should be larger in dictation mode
    assert listener._dictate_silence_timeout > listener._silence_timeout

    chunk1 = np.full(400, 0.1, dtype=np.float32)
    chunk2 = np.full(400, 0.2, dtype=np.float32)
    events = [
        ("AUDIO", chunk1, 1.0, 1.0, 1.01),
        ("AUDIO", chunk2, 1.02, 1.02, 1.03),
        ("END", 1.05, 1.05, 1.05, 1.06),
        # Second utterance: Sarvam fails -> Vosk fallback
        ("AUDIO", chunk1, 2.0, 2.0, 2.01),
        ("END", 2.05, 2.05, 2.05, 2.06),
        # Third utterance: Dictation mode verbatim
        ("AUDIO", chunk1, 3.0, 3.0, 3.01),
        ("END", 3.05, 3.05, 3.05, 3.06),
        # Fourth utterance: Hinglish stop dictation
        ("AUDIO", chunk1, 4.0, 4.0, 4.01),
        ("END", 4.05, 4.05, 4.05, 4.06),
    ]

    def fake_iter(stop_event=None, emit_idle=False):
        for ev in events:
            yield ev

    monkeypatch.setattr(listener, "_iter_audio_events", fake_iter)
    monkeypatch.setattr(listener, "_finalize_utterance", lambda: ("scroll down", []))

    sarvam_calls = []
    responses = iter(["Chrome kholo", None, "Mera naam Rahul hai.", "dictation band karo"])

    def fake_transcribe(chunks, rate=16000):
        sarvam_calls.append(len(chunks))
        return next(responses)

    monkeypatch.setattr(cloud_stt, "transcribe", fake_transcribe)

    gen = listener.listen(calibrate_first=False)
    out1 = next(gen)
    assert out1 == "open chrome"
    assert listener.last_engine == "Sarvam"

    out2 = next(gen)
    assert out2 == "scroll down"
    assert listener.last_engine == "Vosk"

    dictating_flag[0] = True
    out3 = next(gen)
    assert out3 == "Mera naam Rahul hai."

    out4 = next(gen)
    assert out4 == "stop dictation"

    # Utterance 1 had 2 chunks, utterances 2-4 had 1 chunk each
    assert sarvam_calls == [2, 1, 1, 1]


def test_smart_listener_ignores_tv_filler_during_settling(monkeypatch):
    vb = _import_vosk_backend_with_stub(monkeypatch)
    monkeypatch.setattr(vb, "validate_vosk_model", lambda p: (True, ""))
    monkeypatch.setattr(vb, "get_cached_vosk_model", lambda name, allow_download=False: object())

    listener = vb.SmartListener(
        cooldown=0.0,
        free_text_settle_sec=0.20,
        diagnostics=False,
    )
    chunk = np.full(400, 0.1, dtype=np.float32)
    clock = [100.0]
    monkeypatch.setattr(vb.time, "perf_counter", lambda: clock[0])

    def fake_events(stop_event=None, emit_idle=False):
        yield ("AUDIO", chunk, 1.0, 1.0, 1.01)
        yield ("END", 1.05, 1.05, 1.05, 1.06)
        clock[0] = 100.05
        yield ("AUDIO", chunk, 1.15, 1.15, 1.16)
        yield ("END", 1.20, 1.20, 1.20, 1.21)
        clock[0] = 100.50
        yield ("IDLE", None, 2.0, 2.0, 2.0)

    monkeypatch.setattr(listener, "_iter_audio_events", fake_events)
    responses = iter(["Search engineering colleges.", "Haan."])
    monkeypatch.setattr(cloud_stt, "transcribe", lambda chunks, rate=16000: next(responses))

    gen = listener.listen(calibrate_first=False)
    out = next(gen)
    assert out == "search engineering colleges"


def test_voice_controller_dictation_spacing(monkeypatch):
    # Ensure voice_commands imports cleanly even without pyaudio/vosk/pyautogui installed
    for mod_name in ("pyaudio", "pyautogui", "pyttsx3", "pynput", "pygetwindow"):
        if mod_name not in sys.modules:
            fake = types.ModuleType(mod_name)
            if mod_name == "pynput":
                fake.mouse = types.SimpleNamespace(Listener=MagicMock())
                fake.keyboard = types.SimpleNamespace(
                    Key=MagicMock(), Controller=MagicMock(), Listener=MagicMock()
                )
            monkeypatch.setitem(sys.modules, mod_name, fake)

    import importlib
    import voice_commands
    importlib.reload(voice_commands)

    typed = []
    vc = voice_commands.VoiceCommandController()
    vc._kb_ctrl = types.SimpleNamespace(type=lambda s: typed.append(s))
    vc.dictate_mode = True

    assert vc.execute("Mera naam Rahul hai.") is True
    assert vc.execute("Main theek hoon.") is True
    assert typed == ["Mera naam Rahul hai.", " Main theek hoon."]
    assert vc.execute("dictation band karo") is True
    assert vc.dictate_mode is False
    vc.dictate_mode = True
    assert vc.execute("stop dictation") is True
    assert vc.dictate_mode is False
