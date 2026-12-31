"""筹码分布（估算）。

没有真实持仓成本，按换手率递推：每天有“换手率”那么多筹码换到当天的价位，其余按原成本留存。
当天成交在最低价与最高价之间按三角形分布，峰值取 (开+高+低+收)/4；只看最近 210 个交易日。
这些约定与东方财富网页版相同，便于对照。两处有意不同：
1. 东方财富对一字板的权重与普通交易日单位不一致，还会漏掉振幅小于一格的交易日；这里每天的筹码总量严格等于换手率。
2. 价格用后复权对数网格（每格 0.5%），所以除权不影响结果，历史值也不会因以后除权而改变。
"""

import numpy as np
import pandas as pd

WINDOW = 210
STEP = 0.005
COLUMNS = ("winner", "cost_dist", "conc90", "conc70", "trap10", "trap30", "peak_dist", "chip_cover")


def _triangle_cdf(p, lo, peak, hi):
    """三角形分布在价格 p 处的累计比例。"""
    with np.errstate(invalid="ignore", divide="ignore"):
        left = (p - lo) ** 2 / ((hi - lo) * (peak - lo))
        right = 1 - (hi - p) ** 2 / ((hi - lo) * (hi - peak))
    return np.where(p <= lo, 0.0, np.where(p >= hi, 1.0, np.where(p <= peak, left, right)))


def daily_mass(o, h, low, c, turnover, edges):
    """每天新增筹码落在哪些格子。返回起始格、长度、拼接后的筹码量及其起点。"""
    first = np.searchsorted(edges, low, side="right") - 1
    last = np.maximum(np.searchsorted(edges, h, side="left") - 1, first)
    n = last - first + 1
    start = np.concatenate([[0], np.cumsum(n)])
    day = np.repeat(np.arange(len(o)), n)
    cell = first[day] + np.arange(start[-1]) - start[day]
    peak = np.clip((o + h + low + c) / 4, low, h)
    a = _triangle_cdf(edges[cell], low[day], peak[day], h[day])
    b = _triangle_cdf(edges[cell + 1], low[day], peak[day], h[day])
    mass = np.where(h[day] > low[day], b - a, 1.0) * turnover[day]
    return first, n, mass, start


def distribution(d: pd.DataFrame):
    """逐日生成 (行号, 各格筹码, 格子边界)。筹码数组会被复用，调用方不要保留引用。"""
    f = d["hfq"].to_numpy(float)
    o, h, low, c = (d[k].to_numpy(float) * f for k in ("open", "high", "low", "close"))
    turn = np.clip(np.nan_to_num(d["turnover"].to_numpy(float)), 0, 0.999)
    # 格子边界取 STEP 的整数倍，这样只算最近一段时与全量计算落在相同的格子里
    lo, hi = int(np.floor(np.log(low.min()) / STEP)), int(np.ceil(np.log(h.max()) / STEP))
    edges = np.exp(np.arange(lo - 1, hi + 2) * STEP)
    first, n, mass, start = daily_mass(o, h, low, c, turn, edges)
    log_keep = np.concatenate([[0.0], np.cumsum(np.log1p(-turn))])
    x = np.zeros(len(edges) - 1)
    for t in range(len(o)):
        x *= 1 - turn[t]
        x[first[t]: first[t] + n[t]] += mass[start[t]: start[t + 1]]
        s = t - WINDOW
        if s >= 0:  # 移出窗口外那天剩下的筹码
            left = np.exp(log_keep[t + 1] - log_keep[s + 1])
            part = slice(first[s], first[s] + n[s])
            x[part] = np.maximum(x[part] - mass[start[s]: start[s + 1]] * left, 0)
        yield t, x, edges


def chips(d: pd.DataFrame, only_last: int | None = None) -> pd.DataFrame:
    """每日筹码指标。only_last 只输出最后若干行，用于增量更新。

    winner 获利比例；cost_dist 现价相对平均成本；conc90/conc70 集中度，越小越集中；
    trap10/trap30 套牢在现价上方 0–10%、10–30% 的比例；peak_dist 最大筹码峰相对现价；chip_cover 窗口内换手覆盖的比例。
    """
    n = len(d)
    out = np.full((n, len(COLUMNS)), np.nan)
    price = (d["close"] * d["hfq"]).to_numpy(float)
    skip = 0 if only_last is None else n - only_last
    q = np.array([0.05, 0.15, 0.5, 0.85, 0.95])
    for t, x, edges in distribution(d):
        if t < skip:
            continue
        cum = np.empty(len(edges))
        cum[0] = 0
        np.cumsum(x, out=cum[1:])
        whole = cum[-1]
        if whole <= 1e-6:
            continue
        cum /= whole
        p = price[t]
        w, w10, w30 = np.interp((p, p * 1.1, p * 1.3), edges, cum)
        c5, c15, c50, c85, c95 = np.interp(q, cum, edges)
        k = int(x.argmax())
        out[t] = (w, p / c50 - 1, (c95 - c5) / (c95 + c5), (c85 - c15) / (c85 + c15), w10 - w, w30 - w10,
                  (edges[k] + edges[k + 1]) / 2 / p - 1, min(whole, 1.0))
    return pd.DataFrame(out, columns=list(COLUMNS))
