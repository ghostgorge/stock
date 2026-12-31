"""走势推演：站在某一天，只看当天以前的行情，找历史上最像的时刻，看它们后来怎么走，得出预期走势和可能范围。

每个时刻用两类特征描述：近 60 日走势的形状（除以自身波动率，便于不同股票比较），以及量能、换手、筹码、在一年高低点之间的位置和波动率。
“后来”必须在推演日之前就已经走完，绝不使用推演日之后的数据。
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.backtest.panel import Panel

LOOK, AHEAD = 60, 20  # 看多久的走势，往后推演多久
POINTS = 12  # 走势形状取几个点
NEAREST, PER_DAY = 200, 3  # 取多少个相似时刻；同一天最多几个，避免全挤在同一波行情里
LOW, HIGH = 0.1, 0.9  # 范围包含八成的历史结果
STOCK = ["vol5_60", "turnover20", "winner", "cost_dist", "high250", "low250"]


@dataclass
class Library:
    x: np.ndarray  # [时刻, 特征] float32，已标准化并乘好权重
    path: np.ndarray  # [时刻, AHEAD] 之后每天的累计对数涨幅 ÷ 当时的日波动率
    day: np.ndarray  # 时刻在交易日历里的序号，从小到大
    code: np.ndarray
    scale: np.ndarray  # 每个特征的标准化除数
    center: np.ndarray

    def known(self, day: int) -> int:
        """站在 day 收盘后，前多少个时刻的“后来”已经走完。"""
        return int(np.searchsorted(self.day, day - AHEAD, side="right"))


def shapes(log: np.ndarray, rows: np.ndarray, cols: np.ndarray, vol: np.ndarray) -> np.ndarray:
    """近 LOOK 日走势相对今天的位置，以波动率为单位。log 为对数收盘价矩阵。"""
    back = np.linspace(LOOK, LOOK / POINTS, POINTS).round().astype(int)
    now = log[rows, cols]
    return np.stack([(log[rows - b, cols] - now) / (vol * np.sqrt(LOOK)) for b in back], 1).astype("float32")


def volatility(log: np.ndarray) -> np.ndarray:
    """近 60 日日波动率，停牌期间记为没有变动。"""
    r = np.diff(log, axis=0, prepend=np.nan)
    n = np.isfinite(r)
    z = np.where(n, r, 0)
    c, s, q = (np.cumsum(v, 0, dtype="float64") for v in (n, z, z * z))
    c, s, q = (v - np.concatenate([np.zeros((LOOK, v.shape[1])), v[:-LOOK]]) for v in (c, s, q))
    with np.errstate(invalid="ignore", divide="ignore"):
        v = np.sqrt(np.maximum(q / c - (s / c) ** 2, 0))
    return np.where(c >= LOOK * 0.9, np.maximum(v, 0.004), np.nan).astype("float32")


@dataclass
class Source:
    """推演要用的全部矩阵。"""

    p: Panel
    log: np.ndarray
    vol: np.ndarray
    extra: dict[str, np.ndarray]

    def features(self, r: np.ndarray, c: np.ndarray) -> np.ndarray:
        a = shapes(self.log, r, c, self.vol[r, c])
        b = np.stack([self.extra[k][r, c] for k in STOCK], 1)
        v = np.log(self.vol[r, c])[:, None]
        return np.concatenate([a, b, v], 1).astype("float32")

    def future(self, r: np.ndarray, c: np.ndarray) -> np.ndarray:
        now = self.log[r, c]
        return np.stack([(self.log[r + k, c] - now) / self.vol[r, c] for k in range(1, AHEAD + 1)], 1).astype("float32")


def source(p: Panel) -> Source:
    close = pd.DataFrame(p.close).ffill(limit=LOOK).to_numpy("float32")
    with np.errstate(invalid="ignore", divide="ignore"):
        log = np.log(close)
    return Source(p, log, volatility(log), p.factors(STOCK))


# 两类特征分量相同，与各类有几个特征无关
WEIGHTS = np.concatenate([np.full(k, 1 / np.sqrt(k)) for k in (POINTS, len(STOCK) + 1)]).astype("float32")


def library(s: Source, step: int = 10) -> Library:
    """每 step 个交易日取一次全市场，作为“以往的经验”。"""
    T = s.p.shape[0]
    rows, cols = [], []
    for t in range(LOOK, T - AHEAD, step):
        c = np.flatnonzero(s.p.universe[t] & np.isfinite(s.p.close[t]) & np.isfinite(s.vol[t]) & np.isfinite(s.log[t - LOOK]))
        rows.append(np.full(len(c), t))
        cols.append(c)
    r, c = np.concatenate(rows), np.concatenate(cols)
    x, y = s.features(r, c), s.future(r, c)
    ok = np.isfinite(y).all(1) & np.isfinite(x).all(1)
    r, c, x, y = r[ok], c[ok], x[ok], y[ok]
    center, scale = np.median(x, 0), x.std(0) + 1e-6
    x = np.clip((x - center) / scale, -4, 4) * WEIGHTS
    return Library(x.astype("float32"), y, r, s.p.codes[c], scale, center)


def nearest(lib: Library, q: np.ndarray, day: int, k: int = NEAREST) -> np.ndarray:
    """q：[查询, 特征]，都站在同一天。返回 [查询, k] 的时刻序号，按相似程度排。"""
    n = lib.known(day)
    if n < 5000:
        raise ValueError("以往的行情太少，无法推演")
    x = lib.x[:n]
    d = np.einsum("ij,ij->i", x, x)[None] - 2 * (q @ x.T)
    m = min(k * 8, n - 1)
    out = np.empty((len(q), k), "int64")
    for i, e in enumerate(d):
        c = np.argpartition(e, m)[:m]
        c = c[np.argsort(e[c], kind="stable")]
        same = pd.Series(lib.day[c]).groupby(lib.day[c]).cumcount().to_numpy()
        good = c[same < PER_DAY]
        out[i] = np.concatenate([good, c[same >= PER_DAY]])[:k]
    return out


def prepare_query(lib: Library, x: np.ndarray) -> np.ndarray:
    x = np.where(np.isfinite(x), x, lib.center)
    return (np.clip((x - lib.center) / lib.scale, -4, 4) * WEIGHTS).astype("float32")


def forecast(lib: Library, pick: np.ndarray, vol: np.ndarray) -> dict[str, np.ndarray]:
    """由相似时刻得出预期：中位数为预期走势，十分位为范围。返回累计涨幅（小数），[查询, AHEAD]。"""
    y = lib.path[pick] * vol[:, None, None]
    lo, mid, hi = np.quantile(y, [LOW, 0.5, HIGH], axis=1)
    return {"mid": np.expm1(mid), "low": np.expm1(lo), "high": np.expm1(hi), "up": (y > 0).mean(1), "mean": np.expm1(y).mean(1)}
