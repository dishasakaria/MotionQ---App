"""
wake_service.py — Lightweight Windows Boot Wake Daemon for MotionQ.

Runs quietly in standby on Windows login (no webcam, zero cloud API usage)
using MotionQ's offline StrictListener ('model/'):
  - Say "start motionq" ("start motion q" / "start motion cue") -> closes the
    wake microphone stream cleanly and launches packaged MotionQ.exe.
  - While MotionQ.exe runs, wake_service stays silent without holding mic/cam.
  - Say "stop motionq" inside MotionQ -> MotionQ.exe exits cleanly and
    wake_service returns to low-power standby waiting for the next wake phrase.

CLI utilities:
  --install-startup    Install Windows Startup shortcut (%APPDATA%\\...\\Startup\\MotionQ Wake.lnk)
  --uninstall-startup  Remove Windows Startup shortcut
  --status             Print resolved MotionQ.exe path and startup status
  --from-source        Launch mainController.py via current Python instead of MotionQ.exe
  --no-tray            Disable native Windows system tray icon (for headless/CI tests)
  --once               Run at most one wake/launch cycle and exit cleanly
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import threading
import time

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from motionq_config import load_motionq_env
from vosk_backend import SD_AVAILABLE, StrictListener

load_motionq_env()

WAKE_PHRASES = {
    "start motion q": "START_MOTIONQ",
    "start motion cue": "START_MOTIONQ",
    "wake motion q": "START_MOTIONQ",
    "wake motion cue": "START_MOTIONQ",
}

STARTUP_SHORTCUT_NAME = "MotionQ Wake.lnk"
_SINGLE_INSTANCE_MUTEX = "Local\\MotionQWakeServiceMutex"
_LOG_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "MotionQ",
)
_LOG_FILE = os.path.join(_LOG_DIR, "wake_service.log")


def _log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass
    try:
        os.makedirs(_LOG_DIR, exist_ok=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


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

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    if not prefer_source:
        release_exe = os.path.join(repo_dir, "dist_release", "MotionQ", "MotionQ.exe")
        if os.path.isfile(release_exe):
            return [release_exe], os.path.dirname(release_exe)
        dist_exe = os.path.join(repo_dir, "dist", "MotionQ", "MotionQ.exe")
        if os.path.isfile(dist_exe):
            return [dist_exe], os.path.dirname(dist_exe)

    main_py = os.path.join(repo_dir, "mainController.py")
    return [sys.executable, main_py], repo_dir


def resolve_wake_executable() -> tuple[str, str, str]:
    """Return (target_exe, arguments, working_dir) for Windows Startup shortcut."""
    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        return exe_path, "", os.path.dirname(exe_path)

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    release_wake = os.path.join(repo_dir, "dist_release", "MotionQ", "MotionQ_Wake.exe")
    if os.path.isfile(release_wake):
        return release_wake, "", os.path.dirname(release_wake)

    # Fallback to pythonw.exe running wake_service.py silently if not packaged yet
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


class _WakeTrayIcon:
    """Minimal native Win32 system tray icon (zero third-party GUI dependencies)."""

    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20
    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONDBLCLK = 0x0203

    NIF_MESSAGE = 0x01
    NIF_ICON = 0x02
    NIF_TIP = 0x04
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

    def __init__(self, on_manual_start, on_stop_child, on_quit):
        self._on_manual_start = on_manual_start
        self._on_stop_child = on_stop_child
        self._on_quit = on_quit
        self._hwnd = None
        self._nid = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        if os.name != "nt":
            return
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def set_tooltip(self, tip: str) -> None:
        if os.name != "nt" or self._hwnd is None or self._nid is None:
            return
        try:
            self._nid.szTip = tip[:127]
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def stop(self) -> None:
        if os.name != "nt" or self._hwnd is None:
            return
        try:
            ctypes.windll.user32.PostMessageW(self._hwnd, self.WM_DESTROY, 0, 0)
        except Exception:
            pass

    def _run_loop(self) -> None:
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        LRESULT = ctypes.c_ssize_t
        WNDPROCTYPE = ctypes.WINFUNCTYPE(
            LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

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
            ]

        user32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.DefWindowProcW.restype = LRESULT

        def _wnd_proc(hwnd, msg, wparam, lparam):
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
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._cb = WNDPROCTYPE(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"MotionQWakeTray_{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._cb
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, cls_name, "MotionQ Wake", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        self._hwnd = hwnd
        # Load standard application icon (IDI_APPLICATION = 32512)
        hicon = user32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = hicon
        nid.szTip = "MotionQ Standby — Say 'start motionq'"
        self._nid = nid
        shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def run_wake_loop(
    prefer_source: bool = False,
    use_tray: bool = True,
    once: bool = False,
) -> int:
    """Keep listening offline for 'start motionq', launch MotionQ.exe, and re-arm on exit."""
    mutex_handle = None
    if os.name == "nt":
        mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
        if ctypes.windll.kernel32.GetLastError() == 183:
            _log("MotionQ Wake Service is already running.")
            return 0

    if not SD_AVAILABLE:
        _log("sounddevice not available — cannot run wake listener.")
        return 1

    listener = StrictListener(
        grammar=["[unk]"],
        cooldown=2.0,
        model_name="model",
        confidence_threshold=0.68,
        exact_phrases=WAKE_PHRASES,
        diagnostics=False,
    )
    if not listener.ready:
        _log("StrictListener failed to initialize wake model ('model').")
        return 1

    service_stop = threading.Event()
    listen_stop = threading.Event()
    manual_trigger = threading.Event()
    active_proc_lock = threading.Lock()
    active_proc: list[subprocess.Popen | None] = [None]

    def _trigger_start():
        manual_trigger.set()
        listen_stop.set()

    def _stop_child():
        with active_proc_lock:
            p = active_proc[0]
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except Exception:
                    pass

    def _quit_service():
        service_stop.set()
        listen_stop.set()
        _stop_child()

    tray = _WakeTrayIcon(_trigger_start, _stop_child, _quit_service) if use_tray else None
    if tray is not None:
        tray.start()

    _log("Wake service ready — say 'start motionq' to launch MotionQ.")
    first_calibration = True

    try:
        while not service_stop.is_set():
            listen_stop.clear()
            manual_trigger.clear()
            woke_up = False
            if tray is not None:
                tray.set_tooltip("MotionQ Standby — Say 'start motionq'")

            with contextlib.closing(
                listener.listen(stop_event=listen_stop, calibrate_first=first_calibration)
            ) as wake_gen:
                for token in wake_gen:
                    if service_stop.is_set():
                        break
                    if token == "START_MOTIONQ":
                        woke_up = True
                        break
            first_calibration = False

            if service_stop.is_set():
                break
            if not (woke_up or manual_trigger.is_set()):
                time.sleep(0.25)
                continue

            # Ensure audio driver releases microphone cleanly before spawning MotionQ
            time.sleep(0.30)
            cmd, cwd = resolve_motionq_executable(prefer_source=prefer_source)
            _log(f"Wake triggered -> launching: {cmd[0]} (cwd={cwd})")
            if tray is not None:
                tray.set_tooltip("MotionQ Active — Say 'stop motionq' to return to standby")

            try:
                proc = subprocess.Popen(cmd, cwd=cwd)
                with active_proc_lock:
                    active_proc[0] = proc
                while proc.poll() is None and not service_stop.is_set():
                    time.sleep(0.35)
                exit_code = proc.poll()
                _log(f"MotionQ exited (code={exit_code}) — returning to standby.")
            except Exception as exc:
                _log(f"Failed launching MotionQ: {exc}")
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
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MotionQ Always-On Boot Wake Service")
    parser.add_argument("--install-startup", action="store_true", help="Install Windows Startup shortcut")
    parser.add_argument("--uninstall-startup", action="store_true", help="Remove Windows Startup shortcut")
    parser.add_argument("--status", action="store_true", help="Show startup status and resolved target")
    parser.add_argument("--from-source", action="store_true", help="Launch mainController.py instead of EXE")
    parser.add_argument("--no-tray", action="store_true", help="Run without system tray icon")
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
        once=args.once,
    )


if __name__ == "__main__":
    raise SystemExit(main())
