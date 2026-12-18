; Perp Desk setup program (Inno Setup). Don't compile this directly: run build-installer.ps1, which builds the app,
; fetches the portable Python it ships with, and passes the version in.
#ifndef AppVer
  #define AppVer "1.0.0"
#endif
#define Root ".."
#define Build "..\build"

[Setup]
AppId={{C5C841F6-14EF-45D8-904C-165AC09A2BCD}
AppName=Perp Desk
AppVersion={#AppVer}
AppVerName=Perp Desk {#AppVer}
AppPublisher=ctrlaltpnl
AppPublisherURL=https://github.com/ctrlaltpnl/PerpDesk
AppSupportURL=https://github.com/ctrlaltpnl/PerpDesk/issues
; per-user install: no admin rights needed, and Perp Desk can write next to itself
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Perp Desk
DefaultGroupName=Perp Desk
DisableProgramGroupPage=yes
DisableDirPage=auto
OutputDir={#Root}\dist
OutputBaseFilename=PerpDesk-Setup-{#AppVer}
SetupIconFile={#Root}\assets\perp-desk.ico
UninstallDisplayIcon={app}\Perp Desk.exe
UninstallDisplayName=Perp Desk
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=no

[Tasks]
Name: "desktopicon"; Description: "Put a Perp Desk shortcut on the desktop"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start Perp Desk when I sign in to Windows (change it later from the tray icon)"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#Build}\Perp Desk.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Build}\installed.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Root}\server.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Root}\index.html"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Root}\chart.html"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Root}\assets\perp-desk.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "{#Root}\assets\perp-desk-icon-preview.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "{#Root}\assets\themes.js"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "{#Root}\assets\app-fomo.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "{#Root}\assets\app-pump.png"; DestDir: "{app}\assets"; Flags: ignoreversion
; the desktop window's code and the commit it came from, so the Update button knows what this copy has
Source: "{#Root}\assets\app.cs"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "{#Build}\version.json"; DestDir: "{app}"; Flags: ignoreversion
; coin groups are meant to be edited, so an update never overwrites the user's copy
Source: "{#Root}\assets\coin-groups.json"; DestDir: "{app}\assets"; Flags: onlyifdoesntexist
Source: "{#Root}\app\*.dll"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "{#Build}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Perp Desk"; Filename: "{app}\Perp Desk.exe"
Name: "{group}\Uninstall Perp Desk"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Perp Desk"; Filename: "{app}\Perp Desk.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Perp Desk"; ValueData: """{app}\Perp Desk.exe"""; Tasks: autostart

[Run]
Filename: "{app}\Perp Desk.exe"; Description: "Open Perp Desk now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\__pycache__"
; files the Update button added after setup (your wallets and data in %LOCALAPPDATA%\PerpDesk stay)
Type: filesandordirs; Name: "{app}\assets"
Type: filesandordirs; Name: "{app}\mac"
Type: files; Name: "{app}\version.json"
Type: files; Name: "{app}\Perp Desk.old.exe"
Type: files; Name: "{app}\Perp Desk.new.exe"

[Messages]
FinishedLabel=Perp Desk is installed. Your wallets and settings are kept in %LOCALAPPDATA%\PerpDesk, so updating or uninstalling never deletes them.%n%nIf Windows warns about an unknown app the first time, click More info, then Run anyway.

[Code]
// Stop Perp Desk if it's running from this install folder (the window and its Python server), so files can be
// replaced or removed. Copies of Perp Desk running from anywhere else are left alone.
procedure StopOurPerpDesk(Dir: String);
var
  Code: Integer;
  Cmd: String;
begin
  if Dir = '' then exit;
  StringChangeEx(Dir, '''', '''''', True);
  Cmd := '-NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like ''' +
         Dir + '\*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Cmd, '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if FileExists(ExpandConstant('{app}\Perp Desk.exe')) then
    StopOurPerpDesk(ExpandConstant('{app}'));
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Value: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    StopOurPerpDesk(ExpandConstant('{app}'));
    // "Start with Windows" may have been turned on later from the tray icon: remove it if it points here
    if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Perp Desk', Value) then
      if Pos(Lowercase(ExpandConstant('{app}')), Lowercase(Value)) > 0 then
        RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Perp Desk');
  end;
end;
