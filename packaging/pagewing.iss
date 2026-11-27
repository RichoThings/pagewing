; Inno Setup 6 script for the Pagewing installer.
; packaging/build.py compiles it after PyInstaller has built dist\Pagewing, passing
;   /DAppVersion=x.y.z /DAppDir=<dist\Pagewing> /DOutputDir=<dist> /DIconFile=<build\Pagewing.ico>
; The defaults below let it compile on its own too (run from the packaging folder).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppDir
  #define AppDir "..\dist\Pagewing"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
#ifndef IconFile
  #define IconFile "..\build\Pagewing.ico"
#endif
#define RepoURL "https://github.com/RichoThings/pagewing"

[Setup]
; Never change AppId: Windows uses it to recognise upgrades and the uninstaller.
AppId={{D3164324-CFDA-496F-9703-2028415087D9}
AppName=Pagewing
AppVersion={#AppVersion}
AppVerName=Pagewing {#AppVersion}
AppPublisher=Pagewing
AppPublisherURL={#RepoURL}
AppSupportURL={#RepoURL}/issues
AppUpdatesURL={#RepoURL}/releases
DefaultDirName={autopf}\Pagewing
DisableProgramGroupPage=yes
; Installs for the current user without admin rights; the first page offers all users too.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=Pagewing-Setup-{#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\Pagewing.exe
UninstallDisplayName=Pagewing
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ChangesAssociations=yes
CloseApplications=yes
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Pagewing
VersionInfoDescription=Pagewing Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "openwith"; Description: "Add Pagewing to the ""Open with"" menu for PDF files"; GroupDescription: "Windows integration:"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; a clean library folder on upgrades (PyInstaller's file list changes between versions)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Pagewing"; Filename: "{app}\Pagewing.exe"; AppUserModelID: "Pagewing.Viewer"
Name: "{autodesktop}\Pagewing"; Filename: "{app}\Pagewing.exe"; AppUserModelID: "Pagewing.Viewer"; Tasks: desktopicon

[Registry]
; "Open with" for .pdf - HKA is the current user's registry for a per-user install and the
; machine's for an all-users install. The default PDF app is not changed.
Root: HKA; Subkey: "Software\Classes\Pagewing.Document"; ValueType: string; ValueName: ""; ValueData: "PDF Document"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Pagewing.Document\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\Pagewing.exe,0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Pagewing.Document\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Pagewing.exe"" ""%1"""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Pagewing.Document\Application"; ValueType: string; ValueName: "ApplicationName"; ValueData: "Pagewing"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Pagewing.Document\Application"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\Pagewing.exe,0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Pagewing.Document\Application"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "Fast, light PDF viewer"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: none; ValueName: "Pagewing.Document"; ValueData: ""; Flags: uninsdeletevalue; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\Pagewing.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Pagewing"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\Pagewing.exe\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\Pagewing.exe,0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\Pagewing.exe\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Pagewing.exe"" ""%1"""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\Pagewing.exe\SupportedTypes"; ValueType: string; ValueName: ".pdf"; ValueData: ""; Tasks: openwith
Root: HKA; Subkey: "Software\Pagewing"; Flags: uninsdeletekeyifempty; Tasks: openwith
Root: HKA; Subkey: "Software\Pagewing\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "Pagewing"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Pagewing\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "Fast, light PDF viewer"; Tasks: openwith
Root: HKA; Subkey: "Software\Pagewing\Capabilities"; ValueType: string; ValueName: "ApplicationIcon"; ValueData: "{app}\Pagewing.exe,0"; Tasks: openwith
Root: HKA; Subkey: "Software\Pagewing\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pdf"; ValueData: "Pagewing.Document"; Tasks: openwith
Root: HKA; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "Pagewing"; ValueData: "Software\Pagewing\Capabilities"; Flags: uninsdeletevalue; Tasks: openwith

[Run]
Filename: "{app}\Pagewing.exe"; Description: "{cm:LaunchProgram,Pagewing}"; Flags: nowait postinstall skipifsilent
