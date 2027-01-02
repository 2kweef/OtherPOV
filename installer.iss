; Inno Setup: one file to download, installed for this user only (no admin).
#ifndef Version
  #define Version "0.6.1"
#endif
[Setup]
AppId={{7C1B0F52-5B0E-4E0B-9C0A-0B5E3C9E6A11}
AppName=OtherPOV
AppVersion={#Version}
AppPublisher=2kweef
AppPublisherURL=https://github.com/2kweef/OtherPOV
VersionInfoVersion={#Version}
VersionInfoCompany=2kweef
VersionInfoProductName=OtherPOV
VersionInfoDescription=OtherPOV setup
DefaultDirName={localappdata}\Programs\OtherPOV
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir=dist
OutputBaseFilename=OtherPOV-Setup
SetupIconFile=otherpov\ui\icon.ico
UninstallDisplayIcon={app}\OtherPOV.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=force
WizardStyle=modern
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
[Files]
Source: "dist\OtherPOV\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{autoprograms}\OtherPOV"; Filename: "{app}\OtherPOV.exe"
Name: "{autodesktop}\OtherPOV"; Filename: "{app}\OtherPOV.exe"; Tasks: desktop
[Tasks]
Name: desktop; Description: "Put a shortcut on the desktop"
[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "OtherPOV"; Flags: uninsdeletevalue dontcreatekey
Root: HKCU; Subkey: "Software\OtherPOV"; ValueType: string; ValueName: "Installer"; ValueData: "{param:sha|}"; Flags: uninsdeletekey
[Run]
Filename: "{app}\OtherPOV.exe"; Description: "Open OtherPOV"; Flags: nowait postinstall skipifsilent
Filename: "{app}\OtherPOV.exe"; Parameters: "{param:open|}"; Flags: nowait; Check: WizardSilent
