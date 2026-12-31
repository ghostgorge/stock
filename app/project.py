"""界面和命令行用的走势推演：准备“以往经验”，对一只股票或指数的每一天做推演，并和后来的真实走势对比。"""

from datetime import date

import numpy as np
import pandas as pd

from app import config
from app.backtest import forecast as F
from app.backtest.panel import load_panel
from app.data.db import Database
from app.factors.build import load
from app.strategy.gate import market

INDEX = {"sh000300": "沪深300", "sh000001": "上证指数", "sh000905": "中证500", "sh000852": "中证1000", "sz399001": "深证成指", "sz399006": "创业板指"}
STEP = 10
STALE = 100  # 经验库比行情旧这么多天就重建


def experience() -> F.Library:
    """全市场历史时刻，约 80 万个，存成文件。首次准备约 1 分钟，之后每季度更新一次。"""
    f = config.data_dir() / "experience.npz"
    days = market()["date"].to_numpy().astype("datetime64[D]")
    if f.exists():
        try:
            with np.load(f) as z:
                lib = F.Library(**{k: z[k] for k in z.files})
            if days[-1] - lib.end[-1] < np.timedelta64(STALE, "D"):
                return lib
        except (OSError, ValueError, TypeError, KeyError):
            pass  # 文件坏了就重建
    if len(days) < 300:
        raise RuntimeError("以往的行情太少，无法推演")
    pick = np.arange(F.LOOK, len(days) - F.AHEAD, STEP)
    parts = []
    for y in np.unique(days[pick].astype("datetime64[Y]")):  # 一年一年来，省内存
        mine = pick[days[pick].astype("datetime64[Y]") == y]
        a, b = max(0, mine[0] - 2 * F.LOOK), min(len(days) - 1, mine[-1] + F.AHEAD)
        p = load_panel(_date(days[a]), _date(days[b]), unseal=True)
        s = F.stocks(p)
        parts.append(F.collect(s, np.searchsorted(s.days, days[mine])))
    lib = F.assemble(parts, s.weights)
    tmp = f.with_name("experience.tmp.npz")
    np.savez(tmp, **{k: v for k, v in vars(lib).items()})
    tmp.replace(f)
    return lib


def _date(x) -> date:
    return pd.Timestamp(x).date()


def _index() -> tuple[pd.DataFrame, F.Source, F.Library]:
    with Database(schema=False) as db:
        d = db.df("SELECT code, date, open, high, low, close FROM index_daily WHERE date >= '2005-01-01' AND code <> 'bj899050'")
    s = F.indexes(d)
    return d, s, F.library(s, step=2)


def _stock(code: str, days: int) -> tuple[pd.DataFrame, F.Source]:
    cal = market()["date"].tail(days + 4 * F.LOOK)
    d = load(["open", "high", "low", "close", "hfq", *F.STOCK], cal.iloc[0].date(), codes=[code])
    if len(d) < F.LOOK + 10:
        raise ValueError("这只股票上市太短，无法推演")
    for c in ("open", "high", "low", "close"):
        d[c] = d[c] * d["hfq"]
    m = d.set_index("date").reindex(pd.DatetimeIndex(cal))
    log = F._log(m[["close"]].to_numpy(float))
    extra = {k: m[[k]].ffill().to_numpy("float32") for k in F.STOCK}
    return d, F.Source(cal.to_numpy().astype("datetime64[D]"), np.array([code]), m[["close"]].notna().to_numpy(), log, F.volatility(log), extra)


def project(code: str, days: int = 250, lib: F.Library | None = None) -> dict:
    """最近 days 个交易日，每天都只用当天以前的行情推演一次。价格按最近一天前复权。"""
    days = min(max(days, 60), 750)
    if code in INDEX:
        bars, s, lib = _index()
        bars, c = bars[bars["code"] == code], int(np.flatnonzero(s.codes == code)[0])
        k = 1.0
    else:
        bars, s = _stock(code, days)
        c, k = 0, 1 / float(bars["hfq"].iloc[-1])
        lib = lib or experience()
    ts = [t for t in range(max(F.LOOK, len(s.days) - days), len(s.days)) if s.ok[t, c] and np.isfinite(s.vol[t, c]) and np.isfinite(s.log[t - F.LOOK, c])]
    if not ts:
        raise ValueError("近期没有足够的行情，无法推演")
    out = [F.run(s, lib, t, np.array([c])) for t in ts]
    f = {k_: np.concatenate([x[k_] for x in out]) for k_ in ("mid", "low", "high", "mean", "up", "actual")}
    when = s.days[ts]
    b = bars.set_index("date").loc[pd.Timestamp(when[0]) - pd.Timedelta(days=180):]
    price = b["close"].reindex(pd.DatetimeIndex(when)).to_numpy(float) * k
    like = [[{"code": str(lib.code[j]), "day": str(lib.day[j]), "later": float(np.expm1(lib.path[j, -1] * s.vol[t, c]))} for j in x["pick"][0][:4]] for t, x in zip(ts, out)]
    x = s.features(np.array(ts), np.full(len(ts), c))[:, F.POINTS:]
    names = [*s.extra, "vol"]
    x[:, -1] = np.exp(x[:, -1]) * np.sqrt(244)
    return {"code": code, "bars": {"dates": [f"{d:%Y-%m-%d}" for d in b.index], **{n: (b[n].to_numpy(float) * k).round(3) for n in ("open", "high", "low", "close")}},
            "days": [str(d) for d in when], "price": price, **{n: (price[:, None] * (1 + f[n])).round(3) for n in ("mid", "low", "high")},
            "expect": f["mid"][:, -1], "up": f["up"][:, -1], "actual": f["actual"][:, -1], "like": like, "params": {n: x[:, i] for i, n in enumerate(names)},
            "accuracy": {str(h): F.accuracy(when, f, h) for h in (5, 10, 20)}, "library": len(lib.x)}
