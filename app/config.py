"""路径、时间和全局常量。"""

import os
import shutil
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
HISTORY_START = date(2015, 1, 1)  # 日线和财务的入库起点
FACTOR_START = date(2016, 1, 1)  # 因子起点，前一年日线用于预热
DATA_READY = time(17, 0)  # 收盘数据在源站全部就绪的时间
MAX_GAP = 30  # 漏更新不超过这么多个交易日，就只补漏掉的几天，不重下全部历史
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


def home() -> Path:
    """默认的数据目录。location.txt 也放在这里，记着数据搬到了哪里。"""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "stock-data"
    return Path.home() / ".stock-data"


def data_dir() -> Path:
    """数据目录。依次看环境变量 STOCK_DATA_DIR、首次使用时选的位置、默认位置。"""
    note = home() / "location.txt"
    if custom := os.environ.get("STOCK_DATA_DIR"):
        d = Path(custom)
    else:
        d = Path(note.read_text(encoding="utf-8").strip()) if note.exists() else home()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"数据目录 {d} 打不开（{e.strerror}）。如果放在移动硬盘上，请先接好；想换位置，请删除 {note}") from e
    return d


def has_data(d: Path) -> bool:
    """这个文件夹里有没有下载过行情。只有表结构的空库约 0.3 MB，不算；1.0.0 会在默认位置留下一个。"""
    return sum(f.stat().st_size for f in (d / "market.duckdb", d / "market.duckdb.wal") if f.exists()) > 1e6


def move_to(target: str) -> Path:
    """选择数据放在哪里。只在还没下载行情时可用，免得留下两份数据。"""
    if os.environ.get("STOCK_DATA_DIR"):
        raise RuntimeError("已用环境变量 STOCK_DATA_DIR 指定位置，请在那里修改")
    d = Path(target.strip()).expanduser()
    if not target.strip() or not d.is_absolute():
        raise ValueError("请填写完整的文件夹路径，如 D:\\stock-data")
    old = data_dir()
    if has_data(old) and d.resolve() != old.resolve():
        raise RuntimeError("已经下载过数据，不能在这里换位置")
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write-test"
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        raise RuntimeError(f"这个文件夹不能写入：{e.strerror}") from e
    home().mkdir(parents=True, exist_ok=True)
    (home() / "location.txt").write_text(str(d), encoding="utf-8")
    if d.resolve() != old.resolve():  # 已经填过的设置一起带走
        for name in ("user.sqlite", "ledger.sqlite"):
            if (old / name).exists() and not (d / name).exists():
                shutil.copy2(old / name, d / name)
    return d


def now() -> datetime:
    """北京时间，不带时区标记，便于直接入库。"""
    return datetime.now(CN).replace(tzinfo=None)
