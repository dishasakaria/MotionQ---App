"""
voice_commands.py — Full hands-free voice command controller.

New in this version:
  • Smart click by spoken text  ("click search bar")
  • Screen reader               ("read page")
  • Window / app switcher       ("switch to chrome")
  • Tab manager                 ("go to tab 3", "list tabs")
  • Quick replies               ("quick reply yes")
  • Macro record & playback     ("record macro", "stop recording", "run macro morning")
  • Accessibility commands      (magnifier, narrator, high contrast, zoom page …)
  • Extra productivity commands (new doc, translate, define, weather …)
  • Open on-screen keyboard     ("open keyboard")
  • Clipboard management        ("clear clipboard")
"""

import contextlib
import time
import threading
import traceback
import webbrowser
import subprocess
import os
import json
import re
import pyaudio
import cv2

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    PYAUTOGUI_AVAILABLE = True
except ImportError:
    print("⚠️  pyautogui not installed — mouse/keyboard commands disabled")
    PYAUTOGUI_AVAILABLE = False

try:
    import pyttsx3
    TTS_AVAILABLE = True
except ImportError:
    print("⚠️  pyttsx3 not installed — voice feedback disabled")
    TTS_AVAILABLE = False

try:
    from vosk import Model, KaldiRecognizer
    VOSK_AVAILABLE = True
except ImportError:
    VOSK_AVAILABLE = False

try:
    import speech_recognition as sr
    SPEECH_REC_AVAILABLE = True
except ImportError:
    SPEECH_REC_AVAILABLE = False


ROBUST_VOSK_AVAILABLE = False
try:
    from vosk_backend import (
        CLOSED_COMPOUND_HEADS,
        RobustVoskListener,
        get_cached_vosk_model,
        is_incomplete_command,
        is_independent_command,
        is_valid_compound_completion,
        normalize_command_text,
        resolve_resource_path,
        validate_vosk_model,
    )
    ROBUST_VOSK_AVAILABLE = True
except ImportError as e:
    print(f"⚠️  vosk_backend.py not available ({e}) — falling back to old recogniser")
    CLOSED_COMPOUND_HEADS = {}
    get_cached_vosk_model = None
    resolve_resource_path = None
    validate_vosk_model = None

    def normalize_command_text(text: str) -> str:
        return " ".join((text or "").lower().split())

    def is_incomplete_command(text: str) -> bool:
        return normalize_command_text(text) in {
            "stop", "exit", "quit", "face", "back", "back to",
            "open", "search", "search for", "youtube", "type", "write",
            "switch to", "focus", "go to tab", "go to window", "click on",
        }

    def is_independent_command(text: str) -> bool:
        return bool(normalize_command_text(text)) and not is_incomplete_command(text)

    def is_valid_compound_completion(prefix: str, candidate: str) -> bool:
        return True


WISPR_VOICE_AVAILABLE = False
try:
    from wispr_voice import (
        WisprGroqListener,
        _deterministic_cleanup,
        is_stop_motionq_phrase,
        normalize_conversational_command,
        resolve_natural_intent_ai,
    )
    WISPR_VOICE_AVAILABLE = True
except ImportError:
    WisprGroqListener = None

    def is_stop_motionq_phrase(text: str) -> bool:
        norm = normalize_command_text(text)
        if norm in {
            "stop motion", "stop motionq", "stop motion q", "stop motion cue", "stop motionq q",
            "exit motion", "exit motionq", "exit motion q", "exit motion cue", "exit motionq q",
            "quit motion", "quit motionq", "quit motion q", "quit motion cue", "quit motionq q",
            "close motionq",
        }:
            return True
        return bool(re.match(r"^(stop|exit|quit|close|shut down)\s+motion(?:\s*(?:q|cue|queue))*$", norm))

    def normalize_conversational_command(text: str) -> str:
        return normalize_command_text(text)

    def _deterministic_cleanup(text: str) -> str:
        return text.strip()

    def resolve_natural_intent_ai(*args, **kwargs):
        return []


WIN_AUTO_AVAILABLE = False
try:
    from windows_automation import (
        ScreenOverlayManager,
        WindowsAppLauncher,
        WindowsUIController,
    )
    WIN_AUTO_AVAILABLE = True
except ImportError:
    ScreenOverlayManager = None
    WindowsAppLauncher = None
    WindowsUIController = None

CAPTIONS_AVAILABLE = False
try:
    from voice_captions import VoiceCaptionOverlay, format_caption_sentence
    CAPTIONS_AVAILABLE = True
except ImportError:
    VoiceCaptionOverlay = None

    def format_caption_sentence(text: str) -> str:
        return (text or "").strip()

    
# OCR for smart-click and screen reader
try:
    import pytesseract
    from PIL import Image
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False
    print("⚠️  pytesseract / Pillow not installed — smart click & screen reader disabled")

# pynput for macro recording
try:
    from pynput import mouse as pynput_mouse, keyboard as pynput_keyboard
    from pynput.keyboard import Key as PKey, Controller as KbController
    PYNPUT_AVAILABLE = True
except ImportError:
    PYNPUT_AVAILABLE = False
    print("⚠️  pynput not installed — macro recording disabled")

# pygetwindow for window switching (Windows)
try:
    import pygetwindow as gw
    PYGETWINDOW_AVAILABLE = True
except ImportError:
    PYGETWINDOW_AVAILABLE = False


# ── Contacts ────────────────────────────────────────────────────────────────────
CONTACTS = {
    "mom":    {"email": "mom@example.com",    "phone": "+910000000001"},
    "dad":    {"email": "dad@example.com",    "phone": "+910000000002"},
    "boss":   {"email": "boss@example.com",   "phone": "+910000000003"},
    "friend": {"email": "friend@example.com", "phone": "+910000000004"},
}

# ── App launch map ───────────────────────────────────────────────────────────────
APP_MAP = {
    "notepad":      {"linux": "gedit",               "windows": "notepad"},
    "calculator":   {"linux": "gnome-calculator",    "windows": "calc"},
    "terminal":     {"linux": "gnome-terminal",      "windows": "cmd"},
    "file manager": {"linux": "nautilus",            "windows": "explorer"},
    "files":        {"linux": "nautilus",            "windows": "explorer"},
    "spotify":      {"linux": "spotify",             "windows": "spotify"},
    "vscode":       {"linux": "code",                "windows": "code"},
    "vlc":          {"linux": "vlc",                 "windows": "vlc"},
    "zoom":         {"linux": "zoom",                "windows": "zoom"},
    "discord":      {"linux": "discord",             "windows": "discord"},
    "slack":        {"linux": "slack",               "windows": "slack"},
    "settings":     {"linux": "gnome-control-center","windows": "ms-settings:"},
    "chrome":       {"linux": "google-chrome",       "windows": "chrome"},
    "firefox":      {"linux": "firefox",             "windows": "firefox"},
    "edge":         {"linux": "microsoft-edge",      "windows": "msedge"},
    "word":         {"linux": "libreoffice --writer","windows": "winword"},
    "excel":        {"linux": "libreoffice --calc",  "windows": "excel"},
    "powerpoint":   {"linux": "libreoffice --impress","windows": "powerpnt"},
    "paint":        {"linux": "gimp",                "windows": "mspaint"},
    "explorer":     {"linux": "nautilus",            "windows": "explorer"},
    "task manager": {"linux": "gnome-system-monitor","windows": "taskmgr"},
}

WEBSITE_MAP = {
    "google":    "https://www.google.com",
    "youtube":   "https://www.youtube.com",
    "gmail":     "https://mail.google.com",
    "maps":      "https://maps.google.com",
    "github":    "https://github.com",
    "netflix":   "https://www.netflix.com",
    "whatsapp":  "https://web.whatsapp.com",
    "telegram":  "https://web.telegram.org",
    "linkedin":  "https://www.linkedin.com",
    "instagram": "https://www.instagram.com",
    "twitter":   "https://www.twitter.com",
    "reddit":    "https://www.reddit.com",
    "amazon":    "https://www.amazon.in",
    "facebook":  "https://www.facebook.com",
    "meet":      "https://meet.google.com",
    "drive":     "https://drive.google.com",
    "calendar":  "https://calendar.google.com",
    "photos":    "https://photos.google.com",
    "docs":      "https://docs.google.com",
    "sheets":    "https://sheets.google.com",
    "slides":    "https://slides.google.com",
    "notion":    "https://www.notion.so",
    "figma":     "https://www.figma.com",
    "chatgpt":   "https://chat.openai.com",
    "claude":    "https://claude.ai",
    "translate": "https://translate.google.com",
    "weather":   "https://weather.com",
    "news":      "https://news.google.com",
    "maps":      "https://maps.google.com",
    "keep":      "https://keep.google.com",
    "tasks":     "https://tasks.google.com",
}

FOLDER_MAP = {
    "downloads":  os.path.expanduser("~/Downloads"),
    "documents":  os.path.expanduser("~/Documents"),
    "pictures":   os.path.expanduser("~/Pictures"),
    "desktop":    os.path.expanduser("~/Desktop"),
    "music":      os.path.expanduser("~/Music"),
    "videos":     os.path.expanduser("~/Videos"),
}

# ── Quick replies (customise freely) ────────────────────────────────────────────
QUICK_REPLIES = {
    "yes":       "Yes, sounds good!",
    "no":        "No, sorry I can't make it.",
    "busy":      "I'm in a meeting right now, I'll reply shortly.",
    "later":     "Let me get back to you on this soon.",
    "thanks":    "Thank you so much!",
    "welcome":   "You're welcome! Let me know if you need anything else.",
    "on my way": "On my way, be there soon!",
    "sorry":     "Sorry for the delayed response.",
    "ok":        "Okay, got it!",
    "done":      "Done! Let me know if there's anything else.",
}

# ── Macro storage ────────────────────────────────────────────────────────────────
# Saved macros: {name: [(delay_s, event_type, data), ...]}
_MACROS: dict = {}
_MACRO_FILE = os.path.expanduser("~/.face_control_macros.json")


def _load_macros():
    global _MACROS
    if os.path.exists(_MACRO_FILE):
        try:
            with open(_MACRO_FILE) as f:
                _MACROS = json.load(f)
        except Exception:
            _MACROS = {}


def _save_macros():
    try:
        with open(_MACRO_FILE, 'w') as f:
            json.dump(_MACROS, f, indent=2)
    except Exception as e:
        print(f"Macro save error: {e}")


_load_macros()


STANDALONE_MODE_RETURN = {
    "eye": "MODE:EYE",
    "smile": "MODE:SMILE",
    "head": "MODE:HEAD",
    "keyboard": "MODE:KEYBOARD",
}
STANDALONE_MODE_MIN_CONFIDENCE = 0.70

EXPLICIT_MODE_PHRASES = {
    "switch to eye": "MODE:EYE",
    "switch to eye mode": "MODE:EYE",
    "eye mode": "MODE:EYE",
    "activate eye mode": "MODE:EYE",
    "go to eye mode": "MODE:EYE",
    "switch to smile": "MODE:SMILE",
    "switch to smile mode": "MODE:SMILE",
    "smile mode": "MODE:SMILE",
    "activate smile mode": "MODE:SMILE",
    "go to smile mode": "MODE:SMILE",
    "switch to head": "MODE:HEAD",
    "switch to head mode": "MODE:HEAD",
    "head mode": "MODE:HEAD",
    "activate head mode": "MODE:HEAD",
    "go to head mode": "MODE:HEAD",
    "switch to keyboard": "MODE:KEYBOARD",
    "switch to keyboard mode": "MODE:KEYBOARD",
    "keyboard mode": "MODE:KEYBOARD",
    "activate keyboard mode": "MODE:KEYBOARD",
    "go to keyboard mode": "MODE:KEYBOARD",
}

MODE_RETURN_LABELS = {
    "MODE:EYE": "EYE",
    "MODE:SMILE": "SMILE",
    "MODE:HEAD": "HEAD",
    "MODE:KEYBOARD": "KEYBOARD",
    "KEYBOARD": "KEYBOARD",
}


class VoiceCommandController:
    def __init__(
        self,
        cap=None,
        allow_online_fallback: bool = False,
        diagnostics: bool = True,
        captions=None,
    ):
        self.cap = cap
        self.running = False
        self.dictate_mode = False
        self.allow_online_fallback = bool(allow_online_fallback)
        self.diagnostics = bool(diagnostics)

        self._tts_lock   = threading.Lock()
        self._is_speaking = False
        self._tts_end_time = 0.0
        self._tts_guard_sec = 0.35
        self._active_listener = None
        self._pending_command: str | None = None
        self._pending_deadline: float = 0.0
        self._pending_timeout_sec: float = 2.5
        self._pending_confirmation: tuple[str, str, float] | None = None

        if captions is not None:
            self._captions = captions
            self._owns_captions = False
        elif CAPTIONS_AVAILABLE and VoiceCaptionOverlay is not None:
            self._captions = VoiceCaptionOverlay(enabled=True)
            self._owns_captions = True
        else:
            self._captions = None
            self._owns_captions = False
        self._last_action_label: str = ""

        self._timer_thread = None
        self._is_windows = os.name == 'nt'
        self._is_linux   = (hasattr(os, 'uname') and os.uname().sysname == 'Linux')

        # Macro recording state
        self._recording        = False
        self._macro_events: list = []
        self._macro_start_time  = 0.0
        self._mouse_listener    = None
        self._keyboard_listener = None
        self._pending_macro_name: str | None = None

        # pynput keyboard controller for macro playback
        self._kb_ctrl = KbController() if PYNPUT_AVAILABLE else None

        # Universal Windows launcher, native UIAutomation clicking & overlay HUD
        self._app_launcher = WindowsAppLauncher() if WIN_AUTO_AVAILABLE else None
        if self._app_launcher is not None:
            threading.Thread(
                target=self._app_launcher._ensure_loaded,
                name="MotionQAppIndexWarmup",
                daemon=True,
            ).start()
        self._ui_ctrl = WindowsUIController() if WIN_AUTO_AVAILABLE else None
        self._overlay = ScreenOverlayManager() if WIN_AUTO_AVAILABLE else None
        self._ai_resolving = False

    # ══════════════════════════════════════════════════════════════════════
    # TTS
    # ══════════════════════════════════════════════════════════════════════

    def _set_action_label(self, label: str):
        cleaned = " ".join((label or "").strip().rstrip(".").split())
        if cleaned:
            self._last_action_label = cleaned

    def _resolve_mode_switch_command(self, t: str, raw_input: str) -> str | None:
        """
        Return explicit mode token ('MODE:EYE', 'MODE:SMILE', 'MODE:HEAD',
        'MODE:KEYBOARD') only for explicit switch commands or confident
        standalone single-word mode utterances. Never triggers inside longer
        sentences or from low-confidence misrecognitions such as 'i' -> 'eye'.
        """
        if t in EXPLICIT_MODE_PHRASES:
            return EXPLICIT_MODE_PHRASES[t]

        if t not in STANDALONE_MODE_RETURN:
            return None

        raw_norm = normalize_command_text(raw_input)
        if raw_norm != t:
            print(f"🚫 Rejected standalone mode switch: raw='{raw_norm}' != '{t}'")
            return None

        if self._active_listener is not None:
            meta = getattr(self._active_listener, "last_utterance_meta", None) or {}
            conf = meta.get("conf")
            if conf is not None and conf < STANDALONE_MODE_MIN_CONFIDENCE:
                print(
                    f"🚫 Rejected low-confidence mode switch '{t}' "
                    f"(conf={conf:.2f} < {STANDALONE_MODE_MIN_CONFIDENCE:.2f})"
                )
                return None

        return STANDALONE_MODE_RETURN[t]

    def is_mic_suppressed(self) -> bool:
        """True while TTS is speaking or within the short post-TTS echo window."""
        return self._is_speaking or (
            (time.monotonic() - self._tts_end_time) < self._tts_guard_sec
        )

    def speak(self, text: str):
        print(f"🔊 {text}")
        if text and "command not recognised" not in text.lower():
            if not self._last_action_label:
                self._set_action_label(text)
        if not TTS_AVAILABLE:
            return

        def _speak():
            with self._tts_lock:
                self._is_speaking = True
                com_initialized = False
                engine = None
                try:
                    try:
                        import pythoncom
                        pythoncom.CoInitialize()
                        com_initialized = True
                    except ImportError:
                        pass
                    engine = pyttsx3.init()
                    engine.setProperty('rate', 165)
                    engine.setProperty('volume', 0.9)
                    engine.say(text)
                    engine.runAndWait()
                except Exception as e:
                    print(f"TTS error: {e}")
                finally:
                    if engine is not None:
                        try:
                            engine.stop()
                        except Exception:
                            pass
                    if com_initialized:
                        try:
                            import pythoncom
                            pythoncom.CoUninitialize()
                        except Exception:
                            pass
                    self._tts_end_time = time.monotonic()
                    self._is_speaking = False

        threading.Thread(target=_speak, daemon=True).start()

    # ══════════════════════════════════════════════════════════════════════
    # Platform helpers
    # ══════════════════════════════════════════════════════════════════════

    def _run(self, cmd_linux: str, cmd_windows: str | None = None):
        try:
            if self._is_windows and cmd_windows:
                subprocess.Popen(cmd_windows, shell=True)
            else:
                subprocess.Popen(cmd_linux, shell=True)
        except Exception as e:
            print(f"❌ Command error: {e}")

    def _open_folder(self, path: str):
        if self._is_windows:
            self._run(f'explorer "{path}"')
        else:
            self._run(f'xdg-open "{path}"')

    def _hotkey(self, *keys):
        if PYAUTOGUI_AVAILABLE:
            pyautogui.hotkey(*keys)

    def _type_text(self, text: str):
        if not text:
            return
        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if line:
                typed = False
                if not line.isascii():
                    try:
                        import pyperclip
                        pyperclip.copy(line)
                        if PYAUTOGUI_AVAILABLE:
                            pyautogui.hotkey("ctrl", "v")
                            typed = True
                    except Exception:
                        typed = False
                if not typed and self._kb_ctrl is not None:
                    try:
                        self._kb_ctrl.type(line)
                        typed = True
                    except Exception:
                        typed = False
                if not typed and PYAUTOGUI_AVAILABLE:
                    if line.isascii():
                        pyautogui.typewrite(line, interval=0.015)
                    else:
                        ascii_line = line.encode("ascii", "ignore").decode("ascii")
                        if ascii_line:
                            pyautogui.typewrite(ascii_line, interval=0.015)
            if idx < len(lines) - 1:
                if self._kb_ctrl is not None:
                    try:
                        self._kb_ctrl.press(PKey.enter)
                        self._kb_ctrl.release(PKey.enter)
                    except Exception:
                        if PYAUTOGUI_AVAILABLE:
                            pyautogui.press("enter")
                elif PYAUTOGUI_AVAILABLE:
                    pyautogui.press("enter")
        self.speak(f"Typed: {text}")

    def _run_confirmed_action(self, action: str, payload: str = "") -> bool:
        """Execute a previously confirmed destructive or sensitive operation."""
        if action == "shutdown":
            self._set_action_label("Shutting down")
            self.speak("Confirmed. Shutting down now.")
            if self._is_windows:
                self._run("shutdown /s /t 0")
            else:
                self._run("shutdown -h now")
            return True
        if action == "restart":
            self._set_action_label("Restarting")
            self.speak("Confirmed. Restarting now.")
            if self._is_windows:
                self._run("shutdown /r /t 0")
            else:
                self._run("reboot")
            return True
        if action == "empty_trash":
            self._set_action_label("Emptying recycle bin")
            if self._is_windows:
                self._run('PowerShell -Command "Clear-RecycleBin -Force"')
            else:
                self._run("gio trash --empty")
            self.speak("Trash emptied.")
            return True
        if action == "delete_macro":
            if payload in _MACROS:
                del _MACROS[payload]
                _save_macros()
                self.speak(f"Macro '{payload}' deleted.")
            else:
                self.speak(f"No macro named {payload}.")
            return True
        if action == "wifi_off":
            self._run(
                "nmcli radio wifi off",
                "netsh interface set interface Wi-Fi disable",
            )
            self.speak("Wi-Fi off.")
            return True
        return False

    # ══════════════════════════════════════════════════════════════════════
    # Main command dispatcher
    # ══════════════════════════════════════════════════════════════════════

    def execute(self, text: str, allow_ai: bool = True):
        """
        Dispatch a voice command.
        Returns True           → handled
                False          → unrecognised
                'EXIT'         → exit voice mode
                'STOP_MOTIONQ' → exit full MotionQ application
                'KEYBOARD'     → switch to virtual keyboard
        """
        raw_input = (text or "").strip()
        self._last_action_label = ""
        if is_stop_motionq_phrase(raw_input):
            self._pending_command = None
            self._pending_confirmation = None
            self.dictate_mode = False
            self._set_action_label("Stopping MotionQ")
            self.speak("Stopping MotionQ.")
            return 'STOP_MOTIONQ'

        if self._pending_confirmation is not None and not self.dictate_mode:
            action, payload, deadline = self._pending_confirmation
            norm_conf = normalize_command_text(raw_input)
            if time.monotonic() <= deadline:
                if norm_conf in {"confirm", "yes", "proceed", "ok", "haan", "ha", "ho", "confirm it"}:
                    self._pending_confirmation = None
                    return self._run_confirmed_action(action, payload)
                if norm_conf in {"cancel", "no", "abort", "stop", "nako", "cancel it", "never mind"}:
                    self._pending_confirmation = None
                    self._set_action_label("Action cancelled")
                    self.speak("Cancelled.")
                    return True
            self._pending_confirmation = None

        if self.dictate_mode:
            t_dict = normalize_command_text(raw_input)
            self._pending_command = None
            if any(k in t_dict for k in ["stop voice", "exit voice", "quit voice",
                                           "face control", "back to face"]):
                self.dictate_mode = False
                self._set_action_label("Returning to face control")
                self.speak("Switching back to face control.")
                return 'EXIT'
            t_dict_conv = normalize_conversational_command(raw_input)
            if t_dict_conv in EXPLICIT_MODE_PHRASES:
                mode_ret = EXPLICIT_MODE_PHRASES[t_dict_conv]
                self.dictate_mode = False
                label = MODE_RETURN_LABELS[mode_ret].lower()
                self._set_action_label(f"Switching to {label} mode")
                self.speak(f"Switching to {label} mode.")
                return mode_ret
            if t_dict_conv in ("show captions", "show subtitles"):
                self._set_action_label("Live captions enabled")
                if self._captions is not None:
                    self._captions.show()
                self.speak("Captions shown.")
                return True
            if t_dict_conv in ("hide captions", "hide subtitles"):
                self._set_action_label("Live captions hidden")
                self.speak("Captions hidden.")
                if self._captions is not None:
                    self._captions.hide()
                return True
            if "stop dictating" in t_dict or "stop dictation" in t_dict or "exit dictation" in t_dict:
                self.dictate_mode = False
                self._set_action_label("Dictation off")
                print("\n🟢 [DICTATION OFF] Voice commands active.\n")
                self.speak("Dictation off. Voice commands active.")
                return True
            if "dictate" in t_dict or "dictation mode" in t_dict:
                self.dictate_mode = False
                self._set_action_label("Dictation off")
                print("\n🟢 [DICTATION OFF] Voice commands active.\n")
                self.speak("Dictation mode off. Voice commands active.")
                return True
            last_engine = (
                getattr(self._active_listener, "last_engine", None)
                if self._active_listener is not None
                else None
            )
            if last_engine == "Sarvam":
                formatted = raw_input
            else:
                formatted = _deterministic_cleanup(raw_input) if "\n" not in raw_input else raw_input
            print(f"📝 [DICTATION ACTIVE — say 'stop dictation' to exit] Typing: '{formatted}'")
            self._set_action_label("Typing dictated text")
            self._type_text(formatted)
            return True

        t = normalize_conversational_command(raw_input)
        print(f"🗣️  '{t}'")
        if not t:
            return False

        # ── Incomplete command continuation window ─────────────────────────
        now_mono = time.monotonic()
        if self._pending_command is not None and now_mono > self._pending_deadline:
            print(f"⏳ Pending command expired: '{self._pending_command}'")
            self._pending_command = None

        if self._pending_command is not None:
            pending = self._pending_command
            staged = f"{pending} {t}"
            if pending == "open" and (t in WEBSITE_MAP or t in APP_MAP or t in FOLDER_MAP):
                self._pending_command = None
                t = f"open {t}"
                print(f"🔗 Combined pending command → '{t}'")
            elif pending in CLOSED_COMPOUND_HEADS and is_valid_compound_completion(pending, staged):
                self._pending_command = None
                t = staged
                print(f"🔗 Combined pending command → '{t}'")
            elif is_incomplete_command(staged):
                self._pending_command = staged
                return True
            elif is_incomplete_command(t):
                self._pending_command = t
                self._pending_deadline = now_mono + self._pending_timeout_sec
                return True
            elif is_independent_command(t):
                self._pending_command = None
            else:
                combined = t if t.startswith(pending + " ") else staged
                if is_incomplete_command(combined):
                    self._pending_command = combined
                    return True
                self._pending_command = None
                if pending in CLOSED_COMPOUND_HEADS and not is_valid_compound_completion(pending, combined):
                    print(f"🚫 Ignored incomplete combination: '{combined}'")
                    return False
                t = combined
                print(f"🔗 Combined pending command → '{t}'")

        if is_incomplete_command(t):
            self._pending_command = t
            self._pending_deadline = now_mono + self._pending_timeout_sec
            self._set_action_label(f"Waiting to complete: {t}")
            print(
                f"⏳ Holding incomplete command: '{t}' "
                f"(waiting up to {self._pending_timeout_sec:.1f}s for continuation)"
            )
            return True

        # ── Live voice caption overlay controls ─────────────────────────────
        if t in ("show captions", "show subtitles"):
            self._pending_command = None
            self._set_action_label("Live captions shown")
            if self._captions is not None:
                self._captions.show()
            self.speak("Captions shown.")
            return True

        if t in ("hide captions", "hide subtitles"):
            self._pending_command = None
            self._set_action_label("Live captions hidden")
            self.speak("Captions hidden.")
            if self._captions is not None:
                self._captions.hide()
            return True

        # ── Exit voice mode ────────────────────────────────────────────────
        if any(k in t for k in ["stop voice", "exit voice", "quit voice",
                                  "face control", "back to face"]):
            self._pending_command = None
            self.dictate_mode = False
            self._set_action_label("Returning to face control")
            self.speak("Switching back to face control.")
            return 'EXIT'

        # ── Direct voice-to-mode switching (EYE / SMILE / HEAD / KEYBOARD) ──
        mode_switch = self._resolve_mode_switch_command(t, raw_input)
        if mode_switch is not None:
            self._pending_command = None
            self.dictate_mode = False
            mode_label = MODE_RETURN_LABELS[mode_switch].lower()
            self._set_action_label(f"Switching to {mode_label} mode")
            self.speak(f"Switching to {mode_label} mode.")
            return mode_switch

        # ── Open on-screen keyboard ────────────────────────────────────────
        if "open keyboard" in t or "virtual keyboard" in t or "on screen keyboard" in t:
            self._pending_command = None
            self._set_action_label("Opening virtual keyboard")
            self.speak("Opening virtual keyboard.")
            return 'KEYBOARD'

        # ── Dictation toggle ───────────────────────────────────────────────
        if "stop dictating" in t or "stop dictation" in t or "exit dictation" in t:
            self._pending_command = None
            self.speak("Dictation is already off.")
            return True

        if "dictate" in t or "dictation mode" in t:
            self._pending_command = None
            self.dictate_mode = True
            print("\n🟡 [DICTATION ON] Speech will be typed. Say 'stop dictation' to return to commands.\n")
            self.speak("Dictation mode on. Say stop dictation to return to commands.")
            return True

        # ── Overlay HUD (numbered elements / mouse-grid) & quiz options ─────
        if self._handle_overlay_and_tests(t):
            return True

        # ── Smart click by text on screen ──────────────────────────────────
        if t.startswith("click on ") or (
            t.startswith("click ") and t != "click on" and len(t.split()) >= 2
            and t.split()[1] not in ("here",)
        ):
            target = (t[9:] if t.startswith("click on ") else t[6:]).strip()
            if not target:
                return False
            self._smart_click(target)
            return True

        # ── Screen reader ──────────────────────────────────────────────────
        if any(k in t for k in ["read page", "read screen", "read this",
                                  "read aloud", "what does it say"]):
            self._read_screen()
            return True

        # ── Window / app switching ─────────────────────────────────────────
        if t.startswith("switch to ") or t.startswith("focus ") or t.startswith("go to window "):
            app = (t.replace("switch to ", "")
                    .replace("focus ", "")
                    .replace("go to window ", "").strip())
            self._switch_window(app)
            return True

        # ── Quick replies ──────────────────────────────────────────────────
        if t.startswith("quick reply ") or t.startswith("send quick "):
            key = t.replace("quick reply ", "").replace("send quick ", "").strip()
            self._quick_reply(key)
            return True

        if "add quick reply" in t or "save reply" in t:
            # Syntax: "add quick reply [key] as [message]"
            m = re.search(r'(?:add quick reply|save reply)\s+(.+?)\s+as\s+(.+)', t)
            if m:
                rkey, rval = m.group(1).strip(), m.group(2).strip()
                QUICK_REPLIES[rkey] = rval
                self.speak(f"Quick reply '{rkey}' saved.")
            else:
                self.speak("Say: add quick reply [key] as [message].")
            return True

        if "list quick replies" in t or "show quick replies" in t:
            keys = ", ".join(QUICK_REPLIES.keys())
            self.speak(f"Quick reply keys: {keys}.")
            return True

        # ── Macro recording ────────────────────────────────────────────────
        if ("record macro" in t or "start recording" in t or "start macro" in t):
            # Optional name: "record macro morning routine"
            name = (t.replace("record macro", "")
                     .replace("start recording", "")
                     .replace("start macro", "").strip()) or None
            self._start_macro(name)
            return True

        if ("stop recording" in t or "stop macro" in t) and self._recording:
            name_match = re.search(r'(?:stop recording|stop macro)\s*(.*)', t)
            name = name_match.group(1).strip() if name_match else None
            self._stop_macro(name)
            return True

        if t.startswith("run macro ") or t.startswith("play macro "):
            name = t.replace("run macro ", "").replace("play macro ", "").strip()
            self._play_macro(name)
            return True

        if "list macros" in t or "show macros" in t:
            if _MACROS:
                self.speak("Saved macros: " + ", ".join(_MACROS.keys()))
            else:
                self.speak("No macros saved yet.")
            return True

        if t.startswith("delete macro "):
            name = t.replace("delete macro ", "").strip()
            if name in _MACROS:
                self._pending_confirmation = ("delete_macro", name, time.monotonic() + 10.0)
                self._set_action_label(f"Confirm delete macro {name}?")
                self.speak(f"Delete macro {name}? Say confirm to proceed or cancel to abort.")
            else:
                self.speak(f"No macro named {name}.")
            return True

        # ── Tab management ─────────────────────────────────────────────────
        if t.startswith("go to tab "):
            raw = t.replace("go to tab ", "").strip()
            # Try numeric first
            if raw.isdigit():
                n = int(raw)
                if 1 <= n <= 9:
                    self._hotkey("ctrl", str(n))
                    self.speak(f"Tab {n}.")
                else:
                    self.speak("Tab numbers 1 through 9 only.")
            else:
                # "go to tab gmail" → find tab by OCR (best-effort)
                self.speak(f"Switching to {raw} tab.")
                self._smart_click(raw)  # Try OCR click on tab bar text
            return True

        if "list tabs" in t or "show tabs" in t:
            self.speak("Reading tab bar.")
            self._read_region_top()
            return True

        if "open last closed tab" in t or "reopen tab" in t or "restore tab" in t:
            self._hotkey("ctrl", "shift", "t")
            self.speak("Last closed tab restored.")
            return True

        if "pin tab" in t:
            if PYAUTOGUI_AVAILABLE:
                # Right-click the current tab area and press P for pin
                pyautogui.hotkey("ctrl", "l")       # focus address bar
                time.sleep(0.2)
                pyautogui.hotkey("escape")
                pyautogui.hotkey("ctrl", "shift", "p")
            self.speak("Tab pinned.")
            return True

        if "duplicate tab" in t:
            self._hotkey("ctrl", "l")
            time.sleep(0.15)
            if PYAUTOGUI_AVAILABLE:
                pyautogui.hotkey("alt", "enter")
            self.speak("Tab duplicated.")
            return True

        if "mute tab" in t or "mute this tab" in t:
            # Chrome: right-click tab → mute is not directly keyboardable without extension
            self.speak("Tab muting requires a browser extension for full support.")
            return True

        # ── Clipboard management ───────────────────────────────────────────
        if "clear clipboard" in t or "empty clipboard" in t:
            try:
                if PYAUTOGUI_AVAILABLE:
                    import subprocess
                    if self._is_windows:
                        subprocess.run("echo.|clip", shell=True)
                    else:
                        subprocess.run("xclip -selection clipboard /dev/null",
                                       shell=True, capture_output=True)
                self.speak("Clipboard cleared.")
            except Exception:
                self.speak("Could not clear clipboard.")
            return True

        if "show clipboard" in t or "clipboard history" in t:
            if self._is_windows:
                self._hotkey("win", "v")
            else:
                self.speak("Clipboard history requires a clipboard manager on Linux.")
            return True

        if "copy all" in t:
            self._hotkey("ctrl", "a")
            time.sleep(0.1)
            self._hotkey("ctrl", "c")
            self.speak("All selected and copied.")
            return True

        # ── Browser & universal app launcher ───────────────────────────────
        if "refresh apps" in t or "rescan apps" in t:
            if self._app_launcher is not None:
                cnt = self._app_launcher.refresh_cache()
                self.speak(f"App index refreshed. Found {cnt} apps.")
            return True

        if t.startswith("open "):
            target = t[5:].strip()
            if self._open_target(target):
                return True

        if t.startswith("search for ") or t.startswith("search "):
            query = (t[11:] if t.startswith("search for ") else t[7:]).strip()
            if not query:
                return False
            webbrowser.open(f"https://www.google.com/search?q={query.replace(' ', '+')}")
            self.speak(f"Searching for {query}.")
            return True

        if t.startswith("youtube ") or t.startswith("search youtube "):
            if t.startswith("search youtube for "):
                query = t[19:].strip()
            elif t.startswith("search youtube "):
                query = t[15:].strip()
            else:
                query = t[8:].strip()
            if not query:
                return False
            self._search_youtube(query)
            return True

        if t.startswith("play ") and t not in (
            "play video", "play music", "play song", "play pause",
            "play next", "play previous", "play presentation",
        ) and not t.startswith("play macro "):
            query = t[5:].strip()
            query = re.sub(r"\s+(?:on|in)\s+youtube$", "", query).strip()
            if query:
                self._search_youtube(query)
                return True

        # ── YouTube, Docs & PowerPoint hands-free workflows ────────────────
        if self._handle_youtube_docs_ppt(t):
            return True

        if "new tab" in t:
            self._hotkey("ctrl", "t")
            self.speak("New tab.")
            return True
        if "close tab" in t:
            self._hotkey("ctrl", "w")
            self.speak("Tab closed.")
            return True
        if "next tab" in t or "tab right" in t:
            self._hotkey("ctrl", "tab")
            return True
        if "previous tab" in t or "tab left" in t:
            self._hotkey("ctrl", "shift", "tab")
            return True
        if "go back" in t or "browser back" in t:
            self._hotkey("alt", "left")
            return True
        if "go forward" in t or "browser forward" in t:
            self._hotkey("alt", "right")
            return True
        if "refresh" in t or "reload" in t:
            self._hotkey("ctrl", "r")
            return True
        if "hard refresh" in t or "force refresh" in t:
            self._hotkey("ctrl", "shift", "r")
            return True
        if "bookmark" in t and "open" not in t:
            self._hotkey("ctrl", "d")
            self.speak("Bookmarked.")
            return True
        if "open bookmarks" in t:
            self._hotkey("ctrl", "shift", "o")
            return True
        if "full screen" in t or "fullscreen" in t:
            self._hotkey("f11")
            return True
        if "zoom in" in t:
            self._hotkey("ctrl", "+")
            return True
        if "zoom out" in t:
            self._hotkey("ctrl", "-")
            return True
        if "reset zoom" in t or "default zoom" in t:
            self._hotkey("ctrl", "0")
            return True
        if "clear history" in t or "clear browsing" in t:
            self._hotkey("ctrl", "shift", "delete")
            self.speak("Opening clear browsing data.")
            return True
        if "developer tools" in t or "inspect element" in t:
            self._hotkey("f12")
            return True

        # ── Scrolling ──────────────────────────────────────────────────────
        if "scroll up" in t or "page up" in t:
            clicks = 15 if any(k in t for k in ("a lot", "way up", "much")) else 5
            if PYAUTOGUI_AVAILABLE:
                pyautogui.scroll(clicks)
            return True
        if "scroll down" in t or "page down" in t:
            clicks = 15 if any(k in t for k in ("a lot", "way down", "much")) else 5
            if PYAUTOGUI_AVAILABLE:
                pyautogui.scroll(-clicks)
            return True
        if "scroll top" in t or "go to top" in t:
            self._hotkey("ctrl", "home")
            return True
        if "scroll bottom" in t or "go to bottom" in t:
            self._hotkey("ctrl", "end")
            return True

        # ── Mouse controls ─────────────────────────────────────────────────
        if t in ("click", "left click"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.click()
            return True
        if "right click" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.rightClick()
            return True
        if "double click" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.doubleClick()
            return True
        if "middle click" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.middleClick()
            return True
        if t.startswith("move mouse "):
            self._move_mouse(t)
            return True
        if "move mouse center" in t or "mouse center" in t:
            if PYAUTOGUI_AVAILABLE:
                sw, sh = pyautogui.size()
                pyautogui.moveTo(sw // 2, sh // 2, duration=0.3)
            return True
        if "move mouse top right" in t:
            if PYAUTOGUI_AVAILABLE:
                sw, sh = pyautogui.size()
                pyautogui.moveTo(sw - 50, 50, duration=0.3)
            return True
        if "move mouse top left" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.moveTo(50, 50, duration=0.3)
            return True
        if "move mouse bottom" in t:
            if PYAUTOGUI_AVAILABLE:
                sw, sh = pyautogui.size()
                pyautogui.moveTo(sw // 2, sh - 50, duration=0.3)
            return True

        # ── Keyboard shortcuts ─────────────────────────────────────────────
        if "copy" in t and "paste" not in t:
            self._hotkey("ctrl", "c")
            self.speak("Copied.")
            return True
        if "paste" in t:
            self._hotkey("ctrl", "v")
            self.speak("Pasted.")
            return True
        if "cut" in t:
            self._hotkey("ctrl", "x")
            return True
        if "undo" in t and "redo" not in t:
            self._hotkey("ctrl", "z")
            return True
        if "redo" in t:
            self._hotkey("ctrl", "y")
            return True
        if "select all" in t:
            self._hotkey("ctrl", "a")
            return True
        if t in ("find", "open find"):
            self._hotkey("ctrl", "f")
            return True
        if "save file" in t or ("save" in t and len(t) < 12):
            self._hotkey("ctrl", "s")
            self.speak("Saved.")
            return True
        if "save as" in t:
            self._hotkey("ctrl", "shift", "s")
            return True
        if "print" in t:
            self._hotkey("ctrl", "p")
            return True
        if "press enter" in t or "hit enter" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("enter")
            return True
        if "press escape" in t or t == "escape" or "press esc" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("escape")
            return True
        if "press space" in t or "press spacebar" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("space")
            return True
        if "press tab" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("tab")
            return True
        if "press backspace" in t or "delete word" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("backspace")
            return True
        if "press delete" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("delete")
            return True

        # ── Email intent before generic 'write <text>' typing ──────────────
        if (
            "compose email" in t
            or "new email" in t
            or "write email" in t
            or "write an email" in t
            or "draft email" in t
            or "draft an email" in t
        ):
            webbrowser.open("https://mail.google.com/mail/u/0/#compose")
            self._set_action_label("Opening email composer")
            self.speak("Opening email composer.")
            return True

        # ── Typing ─────────────────────────────────────────────────────────
        if t.startswith("type "):
            self._type_text(t[5:].strip())
            return True
        if t.startswith("write "):
            self._type_text(t[6:].strip())
            return True

        # ── Window management ──────────────────────────────────────────────
        if "minimize" in t or "minimise" in t:
            if self._is_windows:
                self._hotkey("win", "down")
            else:
                self._hotkey("super", "down")
            return True
        if "maximize" in t or "maximise" in t:
            if self._is_windows:
                self._hotkey("win", "up")
            else:
                self._hotkey("super", "up")
            return True
        if "close window" in t or "close app" in t:
            self._hotkey("alt", "f4")
            return True
        if t.startswith("close ") and t not in ("close tab", "close grid"):
            target = t[6:].strip()
            if target:
                self._close_target(target)
                return True
        if "switch window" in t or "alt tab" in t:
            self._hotkey("alt", "tab")
            return True
        if "show desktop" in t:
            if self._is_windows:
                self._hotkey("win", "d")
            else:
                self._hotkey("super", "d")
            return True
        if "snap left" in t or "window left" in t:
            if self._is_windows:
                self._hotkey("win", "left")
            return True
        if "snap right" in t or "window right" in t:
            if self._is_windows:
                self._hotkey("win", "right")
            return True

        # ── Volume & media ─────────────────────────────────────────────────
        if "volume up" in t or "louder" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("volumeup", presses=5)
            return True
        if "volume down" in t or "quieter" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("volumedown", presses=5)
            return True
        if "mute" in t and "unmute" not in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("volumemute")
            self.speak("Muted.")
            return True
        if "unmute" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("volumemute")
            self.speak("Unmuted.")
            return True
        if t in ("play", "play video", "play music", "play song", "resume", "play pause"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("playpause")
            return True
        if "pause" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("playpause")
            return True
        if "next song" in t or "next track" in t or t == "next":
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("nexttrack")
            return True
        if "previous song" in t or "previous track" in t or t == "previous":
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("prevtrack")
            return True

        # ── Productivity ───────────────────────────────────────────────────
        if "new google doc" in t or "new doc" in t:
            webbrowser.open("https://docs.new")
            self.speak("Opening new Google Doc.")
            return True
        if "new google sheet" in t or "new sheet" in t:
            webbrowser.open("https://sheets.new")
            self.speak("Opening new Google Sheet.")
            return True
        if "new google slide" in t or "new presentation" in t:
            webbrowser.open("https://slides.new")
            self.speak("Opening new Google Slides.")
            return True
        if t.startswith("translate "):
            query = t[10:].strip()
            webbrowser.open(
                f"https://translate.google.com/?text={query.replace(' ', '+')}&op=translate"
            )
            self.speak(f"Translating: {query}.")
            return True
        if t.startswith("define ") or t.startswith("definition of ") or t.startswith("meaning of "):
            word = (t.replace("define ", "")
                     .replace("definition of ", "")
                     .replace("meaning of ", "").strip())
            webbrowser.open(f"https://www.google.com/search?q=define+{word}")
            self.speak(f"Looking up: {word}.")
            return True
        if "weather" in t and len(t) < 20:
            webbrowser.open("https://weather.com")
            self.speak("Opening weather.")
            return True
        if "news" in t and len(t) < 12:
            webbrowser.open("https://news.google.com")
            self.speak("Opening Google News.")
            return True
        if "calculator" in t and "open" not in t:
            key = "windows" if self._is_windows else "linux"
            self._run(APP_MAP["calculator"][key])
            return True

        # ── Accessibility ──────────────────────────────────────────────────
        if "magnifier" in t or "open magnifier" in t:
            if self._is_windows:
                self._run("magnify", "magnify")
            else:
                self._run("gnome-magnifier")
            self.speak("Magnifier opened.")
            return True

        if "narrator on" in t or "turn on narrator" in t:
            if self._is_windows:
                self._run("narrator", "narrator")
            else:
                self._run("orca")
            self.speak("Narrator started.")
            return True
        if "narrator off" in t or "turn off narrator" in t:
            if self._is_windows:
                subprocess.run("taskkill /f /im narrator.exe", shell=True)
            else:
                subprocess.run("pkill orca", shell=True)
            self.speak("Narrator stopped.")
            return True

        if "high contrast" in t or "toggle contrast" in t:
            if self._is_windows:
                # Toggle high contrast via left Alt+left Shift+Print Screen
                self._hotkey("lalt", "lshift", "printscreen")
            else:
                self._run("gsettings set org.gnome.desktop.interface gtk-theme 'HighContrast'")
            self.speak("High contrast toggled.")
            return True

        if "bigger text" in t or "increase text size" in t or "larger font" in t:
            if self._is_windows:
                webbrowser.open("ms-settings:easeofaccess-display")
            else:
                self._run("gnome-control-center universal-access")
            self.speak("Opening text size settings.")
            return True

        if "sticky keys" in t:
            if self._is_windows:
                webbrowser.open("ms-settings:easeofaccess-keyboard")
            self.speak("Opening keyboard accessibility settings.")
            return True

        if t.startswith("zoom page "):
            # "zoom page 150" → set browser zoom level
            raw = t.replace("zoom page ", "").strip()
            if raw.isdigit():
                level = int(raw)
                self.speak(f"Browser zoom is controlled by Ctrl + or Ctrl minus. Setting {level} percent.")
                # Best we can do: use Ctrl+0 to reset then zoom in/out
                self._hotkey("ctrl", "0")
                if level > 100:
                    steps = max(1, (level - 100) // 10)
                    for _ in range(steps):
                        self._hotkey("ctrl", "+")
                elif level < 100:
                    steps = max(1, (100 - level) // 10)
                    for _ in range(steps):
                        self._hotkey("ctrl", "-")
            return True

        if "on screen keyboard" in t or "accessibility keyboard" in t:
            if self._is_windows:
                self._run("osk", "osk")
            else:
                self._run("onboard")
            return True

        # ── System ─────────────────────────────────────────────────────────
        if "screenshot" in t or "take screenshot" in t or "screen shot" in t:
            self._take_screenshot()
            return True
        if "take photo" in t or "take picture" in t or "capture photo" in t:
            self._take_photo()
            return True
        if "lock screen" in t or "lock computer" in t:
            if self._is_windows:
                self._run("rundll32.exe user32.dll, LockWorkStation")
            else:
                self._run("loginctl lock-session")
            self.speak("Locking screen.")
            return True
        if "shutdown" in t or "shut down" in t:
            self._pending_confirmation = ("shutdown", "", time.monotonic() + 10.0)
            self._set_action_label("Confirm shutdown?")
            self.speak("Shut down this computer? Say confirm to proceed or cancel to abort.")
            return True
        if "restart" in t or "reboot" in t:
            self._pending_confirmation = ("restart", "", time.monotonic() + 10.0)
            self._set_action_label("Confirm restart?")
            self.speak("Restart this computer? Say confirm to proceed or cancel to abort.")
            return True
        if "sleep" in t and "timer" not in t:
            if self._is_windows:
                self._run("rundll32.exe powrprof.dll,SetSuspendState 0,1,0")
            else:
                self._run("systemctl suspend")
            return True
        if "wifi on" in t or "turn on wifi" in t:
            self._run("nmcli radio wifi on",
                      "netsh interface set interface Wi-Fi enable")
            self.speak("Wi-Fi on.")
            return True
        if "wifi off" in t or "turn off wifi" in t:
            self._pending_confirmation = ("wifi_off", "", time.monotonic() + 10.0)
            self._set_action_label("Confirm Wi-Fi off?")
            self.speak("Turn off Wi-Fi? Say confirm to proceed or cancel to abort.")
            return True
        if "battery" in t:
            self._report_battery()
            return True
        if "disk" in t and ("usage" in t or "space" in t):
            self._report_disk()
            return True
        if "task manager" in t:
            if self._is_windows:
                self._hotkey("ctrl", "shift", "esc")
            else:
                self._run("gnome-system-monitor")
            self.speak("Opening task manager.")
            return True

        # ── Time / date / timers ───────────────────────────────────────────
        if "time" in t and len(t) < 12:
            import datetime
            now = datetime.datetime.now().strftime("%I:%M %p")
            self.speak(f"It is {now}.")
            return True
        if "date" in t and len(t) < 12:
            import datetime
            today = datetime.datetime.now().strftime("%A, %B %d")
            self.speak(f"Today is {today}.")
            return True
        if t.startswith("set alarm") or t.startswith("alarm at"):
            alarm_time = (t.replace("set alarm", "")
                           .replace("alarm at", "").strip())
            self._set_alarm(alarm_time)
            return True
        if (t.startswith("set timer") or t.startswith("start timer")
                or "minute timer" in t or "second timer" in t):
            self._parse_and_set_timer(t)
            return True
        if t.startswith("remind me") or t.startswith("reminder"):
            reminder_text = (t.replace("remind me to", "")
                               .replace("remind me", "")
                               .replace("reminder", "").strip())
            self.speak(f"Reminder set: {reminder_text}.")
            webbrowser.open(
                f"https://calendar.google.com/calendar/r/eventedit"
                f"?text={reminder_text.replace(' ', '+')}"
            )
            return True

        # ── Email ──────────────────────────────────────────────────────────
        if "compose email" in t or "new email" in t or "write email" in t:
            webbrowser.open("https://mail.google.com/mail/u/0/#compose")
            self.speak("Opening email composer.")
            return True
        if "check inbox" in t or "check email" in t or "open inbox" in t:
            webbrowser.open("https://mail.google.com")
            self.speak("Opening inbox.")
            return True
        if "reply email" in t or "reply to email" in t:
            self._hotkey("r")
            return True
        if t.startswith("send email to ") or t.startswith("email "):
            name = (t.replace("send email to ", "")
                     .replace("email ", "").strip())
            self._compose_email(name)
            return True

        # ── Messaging ──────────────────────────────────────────────────────
        if t.startswith("whatsapp ") or t.startswith("message "):
            name = (t.replace("whatsapp ", "")
                     .replace("message ", "").strip())
            self._open_whatsapp_chat(name)
            return True
        if "open telegram" in t:
            webbrowser.open("https://web.telegram.org")
            return True
        if t.startswith("call ") or t.startswith("video call "):
            name = (t.replace("video call ", "")
                     .replace("call ", "").strip())
            self._initiate_call(name)
            return True
        if "zoom meeting" in t or "open zoom" in t:
            key = "windows" if self._is_windows else "linux"
            self._run(APP_MAP.get("zoom", {}).get(key, "zoom"))
            return True
        if "google meet" in t:
            webbrowser.open("https://meet.google.com")
            return True
        if "schedule meeting" in t or "add event" in t:
            title = (t.replace("schedule meeting ", "")
                      .replace("add event ", "").strip())
            webbrowser.open(
                f"https://calendar.google.com/calendar/r/eventedit"
                f"?text={title.replace(' ', '+')}"
            )
            self.speak(f"Opening calendar for: {title}.")
            return True

        # ── Files ──────────────────────────────────────────────────────────
        if "new folder" in t or "create folder" in t:
            self._hotkey("ctrl", "shift", "n")
            return True
        if "new file" in t:
            self._hotkey("ctrl", "n")
            return True
        if "rename" in t:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("f2")
            return True
        if "empty trash" in t or "empty recycle bin" in t:
            self._pending_confirmation = ("empty_trash", "", time.monotonic() + 10.0)
            self._set_action_label("Confirm empty recycle bin?")
            self.speak("Empty recycle bin? Say confirm to proceed or cancel to abort.")
            return True
        if "open recycle bin" in t or "open trash" in t:
            if self._is_windows:
                self._run("explorer shell:RecycleBinFolder")
            else:
                self._open_folder(os.path.expanduser("~/.local/share/Trash"))
            return True

        # ── Help ───────────────────────────────────────────────────────────
        if "help" in t or "what can you do" in t or "commands" in t:
            self.speak(
                "You can say: open any app, search, youtube, click any button, "
                "show numbers, show grid, select option A B C D, "
                "new slide, next slide, bold, bullet list, read screen, "
                "dictate, switch to any window, and stop motionq to return to standby."
            )
            return True

        if allow_ai and not self._ai_resolving and self._try_natural_ai_fallback(raw_input):
            return True

        return False

    # ══════════════════════════════════════════════════════════════════════
    # Universal Windows app launcher, UIA overlays, YouTube / Docs / PPT / Tests
    # ══════════════════════════════════════════════════════════════════════

    def _active_window_title(self) -> str:
        if PYGETWINDOW_AVAILABLE:
            try:
                win = gw.getActiveWindow()
                if win and win.title:
                    return win.title.lower()
            except Exception:
                pass
        return ""

    def _search_youtube(self, query: str) -> None:
        """Open YouTube search results for the spoken query."""
        from urllib.parse import quote_plus

        cleaned = " ".join((query or "").strip().split())
        if not cleaned:
            return
        url = f"https://www.youtube.com/results?search_query={quote_plus(cleaned)}"
        webbrowser.open(url)
        self._set_action_label(f"YouTube search: {cleaned}")
        self.speak(f"Showing YouTube videos for {cleaned}.")

    def _close_target(self, target: str) -> bool:
        """Gracefully close any matching open app/window by name."""
        raw_target = " ".join((target or "").lower().strip().split())
        if not raw_target:
            return False

        aliases = {
            "notepad": ("notepad", "notepad.exe"),
            "chrome": ("chrome", "chrome.exe"),
            "google chrome": ("chrome", "chrome.exe"),
            "edge": ("edge", "msedge.exe"),
            "microsoft edge": ("edge", "msedge.exe"),
            "firefox": ("firefox", "firefox.exe"),
            "vscode": ("visual studio code", "Code.exe"),
            "vs code": ("visual studio code", "Code.exe"),
            "code": ("visual studio code", "Code.exe"),
            "calculator": ("calculator", "CalculatorApp.exe"),
            "calc": ("calculator", "CalculatorApp.exe"),
            "spotify": ("spotify", "Spotify.exe"),
            "vlc": ("vlc", "vlc.exe"),
            "word": ("word", "WINWORD.EXE"),
            "ms word": ("word", "WINWORD.EXE"),
            "microsoft word": ("word", "WINWORD.EXE"),
            "excel": ("excel", "EXCEL.EXE"),
            "ms excel": ("excel", "EXCEL.EXE"),
            "microsoft excel": ("excel", "EXCEL.EXE"),
            "powerpoint": ("powerpoint", "POWERPNT.EXE"),
            "ms powerpoint": ("powerpoint", "POWERPNT.EXE"),
            "ppt": ("powerpoint", "POWERPNT.EXE"),
            "paint": ("paint", "mspaint.exe"),
            "ms paint": ("paint", "mspaint.exe"),
            "terminal": ("terminal", "WindowsTerminal.exe"),
            "windows terminal": ("terminal", "WindowsTerminal.exe"),
            "cmd": ("command prompt", "cmd.exe"),
            "command prompt": ("command prompt", "cmd.exe"),
            "powershell": ("powershell", "powershell.exe"),
            "whatsapp": ("whatsapp", "WhatsApp.exe"),
            "discord": ("discord", "Discord.exe"),
            "slack": ("slack", "slack.exe"),
            "zoom": ("zoom", "Zoom.exe"),
            "task manager": ("task manager", "Taskmgr.exe"),
            "settings": ("settings", "SystemSettings.exe"),
            "youtube": ("youtube", None),
            "files": ("file explorer", None),
            "file manager": ("file explorer", None),
            "explorer": ("file explorer", None),
            "file explorer": ("file explorer", None),
        }

        title_kw, proc_name = aliases.get(raw_target, (raw_target, None))
        closed_any = False

        # 1. Try graceful window close first via pygetwindow
        if PYGETWINDOW_AVAILABLE:
            try:
                for win in gw.getAllWindows():
                    wtitle = (win.title or "").strip()
                    low = wtitle.lower()
                    if not low or "motionq" in low:
                        continue
                    if title_kw in low or raw_target in low:
                        try:
                            win.close()
                            closed_any = True
                        except Exception:
                            pass
            except Exception:
                pass

        if closed_any:
            self._set_action_label(f"Closed {raw_target}")
            self.speak(f"Closed {raw_target}.")
            return True

        # 2. Fallback to safe Windows process close (never kill explorer.exe shell)
        if self._is_windows:
            candidates = []
            if proc_name:
                candidates.append(proc_name)
            elif raw_target not in ("explorer", "files", "file manager", "file explorer"):
                clean_exe = re.sub(r"[^a-z0-9_.-]+", "", raw_target)
                if clean_exe:
                    candidates.append(
                        clean_exe if clean_exe.endswith(".exe") else f"{clean_exe}.exe"
                    )

            for exe in candidates:
                if exe.lower() == "explorer.exe":
                    continue
                res = subprocess.run(
                    ["taskkill", "/IM", exe],
                    capture_output=True,
                    text=True,
                    creationflags=0x08000000,
                )
                if res.returncode == 0:
                    closed_any = True
                    break
                # UWP apps like CalculatorApp.exe / SystemSettings.exe may require /F
                if exe in ("CalculatorApp.exe", "SystemSettings.exe"):
                    res_f = subprocess.run(
                        ["taskkill", "/F", "/IM", exe],
                        capture_output=True,
                        text=True,
                        creationflags=0x08000000,
                    )
                    if res_f.returncode == 0:
                        closed_any = True
                        break
        else:
            clean_name = re.sub(r"[^a-z0-9_.-]+", "", title_kw)
            if clean_name:
                res = subprocess.run(["pkill", "-i", clean_name], capture_output=True)
                closed_any = (res.returncode == 0)

        if closed_any:
            self._set_action_label(f"Closed {raw_target}")
            self.speak(f"Closed {raw_target}.")
            return True

        self.speak(f"Could not find {raw_target} open.")
        return True

    def _open_target(self, target: str) -> bool:
        if not target:
            return False
        if target in WEBSITE_MAP:
            webbrowser.open(WEBSITE_MAP[target])
            self.speak(f"Opening {target}.")
            return True
        for fname, path in FOLDER_MAP.items():
            if fname in target:
                self._open_folder(path)
                self.speak(f"Opening {fname}.")
                return True
        if self._is_windows and self._app_launcher is not None:
            ok, resolved_name = self._app_launcher.open_app(target)
            if ok:
                self.speak(f"Opening {resolved_name}.")
                return True
        if target in APP_MAP:
            key = "windows" if self._is_windows else "linux"
            self._run(APP_MAP[target][key])
            self.speak(f"Opening {target}.")
            return True
        if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", target):
            url = target if target.startswith("http") else f"https://{target}"
            webbrowser.open(url)
            self.speak(f"Opening {target}.")
            return True
        self.speak(f"Could not find {target} on this laptop.")
        return True

    def _handle_overlay_and_tests(self, t: str) -> bool:
        # Show clickable UIA numbers overlay
        if t in ("show numbers", "show labels", "label screen", "number screen"):
            if self._ui_ctrl is None or self._overlay is None:
                self.speak("Screen labels unavailable.")
                return True
            elements = self._ui_ctrl.list_clickable_elements(max_items=50)
            if not elements:
                self.speak("No clickable UI elements detected. Opening screen grid.")
                self._overlay.show_grid()
                return True
            count = self._overlay.show_numbers(elements)
            self.speak(f"Showing {count} clickable items. Say click and the number.")
            return True

        if t in ("show grid", "mouse grid", "open grid"):
            if self._overlay is None:
                return False
            self._overlay.show_grid()
            self.speak("Grid ready. Say grid and a number, or click and a number.")
            return True

        if t in ("hide numbers", "hide labels", "hide grid", "close grid", "cancel grid"):
            if self._overlay is not None:
                self._overlay.hide()
            return True

        m_grid = re.match(r"^(?:grid|zoom|sector)\s+(\d+)$", t)
        if m_grid and self._overlay is not None:
            cell = int(m_grid.group(1))
            if self._overlay.zoom_grid(cell):
                return True

        m_drag = re.match(r"^drag\s+(\d+)\s+to\s+(\d+)$", t)
        if m_drag and self._overlay is not None:
            src, dst = int(m_drag.group(1)), int(m_drag.group(2))
            if self._overlay.drag_cells(src, dst):
                return True

        m_num = re.match(
            r"^(?:(double click|right click|click|press|number|tap)\s+)?(\d+)$", t
        )
        if m_num and self._overlay is not None and self._overlay._mode is not None:
            action_kw = (m_num.group(1) or "click").strip()
            num = int(m_num.group(2))
            btn = "right" if action_kw == "right click" else "left"
            clicks = 2 if action_kw == "double click" else 1
            ok, label = self._overlay.click_numbered(num, button=btn, clicks=clicks)
            if ok:
                self.speak(f"Clicked {label}.")
            else:
                self.speak(f"Number {num} is not visible.")
            return True

        # Taking online tests hands-free (MCQ / Forms / Surveys)
        m_opt = re.match(
            r"^(?:select|choose|pick|mark)\s+(?:option|choice|answer)\s+(.+)$", t
        )
        if m_opt and self._ui_ctrl is not None:
            opt = m_opt.group(1).strip()
            ok, label = self._ui_ctrl.select_test_option(opt)
            if ok:
                self.speak(f"Selected {label}.")
            else:
                self.speak(f"Could not find option {opt}.")
            return True

        if t in ("next question", "next field", "next box", "next placeholder"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("tab")
            return True
        if t in ("previous question", "previous field", "previous box"):
            self._hotkey("shift", "tab")
            return True
        if t in ("check box", "toggle check", "select box"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("space")
            return True

        return False

    def _handle_youtube_docs_ppt(self, t: str) -> bool:
        active = self._active_window_title()

        # YouTube controls
        if "skip ad" in t or "skip ads" in t:
            if self._ui_ctrl is not None:
                ok, _ = self._ui_ctrl.click_by_label("skip")
                if ok:
                    self.speak("Skipped ad.")
                    return True
            self.speak("Skip button not found.")
            return True
        if t in ("theater mode", "theatre mode"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("t")
            return True
        if t in ("miniplayer", "mini player"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("i")
            return True
        if t in ("captions", "subtitles", "captions on", "captions off", "toggle captions"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("c")
            return True
        if t in ("skip forward", "forward 10 seconds", "fast forward"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("l")
            return True
        if t in ("rewind", "back 10 seconds", "rewind 10 seconds"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("j")
            return True
        if "next video" in t:
            self._hotkey("shift", "n")
            return True
        if "previous video" in t:
            self._hotkey("shift", "p")
            return True
        if t in ("speed up", "faster", "faster playback"):
            self._hotkey("shift", ">")
            return True
        if t in ("slow down", "slower", "slower playback"):
            self._hotkey("shift", "<")
            return True
        if (t in ("full screen", "fullscreen") or "youtube fullscreen" in t) and "youtube" in active:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("f")
            return True
        if t in ("play", "resume video", "play video") and "youtube" in active:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("k")
            return True
        if t in ("pause", "pause video") and "youtube" in active:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("k")
            return True
        if t in ("mute video",) and "youtube" in active:
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("m")
            return True

        # Docs / Word formatting
        if t == "bold":
            self._hotkey("ctrl", "b")
            return True
        if t == "italic":
            self._hotkey("ctrl", "i")
            return True
        if t == "underline":
            self._hotkey("ctrl", "u")
            return True
        if t in ("bullet list", "bulleted list"):
            self._hotkey("ctrl", "shift", "8")
            return True
        if t in ("numbered list", "number list"):
            self._hotkey("ctrl", "shift", "7")
            return True
        if t in ("heading 1", "heading one"):
            self._hotkey("ctrl", "alt", "1")
            return True
        if t in ("heading 2", "heading two"):
            self._hotkey("ctrl", "alt", "2")
            return True
        if t in ("heading 3", "heading three"):
            self._hotkey("ctrl", "alt", "3")
            return True
        if t in ("normal text", "body text"):
            self._hotkey("ctrl", "alt", "0")
            return True
        if t == "align left":
            self._hotkey("ctrl", "shift", "l")
            return True
        if t in ("align center", "center align"):
            self._hotkey("ctrl", "shift", "e")
            return True
        if t == "align right":
            self._hotkey("ctrl", "shift", "r")
            return True
        if t in ("new paragraph", "next paragraph"):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("enter")
            return True
        if t in ("new line", "next line"):
            self._hotkey("shift", "enter")
            return True
        if t in ("increase font", "increase font size"):
            self._hotkey("ctrl", "shift", ">")
            return True
        if t in ("decrease font", "decrease font size"):
            self._hotkey("ctrl", "shift", "<")
            return True

        # PowerPoint / Google Slides workflows
        if t in ("new slide", "add slide", "insert slide"):
            self._hotkey("ctrl", "m")
            self.speak("New slide added.")
            return True
        if t == "duplicate slide":
            self._hotkey("ctrl", "d")
            return True
        if t == "delete slide":
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("delete")
            return True
        if t in (
            "start slideshow", "present slideshow", "present from beginning",
            "start presentation", "begin presentation", "present presentation",
            "start the presentation", "start slides", "play presentation",
        ):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("f5")
            self._set_action_label("Starting presentation")
            self.speak("Starting presentation.")
            return True
        if t in ("present from here", "present current slide"):
            self._hotkey("shift", "f5")
            return True
        if t == "next slide":
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("pagedown")
            return True
        if t == "previous slide":
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("pageup")
            return True
        if t in (
            "end slideshow", "exit slideshow", "stop slideshow",
            "end presentation", "exit presentation", "stop presentation",
        ):
            if PYAUTOGUI_AVAILABLE:
                pyautogui.press("escape")
            self._set_action_label("Presentation ended")
            self.speak("Presentation ended.")
            return True

        return False

    def _try_natural_ai_fallback(self, raw_text: str) -> bool:
        if not WISPR_VOICE_AVAILABLE or not raw_text.strip():
            return False
        labels: list[str] = []
        if self._ui_ctrl is not None:
            labels = [
                el["name"]
                for el in self._ui_ctrl.list_clickable_elements(max_items=25)
                if el.get("name")
            ]
        actions = resolve_natural_intent_ai(
            raw_text,
            active_window_title=self._active_window_title(),
            visible_labels=labels,
        )
        if not actions:
            return False

        self._ai_resolving = True
        handled_any: bool | str = False
        try:
            for act in actions:
                cmd = act.get("cmd", "").strip()
                if not cmd:
                    continue
                print(f"🧠 [Natural Intent] → '{cmd}'")
                res = self.execute(cmd, allow_ai=False)
                if isinstance(res, str) and (
                    res in ("EXIT", "STOP_MOTIONQ", "KEYBOARD")
                    or res.startswith("MODE:")
                ):
                    return res
                if res:
                    handled_any = True
                if len(actions) > 1:
                    time.sleep(0.25)
        finally:
            self._ai_resolving = False
        return handled_any

    # ══════════════════════════════════════════════════════════════════════
    # Smart click by text (OCR)
    # ══════════════════════════════════════════════════════════════════════

    def _smart_click(self, target_text: str):
        """Click target UI element natively via Windows UIA first, then OCR fallback."""
        if not PYAUTOGUI_AVAILABLE:
            return
        if self._ui_ctrl is not None:
            ok, matched = self._ui_ctrl.click_by_label(target_text)
            if ok:
                self.speak(f"Clicked {matched}.")
                return

        if not OCR_AVAILABLE:
            self.speak(f"Could not find '{target_text}'. Say show numbers or show grid.")
            return
        self.speak(f"Looking for: {target_text}.")
        try:
            screenshot = pyautogui.screenshot()
            data = pytesseract.image_to_data(
                screenshot,
                output_type=pytesseract.Output.DICT,
                config='--psm 11',
            )
            target_lower = target_text.lower()
            found = False
            for i, word in enumerate(data['text']):
                if not word:
                    continue
                if target_lower in word.lower():
                    x = data['left'][i] + data['width'][i]  // 2
                    y = data['top'][i]  + data['height'][i] // 2
                    pyautogui.moveTo(x, y, duration=0.25)
                    pyautogui.click()
                    self.speak(f"Clicked on {word}.")
                    found = True
                    break
            if not found:
                self.speak(f"Could not find '{target_text}' on screen.")
        except Exception as e:
            print(f"Smart click error: {e}")
            self.speak("Could not find that on screen. Say show numbers or show grid.")

    # ══════════════════════════════════════════════════════════════════════
    # Screen reader (UIA + OCR → TTS)
    # ══════════════════════════════════════════════════════════════════════

    def _read_screen(self):
        if not PYAUTOGUI_AVAILABLE:
            return
        self.speak("Reading the screen now.")
        uia_text = ""
        if self._ui_ctrl is not None:
            uia_text = self._ui_ctrl.read_foreground_text(max_chars=700)
        if uia_text:
            self.speak(uia_text)
            return

        if not OCR_AVAILABLE:
            self.speak("No readable UI text found on screen.")
            return
        try:
            screenshot = pyautogui.screenshot()
            text = pytesseract.image_to_string(screenshot, config='--psm 6')
            text = text.strip()
            # Limit length to avoid very long TTS
            if len(text) > 800:
                text = text[:800] + " … text truncated."
            if text:
                self.speak(text)
            else:
                self.speak("No readable text found on screen.")
        except Exception as e:
            print(f"Screen reader error: {e}")
            self.speak("Could not read screen.")

    def _read_region_top(self):
        """OCR only the top portion of the screen (tab bar area)."""
        if not OCR_AVAILABLE or not PYAUTOGUI_AVAILABLE:
            return
        try:
            sw, sh = pyautogui.size()
            region = (0, 0, sw, 80)  # top 80 pixels
            screenshot = pyautogui.screenshot(region=region)
            text = pytesseract.image_to_string(screenshot, config='--psm 6')
            text = text.strip()
            if text:
                self.speak(f"Tabs: {text}")
            else:
                self.speak("Could not read tab bar.")
        except Exception as e:
            print(f"Tab read error: {e}")

    # ══════════════════════════════════════════════════════════════════════
    # Window / app switcher
    # ══════════════════════════════════════════════════════════════════════

    def _switch_window(self, app_name: str):
        """Bring a window to front by partial title match."""
        app_lower = app_name.lower()

        # Windows — use pygetwindow
        if PYGETWINDOW_AVAILABLE:
            try:
                wins = [w for w in gw.getAllWindows()
                        if w.title and app_lower in w.title.lower()]
                if wins:
                    wins[0].activate()
                    self.speak(f"Switched to {wins[0].title}.")
                    return
            except Exception as e:
                print(f"pygetwindow error: {e}")

        # Linux — use wmctrl
        if self._is_linux:
            result = subprocess.run(
                f'wmctrl -a "{app_name}"', shell=True, capture_output=True
            )
            if result.returncode == 0:
                self.speak(f"Switched to {app_name}.")
                return

        # Fallback: Alt+Tab and hope for the best
        self.speak(f"Could not find {app_name}. Try Alt Tab to cycle windows.")
        self._hotkey("alt", "tab")

    # ══════════════════════════════════════════════════════════════════════
    # Quick replies
    # ══════════════════════════════════════════════════════════════════════

    def _quick_reply(self, key: str):
        reply = QUICK_REPLIES.get(key.lower())
        if reply:
            self._type_text(reply)
            self.speak(f"Quick reply sent: {key}.")
        else:
            available = ", ".join(QUICK_REPLIES.keys())
            self.speak(f"No quick reply for '{key}'. Available: {available}.")

    # ══════════════════════════════════════════════════════════════════════
    # Macro recording & playback
    # ══════════════════════════════════════════════════════════════════════

    def _start_macro(self, name: str | None = None):
        if not PYNPUT_AVAILABLE:
            self.speak("Macro recording requires pynput. Please install it.")
            return
        if self._recording:
            self.speak("Already recording. Say stop recording first.")
            return

        self._recording       = True
        self._macro_events    = []
        self._macro_start_time = time.time()
        self._pending_macro_name = name

        def on_move(x, y):
            if self._recording:
                t = time.time() - self._macro_start_time
                self._macro_events.append(('move', t, x, y))

        def on_click(x, y, button, pressed):
            if self._recording:
                t = time.time() - self._macro_start_time
                self._macro_events.append(('click', t, x, y, str(button), pressed))

        def on_scroll(x, y, dx, dy):
            if self._recording:
                t = time.time() - self._macro_start_time
                self._macro_events.append(('scroll', t, x, y, dx, dy))

        def on_press(key):
            if self._recording:
                t = time.time() - self._macro_start_time
                try:
                    k = key.char
                except AttributeError:
                    k = str(key)
                self._macro_events.append(('key_press', t, k))

        def on_release(key):
            if self._recording:
                t = time.time() - self._macro_start_time
                try:
                    k = key.char
                except AttributeError:
                    k = str(key)
                self._macro_events.append(('key_release', t, k))

        self._mouse_listener    = pynput_mouse.Listener(
            on_move=on_move, on_click=on_click, on_scroll=on_scroll)
        self._keyboard_listener = pynput_keyboard.Listener(
            on_press=on_press, on_release=on_release)
        self._mouse_listener.start()
        self._keyboard_listener.start()

        label = f"'{name}'" if name else "(unnamed)"
        self.speak(f"Recording macro {label}. Say stop recording when done.")
        print(f"🔴 Macro recording started {label}")

    def _stop_macro(self, name: str | None = None):
        if not self._recording:
            self.speak("Not currently recording.")
            return

        self._recording = False
        if self._mouse_listener:
            self._mouse_listener.stop()
        if self._keyboard_listener:
            self._keyboard_listener.stop()

        final_name = (name or self._pending_macro_name
                      or f"macro_{len(_MACROS) + 1}")
        final_name = final_name.strip()
        _MACROS[final_name] = self._macro_events
        _save_macros()
        self.speak(f"Macro '{final_name}' saved with {len(self._macro_events)} events.")
        print(f"✅ Macro '{final_name}' saved ({len(self._macro_events)} events).")

    def _play_macro(self, name: str):
        if name not in _MACROS:
            available = ", ".join(_MACROS.keys()) if _MACROS else "none"
            self.speak(f"No macro named '{name}'. Available: {available}.")
            return
        if not PYNPUT_AVAILABLE or not PYAUTOGUI_AVAILABLE:
            self.speak("Macro playback requires pynput and pyautogui.")
            return

        events = _MACROS[name]
        self.speak(f"Running macro '{name}'.")

        def _run():
            prev_t = 0.0
            for event in events:
                evt_type = event[0]
                evt_time = event[1]
                delay = evt_time - prev_t
                if delay > 0:
                    time.sleep(min(delay, 2.0))  # cap single delay to 2s
                prev_t = evt_time

                try:
                    if evt_type == 'move':
                        pyautogui.moveTo(event[2], event[3], duration=0)
                    elif evt_type == 'click':
                        x, y, btn_str, pressed = event[2], event[3], event[4], event[5]
                        pyautogui.moveTo(x, y, duration=0)
                        if pressed:
                            if 'right' in btn_str:
                                pyautogui.mouseDown(button='right')
                            else:
                                pyautogui.mouseDown()
                        else:
                            if 'right' in btn_str:
                                pyautogui.mouseUp(button='right')
                            else:
                                pyautogui.mouseUp()
                    elif evt_type == 'scroll':
                        pyautogui.scroll(event[5])
                    elif evt_type == 'key_press':
                        k = event[2]
                        if len(k) == 1:
                            self._kb_ctrl.press(k)
                        else:
                            try:
                                self._kb_ctrl.press(
                                    getattr(PKey, k.replace('Key.', ''), k)
                                )
                            except Exception:
                                pass
                    elif evt_type == 'key_release':
                        k = event[2]
                        if len(k) == 1:
                            self._kb_ctrl.release(k)
                        else:
                            try:
                                self._kb_ctrl.release(
                                    getattr(PKey, k.replace('Key.', ''), k)
                                )
                            except Exception:
                                pass
                except Exception as e:
                    print(f"Macro event error: {e}")

            print(f"✅ Macro '{name}' playback complete.")

        threading.Thread(target=_run, daemon=True).start()

    # ══════════════════════════════════════════════════════════════════════
    # Internal helpers (unchanged + new)
    # ══════════════════════════════════════════════════════════════════════

    def _move_mouse(self, text: str):
        if not PYAUTOGUI_AVAILABLE:
            return
        step = 100
        if "left" in text:
            pyautogui.moveRel(-step, 0, duration=0.2)
        elif "right" in text:
            pyautogui.moveRel(step, 0, duration=0.2)
        elif "up" in text:
            pyautogui.moveRel(0, -step, duration=0.2)
        elif "down" in text:
            pyautogui.moveRel(0, step, duration=0.2)

    def _compose_email(self, name: str):
        contact = CONTACTS.get(name.lower())
        if contact:
            webbrowser.open(
                f"https://mail.google.com/mail/u/0/#compose?to={contact['email']}"
            )
            self.speak(f"Composing email to {name}.")
        else:
            webbrowser.open("https://mail.google.com/mail/u/0/#compose")
            self.speak(f"Could not find {name} in contacts. Opening composer.")

    def _open_whatsapp_chat(self, name: str):
        contact = CONTACTS.get(name.lower())
        if contact and "phone" in contact:
            phone = contact["phone"].replace("+", "").replace(" ", "")
            webbrowser.open(f"https://wa.me/{phone}")
            self.speak(f"Opening WhatsApp chat with {name}.")
        else:
            webbrowser.open("https://web.whatsapp.com")
            self.speak(f"Could not find {name}. Opening WhatsApp Web.")

    def _initiate_call(self, name: str):
        contact = CONTACTS.get(name.lower())
        if contact:
            webbrowser.open("https://meet.google.com/new")
            self.speak(f"Starting call with {name}.")
        else:
            self.speak(f"Contact {name} not found.")

    def _take_screenshot(self):
        import datetime
        filename = os.path.expanduser(
            f"~/Pictures/screenshot_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        )
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        if PYAUTOGUI_AVAILABLE:
            img = pyautogui.screenshot()
            img.save(filename)
            self.speak("Screenshot saved to Pictures.")
            print(f"📸 Screenshot saved: {filename}")
        else:
            self.speak("pyautogui not available for screenshot.")

    def _take_photo(self):
        import datetime
        cap = self.cap
        release_after = False
        if cap is None or not cap.isOpened():
            cap = cv2.VideoCapture(0)
            release_after = True
        ret, frame = cap.read()
        if ret:
            filename = os.path.expanduser(
                f"~/Pictures/photo_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            )
            os.makedirs(os.path.dirname(filename), exist_ok=True)
            cv2.imwrite(filename, frame)
            self.speak("Photo taken and saved to Pictures.")
            print(f"📷 Photo saved: {filename}")
        else:
            self.speak("Could not access camera.")
        if release_after:
            cap.release()

    def _report_battery(self):
        try:
            if self._is_windows:
                result = subprocess.check_output(
                    "wmic path Win32_Battery get EstimatedChargeRemaining",
                    shell=True
                ).decode()
                levels = [x for x in result.split() if x.isdigit()]
                pct = levels[0] if levels else "unknown"
            else:
                result = subprocess.check_output(
                    "cat /sys/class/power_supply/BAT*/capacity 2>/dev/null || echo unknown",
                    shell=True
                ).decode().strip()
                pct = result.split("\n")[0]
            self.speak(f"Battery is at {pct} percent.")
        except Exception:
            self.speak("Could not read battery status.")

    def _report_disk(self):
        try:
            import shutil
            total, used, free = shutil.disk_usage("/")
            free_gb  = free  // (2 ** 30)
            total_gb = total // (2 ** 30)
            self.speak(f"{free_gb} gigabytes free of {total_gb} total.")
        except Exception:
            self.speak("Could not read disk usage.")

    def _parse_and_set_timer(self, text: str):
        match = re.search(r'(\d+)\s*(minute|min|second|sec|hour|hr)', text)
        if match:
            amount = int(match.group(1))
            unit   = match.group(2)
            if "sec" in unit:
                seconds, label = amount, f"{amount} second"
            elif "hour" in unit or "hr" in unit:
                seconds, label = amount * 3600, f"{amount} hour"
            else:
                seconds, label = amount * 60, f"{amount} minute"
            self.speak(f"{label} timer started.")

            def _timer():
                time.sleep(seconds)
                self.speak(f"Your {label} timer is done!")
                if PYAUTOGUI_AVAILABLE:
                    try:
                        pyautogui.alert(f"⏰ {label} timer done!")
                    except Exception:
                        pass

            self._timer_thread = threading.Thread(target=_timer, daemon=True)
            self._timer_thread.start()
        else:
            self.speak("Could not parse timer duration. Try: set timer 5 minutes.")

    def _set_alarm(self, alarm_time_str: str):
        self.speak(f"Opening calendar to set alarm at {alarm_time_str}.")
        webbrowser.open(
            f"https://calendar.google.com/calendar/r/eventedit"
            f"?text=Alarm&dates={alarm_time_str}"
        )

    # ══════════════════════════════════════════════════════════════════════
    # Main recognition loop
    # ══════════════════════════════════════════════════════════════════════

    def run(self, stop_flag=None):
        """
        Blocking loop. Exits when stop_flag is set, user says 'stop voice',
        'stop motionq', or a mode-switch phrase ('switch to eye', etc.).
        Returns 'STOP_MOTIONQ', 'KEYBOARD', or 'MODE:EYE'/'MODE:SMILE'/'MODE:HEAD'/'MODE:KEYBOARD'.
        """
        if stop_flag is None:
            stop_flag = threading.Event()

        self.running = True
        if self._captions is not None:
            try:
                self._captions.start()
                self._captions.show_listening(processing=False)
            except Exception as e:
                print(f"⚠️ Voice captions init error: {e}")

        self.speak(
            "Voice command mode active. Say help for commands, "
            "or stop voice to return to face control."
        )
        print("\n" + "=" * 55)
        print("🎙️  VOICE COMMAND MODE ACTIVE")
        print("=" * 55)
        print("   Say any command. 'stop voice' to exit.\n")

        def _on_partial(partial_text: str):
            if self._captions is not None and not self.is_mic_suppressed():
                self._captions.show_partial(partial_text)

        def _on_state(state_name: str):
            if self._captions is None or self.is_mic_suppressed():
                return
            if state_name == "listening_speech":
                self._captions.show_listening(processing=False)
            elif state_name == "processing":
                self._captions.show_listening(processing=True)
            elif state_name == "unrecognized":
                self._captions.show_unrecognized()

        result = None
        try:
            with contextlib.closing(
                self._build_recognizer(
                    stop_flag,
                    on_partial_fn=_on_partial,
                    on_state_fn=_on_state,
                )
            ) as recognizer_gen:
                for text in recognizer_gen:
                    if stop_flag.is_set():
                        break
                    if not text:
                        continue
                    if self._active_listener is not None:
                        self._active_listener.mark_dispatched(f"CMD:{text}")
                    if self._captions is not None:
                        heard_display = (
                            text
                            if self.dictate_mode
                            else (normalize_conversational_command(text) or text)
                        )
                        self._captions.show_heard(heard_display)

                    cmd_result = self.execute(text)
                    if cmd_result in MODE_RETURN_LABELS:
                        mode_label = MODE_RETURN_LABELS[cmd_result]
                        if self._captions is not None:
                            self._captions.show_transition(f"{mode_label} mode")
                            time.sleep(0.28)
                        result = cmd_result
                        break
                    if cmd_result == 'EXIT':
                        if self._captions is not None:
                            self._captions.show_transition("mode selector")
                            time.sleep(0.22)
                        break
                    if cmd_result == 'STOP_MOTIONQ':
                        if self._captions is not None:
                            self._captions.show_executing("Stopping MotionQ...")
                            time.sleep(0.22)
                        result = 'STOP_MOTIONQ'
                        break
                    if cmd_result is True:
                        if self._captions is not None:
                            fallback_lbl = format_caption_sentence(
                                normalize_conversational_command(text) or text
                            )
                            action_lbl = self._last_action_label or fallback_lbl
                            if not action_lbl.endswith("..."):
                                action_lbl = f"{action_lbl}..."
                            self._captions.show_executing(action_lbl)
                    if cmd_result is False:
                        if self._captions is not None:
                            self._captions.show_unrecognized()
                        now = time.time()
                        if not hasattr(self, '_last_unrecog') or now - self._last_unrecog > 4:
                            self.speak("Command not recognised. Say help for options.")
                            self._last_unrecog = now
        except Exception as e:
            print(f"❌ Voice controller error: {e}")
            traceback.print_exc()
        finally:
            self.running = False
            self.dictate_mode = False
            self._pending_command = None
            self._active_listener = None
            if self._captions is not None:
                try:
                    if self._owns_captions:
                        self._captions.shutdown()
                    else:
                        self._captions.hide()
                except Exception:
                    pass
            if self._overlay is not None:
                try:
                    self._overlay.shutdown()
                except Exception:
                    pass
            if self._recording:
                try:
                    self._stop_macro()
                except Exception as e:
                    print(f"⚠️ Macro cleanup error: {e}")
            print("⏹️  Voice command mode stopped.\n")

        return result

    # ══════════════════════════════════════════════════════════════════════
    # Speech recognition back-ends
    # ══════════════════════════════════════════════════════════════════════

    def _build_recognizer(self, stop_flag=None, on_partial_fn=None, on_state_fn=None):
        engine_mode = "hybrid"
        groq_key = ""
        try:
            from motionq_config import get_config
            cfg = get_config()
            engine_mode = cfg.voice_engine
            groq_key = cfg.groq_api_key
        except Exception:
            pass

        sarvam_active = False
        try:
            import cloud_stt
            sarvam_active = cloud_stt.is_sarvam_enabled()
        except Exception:
            sarvam_active = False

        use_wispr_groq = (
            WISPR_VOICE_AVAILABLE
            and WisprGroqListener is not None
            and not sarvam_active
            and (engine_mode == "groq" or (engine_mode == "auto" and bool(groq_key)))
        )

        if use_wispr_groq:
            listener = WisprGroqListener(
                cooldown=0.25,
                is_muted_fn=self.is_mic_suppressed,
                is_dictating_fn=lambda: self.dictate_mode,
                diagnostics=self.diagnostics,
            )
            if listener.ready:
                self._active_listener = listener
                with contextlib.closing(
                    listener.listen(
                        stop_event=stop_flag,
                        on_partial_fn=on_partial_fn,
                        on_state_fn=on_state_fn,
                    )
                ) as stream_gen:
                    for text in stream_gen:
                        if stop_flag is not None and stop_flag.is_set():
                            break
                        if not self.is_mic_suppressed():
                            yield text
                return

        if ROBUST_VOSK_AVAILABLE:
            use_cloud = engine_mode != "vosk"
            if engine_mode == "vosk":
                print("📡 Using Robust Vosk (forced offline mode: MOTIONQ_VOICE_ENGINE=vosk)")
            elif sarvam_active:
                print("📡 Using Sarvam AI (saaras:v4) primary + improved offline Vosk fallback")
            else:
                print("📡 Using Robust Vosk (offline model/ — set SARVAM_API_KEY for Sarvam primary)")
            listener = RobustVoskListener(
                cooldown=0.25,
                model_name="model",
                is_muted_fn=self.is_mic_suppressed,
                is_dictating_fn=lambda: self.dictate_mode,
                use_cloud_stt=use_cloud,
                diagnostics=self.diagnostics,
            )
            if listener.ready:
                self._active_listener = listener
                with contextlib.closing(
                    listener.listen(
                        stop_event=stop_flag,
                        on_partial_fn=on_partial_fn,
                        on_state_fn=on_state_fn,
                    )
                ) as stream_gen:
                    for text in stream_gen:
                        if stop_flag is not None and stop_flag.is_set():
                            break
                        if not self.is_mic_suppressed():
                            yield text
                return
            print("❌ RobustVoskListener failed — falling back to offline Vosk")

        if VOSK_AVAILABLE:
            print("📡 Falling back to offline free-form Vosk")
            with contextlib.closing(self._listen_vosk_free(stop_flag)) as vosk_gen:
                yield from vosk_gen
            return

        if self.allow_online_fallback and SPEECH_REC_AVAILABLE:
            print("📡 Falling back to optional Google Speech API")
            with contextlib.closing(self._listen_google(stop_flag)) as google_gen:
                yield from google_gen
            return

        if SPEECH_REC_AVAILABLE and not self.allow_online_fallback:
            print("ℹ️  Offline Vosk unavailable and online Google fallback is disabled.")
        else:
            print("❌ No voice recognition available.")
        while stop_flag is None or not stop_flag.is_set():
            yield None
            time.sleep(0.5)

    def _listen_vosk_free(self, stop_flag=None):
        if stop_flag is not None and stop_flag.is_set():
            return

        model = None
        if get_cached_vosk_model is not None:
            model = get_cached_vosk_model("model", allow_download=False)
        if model is None:
            if resolve_resource_path is not None:
                model_path = resolve_resource_path("model")
            else:
                import sys
                base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
                model_path = os.path.join(base_dir, "model")

            if validate_vosk_model is not None:
                valid, err = validate_vosk_model(model_path)
                if not valid:
                    print(f"❌ {err}")
                    if self.allow_online_fallback and SPEECH_REC_AVAILABLE:
                        with contextlib.closing(self._listen_google(stop_flag)) as google_gen:
                            yield from google_gen
                    return

            try:
                model = Model(model_path)
            except Exception as e:
                print(f"❌ Vosk model load error ({model_path}): {e}")
                traceback.print_exc()
                if self.allow_online_fallback and SPEECH_REC_AVAILABLE:
                    with contextlib.closing(self._listen_google(stop_flag)) as google_gen:
                        yield from google_gen
                return

        rec = KaldiRecognizer(model, 16000)
        p = pyaudio.PyAudio()
        stream = None
        try:
            stream = p.open(format=pyaudio.paInt16, channels=1, rate=16000,
                            input=True, frames_per_buffer=800)
            stream.start_stream()
            print("✅ Vosk (free-form) ready — speak a command")
            last_yield = 0.0
            cooldown   = 2.0
            consecutive_errors = 0

            SINGLE_WORD_COMMANDS = {
                "help", "time", "date", "click", "mute", "unmute",
                "copy", "paste", "cut", "undo", "redo", "play", "pause",
                "next", "previous", "refresh", "reload", "bookmark",
                "screenshot", "battery", "print", "rename",
                "minimize", "maximize", "dictate",
            }

            while stop_flag is None or not stop_flag.is_set():
                try:
                    data = stream.read(800, exception_on_overflow=False)
                    consecutive_errors = 0
                except Exception as e:
                    consecutive_errors += 1
                    print(f"⚠️ Free-form Vosk mic read error: {e}")
                    if consecutive_errors >= 5:
                        traceback.print_exc()
                        break
                    time.sleep(0.1)
                    continue

                if stop_flag is not None and stop_flag.is_set():
                    break
                if self.is_mic_suppressed():
                    if hasattr(rec, "Reset"):
                        rec.Reset()
                    continue

                if rec.AcceptWaveform(data):
                    result = json.loads(rec.Result())
                    text   = result.get("text", "").strip()
                    words  = text.split()
                    valid  = (
                        len(words) >= 2
                        or (len(words) == 1 and words[0] in SINGLE_WORD_COMMANDS)
                    )
                    now = time.time()
                    if text and valid and now - last_yield > cooldown:
                        last_yield = now
                        yield text
        except Exception as e:
            print(f"❌ Free-form Vosk mic error: {e}")
            traceback.print_exc()
        finally:
            if stream is not None:
                try:
                    if stream.is_active():
                        stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            try:
                p.terminate()
            except Exception:
                pass

    def _listen_google(self, stop_flag=None):
        if stop_flag is not None and stop_flag.is_set():
            return

        recognizer = sr.Recognizer()
        mic = sr.Microphone()
        try:
            with mic as source:
                recognizer.adjust_for_ambient_noise(source, duration=2)
            print("✅ Google Speech ready — speak a command")
            consecutive_errors = 0
            while stop_flag is None or not stop_flag.is_set():
                try:
                    with mic as source:
                        audio = recognizer.listen(source, timeout=2, phrase_time_limit=6)
                    if stop_flag is not None and stop_flag.is_set():
                        break
                    text = recognizer.recognize_google(
                        audio, language="en-US"
                    ).lower().strip()
                    consecutive_errors = 0
                    if text:
                        yield text
                except sr.UnknownValueError:
                    consecutive_errors = 0
                    continue
                except sr.WaitTimeoutError:
                    consecutive_errors = 0
                    continue
                except sr.RequestError as e:
                    print(f"❌ Google API: {e}")
                    time.sleep(2)
                except Exception as e:
                    consecutive_errors += 1
                    print(f"⚠️ Google Speech error: {e}")
                    if consecutive_errors >= 5:
                        traceback.print_exc()
                        break
                    time.sleep(0.2)
        except Exception as e:
            print(f"❌ Google Speech mic error: {e}")
            traceback.print_exc()
        finally:
            mic = None