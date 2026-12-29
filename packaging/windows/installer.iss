; iscc /DVersion=1.2.3 packaging\windows\installer.iss
; Installs for one person, without an administrator. The searches live in another folder
; (%LOCALAPPDATA%\House Hunter), which neither an update nor the uninstaller touches.

#ifndef Version
  #define Version "0"
#endif

[Setup]
AppId={{6D7C0B0E-3B0E-4C58-9A1E-5B7C2F3A9D41}
AppName=House Hunter
AppVersion={#Version}
AppPublisher=AtilaU19
; Made by househunter/desktop.py: asks the person to close the program first.
AppMutex=HouseHunterIsOpen
AppPublisherURL=https://github.com/AtilaU19/house-hunter
DefaultDirName={localappdata}\Programs\House Hunter
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
SourceDir=..\..
OutputDir=dist
OutputBaseFilename=House-Hunter-Setup
SetupIconFile=packaging\windows\house-hunter.ico
UninstallDisplayIcon={app}\HouseHunter.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes

[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[InstallDelete]
; Files of an earlier version that this one no longer has.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\House Hunter\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "dist\third-party-licenses.txt"; DestDir: "{app}"; Flags: ignoreversion

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[Icons]
Name: "{userprograms}\House Hunter"; Filename: "{app}\HouseHunter.exe"
Name: "{userdesktop}\House Hunter"; Filename: "{app}\HouseHunter.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\HouseHunter.exe"; Description: "{cm:LaunchProgram,House Hunter}"; Flags: nowait postinstall skipifsilent
