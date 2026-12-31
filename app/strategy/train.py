"""用历史数据定权重，并逐年向前检验：每年只用此前的数据选因子、定权重。"""

import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date
from multiprocessing import get_context

import numpy as np
import pandas as pd

from app.backtest.panel import Panel
from app.factors.build import load
from app.strategy.score import NAMES, standardize

STEP = 5  # 训练时每 5 个交易日取一次截面
LABEL_HOLD = 20  # 训练目标：扣费后 20 个交易日的收益排名
SHRINK = 0.2  # 收缩强度，越大越接近“各因子各管各的”
YEARS = range(2019, 2026)  # 逐年向前检验的年份


@dataclass
class Table:
    """全部可选股票日的标准分，按日期排好。row、col 是在行情矩阵里的位置。"""

    z: np.ndarray  # [股票日, 因子] float16
    row: np.ndarray
    col: np.ndarray
    names: list[str]
    start: np.ndarray  # 每个交易日在表里的起点，长度为天数 + 1

    def day(self, t: int) -> slice:
        return slice(self.start[t], self.start[t + 1])

    def scores(self, weights: np.ndarray, rows: np.ndarray, shape) -> np.ndarray:
        """指定日期的得分矩阵，其余为 NaN。"""
        out = np.full(shape, np.nan, "float32")
        for t in rows:
            s = self.day(t)
            out[t, self.col[s]] = self.z[s].astype("float32") @ weights
        return out


def _year(args) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    a, b, days, codes, mask, path = args
    d = load([*NAMES, "industry", "total_mv"], a, b, path=path)
    r = pd.Index(days).get_indexer(d["date"].to_numpy().astype("datetime64[D]"))
    c = pd.Index(codes).get_indexer(d["code"])
    keep = (r >= 0) & (c >= 0)
    keep[keep] = mask[r[keep], c[keep]]
    d, r, c = d[keep], r[keep], c[keep]
    x = d[NAMES].to_numpy("float32", na_value=np.nan)
    ind = pd.factorize(d["industry"])[0]
    with np.errstate(invalid="ignore", divide="ignore"):
        size = np.log(d["total_mv"].to_numpy("float64", na_value=np.nan))
    out = np.empty(x.shape, "float16")
    for t in np.unique(r):  # 每次一天，绝不跨日
        i = np.flatnonzero(r == t)
        out[i] = standardize(x[i], NAMES, ind[i], size[i])
    return out, r, c


def table(p: Panel, workers: int = 3, say=print) -> Table:
    first, last = pd.Timestamp(p.days[0]).date(), pd.Timestamp(p.days[-1]).date()
    jobs, offset = [], []
    for y in range(first.year, last.year + 1):
        a, b = max(first, date(y, 1, 1)), min(last, date(y, 12, 31))
        i, j = np.searchsorted(p.days, [np.datetime64(a), np.datetime64(b) + np.timedelta64(1, "D")])
        jobs.append((a, b, p.days[i:j], p.codes, p.universe[i:j], p.path))
        offset.append(i)
    parts = []
    os.environ["OPENBLAS_NUM_THREADS"] = "1"  # 子进程各用一个线程，否则互相抢 CPU，慢好几倍
    with ProcessPoolExecutor(min(workers, os.cpu_count() or 1), mp_context=get_context("spawn")) as pool:
        for k, x in enumerate(pool.map(_year, jobs)):
            parts.append(x)
            say(f"    标准分 {jobs[k][0].year}")
    row = np.concatenate([x[1] + i for x, i in zip(parts, offset)])
    z = np.concatenate([x[0] for x in parts])
    col = np.concatenate([x[2] for x in parts])
    assert (np.diff(row) >= 0).all()
    return Table(z, row, col, list(NAMES), np.searchsorted(row, np.arange(p.shape[0] + 1)))


def daily_ic(t: Table, ret: np.ndarray, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """每个取样日、每个因子的秩相关，以及因子之间的平均相关。"""
    ic, corr = np.full((len(rows), len(t.names)), np.nan), np.zeros((len(t.names),) * 2)
    n = 0
    for k, d in enumerate(rows):
        s = t.day(d)
        y = ret[d, t.col[s]]
        ok = np.isfinite(y)
        if ok.sum() < 200:
            continue
        y = pd.Series(y[ok]).rank().to_numpy()
        z = t.z[s][ok].astype("float64")
        z -= z.mean(0)
        sd = z.std(0)
        with np.errstate(invalid="ignore", divide="ignore"):
            z = np.where(sd > 1e-6, z / sd, 0)
        ic[k] = z.T @ ((y - y.mean()) / y.std()) / len(y)
        corr += z.T @ z / len(y)
        n += 1
    return ic, corr / max(n, 1)


def fit(ic: np.ndarray, corr: np.ndarray, names: list[str], shrink: float = SHRINK) -> dict[str, float]:
    """由秩相关定权重，并扣除因子之间的重叠（岭回归）。相关的因子会自动分摊权重，绝对值合计为 1。"""
    seen = np.isfinite(ic).all(1)
    if not seen.any():
        raise RuntimeError("训练数据不足，无法定权重")
    mean = ic[seen].mean(0)
    w = np.linalg.solve(corr + shrink * np.eye(len(mean)), mean)
    return {n: round(float(x), 5) for n, x in zip(names, w / np.abs(w).sum())}


def train(t: Table, ret: np.ndarray, days: np.ndarray, before: np.datetime64, label_hold: int = LABEL_HOLD,
          shrink: float = SHRINK) -> tuple[dict[str, float], str]:
    """返回（权重, 训练区间）。只用 before 之前就已经有结局的样本。"""
    end = int(np.searchsorted(days, before)) - label_hold - 2  # 选中日 + 次日买入 + 持有期，都在 before 之前
    rows = np.arange(STEP - 1, end, STEP)
    ic, corr = daily_ic(t, ret, rows)
    return fit(ic, corr, t.names, shrink), f"{days[rows[0]]}~{days[rows[-1]]}"


def walk_forward(t: Table, ret: np.ndarray, p: Panel, years=YEARS, **kw) -> tuple[np.ndarray, dict[int, dict]]:
    """返回（得分矩阵, 每年的权重）。每年的得分只由此前的数据决定。"""
    out, weights = np.full(p.shape, np.nan, "float32"), {}
    year = p.days.astype("datetime64[Y]").astype(int) + 1970
    for y in years:
        weights[y], _ = train(t, ret, p.days, np.datetime64(f"{y}-01-01"), **kw)
        rows = np.flatnonzero(year == y)
        w = np.array([weights[y][n] for n in t.names], "float32")
        out[rows] = t.scores(w, rows, p.shape)[rows]
    return out, weights
