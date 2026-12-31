"""股票池：哪些股票可以考虑买，不能买的写明原因。回测和每日选股共用。"""

import pandas as pd

from app.backtest.panel import LIQUID, SEASONED
from app.factors.risk import VETO, flags

# P3 检验中之后明显更差的两条，也不买；已持有的不因此卖出
AVOID = ("30 天内解禁超过流通股 5%", "商誉超过净资产一半")
EXCLUDE = (*VETO, *AVOID, LIQUID, SEASONED)


def reasons(d: pd.DataFrame) -> pd.Series:
    """每只股票被剔除的第一条原因，可选的为空字符串。"""
    f = flags(d)[list(EXCLUDE)]
    out = f.idxmax(axis=1).where(f.any(axis=1), "")
    return out.mask(d["board"] == "北交所", "北交所不参与")
