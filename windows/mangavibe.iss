; The MangaVibe installer for Windows (issue #365 step 4). Inno Setup 6.
; Built by `python windows\make-folder.py --installer` from the folder make-folder.py makes:
;   ISCC /DAppVersion=1.2.3 /DSourceDir=windows\build\MangaVibe /Owindows\build windows\mangavibe.iss
;
; - Per user, no admin and no UAC prompt: %LOCALAPPDATA%\Programs\MangaVibe. The updater, the
;   packages a new version brings and plugins can all write there.
; - The data is DATA_DIR = %LOCALAPPDATA%\MangaVibe, never inside the install folder. Installing a
;   newer version keeps it, with the downloaded updates (the installer's own code wins, as with a new
;   Docker image), and the uninstaller keeps it unless "also delete" is answered with Yes.
; - First install: pages for the manga folders and the network (port, phones), written to
;   DATA_DIR\launcher.json. An existing launcher.json is kept as it is.
; - A running MangaVibe is asked to quit first (launcher.py --quit), then anything left of it ends.

#ifndef AppVersion
  #define AppVersion "0.0.0-dev"
#endif
#ifndef SourceDir
  #define SourceDir "build\MangaVibe"
#endif
#define AppId "{{8C1F3D52-5B7E-4E7A-9C0B-6D2A1E4F7B93}"
#define AppUserModelId "MangaVibe.App"

[Setup]
AppId={#AppId}
AppName=MangaVibe
AppVersion={#AppVersion}
AppVerName=MangaVibe {#AppVersion}
AppPublisher=MangaVibe
AppPublisherURL=https://github.com/ivokolarov0/manga-vibe
AppSupportURL=https://github.com/ivokolarov0/manga-vibe/issues
AppUpdatesURL=https://github.com/ivokolarov0/manga-vibe/releases
PrivilegesRequired=lowest
DefaultDirName={userpf}\MangaVibe
DisableDirPage=auto
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UsePreviousTasks=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=MangaVibe-{#AppVersion}-setup
SetupIconFile={#SourceDir}\mangavibe.ico
UninstallDisplayIcon={app}\mangavibe.ico
UninstallDisplayName=MangaVibe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no

[Messages]
WelcomeLabel2=This installs MangaVibe {#AppVersion}, your manga library and reader, on this PC.%n%nIt runs in its own window and keeps running in the tray, so you can also read on your phone.

[Tasks]
Name: "desktopicon"; Description: "Put a MangaVibe shortcut on the desktop"; Flags: unchecked
Name: "autostart"; Description: "Start MangaVibe when I sign in to Windows (in the tray, no window)"; Flags: unchecked

[InstallDelete]
; a newer version replaces these completely, so nothing of the old one is left behind
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\examples"
Type: filesandordirs; Name: "{app}\base"
Type: filesandordirs; Name: "{app}\tools"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
; AppUserModelID: the same as the window's (windows/desktop.py), so a pinned taskbar icon is MangaVibe's
Name: "{autoprograms}\MangaVibe"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\mangavibe.ico"; AppUserModelID: "{#AppUserModelId}"; Comment: "Your manga library and reader"
Name: "{autodesktop}\MangaVibe"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\mangavibe.ico"; AppUserModelID: "{#AppUserModelId}"; Comment: "Your manga library and reader"; Tasks: desktopicon

[Registry]
; Start with Windows, as the tray's tick writes it (windows/desktop.py autostart_command)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "MangaVibe"; ValueData: """{app}\python\pythonw.exe"" ""{app}\launcher.py"" --tray"; Tasks: autostart

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; Description: "Open MangaVibe"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; what Python wrote while it ran (__pycache__), so the folder goes completely
Type: filesandordirs; Name: "{app}"

[Code]
var
  FoldersPage: TWizardPage;
  FolderList: TNewListBox;
  NetworkPage: TInputQueryWizardPage;
  PhonesBox: TNewCheckBox;

function DataDir(): String;
begin
  Result := ExpandConstant('{localappdata}\MangaVibe');
end;

function KeepSettings(): Boolean;
begin
  { installing over an earlier MangaVibe: its folders and port stay as they are }
  Result := FileExists(DataDir() + '\launcher.json');
end;

{ ---------------- a running MangaVibe ---------------- }

procedure StopMangaVibe(Dir: String);
var
  Code: Integer;
  Quoted: String;
begin
  if FileExists(Dir + '\launcher.py') and FileExists(Dir + '\python\python.exe') then
    Exec(Dir + '\python\python.exe', '-s "' + Dir + '\launcher.py" --quit', Dir, SW_HIDE,
         ewWaitUntilTerminated, Code);
  { whatever still runs from the folder (an older launcher without --quit, a stuck app). The folder
    goes into a PowerShell '...' string: a ' in it (C:\Users\O'Brien) is doubled }
  Quoted := Dir + '\';
  StringChangeEx(Quoted, '''', '''''', True);
  Exec('powershell.exe', '-NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | ' +
       'Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith(''' + Quoted +
       ''', [StringComparison]::OrdinalIgnoreCase) } | ' +
       'ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopMangaVibe(WizardDirValue());
  Result := '';
end;

{ ---------------- the manga folders page ---------------- }

procedure AddFolderClick(Sender: TObject);
var
  Dir: String;
begin
  Dir := '';
  if BrowseForFolder('Choose a folder with your manga (one folder per series inside it):', Dir, False) then
    if FolderList.Items.IndexOf(Dir) < 0 then
      FolderList.Items.Add(Dir);
end;

procedure RemoveFolderClick(Sender: TObject);
begin
  if FolderList.ItemIndex >= 0 then
    FolderList.Items.Delete(FolderList.ItemIndex);
end;

procedure CreateFoldersPage();
var
  AddButton, RemoveButton: TNewButton;
  Note: TNewStaticText;
  Guess: String;
begin
  FoldersPage := CreateCustomPage(wpSelectTasks, 'Your manga',
    'Which folders hold your manga? You can change this later in Settings > Library folders.');
  FolderList := TNewListBox.Create(FoldersPage);
  FolderList.Parent := FoldersPage.Surface;
  FolderList.SetBounds(0, 0, FoldersPage.SurfaceWidth - ScaleX(100), ScaleY(150));
  AddButton := TNewButton.Create(FoldersPage);
  AddButton.Parent := FoldersPage.Surface;
  AddButton.Caption := 'Add...';
  AddButton.SetBounds(FoldersPage.SurfaceWidth - ScaleX(90), 0, ScaleX(90), ScaleY(23));
  AddButton.OnClick := @AddFolderClick;
  RemoveButton := TNewButton.Create(FoldersPage);
  RemoveButton.Parent := FoldersPage.Surface;
  RemoveButton.Caption := 'Remove';
  RemoveButton.SetBounds(FoldersPage.SurfaceWidth - ScaleX(90), ScaleY(30), ScaleX(90), ScaleY(23));
  RemoveButton.OnClick := @RemoveFolderClick;
  Note := TNewStaticText.Create(FoldersPage);
  Note.Parent := FoldersPage.Surface;
  Note.AutoSize := False;
  Note.WordWrap := True;
  Note.SetBounds(0, ScaleY(160), FoldersPage.SurfaceWidth, ScaleY(60));
  Note.Caption := 'MangaVibe only reads these folders: it never changes or moves your files. ' +
                  'Folders on a NAS work too (for example \\nas\manga).';
  Guess := ExpandConstant('{%USERPROFILE}\Manga');
  if DirExists(Guess) then
    FolderList.Items.Add(Guess);
end;

{ ---------------- the network page ---------------- }

procedure CreateNetworkPage();
begin
  NetworkPage := CreateInputQueryPage(FoldersPage.ID, 'Network',
    'Where MangaVibe can be reached',
    'MangaVibe is a small web server on this PC. The port is the number in its address ' +
    '(http://localhost:8090). Change it only if another program uses 8090.');
  NetworkPage.Add('Port:', False);
  NetworkPage.Values[0] := '8090';
  PhonesBox := TNewCheckBox.Create(NetworkPage);
  PhonesBox.Parent := NetworkPage.Surface;
  PhonesBox.Top := NetworkPage.Edits[0].Top + NetworkPage.Edits[0].Height + ScaleY(18);
  PhonesBox.Width := NetworkPage.SurfaceWidth;
  PhonesBox.Height := ScaleY(34);
  PhonesBox.Caption := 'Let phones and tablets on my network connect' + #13#10 +
                       '(Windows then asks to allow Python through the firewall: choose Private networks)';
  PhonesBox.Checked := False;
end;

function PortInUse(Port: Integer): Boolean;
var
  Code: Integer;
begin
  { exit code 1 when something listens on the port (works in every Windows language) }
  Result := Exec('powershell.exe', '-NoProfile -NonInteractive -Command "if (Get-NetTCPConnection ' +
                 '-State Listen -LocalPort ' + IntToStr(Port) + ' -ErrorAction SilentlyContinue) { exit 1 }"',
                 '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Port: Integer;
begin
  Result := True;
  if (FoldersPage <> nil) and (CurPageID = FoldersPage.ID) and (FolderList.Items.Count = 0) then
    Result := MsgBox('No folder chosen. MangaVibe then starts with an empty library, and you add your ' +
                     'folders in Settings > Library folders.' + #13#10#13#10 + 'Go on without a folder?',
                     mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  if (NetworkPage <> nil) and (CurPageID = NetworkPage.ID) then
  begin
    Port := StrToIntDef(Trim(NetworkPage.Values[0]), 0);
    if (Port < 1024) or (Port > 65535) then
    begin
      MsgBox('The port is a number from 1024 to 65535.', mbError, MB_OK);
      Result := False;
    end
    else if PortInUse(Port) then
    begin
      MsgBox('Another program already uses port ' + IntToStr(Port) + '. Choose another one, for example ' +
             IntToStr(Port + 1) + '.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := KeepSettings() and ((PageID = FoldersPage.ID) or (PageID = NetworkPage.ID));
end;

procedure InitializeWizard();
begin
  CreateFoldersPage();
  CreateNetworkPage();
end;

{ ---------------- launcher.json ---------------- }

function JsonText(S: String): String;
begin
  StringChangeEx(S, '\', '\\', True);
  StringChangeEx(S, '"', '\"', True);
  Result := '"' + S + '"';
end;

procedure WriteLauncherJson();
var
  Lines: TArrayOfString;
  Paths, Host: String;
  I: Integer;
begin
  Paths := '';
  for I := 0 to FolderList.Items.Count - 1 do
  begin
    if Paths <> '' then
      Paths := Paths + ', ';
    Paths := Paths + JsonText(FolderList.Items[I]);
  end;
  if PhonesBox.Checked then
    Host := '0.0.0.0'
  else
    Host := '127.0.0.1';
  SetArrayLength(Lines, 1);
  Lines[0] := '{"port": ' + IntToStr(StrToIntDef(Trim(NetworkPage.Values[0]), 8090)) +
              ', "library_paths": [' + Paths + '], "host": ' + JsonText(Host) + '}';
  ForceDirectories(DataDir());
  SaveStringsToUTF8File(DataDir() + '\launcher.json', Lines, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not KeepSettings() then
    WriteLauncherJson();
end;

{ ---------------- uninstall ---------------- }

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopMangaVibe(ExpandConstant('{app}'));
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'MangaVibe');
  end;
  if (CurUninstallStep = usPostUninstall) and DirExists(DataDir()) then
    if SuppressibleMsgBox('Also delete your MangaVibe data?' + #13#10#13#10 +
         'That is the library database (reading progress, lists, settings), covers, plugins and ' +
         'downloaded updates in ' + DataDir() + '.' + #13#10#13#10 +
         'Your manga files are not touched either way. Keep the data to pick up where you left off ' +
         'after installing MangaVibe again.',
         mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(DataDir(), True, True, True);
end;
