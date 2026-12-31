"""A 股多维度投研与选股软件。"""

import os

os.environ.setdefault("TQDM_DISABLE", "1")  # 关掉 AkShare 的进度条，必须在导入它之前设置

__version__ = "0.6.0"
