"""冒烟测试：用假数据打开真正的桌面窗口，逐页点一遍，有报错就失败。CI 在 Windows 上运行。"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # CI 的控制台默认不是 UTF-8
folder = Path(tempfile.mkdtemp())
os.environ["STOCK_DATA_DIR"] = str(folder)

import webview  # noqa: E402

from app.desktop import Bridge, serve  # noqa: E402
from tools.demo import make  # noqa: E402

PAGES = ["今日看板", "选股", "热点概念", "政策与公告", "自选与持仓", "回测", "跟踪账本", "学习中心", "设置"]
problems: list[str] = []


def wait(window, js: str, seconds: float = 40) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if window.evaluate_js(js):
            return True
        time.sleep(0.2)
    return False


def walk(window) -> None:
    try:
        if not wait(window, "!!document.querySelector('.welcome form')"):
            problems.append("页面没有显示出来")
            return
        window.evaluate_js("document.querySelector('.welcome .check input').click()")
        time.sleep(0.3)
        window.evaluate_js("document.querySelector('.welcome .main-btn').click()")
        if not wait(window, "!!document.querySelector('nav.side')"):
            problems.append("首次向导没有完成")
            return
        window.evaluate_js("window.__bad = []; addEventListener('error', e => __bad.push(e.message)); "
                           "addEventListener('unhandledrejection', e => __bad.push(String(e.reason)))")
        ready = "!document.querySelector('.scroll .spin') && document.querySelector('.scroll h1')?.innerText.length > 0"
        for name in PAGES:
            window.evaluate_js(f"[...document.querySelectorAll('nav.side button')].find(b => b.innerText === '{name}').click()")
            time.sleep(0.3)
            if not wait(window, ready):
                problems.append(f"{name}：一直没有加载完")
            print(name, window.evaluate_js("document.querySelector('.scroll').innerText.length"), "字", flush=True)
            if bad := window.evaluate_js("[...document.querySelectorAll('.note.bad, .toast')].map(x => x.innerText).join('；')"):
                problems.append(f"{name}：{bad}")
        # 选股 → 个股
        window.evaluate_js("[...document.querySelectorAll('nav.side button')].find(b => b.innerText === '选股').click()")
        wait(window, "!!document.querySelector('.scroll .stock')")
        window.evaluate_js("document.querySelector('.scroll .stock').click()")
        if not wait(window, "document.querySelectorAll('.scroll canvas').length >= 3"):
            problems.append("个股页没有画出图表")
        print("个股诊断", window.evaluate_js("document.querySelector('.scroll h1').innerText"), flush=True)
        problems.extend(window.evaluate_js("window.__bad") or [])
    except Exception as e:
        problems.append(f"{type(e).__name__}：{e}")
    finally:
        window.destroy()


if __name__ == "__main__":
    make(folder)
    _, url, _ = serve()
    w = webview.create_window("冒烟测试", url, width=1360, height=880, js_api=Bridge())
    timer = threading.Timer(240, lambda: (print("超时", problems, flush=True), os._exit(2)))
    timer.daemon = True
    timer.start()
    webview.start(walk, w)
    print("\n".join(problems) or "全部页面正常", flush=True)
    sys.stdout.flush()
    os._exit(1 if problems else 0)
