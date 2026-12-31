"""每天自动更新（Windows 计划任务）。"""

import subprocess
import sys
from pathlib import Path

from app import FROZEN

TASK = "StockDailyUpdate"
AT = "21:15"  # 21 点以后，新闻联播文字稿和晚间公告已发布


def command() -> tuple[Path, str, Path]:
    """（程序, 参数, 工作目录）。装好的 exe 直接带参数运行，不弹窗口。"""
    exe = Path(sys.executable)
    if FROZEN:
        return exe.with_name("AStock.exe"), "update", exe.parent
    return exe, "-m app update", Path(__file__).resolve().parent.parent


def script(action: str, time: str, program: Path, args: str, root: Path) -> str:
    """生成 PowerShell 脚本。错过时间（关机）会在开机后补跑，用电池时也照常运行。"""
    q = lambda x: "'" + str(x).replace("'", "''") + "'"  # noqa: E731
    if action == "remove":
        body = f"Unregister-ScheduledTask -TaskName {TASK} -Confirm:$false"
    elif action == "status":
        body = (f"$t = Get-ScheduledTask -TaskName {TASK}; $i = $t | Get-ScheduledTaskInfo; "
                "$t.Actions | Format-List Execute, Arguments, WorkingDirectory; "
                "$t.Settings | Format-List StartWhenAvailable, DisallowStartIfOnBatteries; "
                "$i | Format-List LastRunTime, LastTaskResult, NextRunTime")
    else:
        body = (f"$a = New-ScheduledTaskAction -Execute {q(program)} -Argument {q(args)} -WorkingDirectory {q(root)}; "
                f"$t = New-ScheduledTaskTrigger -Daily -At {q(time)}; "
                "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
                "-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew; "
                f"Register-ScheduledTask -TaskName {TASK} -Action $a -Trigger $t -Settings $s -Force | Out-Null; "
                f"Write-Output 'OK {time}'")
    return "$ErrorActionPreference = 'Stop'; " + body


def _run(action: str, time: str = AT) -> str:
    if sys.platform != "win32":
        raise RuntimeError("自动更新只支持 Windows")
    p = subprocess.run(["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script(
        action, time, *command())], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[:300] or "设置失败")
    return p.stdout.strip()


def install(time: str = AT) -> str:
    _run("install", time)
    return f"已设置每天 {time} 自动更新，关机错过会在开机后补上"


def remove() -> str:
    _run("remove")
    return "已关闭自动更新"


def status() -> dict:
    """supported：系统是否支持；on：是否已开启；detail：上次和下次运行时间。"""
    if sys.platform != "win32":
        return {"supported": False, "on": False, "detail": "自动更新只支持 Windows"}
    try:
        return {"supported": True, "on": True, "detail": _run("status")}
    except RuntimeError:
        return {"supported": True, "on": False, "detail": ""}
