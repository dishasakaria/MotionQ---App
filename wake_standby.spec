# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for MotionQ Standby Listener (wake_standby.exe).

Build with:
  python -m PyInstaller --clean --noconfirm wake_standby.spec
Output:
  dist/wake_standby/wake_standby.exe (matches MotionQ.iss Source: "dist\\wake_standby\\*")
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
ENTRY_SCRIPT = os.path.join(ROOT, "wake_standby.py")

if not os.path.isfile(ENTRY_SCRIPT):
    raise FileNotFoundError("wake_standby.py was not found beside wake_standby.spec.")

datas = []
for folder in ("model", "model-en-in"):
    source = os.path.join(ROOT, folder)
    if os.path.isdir(source):
        datas.append((source, folder))

if not datas:
    raise FileNotFoundError("At least one Vosk model folder ('model' or 'model-en-in') is required.")

binaries = []
hiddenimports = [
    "vosk",
    "sounddevice",
    "_sounddevice",
    "_sounddevice_data",
    "_cffi_backend",
]

for mod in ("vosk", "sounddevice"):
    d, b, h = collect_all(mod)
    datas += d
    binaries += b
    hiddenimports += h

import _sounddevice_data
_sd_dir = next(iter(_sounddevice_data.__path__))
_pa_dir = os.path.join(_sd_dir, "portaudio-binaries")
for dll_path in glob.glob(os.path.join(_pa_dir, "*.dll")):
    binaries.append((dll_path, "_sounddevice_data/portaudio-binaries"))

datas = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in datas))
binaries = list(dict.fromkeys((os.path.abspath(src), dest) for src, dest in binaries))
hiddenimports = list(dict.fromkeys(hiddenimports))

a = Analysis(
    [ENTRY_SCRIPT],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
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
    name="wake_standby",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="wake_standby",
)
