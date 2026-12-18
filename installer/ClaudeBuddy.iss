; Claude Buddy - Windows installer (Inno Setup 6). Build: installer\build.cmd
#define AppName "Claude Buddy"
#define AppVersion "1.0.0"
#define AppPublisher "shugi12345"
#define AppURL "https://github.com/shugi12345/claude-buddy"

[Setup]
AppId={{6F2B7C1E-3D4A-4E59-9B8C-0C1D2E3F4A5B}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
DefaultDirName={localappdata}\Programs\Claude Buddy
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=ClaudeBuddy-Setup-{#AppVersion}
SetupIconFile=..\buddy.ico
UninstallDisplayIcon={app}\buddy.ico
UninstallDisplayName={#AppName}
LicenseFile=..\LICENSE
InfoBeforeFile=before-install.txt
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start Claude Buddy when &Windows starts"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "..\claudebuddy\*.py"; DestDir: "{app}\claudebuddy"; Flags: ignoreversion
Source: "..\setup\bootstrap.ps1"; DestDir: "{app}\setup"; Flags: ignoreversion
Source: "..\run.pyw"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\Start Claude Buddy.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\buddy.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\run.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\buddy.ico"; Comment: "Hold Ctrl+Win to talk"
Name: "{autoprograms}\{#AppName} - repair setup"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\bootstrap.ps1"" -AppDir ""{app}"" -Launch"; WorkingDir: "{app}"; IconFilename: "{app}\buddy.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\run.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\buddy.ico"; Comment: "Hold Ctrl+Win to talk"; Tasks: desktopicon

[Registry]
; Same value the app's own "Start with Windows" setting uses; always removed on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ClaudeBuddy"; ValueData: """{app}\.venv\Scripts\pythonw.exe"" ""{app}\run.pyw"""; Flags: uninsdeletevalue; Tasks: autostart
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "ClaudeBuddy"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\bootstrap.ps1"" -AppDir ""{app}"" -Unattended"; WorkingDir: "{app}"; StatusMsg: "Setting up Python, the voice model and Claude Code (a few minutes the first time; a window shows progress)..."; Flags: waituntilterminated
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\run.pyw"""; WorkingDir: "{app}"; Description: "Start Claude Buddy now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""Get-CimInstance Win32_Process -Filter \""Name like 'python%'\"" | Where-Object {{ $_.CommandLine -like '*{app}*' } | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }"""; Flags: runhidden; RunOnceId: "StopBuddy"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\models"
Type: filesandordirs; Name: "{app}\claudebuddy\__pycache__"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  { Close a running Claude Buddy from this folder so it restarts on the new version. }
  Exec('powershell.exe', '-NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name like ''python%''\" | Where-Object { $_.CommandLine -like ''*' + ExpandConstant('{app}') + '*run.pyw*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
