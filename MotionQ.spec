# -*- mode: python ; coding: utf-8 -*-
"""
MotionQ PyInstaller build specification.

IMPORTANT:
- Place this file in the top-level MotionQ---App folder, beside mainController.py.
- Build with: python -m PyInstaller --clean --noconfirm MotionQ.spec
- This creates an onedir build at dist/MotionQ/MotionQ.exe.
"""

import glob
import importlib
import importlib.util
import os
import sys

from PyInstaller.utils.hooks import collect_all

# Ensure the active build Python's own DLL/Library directories take precedence
# over any unrelated Anaconda/Python installation on PATH (e.g. base conda).
_env_dll_dirs = [
    sys.prefix,
    os.path.join(sys.prefix, "Library", "mingw-w64", "bin"),
    os.path.join(sys.prefix, "Library", "usr", "bin"),
    os.path.join(sys.prefix, "Library", "bin"),
    os.path.join(sys.prefix, "Scripts"),
    os.path.join(sys.prefix, "DLLs"),
]
_existing_env_dirs = [d for d in _env_dll_dirs if os.path.isdir(d)]
if _existing_env_dirs:
    os.environ["PATH"] = os.pathsep.join(_existing_env_dirs) + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        for _d in _existing_env_dirs:
            try:
                os.add_dll_directory(_d)
            except OSError:
                pass

ROOT = os.path.abspath(SPECPATH)
ENTRY_SCRIPT = os.path.join(ROOT, "mainController.py")

if not os.path.isfile(ENTRY_SCRIPT):
    raise FileNotFoundError(
        "mainController.py was not found beside MotionQ.spec. "
        "Put MotionQ.spec in the top-level MotionQ---App folder."
    )

# ---------------------------------------------------------------------------
# Runtime data required by the existing controller and Vosk recognizers.
# The destinations are relative to PyInstaller's application data directory.
# ---------------------------------------------------------------------------
datas = []
for folder in ("model", "model-en-in"):
    source = os.path.join(ROOT, folder)
    if not os.path.isdir(source):
        raise FileNotFoundError(
            f"Required Vosk model folder is missing: {source}"
        )
    for rel in (os.path.join("am", "final.mdl"), os.path.join("conf", "model.conf")):
        if not os.path.isfile(os.path.join(source, rel)):
            raise FileNotFoundError(
                f"Required Vosk model file '{rel}' is missing in: {source}"
            )
    graph_dir = os.path.join(source, "graph")
    if not os.path.isdir(graph_dir) or not os.listdir(graph_dir):
        raise FileNotFoundError(
            f"Required Vosk model 'graph/' directory is missing or empty in: {source}"
        )
    datas.append((source, folder))

# Keep optional project resources when they exist in the top-level project.
# These are not taken from the nested "final features" folder.
for folder in ("voice", "actions"):
    source = os.path.join(ROOT, folder)
    if os.path.isdir(source):
        datas.append((source, folder))

# Note: local calibration_data.json is intentionally NOT bundled here so end users
# calibrate their own face; an empty '{}' calibration_data.json is generated below
# in _build_work_dir without modifying the developer's local calibration file.

binaries = []
hiddenimports = [
    # Core CV / array / GUI dependencies.
    "cv2",
    "numpy",
    "mediapipe",
    "mediapipe.solutions",
    "mediapipe.solutions.face_mesh",
    "pyautogui",
    "pyscreeze",
    "pymsgbox",
    "pytweening",
    "pyrect",
    "mouseinfo",
    "pyperclip",
    # Loaded by the top-level mode listener / advanced voice listener.
    "pyaudio",
    "pyaudio._portaudio",
    "sounddevice",
    "_sounddevice",
    "_sounddevice_data",
    "_cffi_backend",
    # Used directly or dynamically by the application.
    "cloud_stt",
    "requests",
    "certifi",
    "vosk",
    "speech_recognition",
    "pyttsx3",
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    "comtypes",
    "comtypes.client",
    "comtypes.gen.SpeechLib",
    "pythoncom",
    "pywintypes",
    "tkinter",
    "pynput",
    "pynput.keyboard",
    "pynput.mouse",
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "pynput._util.win32",
    "pygetwindow",
    "pytesseract",
    "PIL",
    "PIL.Image",
]


def _collect_verified_package(module_name, pip_name=None, required=True):
    """Verify that module_name exists and imports in the build interpreter before collecting."""
    install_name = pip_name or module_name
    if importlib.util.find_spec(module_name) is None:
        msg = (
            f"Missing {'required' if required else 'optional'} package '{module_name}' "
            f"(pip package: '{install_name}') in build Python '{sys.executable}'. "
            f"Install with: \"{sys.executable}\" -m pip install {install_name}"
        )
        if required:
            raise RuntimeError(msg)
        print(f"[MotionQ build] Optional package skipped: {msg}")
        return [], [], []

    try:
        importlib.import_module(module_name)
    except Exception as exc:
        msg = (
            f"Package '{module_name}' is installed in '{sys.executable}' "
            f"but failed to import: {exc}"
        )
        if required:
            raise RuntimeError(msg) from exc
        print(f"[MotionQ build] Optional package failed to import: {msg}")
        return [], [], []

    return collect_all(module_name)


def _verify_mediapipe_solutions():
    """Ensure build uses MediaPipe <= 0.10.21 with legacy mp.solutions.face_mesh API."""
    import mediapipe as _mp

    ver_str = getattr(_mp, "__version__", "")
    parts = []
    for token in ver_str.split(".")[:3]:
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    ver_tuple = tuple(parts)

    has_face_mesh = hasattr(_mp, "solutions") and hasattr(_mp.solutions, "face_mesh")
    if not has_face_mesh or ver_tuple > (0, 10, 21):
        raise RuntimeError(
            f"Incompatible mediapipe version '{ver_str}' in build Python '{sys.executable}'. "
            "MotionQ requires mediapipe<=0.10.21 with mediapipe.solutions.face_mesh "
            "(removed in 0.10.30+). Install compatible pins with:\n"
            f"  \"{sys.executable}\" -m pip install -r requirements.txt"
        )
    print(f"[MotionQ build] Verified mediapipe=={ver_str} (solutions.face_mesh present)")


# Verify and collect package data, DLLs, and hidden submodules.
# Note: PyInstaller's collect_all() returns empty tuples without raising when a
# package is absent, so we explicitly verify importability above.
required_packages = (
    ("cv2", "opencv-python"),
    ("numpy", "numpy"),
    ("mediapipe", "mediapipe"),
    ("vosk", "vosk"),
    ("pyaudio", "PyAudio"),
    ("sounddevice", "sounddevice"),
    ("pyautogui", "PyAutoGUI"),
    ("speech_recognition", "SpeechRecognition"),
    ("pyttsx3", "pyttsx3"),
    ("pynput", "pynput"),
    ("pygetwindow", "PyGetWindow"),
    ("pytesseract", "pytesseract"),
    ("PIL", "Pillow"),
    ("requests", "requests"),
    ("certifi", "certifi"),
)
for module_name, pip_name in required_packages:
    package_datas, package_binaries, package_hidden = _collect_verified_package(
        module_name, pip_name=pip_name, required=True
    )
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

_verify_mediapipe_solutions()

optional_packages = (
    ("soundfile", "soundfile"),
)
for module_name, pip_name in optional_packages:
    package_datas, package_binaries, package_hidden = _collect_verified_package(
        module_name, pip_name=pip_name, required=False
    )
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

_verify_mediapipe_solutions()

# sounddevice is a single Python module. Its Windows PortAudio DLLs live in
# the separate _sounddevice_data package, so add them explicitly. The target
# folder must remain _sounddevice_data/portaudio-binaries for sounddevice's
# resource lookup to find the library at runtime.
try:
    import sounddevice  # noqa: F401
    import _sounddevice_data
    sounddevice_data_dir = next(iter(_sounddevice_data.__path__))
    portaudio_dir = os.path.join(sounddevice_data_dir, "portaudio-binaries")
    portaudio_dlls = glob.glob(os.path.join(portaudio_dir, "*.dll"))

    if not portaudio_dlls:
        raise FileNotFoundError(
            f"No PortAudio DLLs found in {portaudio_dir}"
        )

    for dll_path in portaudio_dlls:
        binaries.append((dll_path, "_sounddevice_data/portaudio-binaries"))

except Exception as exc:
    raise RuntimeError(
        "The voice feature requires python-sounddevice and its bundled "
        "PortAudio DLLs. In the same Python environment used to build MotionQ, "
        "run: python -m pip install --upgrade sounddevice"
    ) from exc

# Remove duplicate entries while preserving order. This avoids PyInstaller
# warnings when a package hook and the explicit voice DLL collection overlap.
datas = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in datas))
binaries = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in binaries))
hiddenimports = list(dict.fromkeys(hiddenimports))

# Generate a frozen-only runtime hook in the build workpath so relative
# CalibrationManager("calibration_data.json") paths resolve relative to the
# packaged executable / _MEIPASS directory regardless of shortcut working dir.
try:
    from PyInstaller.config import CONF
    _build_work_dir = os.path.abspath(CONF.get("workpath") or os.path.join(ROOT, "build"))
except Exception:
    _build_work_dir = os.path.join(ROOT, "build")

os.makedirs(_build_work_dir, exist_ok=True)
_empty_cal_path = os.path.join(_build_work_dir, "calibration_data.json")
with open(_empty_cal_path, "w", encoding="utf-8") as _cal_f:
    _cal_f.write("{}\n")
datas.append((os.path.abspath(_empty_cal_path), "."))

_cal_rthook_path = os.path.join(_build_work_dir, "rthook_motionq_paths.py")
with open(_cal_rthook_path, "w", encoding="utf-8") as _rh_f:
    _rh_f.write(
        "import os\n"
        "import shutil\n"
        "import sys\n\n"
        "if getattr(sys, 'frozen', False):\n"
        "    import calibration_manager as _cm\n\n"
        "    _exe_dir = os.path.dirname(os.path.abspath(sys.executable))\n"
        "    _bundle_dir = getattr(sys, '_MEIPASS', _exe_dir)\n"
        "    _orig_cal_init = _cm.CalibrationManager.__init__\n\n"
        "    def _frozen_cal_init(self, filepath='calibration_data.json'):\n"
        "        if not os.path.isabs(filepath):\n"
        "            _exe_path = os.path.join(_exe_dir, filepath)\n"
        "            _bundle_path = os.path.join(_bundle_dir, filepath)\n"
        "            if not os.path.exists(_exe_path) and os.path.isfile(_bundle_path):\n"
        "                try:\n"
        "                    shutil.copy2(_bundle_path, _exe_path)\n"
        "                except OSError:\n"
        "                    pass\n"
        "            filepath = _exe_path if os.path.exists(_exe_path) else (\n"
        "                _bundle_path if os.path.isfile(_bundle_path) else _exe_path\n"
        "            )\n"
        "        _orig_cal_init(self, filepath=filepath)\n\n"
        "    _cm.CalibrationManager.__init__ = _frozen_cal_init\n"
    )

a = Analysis(
    [ENTRY_SCRIPT],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[_cal_rthook_path],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MotionQ",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # Keep the console visible while diagnosing voice errors.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MotionQ",
)
