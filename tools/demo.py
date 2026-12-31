"""生成一套假数据，用来测试界面，不联网。

运行：python tools/demo.py 目录
然后把环境变量 STOCK_DATA_DIR 设为该目录，再运行 python -m app ui
"""

import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app import config
from app.data.db import Database
from app.factors.build import build

STOCKS, DAYS = 60, 420
CONCEPTS = ["AIGC概念", "机器人概念", "创新药", "免税店"]


def make(folder: Path, rising: bool = True) -> list[str]:
    """写入 market.duckdb 和因子文件，返回股票代码。rising：大盘是否走强（决定闸门开关）。"""
    folder.mkdir(parents=True, exist_ok=True)
    g = np.random.default_rng(1)
    today = pd.Timestamp(config.now().date())
    days = pd.bdate_range(end=today, periods=DAYS)
    codes = [f"sh60{i:04d}" for i in range(STOCKS - 20)] + [f"sz30{i:04d}" for i in range(20)]
    db = Database(folder / "market.duckdb")
    db.add("calendar", pd.DataFrame({"date": pd.bdate_range("2014-12-01", today + pd.Timedelta(days=60))}))
    db.add("securities", pd.DataFrame({"code": codes, "name": [f"测试{i:02d}" for i in range(STOCKS)], "status": "在市",
                                       "board": ["主板"] * (STOCKS - 20) + ["创业板"] * 20}))
    for i, c in enumerate(codes):
        close = np.round(12 * np.exp(np.cumsum(g.normal(0.0005, 0.02, DAYS))), 2)
        pre = np.concatenate([[12.0], close[:-1]])
        open_ = np.round(pre * (1 + g.normal(0, 0.004, DAYS)), 2)
        vol = g.uniform(2e6, 2e7, DAYS)
        db.add("daily", pd.DataFrame({
            "code": c, "date": days, "open": open_, "close": close, "high": np.round(np.maximum(open_, close) * 1.005, 2),
            "low": np.round(np.minimum(open_, close) * 0.995, 2), "volume": vol, "amount": vol * close, "source": "假数据"}))
        db.add("adj_factor", pd.DataFrame({"code": [c], "date": [pd.Timestamp("2010-01-01")], "factor": [1.0]}))
        db.add("shares", pd.DataFrame({"code": [c], "date": [pd.Timestamp("2010-01-01")], "float_shares": [5e8]}))
        db.add("valuation", pd.DataFrame({"code": c, "date": days[::20], "industry": f"行业{i % 6}", "total_mv": close[::20] * 6e8}))
        q = pd.date_range(end=today - pd.Timedelta(days=60), periods=12, freq="QE")
        p = 1e8 * (1 + i / 20) * q.quarter
        f = pd.DataFrame({"code": c, "report_date": q, "notice_date": q + pd.Timedelta(days=28), "bps": 5.0, "net_profit": p,
                          "net_profit_deducted": p, "revenue": p * 8, "ocf": p, "gross_margin": 30.0, "roe": 10.0, "debt_ratio": 40.0,
                          "total_assets": 9e9, "total_equity": 3e9, "org_type": "通用", "first_seen": today, "hash": "x"})
        db.add("finance", f)
        db.add("balance", f[["code", "report_date", "notice_date"]].assign(parent_equity=3e9, goodwill=0.0, opinion="标准无保留意见"))
    path = np.linspace(3000, 4500, DAYS) if rising else np.linspace(4500, 3000, DAYS)
    for code in config.INDEXES:
        db.add("index_daily", pd.DataFrame({"code": code, "date": days, "close": path * (1 + g.normal(0, 0.003, DAYS))}))
    db.add("bond_yield", pd.DataFrame({"date": days, "cn10y": 2.0}))
    db.add("concept_member", pd.DataFrame([{"date": days[-1], "concept": k, "code": c} for j, k in enumerate(CONCEPTS) for c in codes[j::4]]))
    db.add("concept_day", pd.DataFrame({"date": days[-1], "source": "同花顺", "concept": ["AIGC概念", "创新药"], "pct": [1.2, -0.5],
                                        "inflow": [3e9, 1e9], "outflow": [2e9, 2e9], "net": [1e9, -1e9], "n": 15, "leader": "测试01"}))
    t = config.now() - timedelta(hours=3)
    db.add("news", pd.DataFrame([
        {"id": "n1", "source": "东方财富", "time": t, "title": "国务院印发人工智能产业发展行动计划", "summary": "推动算力建设", "url": "https://example.com/1", "stocks": ""},
        {"id": "n2", "source": "东方财富", "time": t, "title": "国家药监局：加快创新药审评审批", "summary": "", "url": "https://example.com/2", "stocks": ""}]))
    db.add("notices", pd.DataFrame([
        {"id": "a1", "day": today, "code": codes[0][2:], "name": "测试00", "time": t, "title": "关于控股股东增持公司股份计划的公告", "url": "https://example.com/a1", "types": ""},
        {"id": "a2", "day": today, "code": codes[1][2:], "name": "测试01", "time": t, "title": "关于收到中国证监会立案告知书的公告", "url": "https://example.com/a2", "types": ""}]))
    out = folder / "factors"
    out.mkdir(exist_ok=True)
    build(db, start=(today - pd.Timedelta(days=370)).date(), workers=1, say=lambda _: None, out=out)
    db.set_meta("ready", "1")
    db.close()
    return codes


if __name__ == "__main__":
    make(Path(sys.argv[1]))
    print("已生成")
