# MotionQ Teammate Device Setup Guide (`disha` branch)

Follow this guide to run **MotionQ** cleanly on a Windows 10/11 laptop (including CPU-only machines) in **100% offline mode** or optional Groq mode.

> **Important before starting:** Avoid cloning into an online-only OneDrive folder (`Files On-Demand`) unless the entire folder is set to **"Always keep on this device"**. A regular local path such as `C:\Projects\MotionQ---App` is recommended so Vosk models and DLLs are never locked by cloud sync.

---

## Option A — Quick EXE Setup (No Python Needed)

If your teammate zipped and sent you the compiled build folder (**`dist_caption_acceptance\MotionQ\`**):

1. Extract the **entire** `MotionQ\` folder together (keep `MotionQ.exe`, `MotionQ_Wake.exe`, `MotionQ_Wake_Debug.exe`, `calibration_data.json`, and `_internal\` in the same directory).
2. Right-click `MotionQ` folder properties → if Windows shows an **Unblock** checkbox, check it and click **Apply**.
3. Reset calibration for **your** face & webcam distance:
   - Open `calibration_data.json` inside that folder in Notepad and replace its contents with `{}` (or delete `calibration_data.json` and save).
   - On your first run, MotionQ will record 3 seconds of your neutral expression, 3 seconds of your smile, and 3 seconds of your neutral head pose.
4. Plug in / verify your microphone and webcam:
   - **Recommended quick test:** Double-click **`MotionQ.exe`**, complete the 3-step calibration, wait for `Listening for mode commands...`, and say **`voice`**.
   - **Always-on wake listener:** Double-click **`MotionQ_Wake_Debug.exe`** (console logs visible) or **`MotionQ_Wake.exe`** (silent system-tray icon), wait ~2 s for noise-floor calibration, then say **`start motionq`**. Say **`stop motionq`** anytime to close `MotionQ.exe` back to wake standby.

---

## Option B — Developer Setup From Source (`disha` branch)

### 1. Prerequisites
- **Windows 10 / 11** (64-bit) with working **webcam** and **microphone**
- **Git** + either **Miniconda / Anaconda** (recommended, matches tested Python `3.10.20`) or standard **Python 3.10 (64-bit)**
- *(Optional)* **Tesseract OCR** for Smart Click / Screen Reader OCR fallback (`pytesseract`): install from `https://github.com/UB-Mannheim/tesseract/wiki`

### 2. Clone the `disha` Branch
```powershell
git clone https://github.com/dishasakaria/MotionQ---App.git
cd MotionQ---App
git checkout disha
```
*(If your campus/antivirus HTTPS proxy triggers `schannel: SEC_E_UNTRUSTED_ROOT`, clone with `git -c http.sslBackend=openssl clone https://github.com/dishasakaria/MotionQ---App.git`.)*

### 3. Run the Automated Device Setup & Checker Script
Open PowerShell inside `MotionQ---App` and run:

- **Using Conda (recommended):**
  ```powershell
  .\setup_device.ps1 -ResetCalibration
  ```
- **Or manually with Conda:**
  ```powershell
  conda env create -f environment.yml
  conda activate facecontrol
  .\setup_device.ps1 -VerifyOnly -ResetCalibration
  ```
- **Or without Conda (Python 3.10 `.venv`):**
  ```powershell
  .\setup_device.ps1 -UseVenv -ResetCalibration
  ```

What `setup_device.ps1` verifies automatically on your PC:
- Both bundled Vosk offline models (`model/` and `model-en-in/`) are complete
- Every required library imports (`cv2`, `mediapipe`, `vosk`, `sounddevice`, `pyaudio`, `pyautogui`, `pyttsx3`, `pynput`, `pygetwindow`, `PIL`, `pytesseract`, `requests`, `tkinter`)
- Your Windows default microphone is detected by PortAudio/`sounddevice`
- Webcam index `0` opens cleanly in OpenCV (`-VerifyOnly` also probes camera + mic)
- Resets `calibration_data.json` to `{}` when `-ResetCalibration` is passed so MotionQ calibrates specifically for your camera angle and face *(never push your personal `calibration_data.json` tweaks back unless intended)*

### 4. Offline vs Optional Groq Configuration (`.env`)
- **100% Offline Mode (Default):** Do nothing. When no `.env` exists (or `GROQ_API_KEY=` is empty), MotionQ runs completely offline using local `model/` + `model-en-in/`.
- **Optional Groq Mode:** Copy `.env.example` to `.env` and add your own `GROQ_API_KEY` (never commit `.env`). Set `MOTIONQ_VOICE_ENGINE=vosk` anytime to force offline mode back on.

### 5. Run From Source
```powershell
conda activate facecontrol
python mainController.py
```
Or test the standalone wake service directly from source:
```powershell
python wake_service.py --from-source --no-toast
```

### 6. (Optional) Build Your Own Windows EXEs
```powershell
conda activate facecontrol
python -m PyInstaller --clean --noconfirm --distpath dist_release --workpath build_release MotionQ.spec
```
Output is written into `dist_release\MotionQ\` (`MotionQ.exe`, `MotionQ_Wake.exe`, `MotionQ_Wake_Debug.exe`, `_internal/`).

---

## Troubleshooting on a New Device

| Symptom | Cause & Fix |
|---|---|
| Wake service ignores `"start motionq"` or wrong noise floor | Stay quiet for the initial 1.5 s calibration; check Windows Sound Settings so your active mic is set as **Default Device** |
| Cursor / smile / head scroll sensitivity feels off | Run `Set-Content calibration_data.json '{}'` (or `.\setup_device.ps1 -VerifyOnly -ResetCalibration`) and redo the 3-second calibrations |
| `cv2` webcam fails to open | Close Zoom / Teams / Camera app holding camera `0`; grant **Camera & Microphone permissions** in Windows Privacy Settings |
| `ModuleNotFoundError` when running `python mainController.py` | Confirm the `facecontrol` env (not base Python) is active: `conda activate facecontrol` |
| `wake_service` tray icon not visible | Click the taskbar `^` overflow tray arrow or launch `MotionQ_Wake_Debug.exe`; logs are in `%LOCALAPPDATA%\MotionQ\logs\wake.log` |
| Full list of offline voice commands & architecture | See [OFFLINE_VOICE_GUIDE.md](OFFLINE_VOICE_GUIDE.md) |
