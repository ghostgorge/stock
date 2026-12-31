"""Windows 自带功能：运行 PowerShell、弹桌面通知。"""

import base64
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from app import FROZEN

APP_ID = "GhostGorge.AStock"  # 通知里显示的来源，与安装包 installer.iss 里卸载时清理的名字一致
SCHEME = "astock"  # 点通知打开软件用的链接


def powershell(script: str, timeout: float = 60) -> str:
    if sys.platform != "win32":
        raise RuntimeError("这项功能只支持 Windows")
    p = subprocess.run(["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'; " + script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[:300] or p.stdout.strip()[:300] or "执行失败")
    return p.stdout.strip()


def launcher() -> str:
    """点通知后运行的命令。不接收链接里的任何内容，别的网页即使调用它，也只能打开软件。"""
    exe = Path(sys.executable)
    if FROZEN:
        return f'"{exe.with_name("AStock.exe")}" ui'
    window = exe.with_name("pythonw.exe")
    return f'"{window if window.exists() else exe}" -m app ui'


def _register() -> None:
    """通知要有来源名称才会显示，只写当前用户的注册表。每次都写，换了安装位置也不会失效。"""
    import winreg

    root = r"Software\Classes"
    icon = Path(__file__).parent / "web" / "icon.png"
    for path, name, value in ((rf"{root}\AppUserModelId\{APP_ID}", "DisplayName", "A 股投研"),
                              (rf"{root}\AppUserModelId\{APP_ID}", "IconUri", str(icon)),
                              (rf"{root}\{SCHEME}", "", "URL:A 股投研"), (rf"{root}\{SCHEME}", "URL Protocol", ""),
                              (rf"{root}\{SCHEME}\shell\open\command", "", launcher())):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def toast_xml(title: str, lines: list[str], source: str) -> str:
    """一直留在屏幕上，直到点按钮；错过的在通知中心里还能看到。"""
    text = "".join(f"<text>{escape(x)}</text>" for x in (title, *lines[:2]))
    return (f'<toast scenario="reminder" activationType="protocol" launch="{SCHEME}:"><visual><binding template="ToastGeneric">{text}'
            f'<text placement="attribution">{escape(source)}</text></binding></visual><actions>'
            f'<action content="打开软件" activationType="protocol" arguments="{SCHEME}:"/>'
            '<action content="知道了" activationType="system" arguments="dismiss"/></actions></toast>')


def toast_script(xml: str) -> str:
    """内容用 Base64 传入，股票名称等外来文字不会被当成命令。"""
    data = base64.b64encode(xml.encode()).decode()
    ns = "Windows.UI.Notifications"
    return (f"[void][{ns}.ToastNotificationManager, {ns}, ContentType = WindowsRuntime]; "
            "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]; "
            "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; "
            f"$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{data}'))); "
            f"$n = [{ns}.ToastNotificationManager]::CreateToastNotifier('{APP_ID}'); "
            "$s = 'Enabled'; try { $s = [string]$n.Setting } catch { }; "  # 第一次用时系统还没有记录，读不到就当作允许
            "if ($s -and $s -ne 'Enabled') { Write-Output ('OFF ' + $s) } else { "
            f"$t = New-Object {ns}.ToastNotification $x; $t.Tag = 'sell'; $t.Group = 'astock'; "  # 同名的新通知会替换旧的
            "$n.Show($t); Start-Sleep -Milliseconds 800; Write-Output 'OK' }")


def toast(title: str, lines: list[str], source: str = "仅供学习参考，不构成投资建议") -> None:
    """弹出桌面通知，失败时抛出 RuntimeError 说明原因。"""
    if sys.platform != "win32":
        raise RuntimeError("桌面通知只支持 Windows")
    _register()
    try:
        out = powershell(toast_script(toast_xml(title, lines, source)))
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("系统没有响应") from e
    if "OFF" in out:
        raise RuntimeError("Windows 关闭了本软件的通知。请到“设置 → 系统 → 通知”里打开")
