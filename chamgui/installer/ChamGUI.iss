; Inno Setup 6 script for the ChamGUI Windows installer.
; Packages dist\ChamGUI.exe (build it first with chamgui\build_windows.ps1, which
; also runs this script when Inno Setup is installed). By hand:
;   ISCC.exe /DAppVersion=1.2 chamgui\installer\ChamGUI.iss
; Output: dist\ChamGUI-<version>-setup.exe
;
; Installs per user by default (no administrator rights, into
; %LOCALAPPDATA%\Programs\ChamGUI); the first page offers an install for all
; users instead. Start menu entry, optional desktop icon, uninstaller, and
; optional "Open with ChamGUI" entries for C64 files (unticked by default; they
; add a right-click verb and an "Open with" choice, they never change the
; program a file type opens with on double-click).
; The data folder (%USERPROFILE%\ChamFiles\chamgui: backups, library, history)
; is not touched by the uninstaller.

#ifndef AppVersion
  #define AppVersion "1.2"
#endif
#define AppName "ChamGUI"
#define AppExe "ChamGUI.exe"

[Setup]
AppId={{6E0C1F55-3B8A-4C7E-9B2D-5A1C64C4A3E1}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=omnicron-c64
AppPublisherURL=https://github.com/omnicron-c64/open-source-chameleon-tools
AppComments=Turbo Chameleon 64 manager
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ChangesAssociations=yes
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName} {#AppVersion}
SourceDir=..\..
OutputDir=dist
OutputBaseFilename={#AppName}-{#AppVersion}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=LICENSE
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: desktopicon; Description: "Create a &desktop icon"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: assoc; Description: "Add ""Open with ChamGUI"" for C64 files (.prg .d64 .d71 .d81 .t64 .tap .crt .sid)"; GroupDescription: "File types:"; Flags: unchecked

[Files]
Source: "dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Turbo Chameleon 64 manager"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; The program, for the "Open with" list (HKA = HKCU per user, HKLM for all users)
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#AppName}.File"; ValueType: string; ValueData: "C64 file"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#AppName}.File\DefaultIcon"; ValueType: string; ValueData: "{app}\{#AppExe},0"; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#AppName}.File\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: assoc
; Per extension; uninstall removes only these values and keys, then any key left empty
#define Assoc(Ext) \
  "Root: HKA; Subkey: ""Software\Classes\Applications\" + AppExe + "\SupportedTypes""; ValueType: string; ValueName: """ + Ext + """; ValueData: """"; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\" + Ext + """; ValueType: none; Flags: uninsdeletekeyifempty; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\" + Ext + "\OpenWithProgids""; ValueType: string; ValueName: """ + AppName + ".File""; ValueData: """"; Flags: uninsdeletevalue uninsdeletekeyifempty; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\SystemFileAssociations\" + Ext + """; ValueType: none; Flags: uninsdeletekeyifempty; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\SystemFileAssociations\" + Ext + "\shell""; ValueType: none; Flags: uninsdeletekeyifempty; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\SystemFileAssociations\" + Ext + "\shell\" + AppName + """; ValueType: string; ValueName: ""MUIVerb""; ValueData: ""Open with " + AppName + """; Flags: uninsdeletekey; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\SystemFileAssociations\" + Ext + "\shell\" + AppName + """; ValueType: string; ValueName: ""Icon""; ValueData: ""{app}\" + AppExe + ",0""; Tasks: assoc" + NewLine + \
  "Root: HKA; Subkey: ""Software\Classes\SystemFileAssociations\" + Ext + "\shell\" + AppName + "\command""; ValueType: string; ValueData: """"""{app}\" + AppExe + """"" """"%1""""""; Tasks: assoc" + NewLine
#emit Assoc(".prg")
#emit Assoc(".d64")
#emit Assoc(".d71")
#emit Assoc(".d81")
#emit Assoc(".t64")
#emit Assoc(".tap")
#emit Assoc(".crt")
#emit Assoc(".sid")

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent
