import os
import sys

from app.cli import main

if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # AkShare 内部的 JS 环境会让进程在退出时死锁。此时数据库和日志都已关闭，直接结束
    os._exit(code)
