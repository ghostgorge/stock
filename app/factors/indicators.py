"""技术指标的基本运算，口径与通达信公式一致。输入输出都是一维数组，不足窗口的位置为 NaN。"""

import numpy as np
import pandas as pd


def ref(x, n: int = 1):
    out = np.full(len(x), np.nan)
    if n < len(x):
        out[n:] = x[: len(x) - n]
    return out


def ma(x, n: int):
    return pd.Series(x).rolling(n).mean().to_numpy()


def total(x, n: int):
    return pd.Series(x).rolling(n).sum().to_numpy()


def std(x, n: int):
    return pd.Series(x).rolling(n).std().to_numpy()


def hhv(x, n: int):
    return pd.Series(x).rolling(n).max().to_numpy()


def llv(x, n: int):
    return pd.Series(x).rolling(n).min().to_numpy()


def ema(x, n: int):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def sma(x, n: int, m: int = 1):
    """通达信 SMA：Y = (X·M + Y'·(N−M)) / N。"""
    return pd.Series(x).ewm(alpha=m / n, adjust=False).mean().to_numpy()


def macd(c, fast: int = 12, slow: int = 26, signal: int = 9):
    dif = ema(c, fast) - ema(c, slow)
    dea = ema(dif, signal)
    return dif, dea, 2 * (dif - dea)


def rsi(c, n: int):
    d = c - ref(c)
    d[0] = 0
    with np.errstate(invalid="ignore", divide="ignore"):
        return sma(np.maximum(d, 0), n) / sma(np.abs(d), n) * 100


def kdj(h, low, c, n: int = 9):
    hi, lo = pd.Series(h).rolling(n, min_periods=1).max(), pd.Series(low).rolling(n, min_periods=1).min()
    with np.errstate(invalid="ignore", divide="ignore"):
        rsv = np.nan_to_num(((c - lo) / (hi - lo) * 100).to_numpy(), nan=50.0)
    k = sma(rsv, 3)
    d = sma(k, 3)
    return k, d, 3 * k - 2 * d


def true_range(h, low, c):
    p = ref(c)
    return np.fmax(np.fmax(h - low, np.abs(h - p)), np.abs(p - low))


def dmi(h, low, c, n: int = 14, m: int = 6):
    """返回 PDI、MDI、ADX。"""
    tr = total(true_range(h, low, c), n)
    up, down = h - ref(h), ref(low) - low
    with np.errstate(invalid="ignore", divide="ignore"):
        pdi = total(np.where((up > 0) & (up > down), up, 0.0), n) * 100 / tr
        mdi = total(np.where((down > 0) & (down > up), down, 0.0), n) * 100 / tr
        adx = ma(np.abs(mdi - pdi) / (mdi + pdi) * 100, m)
    return pdi, mdi, adx


def boll(c, n: int = 20, k: float = 2):
    mid, s = ma(c, n), std(c, n)
    return mid, mid + k * s, mid - k * s


def run_length(flag):
    """连续为真的天数，如连板数。"""
    flag = np.asarray(flag, bool)
    i = np.arange(len(flag))
    last_false = np.maximum.accumulate(np.where(~flag, i, -1))
    return np.where(flag, i - last_false, 0)


def since_cross(x):
    """距上次由负转正（正数）或由正转负（负数）的天数，当天穿越为 ±1。"""
    pos = np.asarray(x) > 0
    return np.where(pos, run_length(pos), -run_length(~pos))
