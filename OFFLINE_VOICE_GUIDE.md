# MotionQ Offline Voice Architecture & Complete Command Guide

This document explains how MotionQ's offline voice pipeline operates end to end (zero internet or cloud API required) and lists every supported voice command in the current `disha` branch build.

---

## Part 1 — How Offline Voice Works in MotionQ

### 1. Force or Run 100% Offline (`motionq_config.py`, `.env`)
MotionQ loads optional settings from `.env` (checked next to `.exe`, in the project root, or at `%LOCALAPPDATA%\MotionQ\.env`):
- **Default offline mode:** Leave `GROQ_API_KEY=` blank in `.env` (or omit `.env`). MotionQ runs purely on local CPU + RAM using Vosk.
- **Force offline even if a key exists:** Set `MOTIONQ_VOICE_ENGINE=vosk` in `.env`.
- **Automatic offline failover:** Even if `MOTIONQ_VOICE_ENGINE=auto` with a Groq API key configured, a network error/timeout triggers a 30-second circuit breaker (`WisprGroqListener._groq_retry_at`) and switches seamlessly to incremental offline Vosk.

---

### 2. Dual Offline Vosk Models
MotionQ bundles two offline speech models (resolved relative to the script or PyInstaller `_MEIPASS` via `resolve_resource_path()` and cached once in memory via `get_cached_vosk_model()`):

1. **`model/` (Constrained Grammar Model)**
   - Used by **`StrictListener`** (`vosk_backend.py`) in **Wake Service** (`wake_service.py`) and **Main Mode Listener** (`mainController.py`).
   - Enforces a tiny whitelist grammar plus `[unk]` and enables per-word confidence scores (`SetWords(True)`), ensuring background speech or music cannot trigger unintended launches or random mode switches.
2. **`model-en-in/` (`vosk-model-small-en-in-0.4`, Indian-English Model)**
   - Used inside **`VOICE` mode** by **`SmartListener`** (`vosk_backend.py`) and **`WisprGroqListener`** (`wispr_voice.py`).
   - Handles dynamic multi-word commands, app/website arguments, natural idioms, and continuous dictation tailored for Indian-English pronunciation.

---

### 3. Step-by-Step Offline Audio Pipeline

1. **Single Microphone Ownership (No Resource Conflicts)**
   - `sounddevice.InputStream` captures `16 kHz` mono `float32` PCM frames.
   - Only one listener holds the microphone at a time:
     - **Standby (`MotionQ_Wake.exe`):** Listens exclusively for wake phrases. When triggered, closes its audio stream cleanly before launching `MotionQ.exe` and stays dormant while `MotionQ.exe` runs.
     - **Main Controller (`mainController.py`):** Owns the mic for switching between `EYE`, `SMILE`, `HEAD`, `VOICE`, and `KEYBOARD`. When `VOICE` starts, `voice_mode_active` signals the main listener to close its stream and set `voice_mic_released` before `VoiceCommandController` opens the mic. Saying `"stop voice"` or `"switch to <mode>"` releases the voice mic cleanly before handing control back.

2. **Dynamic Noise Floor, Pre-Speech Buffering & Echo Suppression (`_AudioMixin`)**
   - Calibrates ambient room noise for `1.5 s` on startup (`threshold = noise_floor * 1.8`, adapts slowly during silence).
   - Keeps a **`500 ms` circular pre-speech buffer** so initial syllables (`"o-"` in `"open"`, `"s-"` in `"search"`) are prepended instead of clipped once speech crosses the VAD threshold.
   - **Self-TTS suppression:** While `pyttsx3` SAPI5 speaks feedback (plus a `0.35 s` cooldown guard via `is_mic_suppressed()`), incoming frames are discarded cleanly (`DISCARD`) so MotionQ never executes its own spoken responses.

3. **Real-Time Incremental Recognition & Low Latency**
   - **Wake / Mode `StrictListener`:** `800`-sample blocks (`50 ms`), `500 ms` silence endpoint, bounded queue (`128` chunks).
     - Exact wake phrases (`start motion q`, `start motion cue`, `wake motion q`, `wake motion cue`) use a **wake-only per-token threshold `>= 0.48`** (because `"q"`/`"cue"` split probability to `0.50` in Vosk's grammar graph).
     - Mode switching in `mainController.py` enforces **`>= 0.70` confidence** on single standalone words (`eye`, `smile`, `head`, `voice`, `keyboard`) and `STOP_MOTIONQ_PHRASES`.
   - **Voice Commands `WisprGroqListener` / `SmartListener`:** `400`-sample blocks (`25 ms`), `400 ms` silence endpoint, bounded queue (`256` chunks).
     - A dedicated `WisprAudioIngestThread` feeds every captured `AUDIO` chunk **incrementally** into `model-en-in/` `KaldiRecognizer` (`_consume_offline_chunk`) as you speak.
     - Changed `PartialResult()` words stream immediately to the live subtitle bar (`voice_captions.py`), while end-of-speech finalization (`FinalResult()`) completes in ~`10–25 ms` without backlog buildup.

4. **Offline Phonetic Correction, Fragment Protection & Idiom Normalization**
   - **`PHONETIC_FIXES` (`vosk_backend.py`):** Automatically repairs common Indian-English Vosk mishearings offline (e.g., `"stop points"`/`"stop boys"`/`"stop wise"` → `"stop voice"`, `"switch to i"` → `"switch to eye"`, `"switch to had"` → `"switch to head"`, `"note bad"` → `"notepad"`, `"you too"` → `"youtube"`, `"school up"` → `"scroll up"`). Intentionally **never** converts standalone `"i"` → `"eye"`.
   - **Incomplete-Command Window (`2.5 s`):** Phrases requiring an object (`"open"`, `"search for"`, `"type"`, `"switch to"`, `"stop"`, `"exit"`, `"quit"`, etc.) wait up to `2.5 s` for your next utterance (`"open"` + `"notepad"` → `"open notepad"`, `"stop"` + `"voice"` → `"stop voice"`).
   - **Conversational Normalizer (`normalize_conversational_command`):** Strips polite prefixes/suffixes (`"hey motionq could you please ... please"`) and maps idioms (`"launch spotify"` → `"open spotify"`, `"play ar rahman on youtube"` → `"youtube ar rahman"`, `"choose option b"` → `"select option b"`) deterministically at `0 ms` CPU cost.

5. **Live Subtitle HUD (`voice_captions.py`)**
   - Topmost, non-focus-stealing, mouse click-through bottom navy bar running on its own `tkinter` UI thread.
   - Styled via Win32 (`_resolve_toplevel_hwnd`) with `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` on the `TkTopLevel` handle.
   - Displays: **Listening** (`"MotionQ is listening..."`), **Hearing** (live offline Vosk partials), **You Said** (`"You said: ..."`), **Command** (teal action status), **Retry** (`"Command not recognized. Please try again."`), and **Switching** (`"Switching to <MODE> mode..."`).

---

## Part 2 — Complete Reference of Supported Voice Commands

> **Note:** Speech recognition itself works **100% offline** for all commands below. Commands marked *(launches browser)* recognize offline via Vosk and then open a URL in your default web browser.

### 1. Wake Service (`MotionQ_Wake.exe` / `MotionQ_Wake_Debug.exe`)
Spoken while MotionQ is closed and the wake service is listening in standby:
- `"start motion q"` / `"start motionq"` / `"start motion cue"`
- `"wake motion q"` / `"wake motionq"` / `"wake motion cue"`

### 2. Global App Exit (works in standby, main mode selector, or `VOICE` mode & dictation)
- `"stop motion q"` / `"stop motionq"` / `"stop motion cue"` / `"shut down motionq"`
- `"exit motion q"` / `"exit motionq"` / `"exit motion cue"`
- `"quit motion q"` / `"quit motionq"` / `"quit motion cue"`

### 3. Switching Face & Tracking Modes
**In Main Mode Listener** (standalone single-word exact utterance, `conf >= 0.70`):
- `"eye"` → Eye tracking + double-blink left-click
- `"smile"` → Eye tracking + smile right-click
- `"head"` → Eye tracking + head-tilt vertical scroll
- `"voice"` → Full Voice Command Mode + live captions
- `"keyboard"` → Virtual floating keyboard + eye tracking

**Inside `VOICE` Mode** (returns directly to the requested mode cleanly):
- `"switch to eye"` / `"switch to eye mode"` / `"eye mode"` / `"activate eye mode"` / `"go to eye mode"` *(or confident standalone `"eye"` when not dictating)*
- `"switch to smile"` / `"switch to smile mode"` / `"smile mode"` / `"activate smile mode"` / `"go to smile mode"` *(or confident standalone `"smile"`)*
- `"switch to head"` / `"switch to head mode"` / `"head mode"` / `"activate head mode"` / `"go to head mode"` *(or confident standalone `"head"`)*
- `"switch to keyboard"` / `"switch to keyboard mode"` / `"keyboard mode"` / `"activate keyboard mode"` / `"go to keyboard mode"` *(or confident standalone `"keyboard"`)*
- `"open keyboard"` / `"virtual keyboard"` / `"on screen keyboard"` → Switches to Virtual Keyboard mode
- `"stop voice"` / `"exit voice"` / `"quit voice"` / `"face control"` / `"back to face"` → Returns to Main Mode Listener (`VOICE` off)

### 4. Live Caption Overlay Controls
- `"show captions"` / `"show subtitles"` → Shows the bottom live voice-caption bar
- `"hide captions"` / `"hide subtitles"` → Hides the caption bar (YouTube closed captions remain separate via `"captions"`)

### 5. Opening Applications, Websites & Folders (`voice_commands.py`, `windows_automation.py`)
- **`"open <target>"`** (or conversational `"launch <target>"`, `"open up <target>"`):
  - **Built-in apps:** `notepad`, `calculator` (or standalone `"calculator"`), `terminal`, `files` / `file manager` / `explorer`, `spotify`, `vscode`, `vlc`, `zoom`, `discord`, `slack`, `settings`, `chrome`, `firefox`, `edge`, `word`, `excel`, `powerpoint`, `paint`, `task manager`.
  - **Any installed Windows app:** Automatically searches Start Menu shortcuts, Registry `App Paths`, local `Programs`/`AppData`, and installed UWP / Microsoft Store packages via `WindowsAppLauncher`.
  - **Force re-scan installed apps:** `"refresh apps"` / `"rescan apps"`.
  - **Built-in folders:** `"open downloads"`, `"open documents"`, `"open pictures"`, `"open desktop"`, `"open music"`, `"open videos"`.
  - **Websites** *(launches browser)*: `google`, `youtube`, `gmail`, `maps`, `github`, `netflix`, `whatsapp`, `telegram`, `linkedin`, `instagram`, `twitter`, `reddit`, `amazon`, `facebook`, `meet`, `drive`, `calendar`, `photos`, `docs`, `sheets`, `slides`, `notion`, `figma`, `chatgpt`, `claude`, `translate`, `weather`, `news`, `keep`, `tasks`, or any spoken domain like `"open example.com"`.

### 6. Screen Interaction Overlays, Clicking & Online Tests (`voice_commands.py`, `windows_automation.py`)
- **Clickable UI Numbers & Screen Grid:**
  - `"show numbers"` / `"show labels"` / `"label screen"` / `"number screen"` → Overlays numbered badges on clickable UI Automation controls
  - `"show grid"` / `"mouse grid"` / `"open grid"` → Overlays 3×3 numbered screen grid
  - `"grid <1-9>"` / `"zoom <1-9>"` / `"sector <1-9>"` → Zooms grid inside cell `1–9`
  - `"<number>"` / `"click <number>"` / `"press <number>"` / `"number <number>"` / `"tap <number>"` → Left-click badge or grid cell
  - `"double click <number>"` → Double-click badge/cell
  - `"right click <number>"` → Right-click badge/cell
  - `"drag <num1> to <num2>"` → Drag from grid cell `num1` to `num2`
  - `"hide numbers"` / `"hide labels"` / `"hide grid"` / `"close grid"` / `"cancel grid"` → Dismiss overlay
- **Smart Click by Visible Name (Windows UIA + Tesseract OCR):**
  - `"click on <label>"` / `"click <label>"` / `"tap <label>"` / `"press the <label> button"`
- **Hands-Free MCQ / Tests / Forms:**
  - `"select option <text>"` / `"choose option <text>"` / `"pick option <text>"` / `"mark option <text>"` (supports `a/b/c/d`, `1/2/3/4`, `"choice"`, `"answer"`)
  - `"next question"` / `"next field"` / `"next box"` / `"next placeholder"` (`Tab`)
  - `"previous question"` / `"previous field"` / `"previous box"` (`Shift+Tab`)
  - `"check box"` / `"toggle check"` / `"select box"` (`Space`)
- **Screen Reader (Windows UIA + OCR → TTS):**
  - `"read page"` / `"read screen"` / `"read this"` / `"read aloud"` / `"what does it say"`
  - `"list tabs"` / `"show tabs"` (OCR top tab bar)

### 7. YouTube, Browser Tabs & Web Search
- **YouTube Controls:**
  - `"skip ad"` / `"skip ads"` (clicks Skip UI button)
  - `"theater mode"` / `"theatre mode"` (`t`)
  - `"miniplayer"` / `"mini player"` (`i`)
  - `"captions"` / `"subtitles"` / `"captions on"` / `"captions off"` / `"toggle captions"` (`c`)
  - `"skip forward"` / `"forward 10 seconds"` / `"fast forward"` (`l`)
  - `"rewind"` / `"back 10 seconds"` / `"rewind 10 seconds"` (`j`)
  - `"next video"` (`Shift+N`), `"previous video"` (`Shift+P`)
  - `"speed up"` / `"faster"` / `"faster playback"` (`Shift+>`)
  - `"slow down"` / `"slower"` / `"slower playback"` (`Shift+<`)
  - When YouTube window is active: `"play"` / `"resume video"` / `"play video"` (`k`), `"pause"` / `"pause video"` (`k`), `"mute video"` (`m`), `"full screen"` / `"fullscreen"` / `"youtube fullscreen"` (`f`)
- **Browser Tab & Page Navigation:**
  - `"new tab"`, `"close tab"`, `"next tab"` / `"tab right"`, `"previous tab"` / `"tab left"`
  - `"go to tab <1-9>"`, `"go to tab <name>"`
  - `"open last closed tab"` / `"reopen tab"` / `"restore tab"`
  - `"pin tab"`, `"duplicate tab"`
  - `"go back"` / `"browser back"`, `"go forward"` / `"browser forward"`
  - `"refresh"` / `"reload"`, `"hard refresh"` / `"force refresh"`
  - `"bookmark"`, `"open bookmarks"`, `"full screen"` / `"fullscreen"` (`F11`)
  - `"zoom in"`, `"zoom out"`, `"reset zoom"` / `"default zoom"`, `"zoom page <percent>"`
  - `"clear history"` / `"clear browsing"`, `"developer tools"` / `"inspect element"`
- **Web Search & Lookups** *(launches browser)*:
  - `"search for <query>"` / `"search <query>"` / `"google <query>"` / `"look up <query>"`
  - `"youtube <query>"` / `"search youtube [for] <query>"` / `"play <query> on youtube"`
  - `"translate <phrase>"`
  - `"define <word>"` / `"definition of <word>"` / `"meaning of <word>"`
  - `"weather"`, `"news"`

### 8. Document & Presentation Formatting (Google Docs / Word / PowerPoint / Slides)
- **Quick Creation** *(launches browser)*: `"new doc"` / `"new google doc"`, `"new sheet"` / `"new google sheet"`, `"new presentation"` / `"new google slide"`
- **Docs / Word Formatting Shortcuts:**
  - `"bold"`, `"italic"`, `"underline"`
  - `"bullet list"` / `"bulleted list"`, `"numbered list"` / `"number list"`
  - `"heading 1"`, `"heading 2"`, `"heading 3"`, `"normal text"` / `"body text"`
  - `"align left"`, `"align center"` / `"center align"`, `"align right"`
  - `"new paragraph"` / `"next paragraph"` (`Enter`), `"new line"` / `"next line"` (`Shift+Enter`)
  - `"increase font"` / `"increase font size"`, `"decrease font"` / `"decrease font size"`
- **PowerPoint / Slides Workflows:**
  - `"new slide"` / `"add slide"` / `"insert slide"` (`Ctrl+M`)
  - `"duplicate slide"` (`Ctrl+D`), `"delete slide"` (`Delete`)
  - `"start slideshow"` / `"present slideshow"` / `"present from beginning"` (`F5`)
  - `"present from here"` / `"present current slide"` (`Shift+F5`)
  - `"next slide"` (`PageDown`), `"previous slide"` (`PageUp`), `"end slideshow"` / `"exit slideshow"` / `"stop slideshow"` (`Esc`)

### 9. Dictation, Direct Typing & Editing Shortcuts
- **Direct Command Typing (without entering dictation):**
  - `"type <text>"` / `"write <text>"`
- **Continuous Dictation Mode:**
  - Start: `"dictate"` / `"dictation mode"`
  - Exit: `"stop dictation"` / `"stop dictating"` / `"exit dictation"` *(mode switch phrases like `"switch to eye"` and `"stop voice"` / `"stop motionq"` also exit safely while single words like `"eye"` or `"head"` are typed normally)*
  - **Offline Auto-Formatting (`_deterministic_cleanup`) while dictating:**
    - Strips filler hesitations (`um`, `uh`, `er`, `ah`, `hmm`, `erm`)
    - Resolves `"scratch that"` / `"cancel that"` self-corrections (keeps only what follows)
    - Spoken formatting: `"full stop"` / `"period"` → `.`, `"comma"` → `,`, `"question mark"` → `?`, `"exclamation mark"` / `"exclamation point"` → `!`, `"colon"` → `:`, `"semicolon"` → `;`, `"new line"` / `"next line"` → `\n`, `"new paragraph"` / `"next paragraph"` → `\n\n`, `"bullet point"` / `"new bullet"` → `\n- `
- **Clipboard & Editing Keys:**
  - `"copy"`, `"paste"`, `"cut"`, `"undo"`, `"redo"`, `"select all"`, `"find"` / `"open find"`
  - `"save"` / `"save file"`, `"save as"`, `"print"`
  - `"copy all"`, `"clear clipboard"` / `"empty clipboard"`, `"show clipboard"` / `"clipboard history"`
  - `"press enter"` / `"hit enter"`, `"press escape"` / `"escape"` / `"press esc"`, `"press space"` / `"press spacebar"`, `"press tab"`, `"press backspace"` / `"delete word"`, `"press delete"`

### 10. Mouse, Scrolling, Windows, Volume & Media
- **Mouse Actions:** `"click"` / `"left click"`, `"right click"`, `"double click"`, `"middle click"`, `"move mouse left/right/up/down"`, `"move mouse center"` / `"mouse center"`, `"move mouse top left"`, `"move mouse top right"`, `"move mouse bottom"`
- **Scrolling:** `"scroll up"` / `"page up"`, `"scroll down"` / `"page down"` (add `"a lot"` / `"much"` for 3× distance), `"scroll top"` / `"go to top"`, `"scroll bottom"` / `"go to bottom"`
- **Window Management:** `"switch to <app>"` / `"focus <app>"` / `"go to window <app>"`, `"switch window"` / `"alt tab"`, `"minimize"`, `"maximize"`, `"close window"` / `"close app"`, `"show desktop"`, `"snap left"` / `"window left"`, `"snap right"` / `"window right"`
- **Volume & Media:** `"volume up"` / `"louder"`, `"volume down"` / `"quieter"`, `"mute"`, `"unmute"`, `"play"`, `"pause"`, `"next song"` / `"next track"` / `"next"`, `"previous song"` / `"previous track"` / `"previous"`

### 11. Macros, Quick Replies, Productivity, Accessibility & System
- **Quick Replies:** `"quick reply <key>"` / `"send quick <key>"` (`yes`, `no`, `busy`, `later`, `thanks`, `welcome`, `on my way`, `sorry`, `ok`, `done`), `"list quick replies"` / `"show quick replies"`, `"add quick reply <key> as <message>"` / `"save reply <key> as <message>"`
- **Macros (`~/.face_control_macros.json`):** `"record macro [name]"` / `"start recording [name]"` / `"start macro [name]"`, `"stop recording [name]"` / `"stop macro [name]"`, `"run macro <name>"` / `"play macro <name>"`, `"list macros"` / `"show macros"`, `"delete macro <name>"`
- **Timers, Time & System Utilities:** `"time"`, `"date"`, `"set timer <N> seconds/minutes/hours"` / `"start timer ..."`, `"set alarm <time>"` / `"alarm at <time>"` *(browser)*, `"remind me [to] <text>"` *(browser)*, `"screenshot"` / `"screen shot"`, `"take photo"` / `"take picture"`, `"battery"`, `"disk usage"` / `"disk space"`, `"task manager"`
- **Email & Messaging** *(launches browser/app)*: `"compose email"` / `"new email"` / `"write email"`, `"check inbox"` / `"open inbox"`, `"reply email"`, `"send email to <name>"` / `"email <name>"`, `"whatsapp <name>"` / `"message <name>"`, `"open telegram"`, `"call <name>"` / `"video call <name>"`, `"zoom meeting"`, `"google meet"`, `"schedule meeting <title>"` / `"add event <title>"`
- **Files:** `"new folder"` / `"create folder"`, `"new file"`, `"rename"`, `"open recycle bin"` / `"open trash"`, `"empty trash"` / `"empty recycle bin"`
- **Accessibility:** `"magnifier"` / `"open magnifier"`, `"narrator on"` / `"turn on narrator"`, `"narrator off"` / `"turn off narrator"`, `"high contrast"` / `"toggle contrast"`, `"bigger text"` / `"increase text size"` / `"larger font"`, `"sticky keys"`
- **Power / Network:** `"wifi on"` / `"turn on wifi"`, `"wifi off"` / `"turn off wifi"`, `"lock screen"` / `"lock computer"`, `"sleep"`, `"restart"` / `"reboot"`, `"shutdown"` / `"shut down"`
- **Help:** `"help"` / `"what can you do"` / `"commands"`
