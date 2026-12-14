; Inno Setup script for MotionQ (all-in-one installer: app, Vosk models, Tesseract OCR, standby listener).
; Build both PyInstaller outputs first:
;   python -m PyInstaller --clean --noconfirm MotionQ.spec
;   python -m PyInstaller --clean --noconfirm wake_standby.spec
; Place the standalone Tesseract-OCR folder at .\Tesseract-OCR\ next to this script,
; then compile with Inno Setup:
;   iscc MotionQ.iss

[Setup]
AppId={{8E7B4F2C-5C3A-4E69-A9D1-4B2E8B9E1001}
AppName=MotionQ
AppVersion=0.1
DefaultDirName={localappdata}\MotionQ
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=MotionQ-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "dist\MotionQ\*"; DestDir: "{app}\MotionQ"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "dist\wake_standby\*"; DestDir: "{app}\Standby"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "Tesseract-OCR\*"; DestDir: "{app}\Tesseract-OCR"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userstartup}\MotionQ Standby"; Filename: "{app}\Standby\wake_standby.exe"

[Run]
; Automatically launch standby listener right after install (no checkbox needed)
Filename: "{app}\Standby\wake_standby.exe"; Flags: nowait runhidden
