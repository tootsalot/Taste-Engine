; Inno Setup script for the Windows installer (Inno Setup 6.7 or later).
; Built by scripts/build_release.py, which passes:
;   /DAppVersion=1.0.0  /DAppFolder=<the PyInstaller app folder>
;   /DOutputDir=<dist>  /DOutputName=<setup file name without .exe>
;
; Per user, no admin prompt: installs to %LOCALAPPDATA%\Programs\Taste Engine. Profiles
; and settings live in %LOCALAPPDATA%\taste-engine, outside the install folder, so
; updating or repairing never touches them. Uninstall deletes them only when asked.
;
; Weekly backups go to <data folder>\backups unless a folder is chosen. Setup asks on a
; "Backups" page (not in a silent install, and not when the app has already recorded an
; answer) and records it by running the installed app with --set-backup-folder. A chosen
; folder is the person's own. Uninstall asks about backups separately from the data ("Also
; delete my backups", with the folder shown), and deleting them is the app's job
; (--delete-backups): only the backup files it made, never the rest of a folder. The app
; writes a chosen folder's path to <data folder>\backup_folder.txt (taste/auto_backup.py)
; so the uninstaller can show it.

#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z (scripts/build_release.py does)
#endif
#ifndef AppFolder
  #error Pass /DAppFolder=<the PyInstaller app folder>
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
#ifndef OutputName
  #define OutputName "taste-engine-" + AppVersion + "-windows-x64-setup"
#endif

#define AppName "Taste Engine"
#define AppExe "taste-engine.exe"
; Never change this: updates, repairs, and uninstall find the installed copy by it.
#define AppGuid "3C5D937C-337E-45F7-AB56-E60E3A811924"
#define UninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{" + AppGuid + "}_is1"
#define DataFolder "{localappdata}\taste-engine"
; The oldest Windows that Qt 6 runs on: Windows 10 version 1809.
#define MinWindows "10.0.17763"
; The app holds this mutex while it's open (APP_MUTEX in taste/desktop/__init__.py).
#define AppMutex "TasteEngineRunning-3C5D937C-337E-45F7-AB56-E60E3A811924"

[Setup]
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Taste Engine
AppPublisherURL=https://github.com/tootsalot/Taste-Engine
AppSupportURL=https://github.com/tootsalot/Taste-Engine/issues
AppUpdatesURL=https://github.com/tootsalot/Taste-Engine/releases
; What Windows shows for the setup file itself (Properties > Details, and the name in
; a "Do you want to run this file?" prompt), instead of blanks.
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
VersionInfoCompany={#AppName}
; Older Windows gets told so here, not an app that installs and then won't open.
MinVersion={#MinWindows}
; A second setup started while one is running (a double double-click) waits for the
; first instead of the two writing the same files.
SetupMutex=TasteEngineSetup-{#AppGuid}
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
SetupIconFile=taste-engine.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
Compression=lzma2/max
SolidCompression=yes
; Light or dark to match Windows, in the app's colors when dark. The images come from
; scripts/make_wizard_images.py.
WizardStyle=modern dynamic hidebevels includetitlebar
WizardBackColorDynamicDark=#0E0D16
WizardImageFile=wizard\light\side-*.png
WizardImageFileDynamicDark=wizard\dark\side-*.png
WizardImageBackColor=none
WizardImageBackColorDynamicDark=none
WizardSmallImageFile=wizard\corner-*.png
WizardSmallImageFileDynamicDark=wizard\corner-*.png
WizardSmallImageBackColor=none
WizardSmallImageBackColorDynamicDark=none
; Setup offers to close a running Taste Engine before replacing its files. The
; uninstaller can't, so it asks you to (InitializeUninstall).
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "startmenuicon"; Description: "Create a Start menu shortcut"; GroupDescription: "Shortcuts:"
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[InstallDelete]
; PyInstaller's file list changes between builds, and Inno never removes files a newer
; version no longer ships. Clearing the bundle first keeps old Qt plugins from lingering.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppFolder}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startmenuicon
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
var
  InstalledVersion: String;  // '' when Taste Engine isn't installed for this user
  UninstallCommand: String;
  MaintenancePage: TInputOptionWizardPage;
  BackupPage: TInputDirWizardPage;
  BackupChoiceRecorded: Boolean;  // the app already has an answer to "where should backups go"
  Leaving: Boolean;  // closing setup on purpose, so don't ask "Exit Setup?"

// The next number in a dotted version, removed from the front of S.
function TakeVersionPart(var S: String): Integer;
var
  Dot: Integer;
begin
  Dot := Pos('.', S);
  if Dot = 0 then
  begin
    Result := StrToIntDef(S, 0);
    S := '';
  end
  else
  begin
    Result := StrToIntDef(Copy(S, 1, Dot - 1), 0);
    S := Copy(S, Dot + 1, Length(S));
  end;
end;

// Less than 0 if A is older than B, 0 if they're the same, more than 0 if A is newer.
function CompareVersions(A, B: String): Integer;
var
  I, PartA, PartB: Integer;
begin
  Result := 0;
  for I := 1 to 4 do
  begin
    PartA := TakeVersionPart(A);
    PartB := TakeVersionPart(B);
    if PartA <> PartB then
    begin
      Result := PartA - PartB;
      Exit;
    end;
  end;
end;

function IsInstalled: Boolean;
begin
  Result := InstalledVersion <> '';
end;

function InitializeSetup: Boolean;
begin
  InstalledVersion := '';
  UninstallCommand := '';
  Leaving := False;
  if not RegQueryStringValue(HKCU, '{#UninstallKey}', 'DisplayVersion', InstalledVersion) then
    InstalledVersion := ''
  else if not RegQueryStringValue(HKCU, '{#UninstallKey}', 'UninstallString', UninstallCommand) then
    UninstallCommand := '';
  Result := True;
end;

// Whether the app's window state file says backups were already answered. The app writes
// the file itself, always as `"backup_folder_chosen": true` (json.dumps, indent 2), so a
// plain search is enough and no JSON reader is needed.
function BackupAnswerRecorded: Boolean;
var
  Raw: AnsiString;
begin
  Result := LoadStringFromFile(ExpandConstant('{#DataFolder}\ui_state.json'), Raw)
    and (Pos('"backup_folder_chosen": true', String(Raw)) > 0);
end;

// The command-line form of a folder: quoted, and a folder that ends in a backslash (a drive
// root) gets a second one, or Windows reads \" as a quote inside the argument.
function QuotedFolder(Folder: String): String;
begin
  if Folder <> '' then
    if Folder[Length(Folder)] = '\' then
      Folder := Folder + '\';
  Result := '"' + Folder + '"';
end;

// A full path (C:\... or \\server\...) outside the data folder, which holds the profiles and
// goes with them. The app checks that the folder can be written when it records it.
function BackupFolderIsUsable(Folder: String): Boolean;
var
  Data: String;
begin
  Result := False;
  Folder := Trim(Folder);
  // Copy never fails on a short string, where Folder[2] would. A quote can't be in a Windows
  // path, but one typed here would break the quoting of the command line later.
  if not ((Copy(Folder, 2, 2) = ':\') or (Copy(Folder, 1, 2) = '\\'))
     or (Pos('"', Folder) > 0) then
  begin
    MsgBox('Enter the folder''s full path, like C:\Backups.', mbError, MB_OK);
    Exit;
  end;
  Data := ExpandConstant('{#DataFolder}');
  if (CompareText(RemoveBackslashUnlessRoot(Folder), Data + '\backups') <> 0)
     and (Pos(Lowercase(Data + '\'), Lowercase(Folder + '\')) = 1) then
  begin
    MsgBox('Choose a folder outside ' + Data + ', which holds your profiles and is deleted '
      + 'with them.', mbError, MB_OK);
    Exit;
  end;
  Result := True;
end;

procedure InitializeWizard;
var
  Change: Integer;
  Action, Note: String;
begin
  // After the shortcut choices. Not shown when the app already has an answer (updates and
  // repairs), and never in a silent install (no wizard at all).
  BackupChoiceRecorded := BackupAnswerRecorded;
  BackupPage := CreateInputDirPage(wpSelectTasks, 'Backups',
    'Where should backups go?',
    '{#AppName} saves a copy of each profile''s history, recaps and picture, never your '
    + 'keys, once a week and keeping the last four (Settings > Backups changes both). Choose '
    + 'a folder, or keep the one below.',
    False, '');
  BackupPage.Add('Backup folder:');
  BackupPage.Values[0] := ExpandConstant('{#DataFolder}\backups');
  if not IsInstalled then
    Exit;
  Change := CompareVersions('{#AppVersion}', InstalledVersion);
  Note := '';
  if Change > 0 then
    Action := 'Update to {#AppVersion}'
  else if Change = 0 then
    Action := 'Repair {#AppVersion}'
  else
  begin
    Action := 'Reinstall {#AppVersion}';
    Note := 'This setup is older than the installed version. Profiles a newer version '
      + 'has opened may not work right in it.';
  end;
  MaintenancePage := CreateInputOptionPage(wpWelcome,
    '{#AppName} is already installed',
    'Version ' + InstalledVersion + ' is on this computer. What would you like to do?',
    Note, True, False);
  MaintenancePage.Add(Action);
  MaintenancePage.Add('Uninstall {#AppName}');
  MaintenancePage.Values[0] := True;
end;

// Updates, repairs, and reinstalls keep the license and shortcut choices from last time.
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if PageID = BackupPage.ID then
    Result := BackupChoiceRecorded
  else if IsInstalled then
    Result := (PageID = wpLicense) or (PageID = wpSelectTasks);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ResultCode: Integer;
begin
  Result := True;
  if CurPageID = BackupPage.ID then
  begin
    Result := BackupFolderIsUsable(BackupPage.Values[0]);
    Exit;
  end;
  if not IsInstalled then
    Exit;
  if (CurPageID = MaintenancePage.ID) and MaintenancePage.Values[1] then
  begin
    // Hand over to the installed uninstaller (it asks about the data), then close setup.
    if (UninstallCommand = '') or
       not Exec(RemoveQuotes(UninstallCommand), '', '', SW_SHOW, ewNoWait, ResultCode) then
    begin
      MsgBox('The uninstaller couldn''t be started. Uninstall {#AppName} from Settings > '
        + 'Apps instead.', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    Leaving := True;
    Result := False;
    WizardForm.Close;
  end;
end;

procedure CancelButtonClick(CurPageID: Integer; var Cancel, Confirm: Boolean);
begin
  if Leaving then
    Confirm := False;
end;

// The Backups page's answer goes to the app, which checks the folder and writes it and the
// fact that it was chosen (kept default included) to its own files. A silent install never
// asked, so it records nothing and the app asks the first time a backup is due.
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Folder: String;
begin
  if (CurStep <> ssPostInstall) or WizardSilent or BackupChoiceRecorded then
    Exit;
  Folder := RemoveBackslashUnlessRoot(Trim(BackupPage.Values[0]));
  if not Exec(ExpandConstant('{app}\{#AppExe}'),
              '--set-backup-folder ' + QuotedFolder(Folder) + ' '
                + AddQuotes(ExpandConstant('{#DataFolder}')),
              '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    SuppressibleMsgBox('{#AppName} couldn''t use ' + Folder + ' for backups. It will ask '
      + 'again the first time it makes one.', mbInformation, MB_OK, IDOK);
end;

// Setup offers to close a running app (CloseApplications); the uninstaller can't, so it asks.
// A silent uninstall gives up instead of waiting.
function InitializeUninstall: Boolean;
begin
  Result := True;
  while CheckForMutexes('{#AppMutex}') do
    if SuppressibleMsgBox('{#AppName} is open. Close it, then click Retry to uninstall it.',
        mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
    begin
      Result := False;
      Exit;
    end;
end;

// The folder the person chose for backups, or '' while the default is used. The app keeps
// its path on one line in backup_folder.txt (UTF-8 with a byte order mark); any leftover
// non-ASCII characters at the start, from a reader that didn't take the mark, are dropped.
function CustomBackupFolder: String;
var
  Lines: TArrayOfString;
begin
  Result := '';
  if LoadStringsFromFile(ExpandConstant('{#DataFolder}\backup_folder.txt'), Lines)
     and (GetArrayLength(Lines) > 0) then
    Result := Trim(Lines[0]);
  while Result <> '' do
  begin
    if Result[1] <= #127 then
      Break;
    Delete(Result, 1, 1);
  end;
end;

// Where the backups are: the folder the person chose, else the default one.
function BackupsFolder: String;
begin
  Result := CustomBackupFolder;
  if Result = '' then
    Result := ExpandConstant('{#DataFolder}\backups');
end;

// The uninstall questions, both unticked by default: nothing is deleted unless asked.
// "Also delete my profiles..." never touches backups, wherever they are. "Also delete my
// backups" is its own box, and only shows when the backup folder is there.
procedure AskWhatToDelete(var WipeData, WipeBackups: Boolean);
var
  Form: TSetupForm;
  Box, BackupBox: TNewCheckBox;
  Note, BackupNote: TNewStaticText;
  Button: TNewButton;
  Backups: String;
  HasBackups: Boolean;
  FormHeight: Integer;
begin
  WipeData := False;
  WipeBackups := False;
  Backups := BackupsFolder;
  HasBackups := DirExists(Backups);
  // Roomy on purpose: the notes wrap by the length of the data folder's path (a long user
  // name adds a line), and a note must never run into the next box or the button.
  FormHeight := ScaleY(165);
  if HasBackups then
    FormHeight := ScaleY(265);
  Form := CreateCustomForm(ScaleX(440), FormHeight, False, False);
  try
    Form.Caption := 'Uninstall {#AppName}';
    Box := TNewCheckBox.Create(Form);
    Box.Parent := Form;
    Box.Left := ScaleX(16);
    Box.Top := ScaleY(18);
    Box.Width := Form.ClientWidth - ScaleX(32);
    Box.Height := ScaleY(20);
    Box.Caption := 'Also delete my profiles, settings, and saved API keys';
    Box.Checked := False;
    Note := TNewStaticText.Create(Form);
    Note.Parent := Form;
    Note.Left := ScaleX(34);
    Note.Top := ScaleY(44);
    Note.Width := Form.ClientWidth - ScaleX(50);
    Note.WordWrap := True;
    Note.Caption := 'They''re in ' + ExpandConstant('{#DataFolder}') + '. Left unticked, '
      + 'they stay, and {#AppName} finds them if you install it again.';
    if HasBackups then
    begin
      BackupBox := TNewCheckBox.Create(Form);
      BackupBox.Parent := Form;
      BackupBox.Left := ScaleX(16);
      BackupBox.Top := ScaleY(112);
      BackupBox.Width := Form.ClientWidth - ScaleX(32);
      BackupBox.Height := ScaleY(20);
      BackupBox.Caption := 'Also delete my backups';
      BackupBox.Checked := False;
      BackupNote := TNewStaticText.Create(Form);
      BackupNote.Parent := Form;
      BackupNote.Left := ScaleX(34);
      BackupNote.Top := ScaleY(138);
      BackupNote.Width := Form.ClientWidth - ScaleX(50);
      BackupNote.WordWrap := True;
      BackupNote.Caption := Backups + #13#10 + 'Only the backup files {#AppName} made are '
        + 'deleted; anything else in that folder stays. Left unticked, they all stay.';
    end;
    Button := TNewButton.Create(Form);
    Button.Parent := Form;
    Button.Caption := 'Continue';
    Button.ModalResult := mrOk;
    Button.Default := True;
    Button.Width := ScaleX(90);
    Button.Height := ScaleY(26);
    Button.Left := Form.ClientWidth - Button.Width - ScaleX(16);
    Button.Top := Form.ClientHeight - Button.Height - ScaleY(14);
    Form.ActiveControl := Button;
    Form.FlipAndCenterIfNeeded(True, UninstallProgressForm, False);
    if Form.ShowModal = mrOk then
    begin
      WipeData := Box.Checked;
      if HasBackups then
        WipeBackups := BackupBox.Checked;
    end;
  finally
    Form.Free;
  end;
end;

// The app deletes the backup files it made (and the emptied folders), nothing else. There
// is no fallback here: deleting a folder wholesale could take what the person keeps in
// a folder they chose.
procedure DeleteBackups;
var
  ResultCode: Integer;
  Folder: String;
begin
  Folder := RemoveBackslashUnlessRoot(BackupsFolder);
  if not Exec(ExpandConstant('{app}\{#AppExe}'),
              '--delete-backups ' + QuotedFolder(Folder) + ' '
                + AddQuotes(ExpandConstant('{#DataFolder}')),
              '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    MsgBox('Your backups couldn''t be deleted. You can delete the {#AppName} backup files in '
      + Folder + ' yourself.', mbInformation, MB_OK);
end;

// If the app can't run: the app's own entries in the data folder, one by one. Never the
// backups folder, which only DeleteBackups (the app) may clean up.
procedure DeleteOwnedEntries(Folder: String);
begin
  DelTree(Folder + '\profiles', True, True, True);
  DelTree(Folder + '\recaps', True, True, True);
  DelTree(Folder + '\cache', True, True, True);
  DelTree(Folder + '\reports', True, True, True);
  DeleteFile(Folder + '\ui_state.json');
  DeleteFile(Folder + '\backup_folder.txt');
  DeleteFile(Folder + '\taste.db');
  DeleteFile(Folder + '\taste.db-journal');
  DeleteFile(Folder + '\taste.db-wal');
  DeleteFile(Folder + '\taste.db-shm');
  RemoveDir(Folder);  // only when nothing is left in it
end;

// The app deletes its own keys (it knows how they're named in Credential Manager), then
// its data. If it can't run, the data still goes; the keys may stay. Backups are left for
// DeleteBackups, so the folder itself stays while any remain.
procedure DeleteData(BackupsDeleted: Boolean);
var
  ResultCode: Integer;
  Folder: String;
begin
  Folder := ExpandConstant('{#DataFolder}');
  // The folder goes with the flag: the app would otherwise follow a TASTE_DATA_DIR set
  // for the user, and delete another folder than the one the question named.
  if not Exec(ExpandConstant('{app}\{#AppExe}'), '--delete-all-data ' + AddQuotes(Folder), '', SW_HIDE,
              ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    DeleteOwnedEntries(Folder);
  if DirExists(Folder) and (BackupsDeleted or not DirExists(Folder + '\backups')) then
    MsgBox('Some of your data couldn''t be deleted. You can delete this folder yourself:'
      + #13#10 + Folder, mbInformation, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  WipeData, WipeBackups: Boolean;
begin
  // Before the files go, while the app is still there to delete its keys. A silent
  // uninstall never deletes anything. Backups first, while the note naming a chosen
  // folder is still there, and so the data folder can be emptied after.
  if (CurUninstallStep = usUninstall) and not UninstallSilent then
  begin
    AskWhatToDelete(WipeData, WipeBackups);
    if WipeBackups then
      DeleteBackups;
    if WipeData then
      DeleteData(WipeBackups);
  end;
end;
