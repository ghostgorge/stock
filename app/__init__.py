"""A 股多维度投研与选股软件。"""

import os
import sys

os.environ.setdefault("TQDM_DISABLE", "1")  # 关掉 AkShare 的进度条，必须在导入它之前设置

__version__ = "1.0.0"
DISCLAIMER = "本软件仅供学习参考，不构成任何投资建议。"
FROZEN = getattr(sys, "frozen", False)  # 是否为打包后的 exe
WINDOWED = sys.stdout is None  # 没有命令行窗口

if WINDOWED:  # 第三方库会直接往这里写，None 会让它们报错
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = sys.stdout
