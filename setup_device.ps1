<#
.SYNOPSIS
    Safe cross-device setup and diagnostics script for MotionQ (Windows).

.DESCRIPTION
    Verifies or sets up the MotionQ Python environment, checks offline Vosk
    models, verifies webcam & PortAudio microphone access, and optionally
    resets personal face/head calibration for a teammate's device.

.EXAMPLE
    .\setup_device.ps1 -ResetCalibration
    .\setup_device.ps1 -VerifyOnly
    .\setup_device.ps1 -UseVenv -ResetCalibration
    .\setup_device.ps1 -BuildExe
#>
param(
    [switch]$VerifyOnly,
    [switch]$UseVenv,
    [switch]$ResetCalibration,
    [switch]$BuildExe,
    [switch]$SkipHardwareProbe
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location $RepoRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " MotionQ Teammate Device Setup & Health Check" -ForegroundColor Cyan
Write-Host " Repo: $RepoRoot" -ForegroundColor Gray
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Verify bundled offline Vosk models
foreach ($m in @("model", "model-en-in")) {
    $mdir = Join-Path $RepoRoot $m
    $mdl = Join-Path $mdir "am\final.mdl"
    $conf = Join-Path $mdir "conf\model.conf"
    $graph = Join-Path $mdir "graph"
    if (-not (Test-Path $mdl) -or -not (Test-Path $conf) -or -not (Test-Path $graph)) {
        Write-Host "[ERROR] Missing/incomplete Vosk model folder: $mdir" -ForegroundColor Red
        Write-Host "        Ensure you checked out branch 'disha' and waited for any sync to finish." -ForegroundColor Yellow
        exit 1
    }
    Write-Host "[OK] Vosk model verified: $m" -ForegroundColor Green
}

# 2. Optional calibration reset for a new teammate's camera / face distance
$calFile = Join-Path $RepoRoot "calibration_data.json"
if ($ResetCalibration) {
    Set-Content -Path $calFile -Value "{}" -Encoding UTF8
    Write-Host "[OK] Reset calibration_data.json -> MotionQ will auto-calibrate for your face on next launch." -ForegroundColor Green
} else {
    Write-Host "[INFO] Keeping existing calibration_data.json (pass -ResetCalibration to calibrate for a new user/webcam)." -ForegroundColor Gray
}

# 3. Check .env configuration
$envFile = Join-Path $RepoRoot ".env"
if (Test-Path $envFile) {
    Write-Host "[OK] Found .env configuration." -ForegroundColor Green
} else {
    Write-Host "[OK] No .env found -> MotionQ runs in 100% OFFLINE Vosk mode by default." -ForegroundColor Green
    Write-Host "     (Optional: copy .env.example -> .env and set GROQ_API_KEY to enable cloud Whisper/LLM.)" -ForegroundColor Gray
}

# 4. Resolve or create Python environment
function Resolve-MotionQPython {
    $condaExe = Get-Command conda -ErrorAction SilentlyContinue
    $condaEnvPy = Join-Path $env:USERPROFILE ".conda\envs\facecontrol\python.exe"
    if (Test-Path $condaEnvPy -ErrorAction SilentlyContinue) {
        return $condaEnvPy
    }
    if ($condaExe) {
        $info = & conda info --base 2>$null
        if ($info) {
            $baseEnvPy = Join-Path $info.Trim() "envs\facecontrol\python.exe"
            if (Test-Path $baseEnvPy -ErrorAction SilentlyContinue) {
                return $baseEnvPy
            }
        }
    }
    $venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy -ErrorAction SilentlyContinue) {
        return $venvPy
    }
    return $null
}

$pyExe = Resolve-MotionQPython

if (-not $VerifyOnly -and -not $pyExe) {
    $condaCmd = Get-Command conda -ErrorAction SilentlyContinue
    if (-not $UseVenv -and $condaCmd) {
        Write-Host "`n[STEP] Creating Conda environment 'facecontrol' from environment.yml..." -ForegroundColor Cyan
        & conda env create -f (Join-Path $RepoRoot "environment.yml")
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] conda env create failed." -ForegroundColor Red
            exit 1
        }
        $pyExe = Resolve-MotionQPython
    } else {
        Write-Host "`n[STEP] Creating Python .venv and installing requirements.txt..." -ForegroundColor Cyan
        $sysPy = Get-Command python -ErrorAction SilentlyContinue
        if (-not $sysPy) {
            Write-Host "[ERROR] Neither Conda nor Python 3.10 was found on PATH. Install Miniconda or Python 3.10 first." -ForegroundColor Red
            exit 1
        }
        & python -m venv (Join-Path $RepoRoot ".venv")
        if ($LASTEXITCODE -ne 0) { exit 1 }
        $pyExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
        & $pyExe -m pip install --upgrade pip
        & $pyExe -m pip install -r (Join-Path $RepoRoot "requirements.txt")
        if ($LASTEXITCODE -ne 0) { exit 1 }
    }
}

if (-not $pyExe -or -not (Test-Path $pyExe)) {
    Write-Host "[ERROR] No MotionQ Python environment found. Re-run without -VerifyOnly to create it." -ForegroundColor Red
    exit 1
}

Write-Host "[OK] Using Python: $pyExe" -ForegroundColor Green

# 5. Verify required packages + hardware readiness
$probeHardwareFlag = if ($SkipHardwareProbe) { "0" } else { "1" }
$pyCheck = @"
import sys
mods = [
    'cv2', 'mediapipe', 'numpy', 'vosk', 'sounddevice', 'pyaudio',
    'pyautogui', 'pyttsx3', 'pynput', 'pygetwindow', 'PIL',
    'pytesseract', 'requests', 'tkinter'
]
missing = []
for m in mods:
    try:
        __import__(m)
    except Exception as exc:
        missing.append((m, str(exc)))

if missing:
    for m, err in missing:
        print(f'[ERROR] Import failed: {m} -> {err}')
    sys.exit(1)
print(f'[OK] All {len(mods)} required Python modules imported cleanly.')

import vosk_backend
for model_name in ('model', 'model-en-in'):
    p = vosk_backend.resolve_resource_path(model_name)
    ok, msg = vosk_backend.validate_vosk_model(p)
    if not ok:
        print(f'[ERROR] {msg}')
        sys.exit(1)
print('[OK] Model path resolution verified.')

if '$probeHardwareFlag' == '1':
    import sounddevice as sd
    devs = sd.query_devices()
    in_devs = [d for d in devs if d.get('max_input_channels', 0) > 0]
    if not in_devs:
        print('[WARN] No microphone input device reported by sounddevice.')
    else:
        def_in = sd.default.device[0]
        def_name = sd.query_devices(def_in).get('name', 'unknown')
        print(f'[OK] Audio inputs={len(in_devs)} default_in={def_in} ({def_name})')

    import cv2
    cap = cv2.VideoCapture(0)
    ok_cam = bool(cap.isOpened())
    cap.release()
    if ok_cam:
        print('[OK] Webcam index 0 opened cleanly.')
    else:
        print('[WARN] Webcam index 0 could not be opened (close other camera apps or check Windows Camera privacy).')
"@

& $pyExe -c $pyCheck
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] Environment verification failed." -ForegroundColor Red
    exit 1
}

# 6. Check optional Tesseract OCR binary
$tess = Get-Command tesseract -ErrorAction SilentlyContinue
if ($tess) {
    Write-Host "[OK] Optional Tesseract OCR found: $($tess.Source)" -ForegroundColor Green
} else {
    Write-Host "[INFO] Optional Tesseract OCR not on PATH (UIA smart-click still works; install Tesseract for OCR fallback)." -ForegroundColor Gray
}

# 7. Optional standalone EXE build
if ($BuildExe) {
    Write-Host "`n[STEP] Building standalone EXEs into dist_release\MotionQ\..." -ForegroundColor Cyan
    & $pyExe -m PyInstaller --clean --noconfirm --distpath dist_release --workpath build_release MotionQ.spec
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] PyInstaller build failed." -ForegroundColor Red
        exit 1
    }
    Write-Host "[OK] Build ready: $RepoRoot\dist_release\MotionQ\MotionQ.exe" -ForegroundColor Green
}

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host " Setup Ready! Next steps:" -ForegroundColor Cyan
Write-Host "   Run source app : `"$pyExe`" `"$RepoRoot\mainController.py`"" -ForegroundColor White
Write-Host "   Run wake daemon: `"$pyExe`" `"$RepoRoot\wake_service.py`" --from-source" -ForegroundColor White
Write-Host "============================================================" -ForegroundColor Cyan
