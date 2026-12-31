"""试验登记：每做一次检验或回测都记一笔，包括失败的。

试得越多，碰巧“有效”的就越多。判断一个策略是否真的有效，要知道一共试过多少个。
"""

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from app import config

COLUMNS = ["time", "kind", "name", "period", "params", "result"]


def register(kind: str, name: str, period: str, params: dict, result: dict, path: Path | None = None) -> None:
    path = path or default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    row = pd.DataFrame([[f"{config.now():%Y-%m-%d %H:%M}", kind, name, period, _json(params), _json(result)]], columns=COLUMNS)
    row.to_csv(path, mode="a", header=not path.exists(), index=False, encoding="utf-8")


def trials(kind: str | None = None, path: Path | None = None) -> pd.DataFrame:
    """登记过的不同试验。同样的名称和参数重复运行只算一次。"""
    path = path or default_path()
    if not path.exists():
        return pd.DataFrame(columns=COLUMNS)
    d = pd.read_csv(path)
    d = d if kind is None else d[d["kind"] == kind]
    return d.drop_duplicates(["kind", "name", "period", "params"], keep="last").reset_index(drop=True)


def default_path() -> Path:
    return config.data_dir() / "research" / "trials.csv"


def _json(x: dict) -> str:
    def plain(v):
        if isinstance(v, datetime):
            return str(v)
        return round(float(v), 6) if hasattr(v, "__float__") and not isinstance(v, (int, bool)) else str(v)

    return json.dumps(x, ensure_ascii=False, default=plain, sort_keys=True)
