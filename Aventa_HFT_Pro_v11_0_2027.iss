#define AppName "Aventa HFT Pro v11.0 2027"
#define AppVersion "11.0.2027"
#define AppExeName "Aventa_HFT_Pro_v11_0_2027.exe"
#define AppFolderName "Aventa_HFT_Pro_v11_0_2027"

[Setup]
AppId={{A7B19162-7743-4DFB-8FDB-31AF9E15C75C}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Aventa
DefaultDirName={localappdata}\Programs\{#AppFolderName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=Aventa_HFT_Pro_v11_0_2027_Setup
SetupIconFile=assets\aventa.ico
UninstallDisplayIcon={app}\{#AppExeName}
LicenseFile=LICENSE.txt
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
; Install the complete PyInstaller onedir payload, including its runtime subfolders.
Source: "dist\{#AppFolderName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "assets\*"; DestDir: "{app}\assets"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; WorkingDir: "{app}"; Flags: postinstall nowait skipifsilent
