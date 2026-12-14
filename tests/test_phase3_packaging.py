import importlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _ensure_stubs(monkeypatch):
    for mod_name in ("pyaudio", "pyautogui", "pyttsx3", "pynput", "pygetwindow"):
        if mod_name not in sys.modules:
            monkeypatch.setitem(sys.modules, mod_name, types.ModuleType(mod_name))

    if "pytesseract" not in sys.modules:
        fake_pt = types.ModuleType("pytesseract")
        fake_pt.pytesseract = types.SimpleNamespace(tesseract_cmd="tesseract")
        monkeypatch.setitem(sys.modules, "pytesseract", fake_pt)
    if "PIL" not in sys.modules:
        fake_pil = types.ModuleType("PIL")
        fake_pil.Image = object()
        monkeypatch.setitem(sys.modules, "PIL", fake_pil)


def test_tesseract_bundled_path_resolution(tmp_path, monkeypatch):
    _ensure_stubs(monkeypatch)
    app_dir = tmp_path / "MotionQInstall"
    mq_dir = app_dir / "MotionQ"
    tess_dir = app_dir / "Tesseract-OCR"
    tessdata_dir = tess_dir / "tessdata"
    mq_dir.mkdir(parents=True)
    tessdata_dir.mkdir(parents=True)
    fake_exe = mq_dir / "MotionQ.exe"
    fake_tess = tess_dir / "tesseract.exe"
    fake_exe.write_bytes(b"")
    fake_tess.write_bytes(b"")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)

    import voice_commands
    importlib.reload(voice_commands)

    found = voice_commands._find_bundled_tesseract()
    assert found == str(fake_tess)
    assert sys.modules["pytesseract"].pytesseract.tesseract_cmd == str(fake_tess)


def test_local_calibration_untouched_and_spec_ships_empty_json():
    local_cal = json.loads((ROOT / "calibration_data.json").read_text(encoding="utf-8"))
    assert "smile" in local_cal and "head" in local_cal

    spec_text = (ROOT / "MotionQ.spec").read_text(encoding="utf-8")
    assert '"{}\\n"' in spec_text or '"{}"' in spec_text
    assert 'for filename in ("calibration_data.json"' not in spec_text


def test_iss_and_spec_paths_match(monkeypatch):
    iss_text = (ROOT / "MotionQ.iss").read_text(encoding="utf-8")
    mq_spec = (ROOT / "MotionQ.spec").read_text(encoding="utf-8")
    ws_spec = (ROOT / "wake_standby.spec").read_text(encoding="utf-8")

    assert 'Source: "dist\\MotionQ\\*"; DestDir: "{app}\\MotionQ"' in iss_text
    assert 'Source: "dist\\wake_standby\\*"; DestDir: "{app}\\Standby"' in iss_text
    assert 'Source: "Tesseract-OCR\\*"; DestDir: "{app}\\Tesseract-OCR"' in iss_text
    assert 'Filename: "{app}\\Standby\\wake_standby.exe"' in iss_text
    assert 'name="MotionQ"' in mq_spec
    assert 'name="wake_standby"' in ws_spec

    # Verify wake_standby.app_command() matches {app}\Standby\wake_standby.exe -> {app}\MotionQ\MotionQ.exe
    if "vosk" not in sys.modules:
        fake_vosk = types.ModuleType("vosk")
        fake_vosk.Model = object
        fake_vosk.KaldiRecognizer = object
        monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    import wake_standby as ws
    monkeypatch.setattr(ws, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", r"C:\Users\Test\AppData\Local\MotionQ\Standby\wake_standby.exe")
    cmd, cwd = ws.app_command()
    assert cmd == [r"C:\Users\Test\AppData\Local\MotionQ\MotionQ\MotionQ.exe"]
    assert str(cwd) == r"C:\Users\Test\AppData\Local\MotionQ\MotionQ"


def test_mediapipe_pins_and_spec_guard(monkeypatch):
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    env = (ROOT / "environment.yml").read_text(encoding="utf-8")
    spec = (ROOT / "MotionQ.spec").read_text(encoding="utf-8")

    assert "mediapipe==0.10.21" in req
    assert "numpy>=1.24.0,<2.0.0" in req
    assert "protobuf>=4.25.3,<5.0.0" in req
    assert "opencv-python>=4.8.0,<4.12.0" in req

    assert "mediapipe==0.10.21" in env
    assert "numpy==1.26.4" in env
    assert "protobuf==4.25.9" in env
    assert "opencv-python==4.11.0.86" in env

    # Execute _verify_mediapipe_solutions() logic extracted from MotionQ.spec
    m = re.search(
        r"(def _verify_mediapipe_solutions\(\):.*?)(?=\n\n# Verify and collect)",
        spec,
        flags=re.DOTALL,
    )
    assert m, "_verify_mediapipe_solutions not found in MotionQ.spec"
    ns = {"sys": sys}
    exec(m.group(1), ns)
    verify_fn = ns["_verify_mediapipe_solutions"]

    # Valid 0.10.21 with solutions.face_mesh passes
    good_mp = types.ModuleType("mediapipe")
    good_mp.__version__ = "0.10.21"
    good_mp.solutions = types.SimpleNamespace(face_mesh=object())
    monkeypatch.setitem(sys.modules, "mediapipe", good_mp)
    verify_fn()

    # Broken 0.10.35 without solutions raises RuntimeError
    bad_mp = types.ModuleType("mediapipe")
    bad_mp.__version__ = "0.10.35"
    monkeypatch.setitem(sys.modules, "mediapipe", bad_mp)
    with pytest.raises(RuntimeError, match="Incompatible mediapipe version"):
        verify_fn()

