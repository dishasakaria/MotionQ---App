"""
voice_captions.py — Floating non-focus-stealing live subtitle HUD for MotionQ VOICE mode.

Displays compact, high-contrast captions near the bottom of the screen while
VOICE mode is active without stealing focus or intercepting eye/mouse clicks.

Visual states:
  1. Listening        -> "MotionQ is listening..."
  2. Partial speech   -> "<partial words>..." (only from engines with live partials)
  3. Final utterance  -> "You said: <Transcript>"
  4. Executing action -> "<Action description>..." (teal accent)
  5. Unrecognized     -> "Command not recognized. Please try again."
  6. Mode transition  -> "Switching to <MODE> mode..." (teal accent)
"""

from __future__ import annotations

import ctypes
import queue
import threading

try:
    import tkinter as tk
    TK_AVAILABLE = True
except ImportError:
    tk = None
    TK_AVAILABLE = False


def format_caption_sentence(text: str) -> str:
    """Format recognized command text cleanly for on-screen reading."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return ""
    if cleaned.islower():
        words = cleaned.split()
        minor = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}
        formatted = []
        for idx, w in enumerate(words):
            if idx == 0 or w not in minor:
                formatted.append(w.capitalize())
            else:
                formatted.append(w)
        return " ".join(formatted)
    return cleaned[0].upper() + cleaned[1:]


class VoiceCaptionOverlay:
    """
    Lightweight floating tkinter caption bar on its own UI thread.
    Thread-safe public API via queue.Queue; zero audio/text persistence.
    """

    BG_NAVY = "#0B132B"
    BORDER_NAVY = "#1E3A5F"
    BADGE_BG = "#13224A"
    TEXT_WHITE = "#F8FAFC"
    TEXT_PARTIAL = "#CBD5E1"
    TEXT_TEAL = "#2DD4BF"
    TEXT_WARN = "#FBBF24"

    def __init__(self, enabled: bool = True):
        self._cmd_q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._enabled = bool(enabled)
        self._started = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> bool:
        if not TK_AVAILABLE:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = threading.Thread(
                target=self._ui_loop,
                name="MotionQVoiceCaptionsThread",
                daemon=True,
            )
            self._thread.start()
            self._started = True
        if self._enabled:
            self.show_listening()
        return True

    def _post(self, action: str, payload=None) -> None:
        if not TK_AVAILABLE:
            return
        if not self._started:
            self.start()
        self._cmd_q.put((action, payload))

    def show(self) -> None:
        self._enabled = True
        self._post("SET_VISIBLE", True)
        self.show_listening()

    def hide(self) -> None:
        self._enabled = False
        self._post("SET_VISIBLE", False)

    def show_listening(self, processing: bool = False) -> None:
        if not self._enabled:
            return
        msg = (
            "MotionQ is listening (processing speech)..."
            if processing
            else "MotionQ is listening..."
        )
        self._post("UPDATE", ("LISTENING", msg, self.TEXT_WHITE, 0))

    def show_partial(self, partial_text: str) -> None:
        if not self._enabled:
            return
        cleaned = " ".join((partial_text or "").strip().split())
        if not cleaned:
            return
        self._post("UPDATE", ("HEARING", f"{cleaned}...", self.TEXT_PARTIAL, 0))

    def show_heard(self, text: str) -> None:
        if not self._enabled:
            return
        pretty = format_caption_sentence(text)
        if not pretty:
            return
        self._post("UPDATE", ("YOU SAID", f"You said: {pretty}", self.TEXT_WHITE, 0))

    def show_executing(self, action_text: str) -> None:
        if not self._enabled:
            return
        cleaned = " ".join((action_text or "").strip().split())
        if not cleaned:
            return
        self._post("UPDATE", ("COMMAND", cleaned, self.TEXT_TEAL, 1900))

    def show_unrecognized(self) -> None:
        if not self._enabled:
            return
        self._post(
            "UPDATE",
            ("RETRY", "Command not recognized. Please try again.", self.TEXT_WARN, 2100),
        )

    def show_transition(self, target_label: str) -> None:
        if not self._enabled:
            return
        cleaned = (target_label or "").strip()
        self._post("UPDATE", ("SWITCHING", f"Switching to {cleaned}...", self.TEXT_TEAL, 0))

    def shutdown(self) -> None:
        with self._lock:
            alive = self._thread is not None and self._thread.is_alive()
            self._started = False
        if alive:
            self._cmd_q.put(("QUIT", None))
            try:
                self._thread.join(timeout=1.5)
            except Exception:
                pass

    @staticmethod
    def _resolve_toplevel_hwnd(root) -> int:
        """
        Resolve the real Win32 top-level wrapper HWND for a Tk window.
        On Windows, root.winfo_id() returns the interior TkChild HWND rather
        than the outer TkTopLevel HWND; applying WS_EX_LAYERED to the inner
        child HWND without SetLayeredWindowAttributes causes DWM to render it black.
        """
        child_hwnd = int(root.winfo_id())
        try:
            wm_frame = root.wm_frame()
            if wm_frame and wm_frame != "0x0":
                return int(wm_frame, 16)
        except Exception:
            pass
        try:
            user32 = ctypes.windll.user32
            GA_ROOT = 2
            top_hwnd = int(user32.GetAncestor(child_hwnd, GA_ROOT) or 0)
            if top_hwnd:
                return top_hwnd
            parent_hwnd = int(user32.GetParent(child_hwnd) or 0)
            if parent_hwnd:
                return parent_hwnd
        except Exception:
            pass
        return child_hwnd

    @staticmethod
    def _apply_win32_non_intrusive_style(hwnd: int) -> None:
        if not hwnd:
            return
        try:
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_NOACTIVATE = 0x0010
            SWP_FRAMECHANGED = 0x0020
            HWND_TOPMOST = -1

            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(
                hwnd,
                GWL_EXSTYLE,
                style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            )
            user32.SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        except Exception:
            pass

    def _ui_loop(self) -> None:
        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.92)
        except Exception:
            pass
        root.configure(bg=self.BORDER_NAVY)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        width = min(840, max(480, int(sw * 0.56)))
        height = 72
        x = (sw - width) // 2
        y = max(40, sh - height - 68)
        root.geometry(f"{width}x{height}+{x}+{y}")

        container = tk.Frame(root, bg=self.BG_NAVY, padx=16, pady=10)
        container.pack(fill="both", expand=True, padx=2, pady=2)

        badge_lbl = tk.Label(
            container,
            text="LISTENING",
            bg=self.BADGE_BG,
            fg=self.TEXT_TEAL,
            font=("Segoe UI", 9, "bold"),
            padx=9,
            pady=3,
        )
        badge_lbl.pack(side="left", padx=(0, 12))

        msg_lbl = tk.Label(
            container,
            text="MotionQ is listening...",
            bg=self.BG_NAVY,
            fg=self.TEXT_WHITE,
            font=("Segoe UI", 14, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(320, width - 155),
        )
        msg_lbl.pack(side="left", fill="x", expand=True)

        root.update_idletasks()
        top_hwnd = self._resolve_toplevel_hwnd(root)
        self._apply_win32_non_intrusive_style(top_hwnd)
        if not self._enabled:
            root.withdraw()

        visible_state = [self._enabled]
        revert_after_id: list[str | None] = [None]
        poll_after_id: list[str | None] = [None]

        def cancel_revert():
            if revert_after_id[0] is not None:
                try:
                    root.after_cancel(revert_after_id[0])
                except Exception:
                    pass
                revert_after_id[0] = None

        def reset_to_listening():
            revert_after_id[0] = None
            if visible_state[0]:
                badge_lbl.config(text="LISTENING", fg=self.TEXT_TEAL)
                msg_lbl.config(text="MotionQ is listening...", fg=self.TEXT_WHITE)
                root.update_idletasks()

        def poll():
            poll_after_id[0] = None
            try:
                while True:
                    action, payload = self._cmd_q.get_nowait()
                    if action == "QUIT":
                        cancel_revert()
                        root.quit()
                        return
                    if action == "SET_VISIBLE":
                        visible_state[0] = bool(payload)
                        if visible_state[0]:
                            root.deiconify()
                            self._apply_win32_non_intrusive_style(self._resolve_toplevel_hwnd(root))
                        else:
                            cancel_revert()
                            root.withdraw()
                    elif action == "UPDATE":
                        badge, msg, color, auto_reset_ms = payload
                        cancel_revert()
                        badge_lbl.config(
                            text=badge,
                            fg=self.TEXT_WARN if badge == "RETRY" else self.TEXT_TEAL,
                        )
                        msg_lbl.config(text=msg, fg=color)
                        if visible_state[0]:
                            if root.state() != "normal":
                                root.deiconify()
                                self._apply_win32_non_intrusive_style(self._resolve_toplevel_hwnd(root))
                            self._apply_win32_non_intrusive_style(self._resolve_toplevel_hwnd(root))
                        root.update_idletasks()
                        if auto_reset_ms and auto_reset_ms > 0:
                            revert_after_id[0] = root.after(auto_reset_ms, reset_to_listening)
            except queue.Empty:
                pass
            poll_after_id[0] = root.after(35, poll)

        poll_after_id[0] = root.after(35, poll)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            if poll_after_id[0] is not None:
                try:
                    root.after_cancel(poll_after_id[0])
                except Exception:
                    pass
            cancel_revert()
            try:
                root.destroy()
            except Exception:
                pass
            badge_lbl = None
            msg_lbl = None
            container = None
            root = None
