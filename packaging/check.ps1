# 在没有 Python 的环境里检查安装包：安装 → 命令行 → 真窗口逐页点击 → 覆盖升级 → 卸载。
# 用法：check.ps1 -Setup 安装包 -Demo 假数据文件夹 [-Full]    -Full 会真的下载全部行情，约 2 小时
param([string]$Setup, [string]$Demo, [switch]$Full)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$node = (Get-Command node).Source
$env:PATH = ($env:PATH -split ';' | Where-Object { $_ -notmatch 'python|pipx|vcpkg|conda' }) -join ';'
Get-ChildItem env: | Where-Object Name -match 'python' | ForEach-Object { Remove-Item "env:$($_.Name)" }
if (Get-Command python, py, pythonw -ErrorAction SilentlyContinue | Where-Object Source -notmatch 'WindowsApps|\\Windows\\') { throw '环境里还有 Python' }

function Run($File, $List) {
  $p = Start-Process $File -ArgumentList $List -PassThru -Wait
  if ($p.ExitCode) { throw "$File 返回 $($p.ExitCode)" }
}
function Look {  # 失败时留下现场：日志、进程、截图
  Get-Content "$env:LOCALAPPDATA\stock-data\ui.log" -ErrorAction SilentlyContinue | Out-Host
  Get-Process | Where-Object MainWindowTitle | Format-Table Id, ProcessName, MainWindowTitle | Out-Host
  Get-CimInstance Win32_Process | Where-Object Name -match 'AStock|webview|edge' | ForEach-Object { "$($_.ProcessId) <- $($_.ParentProcessId) $($_.CommandLine)" } | ForEach-Object { $_.Substring(0, [Math]::Min(700, $_.Length)) } | Out-Host
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $r = [Windows.Forms.SystemInformation]::VirtualScreen
  $b = [Drawing.Bitmap]::new($r.Width, $r.Height)
  [Drawing.Graphics]::FromImage($b).CopyFromScreen($r.Location, [Drawing.Point]::Empty, $r.Size)
  $b.Save("$PWD\screen.png")
}
function Toasts {  # 通知中心里本软件的通知。系统接口只有旧版 PowerShell 能直接调用
  powershell -NoProfile -Command {
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    [Windows.UI.Notifications.ToastNotificationManager]::History.GetHistory('GhostGorge.AStock') | ForEach-Object { $_.Content.InnerText }
  } | Out-String
}
function Click($Mode, $Folder) {  # 打开真正的软件窗口，用调试端口从外面点
  $env:STOCK_DEBUG_PORT = '9333'
  $p = Start-Process "$app\AStock.exe" -PassThru
  try {
    & $node "$PSScriptRoot\check_ui.js" $Mode $Folder | Out-Host
    if ($LASTEXITCODE) { Look; throw '窗口检查没有通过' }
    Start-Process "$app\AStock.exe" -Wait   # 再开一次应当只是把原窗口调到前面，然后自己退出
    if ($p.HasExited) { throw '第二次打开影响了第一个窗口' }
    if ((Get-Process AStock).Count -ne 1) { throw '同时开了两个窗口' }
  } finally {
    if (-not $p.HasExited) { $p.CloseMainWindow() | Out-Null; if (-not $p.WaitForExit(20000)) { $p.Kill(); throw '窗口关不掉' } }
    Remove-Item env:STOCK_DEBUG_PORT
  }
}

"系统：$((Get-CimInstance Win32_OperatingSystem).Caption) $([Environment]::OSVersion.Version)"
$app = "$env:LOCALAPPDATA\Programs\AStock"
Run $Setup '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/TASKS=desktop'
"安装完成：{0:N0} MB" -f ((Get-ChildItem $app -Recurse | Measure-Object Length -Sum).Sum / 1MB)
$links = "$([Environment]::GetFolderPath('Programs'))\A 股投研.lnk", "$([Environment]::GetFolderPath('Desktop'))\A 股投研.lnk"
$links | ForEach-Object { if (-not (Test-Path $_)) { throw "缺少快捷方式 $_" } }
$cli = "$app\astock-cli.exe"

if ($Full) {
  $t = Get-Date
  & $cli update | Out-Host
  "首次更新用时 {0:N0} 分钟，返回 {1}" -f ((Get-Date) - $t).TotalMinutes, $LASTEXITCODE
  "数据大小 {0:N1} GB" -f ((Get-ChildItem "$env:LOCALAPPDATA\stock-data" -Recurse | Measure-Object Length -Sum).Sum / 1GB)
  & $cli status | Out-Host
  $out = & $cli pick
  if ($LASTEXITCODE) { $out | Out-Host; throw '选股失败' }
  $out | Select-Object -First 12
  Click real
} else {
  $env:STOCK_DATA_DIR = $Demo
  & $cli pick | Select-Object -First 3
  if ($LASTEXITCODE) { throw '命令行选股失败' }
  & $cli factors --since 2026-01 --workers 2 | Select-Object -Last 1   # 会启动子进程
  if ($LASTEXITCODE) { throw '计算因子失败' }
  Remove-Item env:STOCK_DATA_DIR
  $data = "$env:PUBLIC\新 数据"
  Click empty $data   # 新用户第一次打开，并把数据换到别的文件夹
  if ((Get-Content "$env:LOCALAPPDATA\stock-data\location.txt" -Encoding utf8) -ne $data -or -not (Test-Path "$data\user.sqlite")) { throw '数据位置没有换成' }
  $env:STOCK_DATA_DIR = $Demo
  Click demo
  & $cli alert | Out-Host   # 刚才在界面里记了一笔到期的持仓，应当弹出通知
  $seen = Toasts
  "通知中心：$seen"
  if ($seen -notmatch '1 只持仓触发卖出规则' -or $seen -notmatch '测试03') { Look; throw '没有弹出卖出通知' }
  Start-Process 'astock:'   # 点通知等于打开这个链接
  for ($i = 0; -not ($w = Get-Process AStock -ErrorAction SilentlyContinue | Where-Object MainWindowTitle) -and $i -lt 60; $i++) { Start-Sleep 1 }
  if (-not $w) { Look; throw '点通知打不开软件' }
  Start-Sleep 3
  $w.CloseMainWindow() | Out-Null
  if (-not $w.WaitForExit(20000)) { $w.Kill(); throw '窗口关不掉' }
  '点通知能打开软件'
  Remove-Item env:STOCK_DATA_DIR
}

& $cli schedule install
& $cli schedule status | Select-String 'Execute|Arguments'
Run $Setup '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'   # 覆盖升级
& $cli --help | Select-Object -First 1
if ($LASTEXITCODE) { throw '升级后不能运行' }

Run "$app\unins000.exe" '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'
for ($i = 0; (Test-Path "$app\AStock.exe") -and $i -lt 30; $i++) { Start-Sleep 1 }
if (Test-Path "$app\AStock.exe") { throw '卸载后程序还在' }
$links | ForEach-Object { if (Test-Path $_) { throw "卸载后快捷方式还在 $_" } }
if (Get-ScheduledTask -TaskName StockDailyUpdate -ErrorAction SilentlyContinue) { throw '卸载后计划任务还在' }
foreach ($k in 'AppUserModelId\GhostGorge.AStock', 'astock') { if (Test-Path "HKCU:\Software\Classes\$k") { throw "卸载后注册表还在 $k" } }
if (-not (Test-Path "$env:LOCALAPPDATA\stock-data\user.sqlite")) { throw '静默卸载不应删除使用者的数据' }
'安装、使用、升级、卸载全部通过'
