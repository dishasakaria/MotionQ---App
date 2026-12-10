# -*- mode: python ; coding: utf-8 -*-
"""
MotionQ_Wake.spec — Standalone PyInstaller build specification for the wake
executables (MotionQ_Wake.exe and MotionQ_Wake_Debug.exe) sharing _internal/.

Builds ONLY the wake daemons so MotionQ.exe stays completely untouched.
"""

import glob
import os
import sys

from PyInstaller.utils.hooks import collect_all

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
WAKE_SCRIPT = os.path.join(ROOT, "wake_service.py")
if not os.path.isfile(WAKE_SCRIPT):
    raise FileNotFoundError(f"wake_service.py not found beside MotionQ_Wake.spec: {WAKE_SCRIPT}")

model_dir = os.path.join(ROOT, "model")
if not os.path.isdir(model_dir):
    raise FileNotFoundError(f"Required Vosk 'model' directory not found: {model_dir}")

datas = [(model_dir, "model")]
binaries = []
hiddenimports = [
    "vosk",
    "sounddevice",
    "_sounddevice",
    "_sounddevice_data",
    "_cffi_backend",
    "numpy",
    "vosk_backend",
    "motionq_config",
]

for pkg in ("numpy", "vosk"):
    d, b, h = collect_all(pkg)
    datas.extend(d)
    binaries.extend(b)
    hiddenimports.extend(h)

import _sounddevice_data
_sd_dir = os.path.dirname(_sounddevice_data.__file__)
for dll in glob.glob(os.path.join(_sd_dir, "portaudio-binaries", "*.dll")):
    binaries.append((dll, os.path.join("_sounddevice_data", "portaudio-binaries")))

datas = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in datas))
binaries = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in binaries))
hiddenimports = list(dict.fromkeys(hiddenimports))

wake_a = Analysis(
    [WAKE_SCRIPT],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["cv2", "mediapipe", "matplotlib", "scipy"],
    noarchive=False,
    optimize=0,
)

wake_pyz = PYZ(wake_a.pure)

wake_prod_exe = EXE(
    wake_pyz,
    wake_a.scripts,
    [],
    exclude_binaries=True,
    name="MotionQ_Wake",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # Silent tray wake service for end users.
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
    wake_prod_exe,
    wake_debug_exe,
    wake_a.binaries,
    wake_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MotionQ_Wake_Bundle",
)
