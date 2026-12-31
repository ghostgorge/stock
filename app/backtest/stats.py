"""统计检验：胜率、盈亏比、相对同日随机买入的超额，以及这些差异是不是运气。"""

from dataclasses import asdict, dataclass
from math import erfc, sqrt

import numpy as np
import pandas as pd


@dataclass
class Score:
    signals: int  # 有结果的信号数
    days: int  # 分布在多少个交易日
    win: float  # 胜率
    base_win: float  # 同日随机买入的胜率
    mean: float  # 每笔平均收益
    base_mean: float
    payoff: float  # 平均盈利 ÷ 平均亏损
    base_payoff: float
    t: float  # 超额收益的 t 值，已考虑持有期重叠
    t_win: float  # 胜率差的 t 值
    good_years: float  # 超额为正的年份占比

    @property
    def excess(self) -> float:
        return self.mean - self.base_mean

    @property
    def win_gain(self) -> float:
        return self.win - self.base_win

    def dict(self) -> dict:
        return {**asdict(self), "excess": self.excess, "win_gain": self.win_gain}


def payoff_ratio(r: np.ndarray) -> float:
    up, down = r[r > 0], r[r <= 0]
    return float(up.mean() / -down.mean()) if len(up) and len(down) and down.mean() < 0 else float("nan")


def cluster_t(total: np.ndarray, count: np.ndarray, lag: int) -> float:
    """合并均值的 t 值。total、count 是每个交易日的合计和笔数（没有信号的日子为 0）。

    同一天的信号一起涨跌，持有期重叠的日子也相关，所以按日合并后用 Newey–West 修正。
    """
    n = count.sum()
    if n == 0:
        return float("nan")
    e = total - total.sum() / n * count
    var = float(e @ e)
    for j in range(1, min(lag, len(e) - 1) + 1):
        var += 2 * (1 - j / (lag + 1)) * float(e[j:] @ e[:-j])
    return float(total.sum() / sqrt(var)) if var > 1e-18 else float("nan")


def evaluate(signal: np.ndarray, ret: np.ndarray, universe: np.ndarray, days: np.ndarray, lag: int) -> Score:
    """signal、ret、universe 都是 [日, 股票]。随机基准为当天 universe 里全部能买进的股票。"""
    ok = np.isfinite(ret)
    base, pick = universe & ok, signal & ok
    n_base, n = base.sum(1), pick.sum(1)
    use = (n > 0) & (n_base > 0)
    if not use.any():
        return Score(0, 0, *(float("nan"),) * 9)
    pick, base = pick & use[:, None], base & use[:, None]
    n = np.where(use, n, 0)
    x = np.nan_to_num(ret).astype("float64")
    won = (x > 0) & ok
    with np.errstate(invalid="ignore", divide="ignore"):
        day_mean = np.where(use, (x * base).sum(1) / n_base, 0)
        day_win = np.where(use, (won & base).sum(1) / n_base, 0)
    over = (x * pick).sum(1) - n * day_mean
    over_win = (won & pick).sum(1) - n * day_win
    N = int(n.sum())
    r = ret[pick].astype("float64")
    years = pd.Series(over).groupby(days.astype("datetime64[Y]")).sum()
    seen = pd.Series(n).groupby(days.astype("datetime64[Y]")).sum() > 0
    # 基准盈亏比按信号的日期分布加权，才可比
    w = (n / np.maximum(n_base, 1))[:, None] * base
    gain, loss = (x * w * won).sum(), -(x * w * ~won).sum()
    w_win = (w * won).sum()
    base_payoff = (gain / w_win) / (loss / (w.sum() - w_win)) if loss > 0 and w_win > 0 else float("nan")
    return Score(N, int(use.sum()), float((r > 0).mean()), float((n * day_win).sum() / N), float(r.mean()),
                 float((n * day_mean).sum() / N), payoff_ratio(r), float(base_payoff),
                 cluster_t(over, n, lag), cluster_t(over_win, n, lag), float((years[seen] > 0).mean()))


def p_value(t: float) -> float:
    """双侧 p 值（正态近似）。"""
    return erfc(abs(t) / sqrt(2)) if np.isfinite(t) else 1.0


def adjust(p: np.ndarray) -> np.ndarray:
    """Benjamini–Hochberg 校正：同时试了很多个，控制误判比例。"""
    p = np.asarray(p, float)
    order = np.argsort(p)
    q = p[order] * len(p) / np.arange(1, len(p) + 1)
    out = np.empty(len(p))
    out[order] = np.minimum(np.minimum.accumulate(q[::-1])[::-1], 1)
    return out
