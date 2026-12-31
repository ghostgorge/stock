"""路径、时间和全局常量。"""

import os
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
HISTORY_START = date(2015, 1, 1)  # 日线和财务的入库起点
FACTOR_START = date(2016, 1, 1)  # 因子起点，前一年日线用于预热
DATA_READY = time(17, 0)  # 收盘数据在源站全部就绪的时间
MIN_COVERAGE = 0.95  # 当日覆盖率低于它就不出信号

INDEXES = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sz399006": "创业板指",
    "sh000688": "科创50",
    "sh000300": "沪深300",
    "sh000905": "中证500",
    "sh000852": "中证1000",
    "bj899050": "北证50",
}


def data_dir() -> Path:
    """数据目录。可用环境变量 STOCK_DATA_DIR 改到其他盘。"""
    if custom := os.environ.get("STOCK_DATA_DIR"):
        d = Path(custom)
    elif os.name == "nt":
        d = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "stock-data"
    else:
        d = Path.home() / ".stock-data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def now() -> datetime:
    """北京时间，不带时区标记，便于直接入库。"""
    return datetime.now(CN).replace(tzinfo=None)
