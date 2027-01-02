; SPDX-License-Identifier: AGPL-3.0-or-later
; The Windows installer of the OEPL2 coordinator (Inno Setup 6). Built by build.ps1, which fills windows\build\ first.
;
; - Installs into Program Files: the embeddable Python with the packages, the coordinator, WinSW.
; - Runs the coordinator as the Windows service "OEPL2 Coordinator" (automatic start, restarts after a crash).
; - Data (tag keys, users, pictures, firmware) in %ProgramData%\OEPL2 Coordinator\data, readable only by SYSTEM and
;   Administrators. An update keeps it; uninstalling asks (and keeps it when silent).
; - Start menu: "OEPL2 Coordinator" opens the web UI; the data and log folders.
; - Optional: Windows Firewall rules so other computers can open the web UI (TCP), and OEPL1 access points on the
;   network answer the coordinator's search for them (UDP 16033).
; Silent install (CI does this): OEPL2-Coordinator-Setup-x.y.z.exe /VERYSILENT /SUPPRESSMSGBOXES /TASKS="firewall"

#define AppName "OEPL2 Coordinator"
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define ServiceExe "oepl2-service.exe"
#define DataRoot "{commonappdata}\OEPL2 Coordinator"
#define Port "8470"

[Setup]
AppId={{77188CFA-DD50-4D1A-8D44-CA566BAB9FCD}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=OpenEPaperLink
AppPublisherURL=https://github.com/OpenEPaperLink/OEPL2_Coordinator
AppSupportURL=https://github.com/OpenEPaperLink/OEPL2_Protocol/tree/main/docs
AppUpdatesURL=https://github.com/OpenEPaperLink/OEPL2_Coordinator/releases
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\OEPL2 Coordinator
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
OutputDir=dist
OutputBaseFilename=OEPL2-Coordinator-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
UninstallDisplayName={#AppName}
; the service is stopped by [Code] before files are replaced; nothing else of ours runs
CloseApplications=no

[Tasks]
Name: firewall; Description: "Let other computers and access points on the network reach the coordinator (Windows Firewall: TCP port {#Port}, UDP port 16033)"

[InstallDelete]
; an update replaces the program completely (no modules left over from an older version); the data is elsewhere
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Files]
Source: "build\python\*"; DestDir: "{app}\python"; Flags: recursesubdirs ignoreversion
Source: "build\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs ignoreversion
Source: "build\{#ServiceExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "build\oepl2-service.xml"; DestDir: "{app}"; Flags: ignoreversion
Source: "build\WinSW-LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{#DataRoot}\data"; Flags: uninsneveruninstall
Name: "{#DataRoot}\logs"

[INI]
Filename: "{autoprograms}\OEPL2 Coordinator.url"; Section: "InternetShortcut"; Key: "URL"; String: "http://localhost:{#Port}/"

[Icons]
Name: "{autoprograms}\OEPL2 Coordinator data folder"; Filename: "{#DataRoot}\data"
Name: "{autoprograms}\OEPL2 Coordinator logs"; Filename: "{#DataRoot}\logs"

[UninstallDelete]
Type: files; Name: "{autoprograms}\OEPL2 Coordinator.url"
Type: filesandordirs; Name: "{#DataRoot}\logs"

[Run]
; The data folder holds every tag key: only SYSTEM (the service) and Administrators may read it. ProgramData would
; otherwise let every user of the computer read it.
Filename: "{sys}\icacls.exe"; Parameters: """{#DataRoot}"" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F"; Flags: runhidden waituntilterminated; StatusMsg: "Protecting the data folder..."
Filename: "{app}\{#ServiceExe}"; Parameters: "install"; Flags: runhidden waituntilterminated; StatusMsg: "Installing the service..."
Filename: "{app}\{#ServiceExe}"; Parameters: "start"; Flags: runhidden waituntilterminated; StatusMsg: "Starting the coordinator..."
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""OEPL2 Coordinator"" dir=in action=allow protocol=TCP localport={#Port}"; Flags: runhidden waituntilterminated; Tasks: firewall; StatusMsg: "Adding the firewall rules..."
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""OEPL2 Coordinator"" dir=in action=allow protocol=UDP localport=16033"; Flags: runhidden waituntilterminated; Tasks: firewall
Filename: "http://localhost:{#Port}/"; Description: "Open the web UI"; Flags: postinstall shellexec nowait skipifsilent

[UninstallRun]
Filename: "{app}\{#ServiceExe}"; Parameters: "stop"; Flags: runhidden waituntilterminated; RunOnceId: "StopService"
Filename: "{app}\{#ServiceExe}"; Parameters: "uninstall"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveService"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""OEPL2 Coordinator"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveFirewallRule"

[Code]
// Before the files are replaced (an update): stop and remove the old service, so nothing holds the program's files.
// [Run] installs and starts it again. A new installation has no service yet: that fails quietly.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
  Exe: String;
begin
  Result := '';
  Exe := ExpandConstant('{app}\{#ServiceExe}');
  if FileExists(Exe) then begin
    Exec(Exe, 'stop', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Exec(Exe, 'uninstall', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end;
end;

// Uninstalling: the data stays unless the user says to remove it (never in a silent uninstall). Without it every tag
// has to be paired again.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then begin
    if MsgBox('Also delete the coordinator''s data (tag keys, users, pictures, firmware) in ' +
              ExpandConstant('{#DataRoot}') + '?' + #13#10#13#10 +
              'Keep it to install the coordinator again later with the same tags. Without it every tag has to be ' +
              'paired again.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{#DataRoot}'), True, True, True);
  end;
end;
