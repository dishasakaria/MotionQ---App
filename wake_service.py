"""
wake_service.py — Always-On Windows Boot Wake Daemon for MotionQ.

Runs silently in standby (no webcam, zero cloud API usage) using MotionQ's
offline StrictListener ('model/'):
  - Shows a Windows system tray icon + startup notification balloon.
  - Logs detailed initialization, audio device, tray, and wake recognition
    diagnostics (without recording audio or leaking API keys) to:
      %LOCALAPPDATA%\\MotionQ\\logs\\wake.log
  - Say "start motionq" -> cleanly closes wake mic stream and launches MotionQ.exe.
  - Say "stop motionq" inside MotionQ -> MotionQ.exe exits and wake_service
    resumes offline standby.

CLI utilities:
  --install-startup    Install Windows Startup shortcut (%APPDATA%\\...\\Startup\\MotionQ Wake.lnk)
  --uninstall-startup  Remove Windows Startup shortcut
  --status             Show startup status and resolved target
  --from-source        Launch mainController.py via current Python instead of EXE
  --no-tray            Disable native Windows system tray icon (for headless/CI tests)
  --no-toast           Disable startup Windows balloon notification
  --once               Run at most one wake/launch cycle and exit cleanly
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
from ctypes import wintypes
import io
import os
import subprocess
import sys
import threading
import time
import traceback

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from motionq_config import load_motionq_env
from vosk_backend import (
    SD_AVAILABLE,
    StrictListener,
    VOSK_AVAILABLE,
    resolve_resource_path,
    validate_vosk_model,
)

load_motionq_env()

WAKE_PHRASES = {
    "start motion q": "START_MOTIONQ",
    "start motion cue": "START_MOTIONQ",
    "start motion": "START_MOTIONQ",
    "wake motion q": "START_MOTIONQ",
    "wake motion cue": "START_MOTIONQ",
    "wake motion": "START_MOTIONQ",
}
WAKE_CONFIDENCE_THRESHOLD = 0.48
WAKE_PHRASE_THRESHOLDS = {phrase: WAKE_CONFIDENCE_THRESHOLD for phrase in WAKE_PHRASES}

STARTUP_SHORTCUT_NAME = "MotionQ Wake.lnk"
_SINGLE_INSTANCE_MUTEX = "Local\\MotionQWakeServiceMutex"
_BASE_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "MotionQ",
)
_LOG_DIR = os.path.join(_BASE_APPDATA_DIR, "logs")
_LOG_FILE = os.path.join(_LOG_DIR, "wake.log")
_LOG_LOCK = threading.Lock()


class _LogStreamTee(io.TextIOBase):
    """Mirror stdout/stderr into %LOCALAPPDATA%\\MotionQ\\logs\\wake.log safely even when console=False."""

    def __init__(self, orig_stream, prefix: str = ""):
        self._orig = orig_stream
        self._prefix = prefix
        self._buf = ""

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        if not s:
            return 0
        if self._orig is not None:
            try:
                self._orig.write(s)
            except Exception:
                pass
        with _LOG_LOCK:
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                _write_log_line(f"{self._prefix}{line}")
        return len(s)

    def flush(self) -> None:
        if self._orig is not None:
            try:
                self._orig.flush()
            except Exception:
                pass
        with _LOG_LOCK:
            if self._buf:
                _write_log_line(f"{self._prefix}{self._buf}")
                self._buf = ""


def _write_log_line(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        os.makedirs(_LOG_DIR, exist_ok=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _log(msg: str) -> None:
    if sys.stdout is not None and not isinstance(sys.stdout, _LogStreamTee):
        try:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)
        except Exception:
            pass
        _write_log_line(msg)
    elif sys.stdout is not None:
        try:
            print(msg, flush=True)
        except Exception:
            _write_log_line(msg)
    else:
        _write_log_line(msg)


def _install_logging_streams() -> None:
    if not isinstance(sys.stdout, _LogStreamTee):
        sys.stdout = _LogStreamTee(sys.stdout, prefix="")
    if not isinstance(sys.stderr, _LogStreamTee):
        sys.stderr = _LogStreamTee(sys.stderr, prefix="[STDERR] ")

    def _sys_excepthook(exc_type, exc_val, exc_tb):
        formatted = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        _log(f"UNHANDLED EXCEPTION:\n{formatted.rstrip()}")

    def _thread_excepthook(args):
        formatted = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        tname = args.thread.name if args.thread else "unknown"
        _log(f"THREAD EXCEPTION ({tname}):\n{formatted.rstrip()}")

    sys.excepthook = _sys_excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_excepthook


def resolve_motionq_executable(prefer_source: bool = False) -> tuple[list[str], str]:
    """
    Resolve launch command & working directory for MotionQ.
    Prefers packaged MotionQ.exe beside this executable (frozen) or in dist_release/MotionQ/.
    """
    env_override = os.environ.get("MOTIONQ_STARTUP_EXE", "").strip()
    if env_override and os.path.isfile(env_override) and not prefer_source:
        return [env_override], os.path.dirname(os.path.abspath(env_override))

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        packaged_exe = os.path.join(exe_dir, "MotionQ.exe")
        if os.path.isfile(packaged_exe):
            return [packaged_exe], exe_dir
        project_root = os.path.abspath(os.path.join(exe_dir, "..", ".."))
        for candidate_rel in (
            os.path.join("dist_acceptance", "MotionQ", "MotionQ.exe"),
            os.path.join("dist_release", "MotionQ", "MotionQ.exe"),
        ):
            cand = os.path.join(project_root, candidate_rel)
            if os.path.isfile(cand):
                return [cand], os.path.dirname(cand)

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    if not prefer_source:
        release_exe = os.path.join(repo_dir, "dist_release", "MotionQ", "MotionQ.exe")
        if os.path.isfile(release_exe):
            return [release_exe], os.path.dirname(release_exe)
        dist_exe = os.path.join(repo_dir, "dist", "MotionQ", "MotionQ.exe")
        if os.path.isfile(dist_exe):
            return [dist_exe], os.path.dirname(dist_exe)

    main_py = os.path.join(repo_dir, "mainController.py")
    py_exe = sys.executable
    if os.path.basename(py_exe).lower() == "pythonw.exe":
        cand_py = os.path.join(os.path.dirname(os.path.abspath(py_exe)), "python.exe")
        if os.path.isfile(cand_py):
            py_exe = cand_py
    return [py_exe, main_py], repo_dir


def resolve_wake_executable() -> tuple[str, str, str]:
    """Return (target_exe, arguments, working_dir) for Windows Startup shortcut."""
    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        return exe_path, "", os.path.dirname(exe_path)

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    release_wake = os.path.join(repo_dir, "dist_release", "MotionQ", "MotionQ_Wake.exe")
    if os.path.isfile(release_wake):
        return release_wake, "", os.path.dirname(release_wake)

    py_dir = os.path.dirname(os.path.abspath(sys.executable))
    pythonw = os.path.join(py_dir, "pythonw.exe")
    launcher = pythonw if os.path.isfile(pythonw) else sys.executable
    script = os.path.abspath(__file__)
    return launcher, f'"{script}"', repo_dir


def _startup_shortcut_path() -> str:
    startup_dir = os.path.join(
        os.environ.get("APPDATA", ""),
        r"Microsoft\Windows\Start Menu\Programs\Startup",
    )
    return os.path.join(startup_dir, STARTUP_SHORTCUT_NAME)


def install_startup_shortcut() -> str:
    """Create Windows Startup folder shortcut for automatic boot launch."""
    shortcut = _startup_shortcut_path()
    os.makedirs(os.path.dirname(shortcut), exist_ok=True)
    target, args, workdir = resolve_wake_executable()

    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{shortcut.replace(chr(39), chr(39)*2)}'); "
        f"$sc.TargetPath = '{target.replace(chr(39), chr(39)*2)}'; "
        f"$sc.Arguments = '{args.replace(chr(39), chr(39)*2)}'; "
        f"$sc.WorkingDirectory = '{workdir.replace(chr(39), chr(39)*2)}'; "
        "$sc.Description = 'MotionQ Hands-Free Voice Wake Service'; "
        "$sc.Save()"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        creationflags=0x08000000,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "Failed to create startup shortcut")
    return shortcut


def uninstall_startup_shortcut() -> bool:
    shortcut = _startup_shortcut_path()
    if os.path.isfile(shortcut):
        os.remove(shortcut)
        return True
    return False


def _create_motionq_hicon(user32) -> wintypes.HICON:
    """
    Create a crisp high-contrast 32x32 teal/white MotionQ tray icon via GDI,
    falling back safely to standard IDI_APPLICATION on any GDI error.
    """
    try:
        gdi32 = ctypes.windll.gdi32
        size = 32
        # BGRA 32-bit pixels (bottom-up DIB when height > 0, top-down when height < 0)
        bgra = bytearray(size * size * 4)
        cx = cy = 15.5
        r_outer = 14.5
        for y in range(size):
            for x in range(size):
                idx = (y * size + x) * 4
                dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
                if dist <= r_outer:
                    # Vivid cyan-blue circle with crisp white "M" glyph
                    b, g, r, a = 0xE6, 0x9E, 0x0E, 0xFF
                    if dist > r_outer - 1.6:
                        b, g, r = 0xFF, 0xD8, 0x38
                    # Draw clean bold "M" centered inside circle
                    in_left_leg = 8 <= x <= 10 and 9 <= y <= 22
                    in_right_leg = 21 <= x <= 23 and 9 <= y <= 22
                    in_left_diag = 10 <= x <= 16 and abs((y - 9) - (x - 10) * 1.4) <= 1.4
                    in_right_diag = 15 <= x <= 21 and abs((y - 9) - (21 - x) * 1.4) <= 1.4
                    if in_left_leg or in_right_leg or in_left_diag or in_right_diag:
                        b, g, r = 0xFF, 0xFF, 0xFF
                    bgra[idx:idx + 4] = bytes((b, g, r, a))

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class ICONINFO(ctypes.Structure):
            _fields_ = [
                ("fIcon", wintypes.BOOL),
                ("xHotspot", wintypes.DWORD),
                ("yHotspot", wintypes.DWORD),
                ("hbmMask", wintypes.HBITMAP),
                ("hbmColor", wintypes.HBITMAP),
            ]

        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.CreateBitmap.argtypes = [
            ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p
        ]
        gdi32.CreateBitmap.restype = wintypes.HBITMAP
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        user32.CreateIconIndirect.restype = wintypes.HICON

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = size
        bmi.biHeight = -size  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbm_color = gdi32.CreateDIBSection(
            None, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0
        )
        if not hbm_color or not bits_ptr.value:
            raise RuntimeError("CreateDIBSection failed")

        ctypes.memmove(bits_ptr.value, (ctypes.c_char * len(bgra)).from_buffer(bgra), len(bgra))
        hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

        ii = ICONINFO()
        ii.fIcon = True
        ii.hbmMask = hbm_mask
        ii.hbmColor = hbm_color
        hicon = user32.CreateIconIndirect(ctypes.byref(ii))
        gdi32.DeleteObject(hbm_color)
        gdi32.DeleteObject(hbm_mask)
        if hicon:
            return hicon
    except Exception as exc:
        _log(f"Custom tray icon creation fallback ({exc})")

    return user32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))


class _WakeTrayIcon:
    """Native Win32 system tray icon with Win64-safe handles & balloon notifications."""

    WINDOW_TITLE = "MotionQ Wake"
    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20
    WM_ALREADY_RUNNING_PING = WM_USER + 21
    WM_DESTROY = 0x0002
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIF_MESSAGE = 0x01
    NIF_ICON = 0x02
    NIF_TIP = 0x04
    NIF_INFO = 0x10
    NIIF_INFO = 0x01
    NIM_ADD = 0x00
    NIM_MODIFY = 0x01
    NIM_DELETE = 0x02

    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100
    MF_STRING = 0x0000

    CMD_START = 1001
    CMD_STOP = 1002
    CMD_LOGS = 1003
    CMD_EXIT = 1004

    def __init__(self, on_manual_start, on_stop_child, on_quit, show_startup_toast: bool = True):
        self._on_manual_start = on_manual_start
        self._on_stop_child = on_stop_child
        self._on_quit = on_quit
        self._show_startup_toast = show_startup_toast
        self._hwnd = None
        self._nid = None
        self._hicon = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.initialized = False
        self.error: str = ""

    def start(self) -> bool:
        if os.name != "nt":
            return False
        self._thread = threading.Thread(target=self._run_loop, name="MotionQTrayThread", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.initialized

    def show_balloon(self, title: str, message: str) -> None:
        if os.name != "nt" or not self._hwnd or self._nid is None:
            return
        try:
            self._nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP | self.NIF_INFO
            self._nid.szInfoTitle = title[:63]
            self._nid.szInfo = message[:255]
            self._nid.dwInfoFlags = self.NIIF_INFO
            self._nid.uTimeoutOrVersion = 4000
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(self._nid))
        except Exception as exc:
            _log(f"Tray balloon update skipped: {exc}")

    def set_tooltip(self, tip: str) -> None:
        if os.name != "nt" or not self._hwnd or self._nid is None:
            return
        try:
            self._nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
            self._nid.szTip = tip[:127]
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(self._nid))
        except Exception as exc:
            _log(f"Tray tooltip update skipped: {exc}")

    def stop(self) -> None:
        if os.name != "nt" or not self._hwnd:
            return
        try:
            ctypes.windll.user32.PostMessageW(self._hwnd, self.WM_DESTROY, 0, 0)
        except Exception:
            pass

    def _run_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WNDPROCTYPE = ctypes.WINFUNCTYPE(
            LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROCTYPE),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uTimeoutOrVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadIconW.restype = wintypes.HICON
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [
            wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.LPCWSTR
        ]
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.PostMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == self.WM_ALREADY_RUNNING_PING:
                self.show_balloon(
                    "MotionQ Wake Service Active",
                    "Already listening offline! Say 'start motionq' or right-click this icon.",
                )
                return 0
            if msg == self.WM_TRAY:
                if lparam == self.WM_LBUTTONDBLCLK:
                    self._on_manual_start()
                    return 0
                if lparam == self.WM_RBUTTONUP:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    hmenu = user32.CreatePopupMenu()
                    user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_START, "Start MotionQ Now")
                    user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_STOP, "Stop Active MotionQ")
                    user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_LOGS, "Open Wake Log")
                    user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_EXIT, "Exit Wake Service")
                    user32.SetForegroundWindow(hwnd)
                    cmd = user32.TrackPopupMenu(
                        hmenu,
                        self.TPM_RIGHTBUTTON | self.TPM_RETURNCMD,
                        pt.x,
                        pt.y,
                        0,
                        hwnd,
                        None,
                    )
                    user32.DestroyMenu(hmenu)
                    if cmd == self.CMD_START:
                        self._on_manual_start()
                    elif cmd == self.CMD_STOP:
                        self._on_stop_child()
                    elif cmd == self.CMD_LOGS:
                        try:
                            os.startfile(_LOG_DIR)
                        except OSError:
                            pass
                    elif cmd == self.CMD_EXIT:
                        self._on_quit()
                        user32.PostQuitMessage(0)
                    return 0
            elif msg == self.WM_DESTROY:
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(self._nid))
                if self._hicon:
                    try:
                        user32.DestroyIcon(self._hicon)
                    except Exception:
                        pass
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        try:
            self._cb = WNDPROCTYPE(_wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"MotionQWakeTray_{os.getpid()}"
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            atom = user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                raise ctypes.WinError(ctypes.get_last_error())

            hwnd = user32.CreateWindowExW(
                0, cls_name, self.WINDOW_TITLE, 0, 0, 0, 0, 0, None, None, hinst, None
            )
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hwnd = hwnd

            hicon = _create_motionq_hicon(user32)
            self._hicon = hicon

            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            flags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
            if self._show_startup_toast:
                flags |= self.NIF_INFO
                nid.szInfoTitle = "MotionQ Wake Ready"
                nid.szInfo = "Listening offline. Say 'start motionq' to launch MotionQ, or right-click this icon."
                nid.dwInfoFlags = self.NIIF_INFO
                nid.uTimeoutOrVersion = 4500
            nid.uFlags = flags
            nid.uCallbackMessage = self.WM_TRAY
            nid.hIcon = hicon
            nid.szTip = "MotionQ Standby — Say 'start motionq'"
            self._nid = nid

            added = shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid))
            if not added:
                err = ctypes.get_last_error()
                raise RuntimeError(f"Shell_NotifyIconW(NIM_ADD) returned False (winerr={err})")

            self.initialized = True
            _log(f"Tray icon initialized cleanly (hwnd={hwnd}, toast={self._show_startup_toast}).")
        except Exception as exc:
            self.error = f"{exc}\n{traceback.format_exc()}"
            _log(f"❌ Tray icon initialization failed: {exc}")
            self._ready.set()
            return

        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def _log_startup_diagnostics(prefer_source: bool) -> None:
    _log("=" * 64)
    _log("MotionQ Wake Service starting")
    _log(
        f"Runtime: frozen={getattr(sys, 'frozen', False)} | "
        f"exe={sys.executable} | cwd={os.getcwd()}"
    )
    if getattr(sys, "frozen", False):
        _log(f"Bundle dir (_MEIPASS): {getattr(sys, '_MEIPASS', 'unset')}")
    cmd, cwd = resolve_motionq_executable(prefer_source=prefer_source)
    target_exists = os.path.isfile(cmd[0])
    _log(f"MotionQ target: {cmd[0]} (exists={target_exists}, cwd={cwd})")

    model_dir = resolve_resource_path("model")
    ok_model, model_err = validate_vosk_model(model_dir)
    _log(f"Vosk installed={VOSK_AVAILABLE} | model_dir={model_dir} | valid={ok_model} {model_err}")

    _log(f"PortAudio / sounddevice available={SD_AVAILABLE}")
    if SD_AVAILABLE:
        try:
            import sounddevice as sd
            devs = sd.query_devices()
            inputs = [f"[{i}] {d['name']}" for i, d in enumerate(devs) if d.get("max_input_channels", 0) > 0]
            _log(f"Default audio devices (in, out): {sd.default.device} | input count={len(inputs)}")
            for line in inputs[:6]:
                _log(f"  Audio input: {line}")
        except Exception as exc:
            _log(f"❌ Audio device enumeration failed: {exc}\n{traceback.format_exc()}")


def _notify_existing_instance(use_tray: bool) -> None:
    _log("Mutex conflict: MotionQ Wake Service is already running.")
    if os.name != "nt" or not use_tray:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.PostMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        hwnd = user32.FindWindowW(None, _WakeTrayIcon.WINDOW_TITLE)
        if hwnd:
            user32.PostMessageW(hwnd, _WakeTrayIcon.WM_ALREADY_RUNNING_PING, 0, 0)
        user32.MessageBoxW(
            None,
            "MotionQ Wake Service is already running in the background.\n\n"
            "• Look for the blue 'M' MotionQ Wake icon in the taskbar (or click the '^' overflow arrow).\n"
            "• Say 'start motionq' aloud to open MotionQ.\n"
            "• Right-click the tray icon for Start / Stop / Logs / Exit.",
            "MotionQ Wake Service",
            0x00000040 | 0x00040000,  # MB_ICONINFORMATION | MB_TOPMOST
        )
    except Exception as exc:
        _log(f"Second-instance notification failed: {exc}")


def run_wake_loop(
    prefer_source: bool = False,
    use_tray: bool = True,
    show_toast: bool = True,
    once: bool = False,
) -> int:
    """Keep listening offline for 'start motionq', launch MotionQ.exe, and re-arm on exit."""
    _install_logging_streams()

    mutex_handle = None
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        mutex_handle = kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
        last_err = ctypes.get_last_error()
        if last_err == 183:
            _notify_existing_instance(use_tray=use_tray)
            if mutex_handle:
                kernel32.CloseHandle(mutex_handle)
            return 0
        _log(f"Mutex acquired cleanly (handle={mutex_handle}, err={last_err}).")

    _log_startup_diagnostics(prefer_source=prefer_source)

    if not SD_AVAILABLE:
        _log("❌ sounddevice not available — cannot run wake listener.")
        return 1

    try:
        listener = StrictListener(
            grammar=["[unk]"],
            cooldown=2.0,
            model_name="model",
            confidence_threshold=0.70,
            silence_timeout_sec=0.70,
            exact_phrases=WAKE_PHRASES,
            exact_phrase_thresholds=WAKE_PHRASE_THRESHOLDS,
            diagnostics=True,
        )
    except Exception as exc:
        _log(f"❌ StrictListener threw during init: {exc}\n{traceback.format_exc()}")
        return 1

    if not listener.ready:
        _log("❌ StrictListener failed to initialize wake model ('model').")
        return 1

    service_stop = threading.Event()
    listen_stop = threading.Event()
    manual_trigger = threading.Event()
    active_proc_lock = threading.Lock()
    active_proc: list[subprocess.Popen | None] = [None]

    def _trigger_start():
        _log("Manual Start MotionQ triggered from tray.")
        manual_trigger.set()
        listen_stop.set()

    def _stop_child():
        with active_proc_lock:
            p = active_proc[0]
            if p is not None and p.poll() is None:
                _log(f"Stopping active MotionQ process (PID={p.pid}) from tray.")
                try:
                    p.terminate()
                except Exception as exc:
                    _log(f"Error terminating child MotionQ process: {exc}")

    def _quit_service():
        _log("Exit Wake Service requested from tray.")
        service_stop.set()
        listen_stop.set()
        _stop_child()

    tray = (
        _WakeTrayIcon(
            _trigger_start,
            _stop_child,
            _quit_service,
            show_startup_toast=show_toast,
        )
        if use_tray
        else None
    )
    if tray is not None:
        tray_ok = tray.start()
        if not tray_ok:
            _log(f"⚠️ Continuing without system tray icon: {tray.error}")

    _log("🔊 Wake service active — listening offline for 'start motionq'.")
    first_calibration = True

    try:
        while not service_stop.is_set():
            listen_stop.clear()
            manual_trigger.clear()
            woke_up = False
            if tray is not None and tray.initialized:
                tray.set_tooltip("MotionQ Standby — Say 'start motionq'")

            try:
                with contextlib.closing(
                    listener.listen(stop_event=listen_stop, calibrate_first=first_calibration)
                ) as wake_gen:
                    for token in wake_gen:
                        if service_stop.is_set():
                            break
                        if token == "START_MOTIONQ":
                            woke_up = True
                            break
            except Exception as exc:
                _log(f"❌ Wake microphone loop error: {exc}\n{traceback.format_exc()}")
                time.sleep(1.5)
                continue

            first_calibration = False

            if service_stop.is_set():
                break
            if not (woke_up or manual_trigger.is_set()):
                time.sleep(0.25)
                continue

            # Ensure audio driver releases microphone cleanly before spawning MotionQ
            time.sleep(0.30)
            cmd, cwd = resolve_motionq_executable(prefer_source=prefer_source)
            _log(f"🚀 Wake triggered -> launching MotionQ: {cmd[0]} (cwd={cwd})")
            if tray is not None and tray.initialized:
                tray.set_tooltip("MotionQ Active — Say 'stop motionq' to return to standby")
                tray.show_balloon("Starting MotionQ", "MotionQ is opening. Say 'stop motionq' anytime to stop.")

            try:
                popen_kwargs: dict = {"cwd": cwd}
                if (
                    os.name == "nt"
                    and len(cmd) >= 2
                    and os.path.basename(cmd[0]).lower() == "python.exe"
                    and os.path.basename(sys.executable).lower() == "pythonw.exe"
                ):
                    popen_kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
                proc = subprocess.Popen(cmd, **popen_kwargs)
                with active_proc_lock:
                    active_proc[0] = proc
                _log(f"MotionQ launched (PID={proc.pid}); wake service dormant while MotionQ owns camera/mic.")
                while proc.poll() is None and not service_stop.is_set():
                    time.sleep(0.35)
                exit_code = proc.poll()
                _log(f"MotionQ exited (code={exit_code}) — resuming standby wake listener.")
            except Exception as exc:
                _log(f"❌ Failed launching MotionQ: {exc}\n{traceback.format_exc()}")
            finally:
                with active_proc_lock:
                    active_proc[0] = None

            if once:
                break
            time.sleep(0.8)
    except KeyboardInterrupt:
        _log("Wake service stopped by keyboard interrupt.")
    finally:
        if tray is not None:
            tray.stop()
        if mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass
        if isinstance(sys.stdout, _LogStreamTee):
            sys.stdout.flush()
        if isinstance(sys.stderr, _LogStreamTee):
            sys.stderr.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MotionQ Always-On Boot Wake Service")
    parser.add_argument("--install-startup", action="store_true", help="Install Windows Startup shortcut")
    parser.add_argument("--uninstall-startup", action="store_true", help="Remove Windows Startup shortcut")
    parser.add_argument("--status", action="store_true", help="Show startup status and resolved target")
    parser.add_argument("--from-source", action="store_true", help="Launch mainController.py instead of EXE")
    parser.add_argument("--no-tray", action="store_true", help="Run without system tray icon")
    parser.add_argument("--no-toast", action="store_true", help="Skip startup tray balloon popup")
    parser.add_argument("--once", action="store_true", help="Run one wake cycle then exit")
    args = parser.parse_args(argv)

    if args.install_startup:
        path = install_startup_shortcut()
        print(f"✅ Installed Windows Startup shortcut: {path}")
        return 0
    if args.uninstall_startup:
        removed = uninstall_startup_shortcut()
        print("✅ Removed Windows Startup shortcut." if removed else "ℹ️  Startup shortcut was not installed.")
        return 0
    if args.status:
        cmd, cwd = resolve_motionq_executable(prefer_source=args.from_source)
        sc = _startup_shortcut_path()
        print(f"Target command : {cmd} (cwd={cwd})")
        print(f"Startup link   : {sc} ({'INSTALLED' if os.path.isfile(sc) else 'NOT INSTALLED'})")
        print(f"Log file       : {_LOG_FILE}")
        return 0

    return run_wake_loop(
        prefer_source=args.from_source,
        use_tray=not args.no_tray,
        show_toast=not args.no_toast,
        once=args.once,
    )


if __name__ == "__main__":
    raise SystemExit(main())
