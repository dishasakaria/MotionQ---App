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

for filename in ("calibration_data.json", "calibration_data", ".env.example"):
    source = os.path.join(ROOT, filename)
    if os.path.isfile(source):
        datas.append((source, "."))

binaries = []
hiddenimports = [
    # Core CV / array / GUI dependencies.
    "cv2",
    "numpy",
    "mediapipe",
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
    "vosk",
    "speech_recognition",
    "pyttsx3",
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    "comtypes",
    "comtypes.client",
    "comtypes.gen.SpeechLib",
    "comtypes.gen.UIAutomationClient",
    "requests",
    "wave",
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
    "voice_captions",
    "cloud_stt",
    "motionq_config",
    "windows_automation",
    "wispr_voice",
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
)
for module_name, pip_name in required_packages:
    package_datas, package_binaries, package_hidden = _collect_verified_package(
        module_name, pip_name=pip_name, required=True
    )
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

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

WAKE_SCRIPT = os.path.join(ROOT, "wake_service.py")
if os.path.isfile(WAKE_SCRIPT):
    wake_hidden = [
        "vosk",
        "sounddevice",
        "_sounddevice",
        "_sounddevice_data",
        "_cffi_backend",
        "numpy",
        "vosk_backend",
        "motionq_config",
    ]
    wake_a = Analysis(
        [WAKE_SCRIPT],
        pathex=[ROOT],
        binaries=binaries,
        datas=[],
        hiddenimports=wake_hidden,
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=["cv2", "mediapipe", "matplotlib", "scipy"],
        noarchive=False,
        optimize=0,
    )
    wake_pyz = PYZ(wake_a.pure)
    wake_exe = EXE(
        wake_pyz,
        wake_a.scripts,
        [],
        exclude_binaries=True,
        name="MotionQ_Wake",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,  # Runs silently on Windows startup with system tray icon.
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    wake_debug_exe = EXE(
        wake_pyz,
        wake_a.scripts,
        [],
        exclude_binaries=True,
        name="MotionQ_Wake_Debug",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,   # Console-visible diagnostic wake build.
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
        wake_exe,
        wake_debug_exe,
        wake_a.binaries,
        wake_a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="MotionQ",
    )
else:
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="MotionQ",
    )
