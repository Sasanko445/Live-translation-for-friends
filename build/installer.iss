; Установщик Live Translator (Inno Setup 6/7).
;
; Собирается скриптом build/build_release.py, который передаёт параметры:
;   /DAppVersion=1.2.3        версия приложения
;   /DRepo=owner/repo         репозиторий обновлений
;   /DPayloadDir=...          папка с app\, tools\, version.json, README.md
;   /DComponentsDir=...       папка с runtime.zip / models-*.zip
;
; Режимы:
;   без /DComponentsDir  — обновление: только код приложения (единицы МБ),
;                          среду Python и модели берёт из уже установленной копии
;                          или скачивает с GitHub, если их нет.
;   с    /DComponentsDir — полный офлайн-установщик со всем сразу.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Repo
  #define Repo ""
#endif
#ifndef PayloadDir
  #define PayloadDir "..\dist\payload"
#endif
#ifndef SetupName
  #define SetupName "LiveTranslator-Setup-" + AppVersion
#endif

#define AppName "Live Translator"
#define AppPublisher "Live Translator"

[Setup]
AppId={{8F0B3C41-6D5E-4B7A-9C2D-3E1F5A7B9C10}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\Live Translator
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename={#SetupName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

#ifdef ComponentsDir
; Полный установщик весит больше 4 ГБ — Windows не соберёт такой одним файлом.
; Разбиваем на exe + несколько .bin; при установке нужны все части рядом.
DiskSpanning=yes
DiskSliceSize=2000000000
#endif
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\runtime\python.exe
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes
SetupLogging=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; --- код приложения ---
Source: "{#PayloadDir}\version.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{#PayloadDir}\app\*"; DestDir: "{app}\app"; Excludes: "__pycache__\*,*.pyc,crash.log"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\tools\*"; DestDir: "{app}\tools"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
Source: "{#PayloadDir}\run.bat"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{#PayloadDir}\build\LiveTranslator.bat"; DestDir: "{app}"; DestName: "LiveTranslator.bat"; Flags: ignoreversion skipifsourcedoesntexist

#ifdef ComponentsDir
; --- офлайн-компоненты: сначала во временную папку, потом tar.exe ---
; nocompression: архивы уже сжаты, повторно жать их бессмысленно и очень долго.
Source: "{#ComponentsDir}\runtime.zip"; DestDir: "{tmp}\lt"; Flags: deleteafterinstall nocompression
Source: "{#ComponentsDir}\models-whisper.zip"; DestDir: "{tmp}\lt"; Flags: deleteafterinstall nocompression skipifsourcedoesntexist
Source: "{#ComponentsDir}\models-nllb.zip"; DestDir: "{tmp}\lt"; Flags: deleteafterinstall nocompression skipifsourcedoesntexist
#endif

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\LiveTranslator.bat"; WorkingDir: "{app}"
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\LiveTranslator.bat"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\LiveTranslator.bat"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent shellexec

[Registry]
; HKLM: установка идёт от администратора, текущий пользователь может быть другой.
Root: HKLM; Subkey: "Software\LiveTranslator"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\LiveTranslator"; ValueType: string; ValueName: "Version"; ValueData: "{#AppVersion}"; Flags: uninsdeletekey

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app\__pycache__"
Type: dirifempty; Name: "{app}"

[Code]
const
  COMPONENTS_TAG = 'components-v1';

var
  DownloadPage: TDownloadWizardPage;

function GetRepo(): String;
begin
  Result := '{#Repo}';
end;

{ Среда Python уже стоит в целевом каталоге (переустановка/обновление)? }
function RuntimeExists(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\runtime\python.exe'));
end;

function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  Result := True;
end;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(
    SetupMessage(msgWizardPreparing), SetupMessage(msgPreparingDesc), @OnDownloadProgress);
end;

{ Скачиваем среду и модели, только если их нет на диске. }
function DownloadComponentsIfNeeded(): Boolean;
var
  Base: String;
begin
  Result := True;
  if RuntimeExists() then
    Exit;
#ifdef ComponentsDir
  Exit;
#else
  if GetRepo() = '' then
  begin
    MsgBox('В этом файле нет среды Python, а репозиторий обновлений не задан.' + #13#10 +
           'Поставь полный офлайн-установщик со всеми компонентами.', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  Base := 'https://github.com/' + GetRepo() + '/releases/download/' + COMPONENTS_TAG + '/';
  DownloadPage.Clear;
  DownloadPage.Add(Base + 'runtime.zip', 'runtime.zip', '');
  DownloadPage.Add(Base + 'models-whisper.zip', 'models-whisper.zip', '');
  DownloadPage.Add(Base + 'models-nllb.zip', 'models-nllb.zip', '');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      MsgBox('Не удалось скачать компоненты: ' + GetExceptionMessage + #13#10 +
             'Проверь интернет или возьми полный офлайн-установщик.', mbError, MB_OK);
      Result := False;
    end;
  finally
    DownloadPage.Hide;
  end;
#endif
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpReady then
    Result := DownloadComponentsIfNeeded();
end;

{ Распаковка архива встроенным tar.exe (Windows 10 1803+). }
function ExtractZip(const ZipPath, DestDir: String): Boolean;
var
  ResultCode: Integer;
begin
  if not DirExists(DestDir) then
    ForceDirectories(DestDir);
  Result := Exec(ExpandConstant('{sys}\tar.exe'),
    '-xf "' + ZipPath + '" -C "' + DestDir + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function UnpackZip(const Name, DestDir, Stage: String): Boolean;
var
  TmpDir, ZipPath: String;
begin
  TmpDir := ExpandConstant('{tmp}');
  Result := True;
  { Скачанные компоненты лежат прямо во временной папке, офлайн — во вложенной lt. }
  if FileExists(TmpDir + '\' + Name) then
    ZipPath := TmpDir + '\' + Name
  else if FileExists(TmpDir + '\lt\' + Name) then
    ZipPath := TmpDir + '\lt\' + Name
  else
    Exit;
  WizardForm.StatusLabel.Caption := Stage;
  WizardForm.StatusLabel.Update;
  Result := ExtractZip(ZipPath, DestDir);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    { Компоненты распакованы в папку установки с префиксами runtime\ и models\… }
    if not RuntimeExists() then
      UnpackZip('runtime.zip', ExpandConstant('{app}'), 'Распаковываю среду Python…');
    UnpackZip('models-whisper.zip', ExpandConstant('{app}'), 'Распаковываю модель распознавания…');
    UnpackZip('models-nllb.zip', ExpandConstant('{app}'), 'Распаковываю модель перевода…');
    { Скачанные файлы лежали во временной папке — подчистим. }
    DelTree(ExpandConstant('{tmp}\lt'), True, True, True);
  end;
end;
