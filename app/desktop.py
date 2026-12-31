"""桌面窗口：在本机起一个只给自己用的网页服务，再用系统自带的浏览器内核显示。"""

import os
import socket
import sys
import threading
import time
import webbrowser
from contextlib import suppress

import uvicorn

from app import WINDOWED
from app.api.server import create

TITLE = "A 股投研"


class Bridge:
    """网页里用到的系统功能。"""

    def open_url(self, url: str) -> None:
        if url.startswith(("https://", "http://")):
            webbrowser.open(url)

    def pick_folder(self) -> str:
        import webview

        x = webview.windows[0].create_file_dialog(webview.FileDialog.FOLDER)
        return x[0] if x else ""


def first() -> bool:
    """占用一个系统标记，防止同时打开两个窗口。已经打开时把那个窗口调到前面，返回 False。

    安装程序也靠这个标记判断软件有没有关掉。
    """
    if sys.platform != "win32":
        return True
    import ctypes

    k, u = ctypes.windll.kernel32, ctypes.windll.user32
    k.SetLastError(0)
    k.CreateMutexW(None, False, "AStockUI")
    if k.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
        return True
    if w := u.FindWindowW(None, TITLE):
        u.ShowWindow(w, 9)
        u.SetForegroundWindow(w)
    return False


def serve(port: int = 0) -> tuple[uvicorn.Server, str, object]:
    app = create()
    s = socket.socket()
    s.bind(("127.0.0.1", port))  # 0 表示由系统分配空闲端口
    port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, log_config=None))
    threading.Thread(target=server.run, kwargs={"sockets": [s]}, daemon=True, name="web").start()
    for _ in range(200):
        if server.started:
            threading.Thread(target=app.state.views.warm, daemon=True, name="warm").start()
            return server, f"http://127.0.0.1:{port}/?t={app.state.token}", app.state.job
        time.sleep(0.05)
    raise RuntimeError("界面服务没有启动成功，请重新打开")


def _fatal(e: Exception) -> None:
    """没有命令行窗口时，启动失败也要让人看到原因。"""
    import traceback

    from app import config

    log = config.home() / "ui.log"  # 数据目录可能正是打不开的原因，所以固定写在默认位置
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(traceback.format_exc(), encoding="utf-8")
    text = f"打不开软件：{e}\n\n详细原因已写入 {log}"
    print(text)
    if sys.platform == "win32" and WINDOWED:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10)


def main(browser: bool = False, port: int = 0) -> int:
    if not browser and not first():
        return 0
    try:
        server, url, job = serve(port)
    except Exception as e:
        _fatal(e)
        return 1
    window = None
    if not browser:
        try:
            import webview

            if port_ := os.environ.get("STOCK_DEBUG_PORT"):  # 只给安装包的自动检查用，平时不开
                webview.settings["REMOTE_DEBUGGING_PORT"] = int(port_)
            window = webview.create_window(TITLE, url, width=1360, height=880, min_size=(1000, 640), js_api=Bridge(), text_select=True)

            def closing():
                if job.state == "进行中":
                    return window.create_confirmation_dialog("正在更新数据", "现在关闭会中断更新，下次更新会接着下载。确定关闭？")
                return True

            window.events.closing += closing
            webview.start()
        except Exception as e:  # 缺少系统组件时退回浏览器，照样能用
            print(f"打不开独立窗口（{e}），改用浏览器。Windows 10 可安装 WebView2 运行时后再试。")
            window = None
    if window is None:
        print(f"界面地址：{url}\n用完后在这里按 Ctrl+C 退出。")
        webbrowser.open(url)
        with suppress(KeyboardInterrupt):
            while True:
                time.sleep(1)
    server.should_exit = True
    os._exit(0)  # AkShare 用到的 JS 组件正常退出时可能卡死
