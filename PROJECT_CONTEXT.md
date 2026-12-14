# MotionQ (`MotionQ---App`) — Project Context & Architecture Audit

> Generated via read-only codebase audit. Every claim below is verified directly against files in the repository.

---

## 1. Project Overview

- **Name**: **MotionQ** (also titled **Face Control System** / **Multi-Feature Face Control System** in `mainController.py` and `README.md`; repository URL referenced in `environment.yml`: `https://github.com/dishasakaria/MotionQ---App.git`).
- **Purpose**: A desktop hands-free computer control system combining real-time webcam facial tracking (iris gaze cursor movement, double-blink clicking, smile right-clicking, head-tilt scrolling), offline/online voice command execution (app/web launching, dictation, OCR smart-clicking, screen reading, macro recording/playback, window/tab/media/system automation), and a floating Tkinter on-screen virtual keyboard.
- **Problem It Solves**: Enables users with limited mobility or anyone needing hands-free interaction to operate a Windows/Linux desktop using eye gaze, facial gestures, and natural voice commands without relying on physical mouse/keyboard input or cloud speech APIs (offline-first via Vosk).
- **Target Users**: End users seeking assistive/hands-free desktop accessibility (Windows 10/11 primary target per `environment.yml` and `MotionQ.spec`; partial Linux support in `voice_commands.py` and `head.py`).
- **Current Status**: **Functional Prototype / Pre-release Desktop App**. Evidence:
  - Production-oriented packaging (`MotionQ.spec`) and pinned Conda environment (`environment.yml`) exist alongside bundled Vosk acoustic/graph models (`model/`, `model-en-in/`).
  - However, there are **zero automated tests**, **no CI/CD pipelines**, an **outdated `README.md`**, a **broken secondary entry point (`mainController_keyboard.py`)**, hardcoded placeholder contacts (`CONTACTS` in `voice_commands.py`), and pre-populated developer calibration data tracked in `calibration_data.json`.

---

## 2. Tech Stack

| Layer | Technology | Version (from repo) | Where Used |
|---|---|---|---|
| **Language** | Python | `3.10.20` (`environment.yml`), `3.8+` (`README.md`) | All `*.py` files, `MotionQ.spec` |
| **Computer Vision** | OpenCV (`opencv-python`, `opencv-contrib-python`) | `4.13.0.92` (`environment.yml`), `>=4.8.0` (`requirements.txt`) | `mainController.py`, `mainController_keyboard.py`, `eyefeature.py`, `smile.py`, `head.py`, `voice_commands.py` |
| **Face / Iris Landmarks** | MediaPipe (`mediapipe.solutions.face_mesh`) | `0.10.10` (`environment.yml`), `>=0.10.0,<0.11.0` (`requirements.txt`) | `mainController.py`, `eyefeature.py`, `smile.py`, `head.py` |
| **Numerical Arrays** | NumPy | `2.2.6` (`environment.yml`), `>=1.24.0` (`requirements.txt`) | `eyefeature.py`, `vosk_backend.py`, `calibration_manager.py` |
| **GUI / Input Automation** | PyAutoGUI | `0.9.54` | `eyefeature.py`, `smile.py`, `head.py`, `virtual_keyboard.py`, `voice_commands.py` |
| **Low-level Input & Macros** | `pynput` | `1.8.2` (`environment.yml`), `>=1.7.6` (`requirements.txt`) | `virtual_keyboard.py`, `voice_commands.py` |
| **On-Screen UI** | `tkinter` (Python stdlib) | Python 3.10 stdlib | `virtual_keyboard.py` |
| **Offline Speech Recognition** | Vosk (`vosk`) + Kaldi models (`model/`, `model-en-in/`) | `0.3.45` | `vosk_backend.py`, `mainController.py`, `voice_commands.py` |
| **Audio Capture (Primary)** | `sounddevice` (PortAudio) | `0.5.5` (`environment.yml`), `>=0.5.0` (`requirements.txt`) | `vosk_backend.py` (`_AudioMixin`, `StrictListener`, `SmartListener`) |
| **Audio Capture (Fallback)** | `PyAudio` | `0.2.14` (`environment.yml`), `>=0.2.13` (`requirements.txt`) | `mainController.py`, `voice_commands.py` |
| **Online Speech Fallback** | `SpeechRecognition` (Google Web Speech API) | `3.15.2` (`environment.yml`), `>=3.10.0` (`requirements.txt`) | `mainController.py`, `voice_commands.py` (disabled by default) |
| **Text-to-Speech (TTS)** | `pyttsx3` + `comtypes` + `pywin32` (`pythoncom` / SAPI5) | `pyttsx3==2.99`, `comtypes==1.5.0`, `pywin32==312` | `voice_commands.py` |
| **OCR (Smart Click / Reader)** | `pytesseract` + `Pillow` (+ external Tesseract binary) | `pytesseract==0.3.13`, `pillow==12.1.1` | `voice_commands.py` |
| **Window Management** | `PyGetWindow` (Windows) / `wmctrl` (Linux CLI) | `0.0.9` | `voice_commands.py` |
| **Packaging** | PyInstaller | `6.22.3` (`environment.yml`), `>=6.0.0` (`requirements.txt`) | `MotionQ.spec` |
| **Protobuf** | `protobuf` | `3.20.3` (`environment.yml`), `>=3.20.3,<4.0.0` (`requirements.txt`) | Transitive MediaPipe constraint |

---

## 3. Repository Structure

> **Note on skipped/absent vendor & generated directories**: None of `node_modules`, `.git`, `venv`, `__pycache__`, `dist`, `build`, or `.next` exist on disk in this workspace snapshot. However, `.gitignore` explicitly ignores `__pycache__/`, `*.py[cod]`, `.venv/`, `venv/`, `env/`, `ENV/`, `build/`, `build_release/`, `dist/`, `dist_release/`, `.pytest_cache/`, `vosk-model-*/`, `*.zip`, and `*.log`.

```text
MotionQ---App-main/
├── .gitignore                      # Ignores caches, venvs, PyInstaller build/dist outputs, extra models, .env
├── .vscode/
│   └── settings.json               # Configures VS Code Python extension to use Conda
├── environment.yml                 # Pinned Conda environment ('facecontrol', Python 3.10.20) & collaborator setup notes
├── requirements.txt                # Pip dependency ranges and OS prerequisite notes (Tesseract, wmctrl, tk)
├── MotionQ.spec                    # PyInstaller onedir build spec (bundles models, DLLs, runtime hook for calibration)
├── README.md                       # Older user documentation (out of sync with current 5-mode offline Vosk codebase)
├── calibration_data.json           # Persisted smile & head calibration thresholds (pre-populated in repo)
├── calibration_manager.py          # CalibrationManager class: JSON load/save for 'smile' and 'head' calibration
├── mainController.py               # Primary application entry point: webcam init, calibration, voice mode switcher
├── mainController_keyboard.py      # Secondary CLI keyboard-driven mode switcher (currently broken for modes 1 & 2)
├── eyefeature.py                   # EyeTrackingMouse: MediaPipe iris gaze cursor control + adaptive EAR double-blink click
├── smile.py                        # run_smile_control: lip-corner distance smile detector -> right-click (+ eye tracking)
├── head.py                         # run_head_control / run_head_eye_control: nose-Y tilt hysteresis -> scroll (+ eye tracking)
├── virtual_keyboard.py             # VirtualKeyboard (Tkinter) + run_keyboard_mode (+ background eye tracking)
├── voice_commands.py               # VoiceCommandController: 100+ voice commands, dictation, OCR, macros, TTS, fallbacks
├── vosk_backend.py                 # StrictListener (mode switch), SmartListener (free-form + prefixes + phonetic fixes), VAD
├── final features/                 # Empty directory on disk (noted in environment.yml as legacy nested folder to leave untouched)
├── model/                          # US English Vosk Kaldi model (tracked; used by StrictListener & _listen_vosk_free)
│   ├── README                      # Alpha Cephei US English mobile Vosk model metadata
│   ├── am/final.mdl                # Acoustic model (~15.9 MB)
│   ├── conf/
│   │   ├── mfcc.conf               # 16 kHz, 40 mel bins / 40 cepstra config
│   │   └── model.conf              # Kaldi decoder beam & endpointing config
│   ├── graph/
│   │   ├── Gr.fst                  # Grammar FST (~24.0 MB)
│   │   ├── HCLr.fst                # Decoding graph (~22.4 MB)
│   │   ├── disambig_tid.int        # Disambiguation symbol IDs
│   │   └── phones/word_boundary.int
│   └── ivector/                    # Speaker adaptation i-vector extractor (final.dubm, final.ie, final.mat, cmvn, splice)
└── model-en-in/                    # Indian English Vosk model 'vosk-model-small-en-in-0.4' (used by SmartListener)
    ├── README                      # "Indian English model for mobile Vosk applications"
    ├── am/final.mdl                # Acoustic model (~13.8 MB)
    ├── conf/
    │   ├── mfcc.conf               # 8 kHz, 20 mel bins / 20 cepstra config
    │   └── model.conf              # Kaldi decoder beam & endpointing config
    ├── graph/                      # Gr.fst (~24.0 MB), HCLr.fst (~10.4 MB), disambig_tid.int, phones/word_boundary.int
    └── ivector/                    # i-vector extractor files
```

---

## 4. Architecture

MotionQ is a **single-process, multi-threaded desktop application** orchestrated by `mainController.py`:

- **Main Thread (Controller & Mode Listener)**: Opens a single shared OpenCV `VideoCapture(0)` handle, runs startup calibration (`CalibrationManager`), creates one shared `EyeTrackingMouse` instance, and iterates over `listen_for_commands()` (which wraps `vosk_backend.StrictListener` by default).
- **Worker Thread (Active Feature Mode)**: Each selected mode (`0..4`) runs inside a `threading.Thread(..., daemon=True)` executing `run_feature()`, controlled via a `stop_flag` (`threading.Event`).
- **Microphone Ownership Handoff**: Only one recognizer owns the microphone at a time. When entering Mode `3` (`voice`), `mainController.py` sets `voice_mode_active` (`threading.Event`), causing the main mode listener (`StrictListener.listen` or `_listen_with_pyaudio_vosk` or `listen_with_google`) to close its audio stream and set `voice_mic_released`. `VoiceCommandController` then opens its own stream via `SmartListener` until it exits, clearing `voice_mode_active`.
- **Shared Camera & Composite Frame Processing**: Rather than opening multiple webcams, `cap` is passed to every feature. In combined modes (`smile`, `head`), the mode loop grabs and flips one frame, calls `eye_tracker.process_frame(frame)` first for cursor/blink control, then runs its own MediaPipe `FaceMesh` pass on the same frame. In `keyboard` mode, `run_keyboard_mode` spawns a sub-thread for `eye_tracker.run_modular` while running Tkinter `mainloop()`.
- **TTS Echo Suppression**: `VoiceCommandController` runs `pyttsx3` on daemon threads protected by `_tts_lock` and exposes `is_mic_suppressed()`. `SmartListener` passes this to `_AudioMixin._audio_callback` so microphone chunks captured during TTS playback (plus a `0.35s` post-TTS guard window) emit `"DISCARD"` and reset the recognizer, preventing self-triggering.

```mermaid
flowchart TD
    Main["mainController.py (Main Thread)"]
    Cal["calibration_manager.py<br/>(CalibrationManager)"]
    CalJSON[("calibration_data.json")]
    Strict["vosk_backend.py<br/>(StrictListener + model/)"]
    Worker["Worker Thread: run_feature()"]
    Eye["eyefeature.py<br/>(EyeTrackingMouse)"]
    Smile["smile.py<br/>(run_smile_control)"]
    Head["head.py<br/>(run_head_control)"]
    Voice["voice_commands.py<br/>(VoiceCommandController)"]
    Smart["vosk_backend.py<br/>(SmartListener + model-en-in/)"]
    KB["virtual_keyboard.py<br/>(VirtualKeyboard / Tkinter)"]
    OS["OS / Desktop<br/>(PyAutoGUI, pynput, pyttsx3, Tesseract, Browser)"]
    Macros[("~/.face_control_macros.json")]

    Main --> Cal
    Cal <--> CalJSON
    Main --> Strict
    Main -- "spawns daemon thread + stop_flag" --> Worker
    Main <-- "voice_mode_active / voice_mic_released" --> Voice
    Worker -->|"mode 0"| Eye
    Worker -->|"mode 1 (+eye_tracker)"| Smile
    Worker -->|"mode 2 (+eye_tracker)"| Head
    Worker -->|"mode 3"| Voice
    Worker -->|"mode 4 or result=='KEYBOARD'"| KB
    Smile -->|process_frame| Eye
    Head -->|process_frame| Eye
    KB -->|sub-thread run_modular| Eye
    Voice --> Smart
    Voice <--> Macros
    Eye --> OS
    Smile --> OS
    Head --> OS
    Voice --> OS
    KB --> OS
```

---

## 5. Core Flows

### Flow 1: Startup, Calibration & Voice Mode Switching
1. `mainController.py` (`__main__`) opens `cv2.VideoCapture(0)` at `640x480` and instantiates `CalibrationManager()` (loading `calibration_data.json`).
2. `initial_calibration(cap, calibration_manager)` checks `is_calibrated('smile')` and `is_calibrated('head')`. If missing, it runs `auto_calibrate_smile` (3s neutral + 3s big smile lip-corner distance via MediaPipe landmarks `61` and `291`) and/or `auto_calibrate_head` (3s neutral nose tip `landmark[1]` Y-coordinate), saving results to `calibration_data.json`.
3. `EyeTrackingMouse()` is instantiated once and reused across modes.
4. `listen_for_commands()` calls `listen_with_vosk()` -> `StrictListener(model_name="model")` (or `_listen_with_pyaudio_vosk` if `sounddevice` is unavailable; `listen_with_google` only if `allow_online_fallback=True`).
5. When `StrictListener.listen()` yields a validated single-word command (`"eye"`, `"smile"`, `"head"`, `"voice"`, `"keyboard"` with confidence `>= 0.70` and `2.5s` cooldown), `mainController.py` sets `stop_flag` on any running worker thread, joins it (`timeout=3`), creates a new `threading.Event()`, and starts `run_feature(...)` in a daemon thread.

### Flow 2: Eye Tracking & Combined CV Modes (`eye`, `smile`, `head`)
1. **Eye-only (`mode == 0`)**: `EyeTrackingMouse.run_modular(cap, stop_flag)` resets blink FSM state (`reset_blink_state()`), reads frames in a loop, flips horizontally (`cv2.flip(frame, 1)`), and calls `self.process_frame(frame)`.
2. **`process_frame(frame)`** (`eyefeature.py`):
   - Runs MediaPipe `FaceMesh` (`refine_landmarks=True`).
   - Averages iris landmarks (`LEFT_IRIS = [474..477]`, `RIGHT_IRIS = [469..472]`) in `get_iris_position()`.
   - Maps offset from `(0.5, 0.5)` non-linearly (`sign(o) * |o|**1.2` for `|o| > 0.1`) in `map_to_screen()`, then averages over a 7-frame `deque` in `smooth_coordinates()`.
   - Evaluates blink state via `detect_blink()` using distance-invariant Eye Aspect Ratio (EAR) with an adaptive `_open_ear` EMA baseline (falling back to normalized vertical eye height if eye corner span `<= 0.005`).
   - Moves mouse via `pyautogui.moveTo()` when eyes are open and movement exceeds `jitter_deadzone_px` (`2.0`).
   - Advances a 4-state double-blink FSM (`IDLE` -> `BLINK_1` -> `WAIT_FOR_2` -> `BLINK_2`) bounded by `min_blink_duration=0.025s`, `max_blink_duration=0.50s`, `min_inter_blink_gap=0.065s`, `double_blink_window=0.75s`, and `click_cooldown_sec=0.85s`, calling `pyautogui.click()` on completion.
3. **Smile (`mode == 1`, `smile.py:run_smile_control`)**: Captures frame, calls `eye_tracker.process_frame(frame)`, runs its own `FaceMesh` to compute pixel Euclidean distance between landmarks `61` and `291`, and executes `pyautogui.click(button="right")` with hysteresis (`trigger_distance = neutral + threshold`, `rearm_distance = neutral + 0.5 * threshold`) and `2.0s` cooldown.
4. **Head (`mode == 2`, `head.py:run_head_control`)**: Captures frame, copies raw `rgb_frame` before eye overlays, calls `eye_tracker.process_frame(frame)`, runs its own `FaceMesh` for `landmark[1].y * h`, applies hysteresis (`scroll_threshold=20.0`, `release_threshold=12.0`) to transition between `"NEUTRAL"`, `"UP"`, `"DOWN"`, and calls `pyautogui.scroll(±EFFECTIVE_SCROLL)` (`120` dwData per Windows wheel notch) every `0.15s`.

### Flow 3: Voice Command Mode & Mic Handoff (`mode == 3`)
1. `mainController.py` sets `voice_mode_active` before spawning `run_feature(3, ...)`. `StrictListener` exits its `sounddevice.InputStream` loop and sets `voice_mic_released`.
2. `run_feature` waits up to `5s` on `voice_mic_released.wait(timeout=5)`, constructs `VoiceCommandController(cap=cap)`, and calls `vc.run(stop_flag)`.
3. `VoiceCommandController._build_recognizer()` initializes `SmartListener` (`RobustVoskListener` alias) using `model-en-in/`, `25 ms` audio blocks (`400` samples), `400 ms` silence timeout, `500 ms` pre-speech ring buffer, `is_muted_fn=self.is_mic_suppressed`, and `is_dictating_fn=lambda: self.dictate_mode`.
4. Inside `SmartListener.listen()`:
   - `_AudioMixin._audio_callback` computes RMS vs adaptive `_noise_floor * 1.8`, buffers pre-speech chunks, enqueues `"AUDIO"`, `"END"`, or `"DISCARD"` events into a bounded queue (`maxsize=256`).
   - On `"END"`, `_finalize_utterance()` extracts text; non-dictation speech passes through `_resolve_command_utterance()` (handles incomplete prefixes like `"open"` / `"search for"` held up to `2.5s`, closed compound heads like `"stop"` -> `"stop voice"`, `_apply_phonetic_fixes()`, and `difflib` `_fuzzy_correct()`; free-text commands pause `200 ms` in settling to merge hesitation fragments).
5. `VoiceCommandController.execute(text)` routes the command (dictation typing, exit, keyboard switch, OCR smart click, screen reader, window switch, macros, quick replies, browser/app/system/file actions).
6. If `execute` returns `'EXIT'`, `vc.run()` returns `None` and clears `voice_mode_active` so `StrictListener` re-acquires the mic. If `execute` returns `'KEYBOARD'`, `mainController.py` clears `stop_flag` and launches `run_keyboard_mode(...)`.

### Flow 4: Virtual Keyboard + Eye Tracking (`mode == 4` or Voice → Keyboard)
1. `virtual_keyboard.py:run_keyboard_mode(cap, stop_flag, eye_tracker)` starts a daemon `_eye_thread` running `eye_tracker.run_modular(cap, eye_stop)` and a `_watch` thread that mirrors `stop_flag` onto `eye_stop`.
2. `VirtualKeyboard().build(stop_flag)` constructs a borderless/always-on-top (`-topmost`) Catppuccin-themed Tkinter window anchored near the bottom of the screen, polls `stop_flag` every `150 ms`, and enters `self.root.mainloop()`.
3. Clicking (via physical mouse or eye double-blink) triggers `VirtualKeyboard._on_click(key)`, handling `SHIFT` (single-use toggle), `CAPS` (persistent toggle + key press), special keys, and characters via `pynput.keyboard.Controller` (or `pyautogui` fallback).

### Flow 5: OCR Smart Click, Screen Reader & Macro Automation
1. **Smart Click (`voice_commands.py:_smart_click`)**: Takes full-screen `pyautogui.screenshot()`, runs `pytesseract.image_to_data(..., config='--psm 11')`, searches for `target_text.lower()` as a substring of any individual OCR word token, moves to bounding-box center, and clicks.
2. **Screen Reader (`_read_screen` / `_read_region_top`)**: Captures full screen (or top `80 px` for `"list tabs"`), extracts text via `pytesseract.image_to_string(..., config='--psm 6')`, truncates at 800 chars, and speaks via `pyttsx3`.
3. **Macro Record & Playback (`_start_macro`, `_stop_macro`, `_play_macro`)**: Uses `pynput.mouse.Listener` and `pynput.keyboard.Listener` to record timestamped `(type, t, ...)` tuples, persists `_MACROS` to `~/.face_control_macros.json`, and replays them on a daemon thread using `pyautogui` and `pynput.keyboard.Controller` (capping single event gaps at `2.0s`).

---

## 6. Key Files Deep-Dive

| File | Purpose & Main Symbols | Inputs / Outputs | Dependencies | Tricky Details |
|---|---|---|---|---|
| `mainController.py` | Main entry point, startup calibration, voice mode switching, thread/mic arbitration (`VALID_COMMANDS`, `MODE_NAMES`, `listen_with_vosk`, `_listen_with_pyaudio_vosk`, `listen_with_google`, `run_feature`, `auto_calibrate_smile`, `auto_calibrate_head`, `initial_calibration`) | Reads webcam `0`, `calibration_data.json`, mic audio; spawns worker threads | `cv2`, `pyaudio`, `speech_recognition`, `vosk`, `mediapipe`, `eyefeature`, `smile`, `head`, `calibration_manager`, `voice_commands`, `virtual_keyboard`, `vosk_backend` | Reconfigures `stdout`/`stderr` to UTF-8 at import; coordinates mic via `voice_mode_active` and `voice_mic_released` `threading.Event`s; calibration helpers never close their `FaceMesh` objects |
| `vosk_backend.py` | Dual-mode Vosk engine (`_AudioMixin`, `StrictListener`, `SmartListener`, `RobustVoskListener` alias, `get_cached_vosk_model`, `resolve_resource_path`, `validate_vosk_model`, `_download_model`, `_apply_phonetic_fixes`, `COMMAND_PREFIXES`, `INCOMPLETE_PREFIXES`, `PHONETIC_FIXES`, `KNOWN_ARGS`) | Reads 16 kHz float32 mic audio via `sounddevice`, loads `model/` or `model-en-in/`, yields accepted command strings | `numpy`, `sounddevice`, `vosk`, `difflib`, `queue`, `urllib.request`, `zipfile` | Caches loaded Vosk `Model` instances in `_MODEL_CACHE`; implements VAD + pre-speech ring buffer + pending incomplete-command window (`2.5s`) + free-text settle window (`0.20s`) + dictation exit-word holding (`1.2s`) |
| `voice_commands.py` | Full voice command controller (`VoiceCommandController`, `CONTACTS`, `APP_MAP`, `WEBSITE_MAP`, `FOLDER_MAP`, `QUICK_REPLIES`, `_MACROS`) | Receives recognized text from `SmartListener` (or `_listen_vosk_free` / `_listen_google`); drives OS, browser, OCR, TTS, macros | `vosk_backend`, `pyaudio`, `cv2`, `pyautogui`, `pyttsx3`, `pythoncom`, `pytesseract`, `PIL`, `pynput`, `pygetwindow`, `vosk`, `speech_recognition` | `execute()` returns `True`, `False`, `'EXIT'`, or `'KEYBOARD'`; TTS runs on daemon thread with Windows COM init/uninit; shutdown/restart sleep `5s` synchronously without an abort path |
| `eyefeature.py` | Iris gaze cursor controller + double-blink left-click (`EyeTrackingMouse`: `get_iris_position`, `detect_blink`, `smooth_coordinates`, `map_to_screen`, `process_frame`, `run_modular`, `reset_blink_state`) | Input: BGR webcam frame; Output: annotated BGR frame + `pyautogui.moveTo`/`click` | `cv2`, `mediapipe`, `pyautogui`, `numpy`, `collections.deque` | Sets `pyautogui.FAILSAFE = False`; adapts `_open_ear` dynamically via EMA when eye corner landmarks are wide enough, else falls back to normalized vertical height |
| `smile.py` | Smile-to-right-click controller (`run_smile_control`) | Inputs: `cap`, `stop_flag`, `calibration_manager`, optional `eye_tracker`; Output: `pyautogui.click(button="right")` + OpenCV window | `cv2`, `pyautogui`, `mediapipe`, `math` | Falls back to `neutral_distance=50.0, smile_threshold=10.0` if uncalibrated; uses hysteresis (`rearm_distance`) + `2.0s` cooldown; note `README.md` wrongly says it switches tabs |
| `head.py` | Head-tilt scrolling controller (`run_head_control`, `run_head_eye_control`) | Inputs: `cap`, `stop_flag`, `calibration_manager`, optional `eye_tracker`, tuning kwargs; Output: `pyautogui.scroll` + OpenCV HUD | `os`, `time`, `cv2`, `mediapipe`, `pyautogui` | Aborts immediately if head is not calibrated; copies `rgb_frame` before `eye_tracker.process_frame(frame)` draws overlays; sets `wheel_unit=60` on Windows (`120` dwData = 1 notch) |
| `virtual_keyboard.py` | Floating QWERTY+function Tkinter keyboard (`VirtualKeyboard`, `run_keyboard_mode`, `ROWS`, `SHIFT_MAP`, `KEY_META`, `THEME`) | Inputs: `cap`, `stop_flag`, optional `eye_tracker`; Output: simulated keystrokes via `pynput`/`pyautogui` | `tkinter`, `threading`, `pynput`, `pyautogui` | Spawns `_eye_thread` (`eye_tracker.run_modular`) and `_watch` thread; `CTRL`/`ALT`/`WIN` buttons are intentionally no-ops on click |
| `calibration_manager.py` | JSON persistence wrapper (`CalibrationManager`) | Reads/writes `calibration_data.json` | `json`, `os`, `numpy` (imported, unused) | Bare `except:` on `load()` returns `{}` silently; relative filepath is monkey-patched in frozen EXE by `MotionQ.spec`'s runtime hook |
| `mainController_keyboard.py` | Legacy terminal `input()` mode switcher (`1`/`2`/`3`/`q`) (`listen_for_keyboard`, `run_feature`) | Stdin commands; `cv2.VideoCapture(0)` | `threading`, `cv2`, `eyefeature`, `smile`, `head` | **Broken**: calls `run_smile_control(cap, stop_flag)` and `run_head_control(cap, stop_flag)` without required `calibration_manager` arg |
| `MotionQ.spec` | PyInstaller build script (`onedir` EXE `MotionQ.exe`) | Bundles `mainController.py`, `model/`, `model-en-in/`, `calibration_data.json`, PortAudio DLLs | `PyInstaller`, `_sounddevice_data`, all runtime packages | Generates `rthook_motionq_paths.py` in `workpath` to copy/resolve `calibration_data.json` beside the EXE when `sys.frozen` is True |

---

## 7. Data Layer

There is **no SQL/NoSQL database**. State and models are stored locally on disk and in memory:

### Local Data Files & Schemas
1. **`calibration_data.json`** (repo root; copied beside `MotionQ.exe` in frozen builds):
   ```json
   {
     "smile": {
       "neutral_intensity": 60.96567327515614,
       "smile_threshold": 8.0
     },
     "head": {
       "neutral_y": 324.6630434782609
     }
   }
   ```
   - Written by `CalibrationManager.set_smile_calibration()` and `set_head_calibration()` (`calibration_manager.py`).
2. **`~/.face_control_macros.json`** (`voice_commands.py:_MACRO_FILE`):
   - Schema: `{ "<macro_name>": [ [<event_type>, <rel_time_sec>, ...args], ... ] }`
   - Event tuples: `("move", t, x, y)`, `("click", t, x, y, str(button), pressed)`, `("scroll", t, x, y, dx, dy)`, `("key_press", t, k)`, `("key_release", t, k)`.
3. **Media Captures (`voice_commands.py`)**:
   - Screenshots: `~/Pictures/screenshot_YYYYMMDD_HHMMSS.png`
   - Webcam photos: `~/Pictures/photo_YYYYMMDD_HHMMSS.png`
4. **In-Memory Static/Mutable Tables (`voice_commands.py`)**:
   - `CONTACTS` (4 placeholder entries: `mom`, `dad`, `boss`, `friend`)
   - `APP_MAP` (21 app aliases -> `linux` / `windows` commands)
   - `WEBSITE_MAP` (30 website aliases -> URLs; note `"maps"` key appears twice)
   - `FOLDER_MAP` (6 user directories under `~`)
   - `QUICK_REPLIES` (10 canned responses; `"add quick reply"` mutates this dict in RAM only — **not persisted**)

### ML / Speech Models
- **MediaPipe FaceMesh** (`mp.solutions.face_mesh.FaceMesh`, bundled inside `mediapipe==0.10.10`): 468 face + 10 iris landmarks (`refine_landmarks=True`). Key landmarks used: iris `469–472` & `474–477`, eye corners `33, 133, 362, 263`, eyelids `159, 145, 386, 374, 160, 144, 158, 153, 385, 380, 387, 373` (`eyefeature.py`), lip corners `61, 291` (`mainController.py`, `smile.py`), nose tip `1` (`mainController.py`, `head.py`).
- **Vosk US English (`model/`)**: Alpha Cephei mobile Vosk Kaldi nnet3/i-vector model (`README`: tedlium `10.38`, librispeech test-clean `9.85`, `0.11xRT`), `16000 Hz`, 40 MFCCs (`model/conf/mfcc.conf`). Used by `StrictListener` (`mainController.py`) and `_listen_vosk_free` (`voice_commands.py`).
- **Vosk Indian English (`model-en-in/`)**: `vosk-model-small-en-in-0.4` (~36 MB zip from `alphacephei.com`). `model-en-in/conf/mfcc.conf` configures 20 MFCCs at `8000 Hz`, while `vosk_backend.py` feeds `16000 Hz` PCM to `KaldiRecognizer`. Used by `SmartListener` (`voice_commands.py`).

---

## 8. APIs & Interfaces

MotionQ exposes **no HTTP/REST/WebSocket API**. Its interfaces are CLI entry points, voice grammars/commands, keyboard shortcuts, and Python module APIs:

| Interface / Symbol | Type | Input | Output / Side Effect | File |
|---|---|---|---|---|
| `python mainController.py` | CLI Entry Point | Webcam `0`, mic audio, `calibration_data.json` | Runs startup calibration + voice mode switcher (`0..4`) | `mainController.py` |
| `python mainController_keyboard.py` | CLI Entry Point (Broken) | Stdin `1` / `2` / `3` / `q` | Mode 0 works; Modes 1 & 2 raise `TypeError` | `mainController_keyboard.py` |
| Mode Switch Grammar | Voice (`StrictListener`) | Single words: `"eye"`, `"smile"`, `"head"`, `"voice"`, `"keyboard"` (`conf >= 0.70`) | Switches active feature thread (`0..4`) | `mainController.py`, `vosk_backend.py` |
| OpenCV Window Controls | Keyboard | `Q` (in CV window); `C` (eye mode reset); `Ctrl+C` (terminal) | Stops current mode / resets smoothing / exits app | `mainController.py`, `eyefeature.py`, `smile.py`, `head.py` |
| `EyeTrackingMouse.process_frame(frame)` | Public Method | BGR `np.ndarray` | Annotated BGR `np.ndarray` + cursor moves & double-blink click | `eyefeature.py` |
| `EyeTrackingMouse.run_modular(cap, stop_flag)` | Public Method | `cv2.VideoCapture`, `threading.Event` | Runs eye-tracking CV window loop until `stop_flag` or `Q` | `eyefeature.py` |
| `run_smile_control(cap, stop_flag, calibration_manager, eye_tracker=None)` | Public Function | Camera, event, `CalibrationManager`, optional `EyeTrackingMouse` | Right-clicks on smile (+ optional eye tracking) | `smile.py` |
| `run_head_control(cap, stop_flag, calibration_manager, eye_tracker=None, ...)` | Public Function | Camera, event, `CalibrationManager`, optional `EyeTrackingMouse`, thresholds | Scrolls up/down on head tilt (+ optional eye tracking) | `head.py` |
| `run_head_eye_control(...)` | Public Alias | Same as `run_head_control` (with required `eye_tracker`) | Delegates to `run_head_control` | `head.py` |
| `run_keyboard_mode(cap, stop_flag, eye_tracker=None)` | Public Function | Camera, event, optional `EyeTrackingMouse` | Launches Tkinter `VirtualKeyboard` + background eye tracking | `virtual_keyboard.py` |
| `VoiceCommandController.run(stop_flag=None)` | Public Method | Optional `threading.Event` | Runs `SmartListener` loop; returns `'KEYBOARD'` or `None` | `voice_commands.py` |
| `VoiceCommandController.execute(text)` | Public Method | Command string | Executes OS/app/web/OCR/macro/dictation action; returns `True`/`False`/`'EXIT'`/`'KEYBOARD'` | `voice_commands.py` |
| `StrictListener.listen(stop_event=None, calibrate_first=True)` | Generator | `threading.Event`, `bool` | Yields validated mode command string | `vosk_backend.py` |
| `SmartListener.listen(stop_event=None, calibrate_first=True)` | Generator | `threading.Event`, `bool` | Yields validated/corrected command or dictation string | `vosk_backend.py` |
| `CalibrationManager` methods | Class API | `filepath="calibration_data.json"` | `load()`, `save()`, `set_smile_calibration()`, `get_smile_calibration()`, `set_head_calibration()`, `get_head_calibration()`, `clear_all()`, `is_calibrated()` | `calibration_manager.py` |

### Voice Commands Supported by `VoiceCommandController.execute()` (`voice_commands.py`)
- **Mode / Dictation**: `"stop voice"` / `"exit voice"` / `"quit voice"` / `"face control"` / `"back to face"`, `"open keyboard"` / `"virtual keyboard"` / `"on screen keyboard"`, `"dictate"` / `"dictation mode"`, `"stop dictation"` / `"stop dictating"` / `"exit dictation"`.
- **OCR & Screen**: `"click on <word>"` / `"click <word>"`, `"read page"` / `"read screen"` / `"read this"` / `"read aloud"` / `"what does it say"`.
- **Windows & Tabs**: `"switch to <app>"` / `"focus <app>"` / `"go to window <app>"`, `"minimize"`, `"maximize"`, `"close window"` / `"close app"`, `"switch window"` / `"alt tab"`, `"show desktop"`, `"snap left"` / `"window left"`, `"snap right"` / `"window right"`, `"go to tab <1-9|name>"`, `"list tabs"` / `"show tabs"`, `"new tab"`, `"close tab"`, `"next tab"`, `"previous tab"`, `"open last closed tab"` / `"reopen tab"` / `"restore tab"`, `"pin tab"`, `"duplicate tab"`, `"mute tab"`.
- **Browser / Web / Productivity**: `"open <website|app|folder>"`, `"search [for] <query>"`, `"youtube <query>"`, `"go back"`, `"go forward"`, `"refresh"` / `"reload"`, `"hard refresh"`, `"bookmark"`, `"open bookmarks"`, `"full screen"`, `"zoom in"`, `"zoom out"`, `"reset zoom"`, `"zoom page <percent>"`, `"clear history"`, `"developer tools"`, `"new [google] doc|sheet|slide"`, `"translate <text>"`, `"define <word>"`, `"weather"`, `"news"`.
- **Mouse, Keyboard & Clipboard**: `"scroll up|down|top|bottom"`, `"page up|down"`, `"click"`, `"left|right|double|middle click"`, `"move mouse left|right|up|down|center|top right|top left|bottom"`, `"type <text>"`, `"write <text>"`, `"copy"`, `"copy all"`, `"paste"`, `"cut"`, `"undo"`, `"redo"`, `"select all"`, `"find"`, `"save"`, `"save as"`, `"print"`, `"press enter|escape|space|tab|backspace|delete"`, `"clear clipboard"`, `"show clipboard"`.
- **Macros & Quick Replies**: `"record macro [name]"`, `"stop recording [name]"`, `"run macro <name>"` / `"play macro <name>"`, `"list macros"`, `"delete macro <name>"`, `"quick reply <key>"`, `"add quick reply <key> as <message>"`, `"list quick replies"`.
- **Media, Comms, Files, Accessibility & System**: `"volume up|down"`, `"mute"`, `"unmute"`, `"play"`, `"pause"`, `"next|previous [song|track]"`, `"compose email"`, `"check inbox"`, `"reply email"`, `"email <contact>"`, `"whatsapp <contact>"` / `"message <contact>"`, `"call <contact>"` / `"video call <contact>"`, `"schedule meeting <title>"`, `"open telegram"`, `"zoom meeting"`, `"google meet"`, `"magnifier"`, `"narrator on|off"`, `"high contrast"`, `"bigger text"`, `"sticky keys"`, `"on screen keyboard"`, `"screenshot"`, `"take photo"`, `"lock screen"`, `"shutdown"`, `"restart"`, `"sleep"`, `"wifi on|off"`, `"battery"`, `"disk usage"`, `"task manager"`, `"time"`, `"date"`, `"set timer <N> <unit>"`, `"set alarm <time>"`, `"remind me <text>"`, `"new folder"`, `"new file"`, `"rename"`, `"empty trash"`, `"open recycle bin"`, `"help"`.

---

## 9. Configuration & Environment

- **Environment Variables**: **NONE READ** by any `.py` file. (`environment.yml` notes: *"MotionQ currently uses offline Vosk models and reads no .env secrets."*). `MotionQ.spec` prepends Conda DLL dirs to `os.environ["PATH"]` during PyInstaller build only.
- **Ports**: **NONE** (no network servers or sockets).
- **Config Files**:
  - `environment.yml`: Conda env `facecontrol` (Python `3.10.20`).
  - `requirements.txt`: Pip requirements.
  - `.vscode/settings.json`: Sets `"python-envs.defaultEnvManager"` and `"python-envs.defaultPackageManager"` to `"ms-python.python:conda"`.
  - `calibration_data.json`: Smile & head neutral baselines.
  - `model/conf/model.conf`, `model/conf/mfcc.conf`, `model-en-in/conf/model.conf`, `model-en-in/conf/mfcc.conf`: Kaldi acoustic/decoder settings.
- **External Binaries / Hardware / Services**:
  - **Webcam** (hardcoded index `0` in `mainController.py`, `mainController_keyboard.py`, `voice_commands.py:_take_photo`) and **Microphone** (`16000 Hz`, mono).
  - **Tesseract OCR binary** (optional; required by `pytesseract` for `"click on ..."` and `"read screen"`/`"list tabs"`).
  - **Linux CLI utilities** (if run on Linux): `wmctrl`, `xclip`, `xdg-open`, `gio`, `nmcli`, `gedit`, `gnome-magnifier`, `orca`, `onboard`, etc.
  - **Internet (optional)**: Only needed for `webbrowser.open(...)` commands, auto-downloading `vosk-model-small-en-in-0.4.zip` from `alphacephei.com` if `model-en-in/` is absent, or if `allow_online_fallback=True` is passed in code for Google Web Speech API.
- **Key Tunable Constants**:
  - `eyefeature.py`: `smoothing_frames=7`, `sensitivity=3.0`, `jitter_deadzone_px=2.0`, `double_blink_window=0.75`, `click_cooldown_sec=0.85`.
  - `head.py`: `scroll_threshold=20.0`, `release_threshold=12.0`, `scroll_amount=2`, `scroll_interval=0.15`, `wheel_unit=60` (Windows).
  - `smile.py`: `smile_cooldown=2.0`.
  - `vosk_backend.py`: `SAMPLE_RATE=16000`, `DEFAULT_MODE_CONFIDENCE=0.70`, `DEFAULT_BLOCKSIZE=800` (50 ms), `DEFAULT_COMMAND_BLOCKSIZE=400` (25 ms), `DEFAULT_COMMAND_SILENCE_TIMEOUT_SEC=0.400`, `DEFAULT_PENDING_COMMAND_TIMEOUT_SEC=2.5`, `DEFAULT_FREE_TEXT_SETTLE_SEC=0.20`.

---

## 10. Setup & Run Instructions

### Option A: Conda Setup (Recommended per `environment.yml`)
```bash
conda env create -f environment.yml
conda activate facecontrol
python mainController.py
```

### Option B: Pip Setup (`requirements.txt` / `README.md`)
```bash
pip install -r requirements.txt
python mainController.py
```
- **Windows optional OCR binary**: Install Tesseract OCR from UB-Mannheim (`requirements.txt`, `environment.yml`).
- **Linux prerequisites**: `sudo apt install tesseract-ocr wmctrl python3-tk` (`requirements.txt`).

### Build Windows Standalone EXE (`environment.yml` / `MotionQ.spec`)
```bash
# Output to dist_release/MotionQ/MotionQ.exe (command from environment.yml):
python -m PyInstaller --clean --noconfirm --distpath dist_release --workpath build_release MotionQ.spec

# Or default output to dist/MotionQ/MotionQ.exe (command from MotionQ.spec):
python -m PyInstaller --clean --noconfirm MotionQ.spec
```

### Broken / Outdated Instructions Flagged
- **`python mainController_keyboard.py`**: **Broken** for option `2` (Smile) and `3` (Head) because `run_smile_control(cap, stop_flag)` and `run_head_control(cap, stop_flag)` omit the required `calibration_manager` positional argument (`TypeError`).
- **`README.md` accuracy**: Outdated across multiple claims — lists only 3 modes (`EYE`, `SMILE`, `HEAD`), claims `"Smile to switch between browser tabs (Ctrl+Shift+Tab)"` (actual `smile.py` right-clicks), claims `"Internet connection (for Google Speech Recognition API)"` (actual default is offline Vosk with online fallback disabled), shows `Features/` directory layout, and recommends deprecated `pipwin` for PyAudio.
- **Conda vs `requirements.txt` NumPy/MediaPipe versions**: `environment.yml` pins `numpy==2.2.6` and `mediapipe==0.10.10`, whereas `requirements.txt` specifies `numpy>=1.24.0` and `mediapipe>=0.10.0,<0.11.0`. Verify compatibility if installing via `pip` rather than `environment.yml`.

---

## 11. Testing & CI/CD

- **Automated Tests**: **UNKNOWN / NOT FOUND** — There are **no test files** (`test_*.py`, `tests/` directory, `pytest.ini`, or `unittest` suites) anywhere in the repository. (`.gitignore` lists `.pytest_cache/`, and comments in `eyefeature.py` and `vosk_backend.py` mention synthetic fixtures and latency benchmarks, indicating testing was performed externally or not committed.)
- **CI/CD**: **UNKNOWN / NOT FOUND** — No `.github/workflows/`, Dockerfile, or automation scripts exist.
- **Coverage Gaps**: 100% uncovered by committed automated tests (blink FSM, calibration persistence, Vosk prefix/phonetic/pending command resolution, voice command dispatch, GUI/camera threading).
- **Manual Smoke Verification**: Run `python mainController.py`, verify webcam initialization, calibration (`calibration_data.json`), and voice mode switching (`"eye"`, `"smile"`, `"head"`, `"voice"`, `"keyboard"`).

---

## 12. Conventions & Patterns

- **File Naming**: Mixed — `camelCase` (`mainController.py`, `mainController_keyboard.py`), `snake_case` (`calibration_manager.py`, `virtual_keyboard.py`, `voice_commands.py`, `vosk_backend.py`), and lowercase (`eyefeature.py`, `head.py`, `smile.py`).
- **Optional Dependency Guards**: Module-level `try/except ImportError` blocks setting `*_AVAILABLE` booleans (`PYAUDIO_AVAILABLE`, `SD_AVAILABLE`, `VOSK_AVAILABLE`, `SPEECH_REC_AVAILABLE`, `PYAUTOGUI_AVAILABLE`, `TTS_AVAILABLE`, `OCR_AVAILABLE`, `PYNPUT_AVAILABLE`, `PYGETWINDOW_AVAILABLE`, `ROBUST_VOSK_AVAILABLE`).
- **Concurrency & Lifecycle**: Cooperative shutdown via `stop_flag: threading.Event` checked inside `while` loops and `finally:` cleanup blocks (`cv2.destroyAllWindows()`, `face_mesh.close()`). Mic ownership uses a dual-event handshake (`voice_mode_active`, `voice_mic_released`).
- **Logging**: Standard `print()` statements with emoji status prefixes (`✅`, `❌`, `⚠️`, `🎤`, `🔊`, `🚫`, `⏳`, `🔧`, `🔎 [DIAG ...]`, `⏱️ [Latency]`). No `logging` module is used.
- **Command Matching**: Prefix-based validation (`COMMAND_PREFIXES`, `INCOMPLETE_PREFIXES`, `CLOSED_COMPOUND_HEADS`) + `PHONETIC_FIXES` + `difflib` fuzzy correction in `vosk_backend.py`, followed by ordered substring/prefix `if` chains in `VoiceCommandController.execute()`.

---

## 13. Known Issues & Risks

1. **Broken Entry Point (`mainController_keyboard.py`)**: Lines 53 & 55 call `run_smile_control(cap, stop_flag)` and `run_head_control(cap, stop_flag)` without `calibration_manager`, crashing with `TypeError` when mode `2` or `3` is selected.
2. **Pre-populated `calibration_data.json` Tracked in Repo**: Contains developer calibration values (`neutral_intensity: 60.97`, `neutral_y: 324.66`). New users will skip initial calibration and use thresholds tuned to someone else's face and camera distance.
3. **Non-cancellable Blocking Shutdown/Restart (`voice_commands.py:1037-1052`)**: `"shutdown"` speaks *"Shutting down in 5 seconds. Say cancel to abort."*, then executes a blocking `time.sleep(5)` before `shutdown /s /t 0`. Because `execute()` blocks the recognition loop, the user **cannot** cancel it by voice.
4. **Multi-word OCR `_smart_click` Bug (`voice_commands.py:1211-1238`)**: `pytesseract.image_to_data` splits text into single words in `data['text']`, so multi-word queries (`"click on search bar"` -> `target_lower = "search bar"`) will never match any single-word token.
5. **Cross-Thread GUI / OpenCV Calls**: `mainController.py` runs OpenCV (`cv2.imshow`, `cv2.waitKey`, `cv2.destroyAllWindows()`) and `virtual_keyboard.py` runs `tk.Tk().mainloop()` inside daemon worker threads rather than the main thread. In `run_keyboard_mode()`, `_eye_thread` calls `cv2.destroyAllWindows()` in `finally`, and `cv2.imshow` on non-main threads is unsupported on macOS and fragile on some windowing systems.
6. **MediaPipe `FaceMesh` Resource Leaks**: `auto_calibrate_smile()` and `auto_calibrate_head()` in `mainController.py`, plus `EyeTrackingMouse.__init__()` in `eyefeature.py`, never call `.close()` on their `FaceMesh` instances (unlike `smile.py` and `head.py`).
7. **Command Dispatch Fragility & Security (`voice_commands.py`)**:
   - Uses `subprocess.Popen(..., shell=True)` and `subprocess.run(..., shell=True)` throughout (including `Clear-RecycleBin -Force`).
   - Broad substring matching in `execute()` can misfire (e.g., `"cut" in t`, `"print" in t`, `"pause" in t`, `"time" in t and len(t) < 12`).
   - `add quick reply` mutates `QUICK_REPLIES` in memory only (lost on exit), unlike `_MACROS`.
   - `VirtualKeyboard` renders `CTRL`, `ALT`, and `WIN` buttons that intentionally do nothing when clicked (`virtual_keyboard.py:136-137`), and computes `px_w` (line 240) without using it.
   - `WEBSITE_MAP` has a duplicate `"maps"` key (lines 158, 183).
   - `CONTACTS` contains hardcoded dummy placeholder data (`mom@example.com`, `+910000000001`, etc.).
   - `_report_battery()` relies on `wmic` (deprecated/removed on modern Windows 11).
   - `pyautogui.FAILSAFE = False` is set globally across 5 modules, disabling PyAutoGUI's emergency corner-abort failsafe.
8. **Silent Exception Swallowing & Unpinned Imports**: `calibration_manager.py:18` uses a bare `except:` returning `{}`. `calibration_manager.py` imports unused `numpy`. `vosk_backend.py` feeds `16000 Hz` PCM to `model-en-in/`, whose `mfcc.conf` lists `--sample-frequency=8000` (check accuracy if changing sample rate).
9. **Stale Documentation & Empty Legacy Folder**: `README.md` contradicts current behavior; `final features/` is an empty directory left in the repo root; zero TODO/FIXME comments exist because technical debt is undocumented.

---

## 14. Suggested Next Steps (Ordered by Impact)

1. **Fix `mainController_keyboard.py` and Reset/Gitignore User Calibration**: Pass `CalibrationManager()` into `run_smile_control` and `run_head_control` (or remove the stale script), and avoid shipping personal `calibration_data.json` values (add a `"recalibrate"` voice/CLI command).
2. **Make Shutdown/Restart Non-Blocking & Cancellable**: Replace `time.sleep(5)` in `voice_commands.py` with a cancellable timer thread or require explicit voice confirmation before invoking OS shutdown/reboot.
3. **Add a `pytest` Unit & Smoke Test Suite**: Test `eyefeature.py` EAR blink FSM with synthetic landmarks, `vosk_backend.py` prefix/phonetic/pending state machine, `calibration_manager.py` JSON persistence, and `VoiceCommandController.execute()` routing with mocked OS/PyAutoGUI calls.
4. **Fix `_smart_click` Multi-Word OCR Matching**: Match sliding windows/phrases across `pytesseract.image_to_data` line/word boxes instead of single-word substring checks.
5. **Externalize `CONTACTS` & Persist `QUICK_REPLIES`**: Load/save user contacts and quick replies from a user config JSON (e.g., `~/.motionq_config.json`) instead of hardcoded dummy `CONTACTS` and volatile in-memory `QUICK_REPLIES`.
6. **Harden Threading & Resource Cleanup**: Close MediaPipe `FaceMesh` in `mainController.py` calibration and `EyeTrackingMouse`; avoid calling `cv2.destroyAllWindows()` across concurrent UI threads and consider moving `VirtualKeyboard` to a dedicated process (`multiprocessing`) or main-thread event loop.
7. **Replace `wmic` and `shell=True` Subprocesses**: Use `psutil` or PowerShell CIM for `_report_battery()`, and use list-form `subprocess.Popen([...], shell=False)` where shell features aren't needed.
8. **Update `README.md` & Clean Up Repo**: Document all 5 modes (`eye`, `smile`, `head`, `voice`, `keyboard`), offline Vosk setup, Conda workflow, and remove the empty `final features/` directory.

---

## 15. Instructions for Future AI Agents

### What to Read First
1. [mainController.py](file:///c:/Users/Khushi%20Rathod/OneDrive/Desktop/MotionQ---App-main/mainController.py) — understand startup, calibration, thread lifecycle, and mic handoff (`voice_mode_active` / `voice_mic_released`).
2. [vosk_backend.py](file:///c:/Users/Khushi%20Rathod/OneDrive/Desktop/MotionQ---App-main/vosk_backend.py) — understand `StrictListener`, `SmartListener`, `COMMAND_PREFIXES`, `INCOMPLETE_PREFIXES`, and `PHONETIC_FIXES`.
3. [voice_commands.py](file:///c:/Users/Khushi%20Rathod/OneDrive/Desktop/MotionQ---App-main/voice_commands.py) — understand `VoiceCommandController.execute()` routing and TTS echo suppression.
4. [MotionQ.spec](file:///c:/Users/Khushi%20Rathod/OneDrive/Desktop/MotionQ---App-main/MotionQ.spec) and [environment.yml](file:///c:/Users/Khushi%20Rathod/OneDrive/Desktop/MotionQ---App-main/environment.yml) — check packaging constraints before adding dependencies or data files.

### What NOT to Touch
- Do **not** modify or delete files inside `model/` or `model-en-in/` (binary Kaldi/Vosk models and configs).
- Do **not** break `MotionQ.spec` resource assumptions (`model/`, `model-en-in/`, `calibration_data.json`, `resolve_resource_path()`, `_sounddevice_data/portaudio-binaries`).
- Leave `final features/` untouched unless explicitly asked to clean up legacy artifacts (`environment.yml` specifically warns collaborators to leave it alone).

### How to Add a Feature Safely
- **Adding a new voice command**:
  1. Add its trigger prefix/phrase to `COMMAND_PREFIXES` (and `INCOMPLETE_PREFIXES` / `KNOWN_ARGS` / `PHONETIC_FIXES` if it takes arguments or is misheard) in `vosk_backend.py`.
  2. Add the handler in `VoiceCommandController.execute()` in `voice_commands.py` — place specific multi-word checks **before** broad substring checks, and guard against overlaps (e.g., `"mute"` vs `"unmute"`).
  3. Remember `SmartListener` only forwards utterances matching `COMMAND_PREFIXES` (unless in `dictate_mode`), so adding to `voice_commands.py` without updating `vosk_backend.py` will silently drop the command in offline Vosk mode!
- **Adding a new CV / top-level mode**:
  1. Follow the `(cap, stop_flag, calibration_manager, eye_tracker=None)` signature pattern, capture/flip frames once, call `eye_tracker.process_frame(frame)` if combining with eye tracking, and close `FaceMesh` in `finally:`.
  2. Register the mode in `VALID_COMMANDS`, `MODE_NAMES`, `STRICT_GRAMMAR` (`vosk_backend.py` + `mainController.py`), and `run_feature()`.

### Checks Before Committing
- Run syntax/import checks: `python -m py_compile mainController.py vosk_backend.py voice_commands.py eyefeature.py smile.py head.py virtual_keyboard.py calibration_manager.py`.
- If dependencies or bundled files changed, verify PyInstaller build: `python -m PyInstaller --clean --noconfirm --distpath dist_release --workpath build_release MotionQ.spec`.
- Manually smoke-test `python mainController.py` with webcam & mic if modifying CV or audio pipelines (since no automated test suite exists yet).

### 10 Most Important Things to Know About This Codebase
1. **Offline-first Vosk is the real speech engine**: `mainController.py` uses `StrictListener` (`model/`, US English, strict 5-word grammar) and `voice_commands.py` uses `SmartListener` (`model-en-in/`, Indian English, prefix-validated); Google Speech fallback is disabled by default (`allow_online_fallback=False`).
2. **Commands must exist in BOTH `vosk_backend.py` and `voice_commands.py`**: `SmartListener` filters out any utterance not starting with a prefix in `COMMAND_PREFIXES`.
3. **Mic handoff is explicit**: Mode `3` (`voice`) relies on `voice_mode_active` and `voice_mic_released` events in `mainController.py` so `StrictListener` and `SmartListener` never open the mic simultaneously.
4. **Shared `VideoCapture(0)` and `EyeTrackingMouse`**: Opened/created once in `mainController.py` and passed across modes; combined modes (`smile`, `head`) call `eye_tracker.process_frame(frame)` on the same frame.
5. **TTS self-listening guard**: `SmartListener` mutes/discards audio whenever `VoiceCommandController.is_mic_suppressed()` is True (during `pyttsx3` speech + `0.35s` cooldown).
6. **`README.md` is stale**: Trust `mainController.py`, `environment.yml`, and `MotionQ.spec` over `README.md`.
7. **`mainController_keyboard.py` is broken**: Modes `2` and `3` lack the required `calibration_manager` argument.
8. **PyInstaller frozen path resolution**: Always use `vosk_backend.resolve_resource_path()` for bundled assets; `MotionQ.spec` injects a runtime hook (`rthook_motionq_paths.py`) for `CalibrationManager`.
9. **Zero automated tests and zero `.env` variables**: There is no test suite, CI/CD, or `.env` configuration in this repo.
10. **`calibration_data.json` is pre-populated in Git**: Delete or overwrite it locally if you want to trigger `auto_calibrate_smile` and `auto_calibrate_head` on startup.
