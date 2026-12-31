"""走势推演：站在某一天，只看当天以前的行情，找历史上最像的时刻，看它们后来怎么走，得出预期走势和可能范围。

每个时刻用两类特征描述：近 60 日走势的形状（除以自身波动率，便于不同股票比较），以及量能、换手、筹码、在一年高低点之间的位置和波动率。
“后来”必须在推演日之前就已经走完，绝不使用推演日之后的数据。方法怎么选的、准不准见 docs/走势推演.md。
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
BASE = 900  # 标准化只用最早 900 天的数据，之后固定不变，免得用到推演日以后的信息
BACK = np.linspace(LOOK, LOOK / POINTS, POINTS).round().astype(int)


@dataclass
class Source:
    """推演要用的矩阵，行是交易日，列是股票或指数。"""

    days: np.ndarray
    codes: np.ndarray
    ok: np.ndarray  # 可以放进“以往经验”的格子
    log: np.ndarray  # 对数收盘价（后复权）
    vol: np.ndarray  # 近 60 日的日波动率
    extra: dict[str, np.ndarray]

    @property
    def weights(self) -> np.ndarray:
        """形状和其他参数各占一半分量，与各有几个特征无关。"""
        return np.concatenate([np.full(k, 1 / np.sqrt(k)) for k in (POINTS, len(self.extra) + 1)]).astype("float32")

    def usable(self, t: int) -> np.ndarray:
        return np.flatnonzero(self.ok[t] & np.isfinite(self.vol[t]) & np.isfinite(self.log[t - LOOK]))

    def features(self, r: np.ndarray, c: np.ndarray) -> np.ndarray:
        now, vol = self.log[r, c], self.vol[r, c]
        shape = [(self.log[r - b, c] - now) / (vol * np.sqrt(LOOK)) for b in BACK]
        return np.stack([*shape, *(v[r, c] for v in self.extra.values()), np.log(vol)], 1).astype("float32")

    def future(self, r: np.ndarray, c: np.ndarray) -> np.ndarray:
        """之后每天的累计涨幅（对数）÷ 当时的日波动率。没走完的为 NaN。"""
        out = np.full((len(r), AHEAD), np.nan, "float32")
        for k in range(1, AHEAD + 1):
            i = r + k < len(self.days)
            out[i, k - 1] = (self.log[r[i] + k, c[i]] - self.log[r[i], c[i]]) / self.vol[r[i], c[i]]
        return out


def volatility(log: np.ndarray) -> np.ndarray:
    """近 60 日日波动率。至少要有 54 天的涨跌。"""
    r = np.diff(log, axis=0, prepend=np.nan)
    n = np.isfinite(r)
    z = np.where(n, r, 0)
    c, s, q = (np.cumsum(v, 0, dtype="float64") for v in (n, z, z * z))
    c, s, q = (v - np.concatenate([np.zeros((LOOK, v.shape[1])), v[:-LOOK]]) for v in (c, s, q))
    with np.errstate(invalid="ignore", divide="ignore"):
        v = np.sqrt(np.maximum(q / c - (s / c) ** 2, 0))
    return np.where(c >= LOOK * 0.9, np.maximum(v, 0.004), np.nan).astype("float32")


def _log(close: np.ndarray) -> np.ndarray:
    with np.errstate(invalid="ignore", divide="ignore"):  # 停牌期间沿用停牌前的价格
        return np.log(pd.DataFrame(close).ffill(limit=LOOK).to_numpy("float32"))


def stocks(p: Panel) -> Source:
    log = _log(p.close)
    return Source(p.days, p.codes, p.universe & np.isfinite(p.close), log, volatility(log), p.factors(STOCK))


def indexes(d: pd.DataFrame) -> Source:
    """d：code, date, close。"""
    m = d.pivot(index="date", columns="code", values="close").sort_index()
    log = _log(m.to_numpy(float))
    return Source(m.index.to_numpy().astype("datetime64[D]"), m.columns.to_numpy(), m.notna().to_numpy(), log, volatility(log), {})


@dataclass
class Library:
    """以往的经验：每一行是历史上的一个时刻和它后来的走势。"""

    x: np.ndarray  # [时刻, 特征] 已标准化并乘好分量
    path: np.ndarray  # [时刻, AHEAD]
    day: np.ndarray  # datetime64，从小到大
    end: np.ndarray  # 后来的 AHEAD 天走完的那一天
    code: np.ndarray
    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray

    def known(self, day) -> int:
        """站在 day 收盘后，前多少个时刻的“后来”已经走完。"""
        return int(np.searchsorted(self.end, np.datetime64(day, "D"), side="right"))

    def query(self, x: np.ndarray) -> np.ndarray:
        x = np.where(np.isfinite(x), x, self.center)
        return (np.clip((x - self.center) / self.scale, -4, 4) * self.weights).astype("float32")


def collect(s: Source, rows) -> tuple:
    """取出指定日期全部可用的时刻：（特征, 后来的走势, 日期, 走完的日期, 代码）。"""
    r = [np.full(len(c), t) for t in rows if len(c := s.usable(t))]
    if not r:
        return ()
    c = np.concatenate([s.usable(x[0]) for x in r])
    r = np.concatenate(r)
    x, y = s.features(r, c), s.future(r, c)
    ok = np.isfinite(y).all(1) & np.isfinite(x).all(1)
    r, c = r[ok], c[ok]
    return x[ok], y[ok], s.days[r], s.days[r + AHEAD], s.codes[c]


def assemble(parts: list[tuple], weights: np.ndarray) -> Library:
    x, y, day, end, code = (np.concatenate(v) for v in zip(*(p for p in parts if p)))
    early = day < day[0] + np.timedelta64(BASE, "D")
    out = Library(x, y, day, end, code, np.median(x[early], 0), x[early].std(0) + 1e-6, weights)
    out.x = out.query(x)
    return out


def library(s: Source, step: int = 10) -> Library:
    """每 step 个交易日取一次。"""
    return assemble([collect(s, range(LOOK, len(s.days) - AHEAD, step))], s.weights)


def nearest(lib: Library, q: np.ndarray, day, k: int = NEAREST) -> np.ndarray:
    """q：[查询, 特征]，都站在同一天。返回 [查询, k] 的时刻序号，按相似程度排。"""
    n = lib.known(day)
    if n < k * 8:
        raise ValueError("以往的行情太少，无法推演")
    x = lib.x[:n]
    d = np.einsum("ij,ij->i", x, x)[None] - 2 * (q @ x.T)
    m = k * 8 - 1
    out = np.empty((len(q), k), "int64")
    for i, e in enumerate(d):
        c = np.argpartition(e, m)[:m + 1]
        c = c[np.argsort(e[c], kind="stable")]
        same = pd.Series(lib.day[c]).groupby(lib.day[c]).cumcount().to_numpy()
        out[i] = np.concatenate([c[same < PER_DAY], c[same >= PER_DAY]])[:k]
    return out


def forecast(lib: Library, pick: np.ndarray, vol: np.ndarray) -> dict[str, np.ndarray]:
    """由相似时刻得出预期：中位数为预期走势，十分位为范围。返回累计涨幅（小数），[查询, AHEAD]。"""
    y = lib.path[pick] * vol[:, None, None]
    lo, mid, hi = np.quantile(y, [LOW, 0.5, HIGH], axis=1)
    return {"mid": np.expm1(mid), "low": np.expm1(lo), "high": np.expm1(hi), "up": (y > 0).mean(1), "mean": np.expm1(y).mean(1)}


def run(s: Source, lib: Library, t: int, cols: np.ndarray) -> dict[str, np.ndarray]:
    """站在第 t 天推演若干只，附上真实走势（没走完的为 NaN）。"""
    r = np.full(len(cols), t)
    vol = s.vol[r, cols]
    pick = nearest(lib, lib.query(s.features(r, cols)), s.days[t])
    return forecast(lib, pick, vol) | {"actual": np.expm1(s.future(r, cols) * vol[:, None]), "pick": pick}


def accuracy(day: np.ndarray, f: dict[str, np.ndarray], h: int) -> dict:
    """推演 h 个交易日后的准确程度。day 用来按天分组，同一天的股票同涨同跌，不能当成互相独立。"""
    a, mid, mean = f["actual"][:, h - 1], f["mid"][:, h - 1], f["mean"][:, h - 1]
    ok = np.isfinite(a)
    d = pd.DataFrame({"day": day, "a": a, "mid": mid, "mean": mean, "in": (a >= f["low"][:, h - 1]) & (a <= f["high"][:, h - 1])})[ok]
    out = {"n": len(d), "days": int(d["day"].nunique()), "error": float((d["a"] - d["mid"]).abs().mean()), "still": float(d["a"].abs().mean()),
           "direction": float(((d["mid"] > 0) == (d["a"] > 0)).mean()), "rise": float((d["a"] > 0).mean()), "cover": float(d["in"].mean()),
           "expect": float(d["mean"].mean()), "actual": float(d["a"].mean()), "corr": float(d["a"].corr(d["mean"]))}
    ic = d.groupby("day")[["a", "mean"]].apply(lambda x: x["a"].corr(x["mean"], method="spearman") if len(x) > 20 else np.nan).dropna()
    if len(ic) > 2:
        gap = max(1, round(h / np.median(np.diff(np.sort(ic.index.to_numpy())).astype("timedelta64[D]").astype(int) / 1.45)))
        out |= {"ic": float(ic.mean()), "ic_t": float(ic.mean() / ic.std() * np.sqrt(len(ic) / gap))}  # 持有期重叠时按不重叠的段数折算
    return out
