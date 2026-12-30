; Inno Setup script — 由 build.ps1 呼叫：ISCC /DStageDir=... /DAppVer=... installer.iss
; 程式本身由官方簽章的 python.org pythonw.exe 啟動；只有這個 Setup.exe 與解除安裝程式需要簽章
; （使用 build.ps1 -SignCmd 時會自動簽）。
#ifndef StageDir
  #error StageDir not defined
#endif
#ifndef AppVer
  #define AppVer "1.0.0"
#endif
#define AppName "萬用影片下載器"

[Setup]
AppId={{A7D2E914-3B6C-4F0A-8E51-9C4B7D2F1E63}
AppName={#AppName}
AppVersion={#AppVer}
AppPublisher=我覺得很簡單系列
DefaultDirName={autopf}\UniVDL
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=UniVDL-Setup-{#AppVer}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\app\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
#ifdef Sign
SignTool=mysign
SignedUninstaller=yes
#endif

[Languages]
Name: "cht"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\lib"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\icon.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
Type: filesandordirs; Name: "{localappdata}\UniVDL"
