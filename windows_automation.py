"""
windows_automation.py — Universal Windows Hands-Free Control Helpers for MotionQ.

Provides three self-contained capabilities with no external binaries required:
  1. WindowsAppLauncher    : Discovers Start Menu shortcuts, Desktop apps, Registry
                             App Paths, and Microsoft Store/UWP apps (Get-StartApps)
                             so "open <anything>" works across the entire laptop.
  2. WindowsUIController   : Native Windows UI Automation (UIAutomationCore via
                             comtypes) for clicking buttons/links/options by label,
                             selecting quiz/test MCQ options, and reading text aloud.
  3. ScreenOverlayManager  : Click-through, non-focus-stealing tkinter overlay for
                             numbered clickable elements ("show numbers") and a
                             zoomable 3x3 screen mouse-grid ("show grid").
"""

from __future__ import annotations

import ctypes
import difflib
import json
import os
import queue
import re
import subprocess
import threading
import time
from typing import Any

try:
    import pyautogui
    PYAUTOGUI_AVAILABLE = True
except ImportError:
    pyautogui = None
    PYAUTOGUI_AVAILABLE = False

try:
    import pythoncom
    import comtypes.client
    COM_AVAILABLE = True
except ImportError:
    pythoncom = None
    comtypes = None
    COM_AVAILABLE = False

try:
    import tkinter as tk
    TK_AVAILABLE = True
except ImportError:
    tk = None
    TK_AVAILABLE = False

try:
    import winreg
except ImportError:
    winreg = None

CREATE_NO_WINDOW = 0x08000000
_APP_CACHE_FILE = os.path.expanduser("~/.motionq_app_cache.json")

_APP_ALIASES = {
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "ppt": "powerpoint",
    "power point": "powerpoint",
    "ms powerpoint": "powerpoint",
    "google slides": "https://slides.google.com",
    "google docs": "https://docs.google.com",
    "ms word": "word",
    "microsoft word": "word",
    "ms excel": "excel",
    "microsoft excel": "excel",
    "file manager": "file explorer",
    "files": "file explorer",
    "explorer": "file explorer",
    "chrome": "google chrome",
    "edge": "microsoft edge",
    "ms edge": "microsoft edge",
    "calc": "calculator",
    "cmd": "command prompt",
    "terminal": "windows terminal",
    "powershell": "windows powershell",
    "paint": "paint",
    "ms paint": "paint",
    "store": "microsoft store",
    "whatsapp": "whatsapp",
    "wordpad": "wordpad",
    "task manager": "task manager",
    "settings": "settings",
    "control panel": "control panel",
    "sticky notes": "sticky notes",
    "snipping tool": "snipping tool",
}

_BUILTIN_EXEC = {
    "notepad": ("cmd", "notepad"),
    "calculator": ("cmd", "calc"),
    "command prompt": ("cmd", "cmd"),
    "windows powershell": ("cmd", "powershell"),
    "file explorer": ("cmd", "explorer"),
    "paint": ("cmd", "mspaint"),
    "settings": ("uri", "ms-settings:"),
    "task manager": ("cmd", "taskmgr"),
    "control panel": ("cmd", "control"),
    "word": ("cmd", "start winword"),
    "excel": ("cmd", "start excel"),
    "powerpoint": ("cmd", "start powerpnt"),
    "google chrome": ("cmd", "start chrome"),
    "microsoft edge": ("cmd", "start msedge"),
    "firefox": ("cmd", "start firefox"),
}


def _norm_label(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9\s]+", " ", text.lower()).split())


class WindowsAppLauncher:
    """Discovers installed Windows apps (Start Menu, Registry, Store UWP) and launches them."""

    def __init__(self, cache_path: str = _APP_CACHE_FILE):
        self._cache_path = cache_path
        self._lock = threading.Lock()
        self._apps: dict[str, dict[str, str]] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
            if self._load_cache_file():
                self._loaded = True
                return
            self._rebuild_index_unlocked()
            self._loaded = True

    def _load_cache_file(self) -> bool:
        if not os.path.isfile(self._cache_path):
            return False
        try:
            age = time.time() - os.path.getmtime(self._cache_path)
            if age > 86400 * 3:
                return False
            with open(self._cache_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data:
                self._apps = data
                return True
        except Exception:
            pass
        return False

    def refresh_cache(self) -> int:
        with self._lock:
            self._rebuild_index_unlocked()
            self._loaded = True
            return len(self._apps)

    def _add_entry(self, name: str, kind: str, target: str) -> None:
        key = _norm_label(name)
        if not key or len(key) < 2:
            return
        # Prefer Start Menu / direct shortcut entries over raw AppIDs when colliding
        if key not in self._apps or kind == "shortcut":
            self._apps[key] = {"name": name.strip(), "kind": kind, "target": target}

    def _rebuild_index_unlocked(self) -> None:
        self._apps = {}
        for key, (kind, target) in _BUILTIN_EXEC.items():
            self._add_entry(key, kind, target)

        # 1. Start Menu & Desktop shortcuts
        search_dirs = [
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.expanduser("~/Desktop"),
        ]
        for base in search_dirs:
            if not base or not os.path.isdir(base):
                continue
            for root, _dirs, files in os.walk(base):
                for fname in files:
                    low = fname.lower()
                    if low.endswith((".lnk", ".url", ".exe")):
                        stem = os.path.splitext(fname)[0]
                        if any(skip in stem.lower() for skip in ("uninstall", "readme", "help", "license")):
                            continue
                        self._add_entry(stem, "shortcut", os.path.join(root, fname))

        # 2. Windows Registry App Paths
        if winreg is not None:
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        idx = 0
                        while True:
                            try:
                                exe_name = winreg.EnumKey(k, idx)
                                idx += 1
                            except OSError:
                                break
                            stem = os.path.splitext(exe_name)[0]
                            try:
                                with winreg.OpenKey(k, exe_name) as ek:
                                    path_val, _ = winreg.QueryValueEx(ek, "")
                                    if path_val:
                                        self._add_entry(stem, "exe", str(path_val))
                            except OSError:
                                pass
                except OSError:
                    pass

        # 3. Microsoft Store / UWP / Start Apps via Get-StartApps
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                items = json.loads(proc.stdout.strip())
                if isinstance(items, dict):
                    items = [items]
                for item in items:
                    name = str(item.get("Name", "")).strip()
                    appid = str(item.get("AppID", "")).strip()
                    if name and appid and not any(
                        skip in name.lower() for skip in ("uninstall", "update", "setup")
                    ):
                        self._add_entry(name, "uwp", appid)
        except Exception:
            pass

        try:
            with open(self._cache_path, "w", encoding="utf-8") as fh:
                json.dump(self._apps, fh, indent=2)
        except OSError:
            pass

    def resolve_app(self, spoken_name: str) -> dict[str, str] | None:
        q = _norm_label(spoken_name)
        if not q:
            return None
        alias = _APP_ALIASES.get(q)
        if alias:
            if alias.startswith("http"):
                return {"name": spoken_name, "kind": "uri", "target": alias}
            q = _norm_label(alias)

        if q in _BUILTIN_EXEC:
            kind, target = _BUILTIN_EXEC[q]
            return {"name": q, "kind": kind, "target": target}

        self._ensure_loaded()
        if q in self._apps:
            return self._apps[q]

        # Word-boundary / substring match (prefer shortest close title)
        candidates = [
            (len(k), k, v)
            for k, v in self._apps.items()
            if q in k or k in q
        ]
        if candidates:
            candidates.sort(key=lambda item: item[0])
            return candidates[0][2]

        matches = difflib.get_close_matches(q, list(self._apps.keys()), n=1, cutoff=0.62)
        if matches:
            return self._apps[matches[0]]
        return None

    def open_app(self, spoken_name: str) -> tuple[bool, str]:
        """Find and launch any Windows app; returns (success, resolved_name)."""
        entry = self.resolve_app(spoken_name)
        if entry is None:
            # One live cache refresh in case a new app was installed today
            self.refresh_cache()
            entry = self.resolve_app(spoken_name)
        if entry is None:
            return False, ""

        kind = entry["kind"]
        target = entry["target"]
        name = entry["name"]
        try:
            if kind in ("shortcut", "uri"):
                os.startfile(target)
            elif kind == "uwp":
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{target}"],
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                )
            elif kind == "exe":
                cleaned = target.strip().strip('"')
                if os.path.isfile(cleaned):
                    subprocess.Popen(
                        [cleaned],
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                    )
                else:
                    subprocess.Popen(
                        target,
                        shell=True,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                    )
            else:
                subprocess.Popen(
                    target,
                    shell=True,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                )
            return True, name
        except Exception as exc:
            print(f"⚠️  Failed to open app '{name}' ({target}): {exc}")
            return False, name


class WindowsUIController:
    """Inspects and clicks live UI elements in the foreground Windows app via UIAutomation."""

    def __init__(self):
        self._uia_mod = None
        self._last_elements: list[dict[str, Any]] = []

    def _get_uia_client(self):
        if not COM_AVAILABLE:
            return None, None
        if self._uia_mod is None:
            self._uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        client = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=self._uia_mod.IUIAutomation,
        )
        return client, self._uia_mod

    def _build_or_condition(self, client, uia, control_type_ids: list[int]):
        cond = client.CreatePropertyCondition(
            uia.UIA_ControlTypePropertyId, control_type_ids[0]
        )
        for ct in control_type_ids[1:]:
            nxt = client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, ct)
            cond = client.CreateOrCondition(cond, nxt)
        return cond

    def list_clickable_elements(
        self,
        max_items: int = 60,
        include_edits: bool = True,
    ) -> list[dict[str, Any]]:
        if not COM_AVAILABLE:
            return []

        pythoncom.CoInitialize()
        try:
            client, uia = self._get_uia_client()
            if client is None:
                return []

            hwnd = ctypes.windll.user32.GetForegroundWindow()
            root = client.ElementFromHandle(hwnd) if hwnd else client.GetRootElement()
            if root is None:
                return []

            type_map = {
                uia.UIA_ButtonControlTypeId: "button",
                uia.UIA_HyperlinkControlTypeId: "link",
                uia.UIA_RadioButtonControlTypeId: "radio",
                uia.UIA_CheckBoxControlTypeId: "checkbox",
                uia.UIA_MenuItemControlTypeId: "menu",
                uia.UIA_TabItemControlTypeId: "tab",
                uia.UIA_ListItemControlTypeId: "list",
                uia.UIA_ComboBoxControlTypeId: "dropdown",
                uia.UIA_SplitButtonControlTypeId: "button",
            }
            if include_edits:
                type_map[uia.UIA_EditControlTypeId] = "edit"

            cond = self._build_or_condition(client, uia, list(type_map.keys()))
            arr = root.FindAll(uia.TreeScope_Subtree, cond)
            if not arr or arr.Length == 0:
                return []

            sw, sh = (1920, 1080)
            if PYAUTOGUI_AVAILABLE:
                sw, sh = pyautogui.size()

            results: list[dict[str, Any]] = []
            seen_centers: set[tuple[int, int, str]] = set()
            t_start = time.monotonic()
            limit = min(arr.Length, 400)

            for i in range(limit):
                if len(results) >= max_items or (time.monotonic() - t_start) > 0.75:
                    break
                try:
                    el = arr.GetElement(i)
                    if el.CurrentIsOffscreen:
                        continue
                    rect = el.CurrentBoundingRectangle
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    if w < 6 or h < 6 or w > sw or h > sh:
                        continue
                    cx = int((rect.left + rect.right) / 2)
                    cy = int((rect.top + rect.bottom) / 2)
                    if cx < 0 or cy < 0 or cx >= sw or cy >= sh:
                        continue
                    name = (el.CurrentName or "").strip()
                    ct = el.CurrentControlType
                    key = (cx // 8, cy // 8, name.lower())
                    if key in seen_centers:
                        continue
                    seen_centers.add(key)
                    results.append(
                        {
                            "idx": len(results) + 1,
                            "name": name,
                            "type": type_map.get(ct, "control"),
                            "rect": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                            "cx": cx,
                            "cy": cy,
                        }
                    )
                except Exception:
                    continue

            self._last_elements = results
            return results
        except Exception as exc:
            print(f"⚠️  UIAutomation scan failed: {exc}")
            return []
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def find_element(
        self,
        query: str,
        prefer_types: set[str] | None = None,
    ) -> dict[str, Any] | None:
        q = _norm_label(query)
        if not q:
            return None
        elements = self.list_clickable_elements(max_items=80)
        if not elements:
            return None

        best: tuple[float, dict[str, Any]] | None = None
        for el in elements:
            raw_name = el["name"]
            if not raw_name:
                continue
            n = _norm_label(raw_name)
            if not n:
                continue

            type_bonus = 0.08 if (prefer_types and el["type"] in prefer_types) else 0.0
            score = 0.0
            if n == q:
                score = 1.0
            elif n.startswith(q + " ") or n.endswith(" " + q):
                score = 0.92
            elif re.search(rf"\b{re.escape(q)}\b", n):
                score = 0.86
            elif q in n:
                score = 0.76
            else:
                ratio = difflib.SequenceMatcher(None, q, n).ratio()
                if ratio >= 0.62:
                    score = ratio * 0.75

            if score > 0:
                total = score + type_bonus
                if best is None or total > best[0]:
                    best = (total, el)

        return best[1] if best is not None else None

    def click_by_label(
        self,
        query: str,
        button: str = "left",
        clicks: int = 1,
        prefer_types: set[str] | None = None,
    ) -> tuple[bool, str]:
        if not PYAUTOGUI_AVAILABLE:
            return False, ""
        match = self.find_element(query, prefer_types=prefer_types)
        if match is None:
            return False, ""
        pyautogui.moveTo(match["cx"], match["cy"], duration=0.12)
        pyautogui.click(match["cx"], match["cy"], button=button, clicks=clicks)
        return True, match["name"]

    def select_test_option(self, option_query: str) -> tuple[bool, str]:
        """Select an MCQ/quiz option ('a', 'b', 'c', 'd', '1'..'4', or option text)."""
        q = _norm_label(option_query)
        option_types = {"radio", "checkbox", "list", "button"}
        # Look for exact letter/number match first, then prefixed forms like 'a ...'
        for candidate in (q, f"option {q}"):
            match = self.find_element(candidate, prefer_types=option_types)
            if match is not None:
                if PYAUTOGUI_AVAILABLE:
                    pyautogui.moveTo(match["cx"], match["cy"], duration=0.12)
                    pyautogui.click(match["cx"], match["cy"])
                return True, match["name"]

        # Check radio/checkbox elements whose name starts with e.g. 'b ' or '(b)' or index
        elements = [
            el for el in self.list_clickable_elements(max_items=60)
            if el["type"] in ("radio", "checkbox")
        ]
        idx_map = {"a": 0, "1": 0, "first": 0, "b": 1, "2": 1, "second": 1,
                   "c": 2, "3": 2, "third": 2, "d": 3, "4": 3, "fourth": 3}
        if q in idx_map and idx_map[q] < len(elements):
            el = elements[idx_map[q]]
            if PYAUTOGUI_AVAILABLE:
                pyautogui.moveTo(el["cx"], el["cy"], duration=0.12)
                pyautogui.click(el["cx"], el["cy"])
            return True, el["name"] or f"option {q.upper()}"

        return False, ""

    def read_foreground_text(self, max_chars: int = 650) -> str:
        """Read visible labels/question text from the active window natively without Tesseract."""
        if not COM_AVAILABLE:
            return ""
        pythoncom.CoInitialize()
        try:
            client, uia = self._get_uia_client()
            if client is None:
                return ""
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            root = client.ElementFromHandle(hwnd) if hwnd else client.GetRootElement()
            if root is None:
                return ""

            text_types = [
                uia.UIA_TextControlTypeId,
                uia.UIA_RadioButtonControlTypeId,
                uia.UIA_CheckBoxControlTypeId,
                uia.UIA_ButtonControlTypeId,
                uia.UIA_HyperlinkControlTypeId,
                uia.UIA_EditControlTypeId,
            ]
            cond = self._build_or_condition(client, uia, text_types)
            arr = root.FindAll(uia.TreeScope_Subtree, cond)
            if not arr or arr.Length == 0:
                return ""

            snippets: list[str] = []
            seen: set[str] = set()
            total_len = 0
            limit = min(arr.Length, 200)
            for i in range(limit):
                if total_len >= max_chars:
                    break
                try:
                    el = arr.GetElement(i)
                    if el.CurrentIsOffscreen:
                        continue
                    txt = (el.CurrentName or "").strip()
                    if len(txt) < 2:
                        continue
                    low = txt.lower()
                    if low in seen:
                        continue
                    seen.add(low)
                    snippets.append(txt)
                    total_len += len(txt) + 2
                except Exception:
                    continue
            return ". ".join(snippets)[:max_chars]
        except Exception:
            return ""
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


class ScreenOverlayManager:
    """
    Lazy non-focus-stealing, click-through tkinter HUD for:
      - Numbered UI element badges ('show numbers' -> 'click 4')
      - Zoomable 3x3 numbered screen grid ('show grid' -> 'grid 5' -> 'click 3')
    """

    TRANSPARENT_KEY = "#010203"

    def __init__(self):
        self._cmd_q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._mode: str | None = None  # "numbers" | "grid" | None
        self._elements: list[dict[str, Any]] = []
        self._grid_rect: tuple[int, int, int, int] | None = None

    def _ensure_thread(self) -> bool:
        if not TK_AVAILABLE:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = threading.Thread(target=self._tk_main, daemon=True)
            self._thread.start()
            return True

    def _make_clickthrough(self, hwnd: int) -> None:
        try:
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd,
                GWL_EXSTYLE,
                style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            )
        except Exception:
            pass

    def _tk_main(self) -> None:
        root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-transparentcolor", self.TRANSPARENT_KEY)
        except Exception:
            pass
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        root.geometry(f"{sw}x{sh}+0+0")
        canvas = tk.Canvas(
            root,
            width=sw,
            height=sh,
            bg=self.TRANSPARENT_KEY,
            highlightthickness=0,
        )
        canvas.pack(fill="both", expand=True)
        root.update_idletasks()
        self._make_clickthrough(root.winfo_id())

        def poll():
            try:
                while True:
                    action, payload = self._cmd_q.get_nowait()
                    if action == "QUIT":
                        root.destroy()
                        return
                    if action == "HIDE":
                        canvas.delete("all")
                        root.withdraw()
                    elif action == "NUMBERS":
                        canvas.delete("all")
                        for el in payload:
                            idx = str(el["idx"])
                            x = max(14, min(sw - 22, el["rect"][0] + 10))
                            y = max(14, min(sh - 16, el["rect"][1] + 10))
                            canvas.create_rectangle(
                                x - 12, y - 10, x + 14, y + 10,
                                fill="#111827", outline="#38BDF8", width=2,
                            )
                            canvas.create_text(
                                x + 1, y, text=idx, fill="#FACC15",
                                font=("Segoe UI", 10, "bold"),
                            )
                        root.deiconify()
                        root.lift()
                    elif action == "GRID":
                        l, t, r, b = payload
                        canvas.delete("all")
                        cw = (r - l) / 3.0
                        ch = (b - t) / 3.0
                        for i in range(4):
                            gx = int(l + i * cw)
                            gy = int(t + i * ch)
                            canvas.create_line(gx, t, gx, b, fill="#38BDF8", width=2)
                            canvas.create_line(l, gy, r, gy, fill="#38BDF8", width=2)
                        cell = 1
                        for row in range(3):
                            for col in range(3):
                                cx = int(l + (col + 0.5) * cw)
                                cy = int(t + (row + 0.5) * ch)
                                canvas.create_oval(
                                    cx - 18, cy - 18, cx + 18, cy + 18,
                                    fill="#0F172A", outline="#38BDF8", width=2,
                                )
                                canvas.create_text(
                                    cx, cy, text=str(cell), fill="#FACC15",
                                    font=("Segoe UI", 14, "bold"),
                                )
                                cell += 1
                        root.deiconify()
                        root.lift()
            except queue.Empty:
                pass
            root.after(40, poll)

        root.after(40, poll)
        try:
            root.mainloop()
        except Exception:
            pass

    def show_numbers(self, elements: list[dict[str, Any]]) -> int:
        if not elements or not self._ensure_thread():
            return 0
        self._mode = "numbers"
        self._elements = list(elements)
        self._cmd_q.put(("NUMBERS", self._elements))
        return len(self._elements)

    def show_grid(self) -> None:
        if not self._ensure_thread():
            return
        sw, sh = pyautogui.size() if PYAUTOGUI_AVAILABLE else (1920, 1080)
        self._mode = "grid"
        self._grid_rect = (0, 0, int(sw), int(sh))
        self._cmd_q.put(("GRID", self._grid_rect))

    def _cell_rect(self, cell_num: int) -> tuple[int, int, int, int]:
        l, t, r, b = self._grid_rect
        row = (cell_num - 1) // 3
        col = (cell_num - 1) % 3
        cw = (r - l) / 3.0
        ch = (b - t) / 3.0
        return (
            int(l + col * cw),
            int(t + row * ch),
            int(l + (col + 1) * cw),
            int(t + (row + 1) * ch),
        )

    def zoom_grid(self, cell_num: int) -> bool:
        if cell_num < 1 or cell_num > 9:
            return False
        if self._mode != "grid":
            self.show_grid()
        self._grid_rect = self._cell_rect(cell_num)
        self._cmd_q.put(("GRID", self._grid_rect))
        return True

    def get_cell_center(self, cell_num: int) -> tuple[int, int] | None:
        if cell_num < 1 or cell_num > 9:
            return None
        if self._grid_rect is None:
            sw, sh = pyautogui.size() if PYAUTOGUI_AVAILABLE else (1920, 1080)
            self._grid_rect = (0, 0, int(sw), int(sh))
        cl, ct, cr, cb = self._cell_rect(cell_num)
        return int((cl + cr) / 2), int((ct + cb) / 2)

    def click_numbered(self, number: int, button: str = "left", clicks: int = 1) -> tuple[bool, str]:
        if not PYAUTOGUI_AVAILABLE:
            return False, ""
        if self._mode == "numbers":
            for el in self._elements:
                if el["idx"] == number:
                    self.hide()
                    time.sleep(0.06)
                    pyautogui.moveTo(el["cx"], el["cy"], duration=0.12)
                    pyautogui.click(el["cx"], el["cy"], button=button, clicks=clicks)
                    return True, el["name"] or f"item {number}"
            return False, ""

        if self._mode == "grid" and 1 <= number <= 9:
            cx, cy = self.get_cell_center(number)
            self.hide()
            time.sleep(0.06)
            pyautogui.moveTo(cx, cy, duration=0.12)
            pyautogui.click(cx, cy, button=button, clicks=clicks)
            return True, f"grid {number}"

        return False, ""

    def drag_cells(self, src_cell: int, dst_cell: int) -> bool:
        if not PYAUTOGUI_AVAILABLE:
            return False
        p1 = self.get_cell_center(src_cell)
        p2 = self.get_cell_center(dst_cell)
        if not p1 or not p2:
            return False
        self.hide()
        time.sleep(0.06)
        pyautogui.moveTo(p1[0], p1[1], duration=0.12)
        pyautogui.dragTo(p2[0], p2[1], duration=0.35, button="left")
        return True

    def hide(self) -> None:
        self._mode = None
        self._grid_rect = None
        self._cmd_q.put(("HIDE", None))

    def shutdown(self) -> None:
        self._mode = None
        self._cmd_q.put(("QUIT", None))
