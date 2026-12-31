"""打包后的入口。双击打开界面；带参数时等同命令行，如 AStock.exe update。"""

import multiprocessing
import os
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()  # 计算因子的子进程从这里进入，必须最先执行
    from app.cli import main

    code = main(sys.argv[1:] or (["ui"] if "cli" not in os.path.basename(sys.executable).lower() else ["--help"]))
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # 与 app/__main__.py 相同：AkShare 的 JS 环境正常退出时会卡死
