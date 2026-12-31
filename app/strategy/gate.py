"""市场闸门：大盘适不适合开新仓，总仓位最多多少。

仓位上限 = 趋势 × 波动。趋势：沪深300、中证500 各看是否在 60、120、250 日均线上方，六项中满足的比例。
波动：近 20 日年化波动率超过 20% 时按比例降仓。
规则用 2006–2018 年的指数历史选定，没有用策略检验期（2019 年起）的数据。
"""

import numpy as np
import pandas as pd

from app.factors.build import folder

INDEXES = {"hs300": "沪深300", "zz500": "中证500"}
AVERAGES = (60, 120, 250)
TARGET_VOL = 0.20


def market(path=None) -> pd.DataFrame:
    import duckdb

    src = ((path or folder()) / "market.parquet").as_posix()
    with duckdb.connect() as con:
        return con.execute(f"SELECT * FROM read_parquet('{src}') ORDER BY date").df()


def gate(d: pd.DataFrame, averages=AVERAGES, target: float = TARGET_VOL) -> pd.DataFrame:
    """d：date 和各指数收盘价。每天一行：各条件是否满足、波动率、等级、总仓位上限。只用当天收盘时已知的数据。"""
    if missing := set(INDEXES) - set(d.columns):
        raise RuntimeError(f"市场数据缺少 {'、'.join(INDEXES[k] for k in missing)}，请先运行 python -m app update")
    close = d[list(INDEXES)].ffill()
    out = pd.DataFrame({"date": d["date"]})
    checks = []
    for k, name in INDEXES.items():
        for n in averages:
            checks.append(f"{name} 在 {n} 日线上方")
            out[checks[-1]] = close[k] > close[k].rolling(n, min_periods=20).mean()
    out["trend"] = out[checks].mean(axis=1)
    out["vol"] = close.pct_change().mean(axis=1).rolling(20).std() * 244**0.5
    out["exposure"] = (out["trend"] * (target / out["vol"]).clip(upper=1)).fillna(0).round(4)
    out["level"] = pd.cut(out["exposure"], [-1, 0.1, 0.35, 0.65, 2], labels=["极弱", "弱", "中", "强"]).astype(str)
    return out


def exposure(days: np.ndarray, path=None, **kw) -> np.ndarray:
    """与行情矩阵对齐的仓位上限，没有数据的日子为 0。"""
    g = gate(market(path), **kw).set_index("date")["exposure"]
    return g.reindex(pd.DatetimeIndex(days)).fillna(0).to_numpy()
