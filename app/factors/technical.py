"""技术因子。内部用后复权价计算，输出都是比值，所以不受以后除权的影响。

量的比较一律用换手率而不是成交量，避免送转后股数变化造成假放量。
"""

import numpy as np
import pandas as pd

from app.factors import indicators as ta
from app.rules import limit_pct, limit_price

WARMUP = 520  # 增量计算时，除新增的天数外还要往前多取的行数
EPS = 1e-9  # 均线恰好相等时，避免浮点误差左右比较结果


def technical(d: pd.DataFrame, board: str) -> pd.DataFrame:
    """d：单只股票按日期升序的 date, open, high, low, close, preclose, hfq, amount, turnover, st, listed_days。"""
    f = d["hfq"].to_numpy(float)
    raw_h, raw_l, raw_c = (d[k].to_numpy(float) for k in ("high", "low", "close"))
    pre = d["preclose"].to_numpy(float)
    h, low, c = raw_h * f, raw_l * f, raw_c * f
    amount, turn = d["amount"].to_numpy(float), d["turnover"].to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        r = c / ta.ref(c) - 1
        m = {n: ta.ma(c, n) for n in (5, 10, 20, 60, 120, 250)}
        dif, dea, hist = ta.macd(c)
        pdi, mdi, adx = ta.dmi(h, low, c)
        mid, upper, lower = ta.boll(c)
        atr = ta.ma(ta.true_range(h, low, c), 14)
        up_turn = ta.total(np.where(r > 0, turn, 0.0), 20)
        down_turn = ta.total(np.where(r < 0, turn, 0.0), 20)

        pct = limit_pct(board, d["date"].to_numpy(), d["st"].to_numpy(bool), d["listed_days"].to_numpy())
        up_px, down_px = limit_price(pre, pct, True), limit_price(pre, pct, False)
        limit_up, limit_down = raw_c >= up_px - 1e-6, raw_c <= down_px + 1e-6
        broken = (raw_h >= up_px - 1e-6) & ~limit_up

        out = {
            # 动量与趋势
            "ret5": c / ta.ref(c, 5) - 1, "ret20": c / ta.ref(c, 20) - 1, "ret60": c / ta.ref(c, 60) - 1,
            "ret120": c / ta.ref(c, 120) - 1, "ret250": c / ta.ref(c, 250) - 1,
            "mom250_20": ta.ref(c, 20) / ta.ref(c, 250) - 1,
            "bias20": c / m[20] - 1, "bias60": c / m[60] - 1, "bias250": c / m[250] - 1,
            "ma_align": np.where(np.isnan(m[120]), np.nan,
                                 sum((m[a] > m[b] * (1 + EPS)) * 1.0 for a, b in ((5, 10), (10, 20), (20, 60), (60, 120)))),
            "slope20": m[20] / ta.ref(m[20], 5) - 1, "slope60": m[60] / ta.ref(m[60], 20) - 1,
            "macd_dif": dif / c, "macd_dea": dea / c, "macd_hist": hist / c, "macd_cross": ta.since_cross(hist),
            "pdi": pdi, "mdi": mdi, "adx": adx, "rsi14": ta.rsi(c, 14),
            # 位置与形态
            "boll_pos": (c - lower) / (upper - lower), "boll_width": (upper - lower) / mid,
            "high250": c / ta.hhv(h, 250) - 1, "low250": c / ta.llv(low, 250) - 1,
            "box60": ta.ref(ta.hhv(h, 60)) / ta.ref(ta.llv(low, 60)) - 1,
            "break20": c / ta.ref(ta.hhv(h, 20)) - 1, "break60": c / ta.ref(ta.hhv(h, 60)) - 1,
            "close_pos": np.where(h > low, (c - low) / (h - low), 0.5), "gap": d["open"].to_numpy(float) / pre - 1,
            # 波动
            "atr14": atr / c, "vol20": ta.std(r, 20), "vol60": ta.std(r, 60), "max_ret20": ta.hhv(r, 20),
            # 量能
            "turnover": turn, "turnover20": ta.ma(turn, 20), "vol_ratio": turn / ta.ref(ta.ma(turn, 5)),
            "vol5_60": ta.ma(turn, 5) / ta.ma(turn, 60), "up_vol20": up_turn / (up_turn + down_turn),
            "pv_corr20": pd.Series(c).rolling(20).corr(pd.Series(turn)).to_numpy(),
            "amount20": ta.ma(amount, 20), "illiq20": ta.ma(np.abs(r) / amount, 20) * 1e8,
            # 涨跌停
            "limit_up": limit_up, "limit_down": limit_down, "limit_broken": broken,
            "limit_streak": ta.run_length(limit_up), "limit_up20": ta.total(limit_up.astype(float), 20),
        }
    return pd.DataFrame(out).replace([np.inf, -np.inf], np.nan)
