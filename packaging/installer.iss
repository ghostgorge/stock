; 安装包：iscc /DVersion=1.0.0 packaging\installer.iss
; 只装到当前用户，不需要管理员权限
#ifndef Version
  #error 需要 /DVersion=x.y.z
#endif
#define Name "A 股投研"

[Setup]
AppId={{7C1B0B53-6F0A-4E0E-9C55-2F1C7F6B9A41}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=ghostgorge
AppPublisherURL=https://github.com/ghostgorge/stock
AppComments=本软件仅供学习参考，不构成任何投资建议。
DefaultDirName={autopf}\AStock
DefaultGroupName={#Name}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
LicenseFile=disclaimer.txt
SetupIconFile=astock.ico
UninstallDisplayIcon={app}\AStock.exe
AppMutex=AStockUI
CloseApplications=yes
OutputDir=..\dist
OutputBaseFilename=AStock-Setup-{#Version}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion={#Version}

[Languages]
Name: "zh"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktop"; Description: "在桌面放一个图标"

[InstallDelete]
; 升级时先清掉旧版程序文件，数据不在这里
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"

[Files]
Source: "..\dist\AStock\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\dist\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedWebView2

[Registry]
; 桌面通知的来源名称和“点通知打开软件”由软件自己登记，这里只负责卸载时清掉
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\GhostGorge.AStock"; ValueType: none; Flags: dontcreatekey uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\astock"; ValueType: none; Flags: dontcreatekey uninsdeletekey

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\AStock.exe"; Comment: "仅供学习参考，不构成投资建议"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\AStock.exe"; Tasks: desktop; Comment: "仅供学习参考，不构成投资建议"

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "正在安装界面组件 WebView2（需要联网）……"; Check: NeedWebView2
Filename: "{app}\AStock.exe"; Description: "打开 {#Name}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\astock-cli.exe"; Parameters: "schedule remove"; Flags: runhidden; RunOnceId: "schedule"

[Code]
function HasWebView2(Root: Integer; Key: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(Root, Key + '\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V)
    and (V <> '') and (V <> '0.0.0.0');
end;

function NeedWebView2: Boolean;
begin
  Result := not (HasWebView2(HKLM32, 'SOFTWARE') or HasWebView2(HKLM64, 'SOFTWARE') or HasWebView2(HKCU, 'Software'));
end;

{ 只删软件自己写的文件，不整个删除使用者选的文件夹 }
procedure DropData(Dir: String);
var
  I: Integer;
  Parts: TArrayOfString;
begin
  Parts := ['market.duckdb', 'market.duckdb.wal', 'user.sqlite', 'ledger.sqlite'];
  for I := 0 to GetArrayLength(Parts) - 1 do
    DeleteFile(Dir + '\' + Parts[I]);
  Parts := ['market.duckdb.tmp', 'factors', 'logs', 'research', 'export', 'backup'];
  for I := 0 to GetArrayLength(Parts) - 1 do
    DelTree(Dir + '\' + Parts[I], True, True, True);
  RemoveDir(Dir);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Home, Dir: String;
  Text: AnsiString;
begin
  if (Step <> usPostUninstall) or UninstallSilent then
    exit;
  Home := ExpandConstant('{localappdata}\stock-data');
  Dir := Home;
  if LoadStringFromFile(Home + '\location.txt', Text) then
    Dir := Trim(UTF8Decode(Text));
  if not DirExists(Dir) then
    exit;
  if MsgBox('要同时删除下载的行情，以及自选、持仓和跟踪账本吗？' + #13#10#13#10 + Dir + #13#10#13#10 + '删除后无法恢复。选“否”会保留，重新安装后可以继续使用。',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    DropData(Dir);
    DeleteFile(Home + '\location.txt');
    DeleteFile(Home + '\ui.log');
    RemoveDir(Home);
  end;
end;
