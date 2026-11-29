; PostFader per-user Windows installer script (Inno Setup 6.3+)
;
; Build example:
;   iscc /DMyAppVersion=12.0.3 /DMyStagingDir=build\windows-staging ^
;        /DMyRepoSlug=synopsys0/postfader-fl-studio-mcp /DMyOutputDir=dist ^
;        installer\windows\postfader.iss

#ifndef MyAppVersion
  #define MyAppVersion "12.0.3"
#endif
#ifndef MyStagingDir
  #define MyStagingDir "..\..\build\windows-staging"
#endif
#ifndef MyRepoSlug
  #define MyRepoSlug "synopsys0/postfader-fl-studio-mcp"
#endif
#ifndef MyOutputDir
  #define MyOutputDir "..\..\dist"
#endif

#define MyAppName "PostFader"
#define MyAppPublisher "ZEROD4Y"
#define MyAppURL "https://github.com/" + MyRepoSlug
#define MyAppSupportURL MyAppURL + "/issues"
#define MyAppUpdatesURL MyAppURL + "/releases"
#define MyAppGuid "{8E7B4F2C-5D91-4B6A-A31C-9F02E61D4C8A}"

[Setup]
AppId={{8E7B4F2C-5D91-4B6A-A31C-9F02E61D4C8A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppSupportURL}
AppUpdatesURL={#MyAppUpdatesURL}
DefaultDirName={localappdata}\PostFader
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
ShowLanguageDialog=auto
LicenseFile={#MyStagingDir}\licenses\LICENSE
SetupIconFile={#MyStagingDir}\assets\postfader.ico
UninstallDisplayIcon={app}\assets\postfader.ico
UninstallDisplayName={#MyAppName}
OutputDir={#MyOutputDir}
OutputBaseFilename=PostFader-Setup-v{#MyAppVersion}-win-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
ptbr.LaunchSetup=Abrir o assistente de configuração do PostFader
en.LaunchSetup=Launch PostFader setup wizard
ptbr.FlRunningWarning=O FL Studio está em execução no momento. Feche o FL Studio antes de atualizar o PostFader para evitar arquivos em uso.%n%nClique em Tentar novamente após fechar o FL Studio, ou em Cancelar para sair.
en.FlRunningWarning=FL Studio is currently running. Please close FL Studio before upgrading PostFader to avoid locked files.%n%nClick Retry after closing FL Studio, or Cancel to exit.
ptbr.CleanupClientsPrompt=Deseja remover as entradas do servidor MCP do PostFader das configurações JSON dos seus clientes de IA (Claude Desktop e Cursor)?%n%nUm backup com carimbo de data/hora será salvo antes da alteração.
en.CleanupClientsPrompt=Remove PostFader MCP server entries from your JSON-managed AI client configurations (Claude Desktop and Cursor)?%n%nA timestamped backup will be saved before modifying any file.
ptbr.CleanupBridgePrompt=Deseja também remover o script Universal Bridge (device_UniversalBridge.py) da pasta do FL Studio?%n%nUm backup com carimbo de data/hora será salvo na mesma pasta antes da remoção.
en.CleanupBridgePrompt=Also remove the Universal Bridge script (device_UniversalBridge.py) from your FL Studio Hardware folder?%n%nA timestamped backup will be saved in the same folder before removal.
ptbr.CleanupManualClientsHeader=Clientes de IA gerenciados por CLI detectados. Execute os comandos abaixo manualmente para remover o PostFader:%n%n
en.CleanupManualClientsHeader=CLI-managed AI clients were detected. Run the commands below manually to remove PostFader:%n%n
ptbr.AppShortcutComment=Central de Configuração e Manutenção do PostFader para FL Studio
en.AppShortcutComment=PostFader Setup Wizard and Maintenance Center for FL Studio

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#MyStagingDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m fl_studio_mcp.gui"; WorkingDir: "{app}"; IconFilename: "{app}\assets\postfader.ico"; Comment: "{cm:AppShortcutComment}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m fl_studio_mcp.gui"; WorkingDir: "{app}"; IconFilename: "{app}\assets\postfader.ico"; Comment: "{cm:AppShortcutComment}"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m fl_studio_mcp.gui --first-run"; WorkingDir: "{app}"; Description: "{cm:LaunchSetup}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
Type: dirifempty; Name: "{app}"

[Code]
function IsFlStudioRunning(): Boolean;
var
  WbemLocator: Variant;
  WbemServices: Variant;
  WbemObjectSet: Variant;
begin
  Result := False;
  try
    WbemLocator := CreateOleObject('WbemScripting.SWbemLocator');
    WbemServices := WbemLocator.ConnectServer('localhost', 'root\CIMV2', '', '');
    WbemObjectSet := WbemServices.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name="FL64.exe" OR Name="FL.exe"');
    Result := (WbemObjectSet.Count > 0);
  except
    Result := False;
  end;
end;

function IsExistingInstall(): Boolean;
begin
  Result :=
    DirExists(ExpandConstant('{localappdata}\PostFader')) or
    RegKeyExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppGuid}_is1');
end;

function InitializeSetup(): Boolean;
var
  KeepChecking: Boolean;
begin
  Result := True;
  if IsExistingInstall() and IsFlStudioRunning() then
  begin
    if not WizardSilent() then
    begin
      KeepChecking := True;
      while KeepChecking and IsFlStudioRunning() do
      begin
        if MsgBox(CustomMessage('FlRunningWarning'), mbConfirmation, MB_RETRYCANCEL) = IDRETRY then
        begin
          KeepChecking := True;
        end
        else
        begin
          Result := False;
          KeepChecking := False;
        end;
      end;
    end
    else
    begin
      Log('FL64.exe or FL.exe is running during silent upgrade; proceeding without modal prompt.');
    end;
  end;
end;

procedure RunInteractiveCleanup();
var
  PythonExe: string;
  Args: string;
  NoticeFile: string;
  NoticeText: AnsiString;
  DoClients: Boolean;
  DoBridge: Boolean;
  ResultCode: Integer;
begin
  PythonExe := ExpandConstant('{app}\runtime\python.exe');
  if not FileExists(PythonExe) then
  begin
    Log('Embedded runtime\python.exe not found during uninstall; skipping cleanup.');
    Exit;
  end;

  DoClients := MsgBox(CustomMessage('CleanupClientsPrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  DoBridge := MsgBox(CustomMessage('CleanupBridgePrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  if (not DoClients) and (not DoBridge) then
    Exit;

  NoticeFile := ExpandConstant('{tmp}\postfader-cleanup-manual.txt');
  if FileExists(NoticeFile) then
    DeleteFile(NoticeFile);

  Args := '-I -B -m fl_studio_mcp.gui.cleanup';
  if DoClients then
    Args := Args + ' --unregister-clients --manual-notice-file "' + NoticeFile + '"';
  if DoBridge then
    Args := Args + ' --remove-bridge --settings-file "' + ExpandConstant('{userappdata}\PostFader\gui-settings.json') + '"';

  if not Exec(PythonExe, Args, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Log('Failed to run fl_studio_mcp.gui.cleanup during uninstall.')
  else if ResultCode <> 0 then
    Log(Format('fl_studio_mcp.gui.cleanup exited with code %d.', [ResultCode]));

  if DoClients and FileExists(NoticeFile) then
  begin
    if LoadStringFromFile(NoticeFile, NoticeText) and (Trim(String(NoticeText)) <> '') then
      MsgBox(CustomMessage('CleanupManualClientsHeader') + String(NoticeText), mbInformation, MB_OK);
    DeleteFile(NoticeFile);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    if not UninstallSilent then
      RunInteractiveCleanup()
    else
      Log('UninstallSilent is active; skipping interactive cleanup dialogs.');
  end;
end;
