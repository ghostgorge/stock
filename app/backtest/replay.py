"""模拟账户：从策略定稿后的第一个交易日起，按规则一天天买卖，把每一笔都记下来。

权重只用 2025 年及以前的数据算出，所以 2026 年起的每一天都是“当时没见过”的。
结果含真实价格，只存在本机的数据目录，不进仓库。
"""

import json
from datetime import date

import numpy as np
import pandas as pd

from app import config
from app.backtest.panel import load_panel, risk_flags
from app.backtest.portfolio import equal_weight
from app.factors.build import folder
from app.factors.risk import VETO
from app.strategy.gate import exposure, market
from app.strategy.score import Model, load_model
from app.strategy.train import table
from app.strategy.universe import AVOID
from app.strategy.validate import Data, cut, portfolio

START = date(2026, 1, 1)
WARMUP = date(2025, 1, 1)  # 判断上市天数和除权需要之前的行情
CASH = 100_000


def data(model: Model, start: date = START, path=None, say=print) -> Data:
    """把行情和得分按天对齐。全部得分都用随软件发布的权重。"""
    last = market(path)["date"].iloc[-1].date()
    p = load_panel(WARMUP, last, unseal=True, path=path)
    flags = risk_flags(p)
    veto = np.logical_or.reduce([flags[k] for k in VETO])
    p.universe = p.universe & ~np.logical_or.reduce([flags[k] for k in AVOID])
    rows = np.flatnonzero(p.days >= np.datetime64(start))
    keep = p.universe.copy()
    p.universe = keep & (p.days >= np.datetime64(start))[:, None]  # 只算要用的日子，快一倍
    t = table(p, say=lambda *_: None)
    p.universe = keep
    score = t.scores(np.array([model.weights[n] for n in t.names], "float32"), rows, p.shape)
    q, k = cut(p, f"{start}", f"{last}")
    hs300 = market(p.path).set_index("date")["hs300"].reindex(pd.DatetimeIndex(q.days)).ffill()
    return Data(q, score[k], p.groups()[k], exposure(q.days, p.path), hs300, veto[k])


def replay(model: Model | None = None, path=None, cash: float = CASH) -> dict:
    model = model or load_model()
    d = data(model, path=path)
    stats, runs = portfolio(d, model, cash=cash)
    first = runs[0]  # 照单全买的那一遍，逐笔展示用它
    fills = first.fills
    buys = fills[fills["side"] == "买"].set_index(["code", "day"])
    sells = fills[fills["side"] == "卖"].set_index(["code", "day"])
    index = pd.DatetimeIndex(d.p.days)
    trades = []
    for x in first.trades.itertuples():
        b, s = buys.loc[(x.code, x.buy_day)], sells.loc[(x.code, x.sell_day)]
        i, a, z = np.searchsorted(d.p.codes, x.code), *index.get_indexer([x.buy_day, x.sell_day])
        path_ = np.concatenate([d.p.close[a:z, i] / d.p.open[a, i] - 1, [x.ret]], dtype="float64")  # 持有期间每天收盘，加上卖出那一刻
        trades.append({"code": x.code, "buy": f"{x.buy_day:%Y-%m-%d}", "sell": f"{x.sell_day:%Y-%m-%d}", "days": x.days, "shares": b.shares, "buy_price": b.price,
                       "sell_price": s.price, "amount": b.shares * b.price, "pnl": x.pnl, "ret": x.ret, "best": np.nanmax(path_),
                       "worst": np.nanmin(path_), "reason": _why(d, model, x, i, z)})
    curves = pd.concat([r.equity for r in runs], axis=1)
    mean = curves.pct_change().mean(axis=1).fillna(0).add(1).cumprod()
    ew = equal_weight(d.p)
    held = first.invested.shift(1).fillna(0).to_numpy() * ew.pct_change().fillna(0).to_numpy()  # 仓位相同，但买的是全市场
    out = {"version": model.version, "cash": cash, "start": str(d.p.days[0]), "end": str(d.p.days[-1]), "stats": stats,
           "dates": [str(x) for x in d.p.days], "equity": (first.equity / cash).round(5).tolist(), "mean": mean.round(5).tolist(),
           "low": (curves.min(axis=1) / cash).round(5).tolist(), "high": (curves.max(axis=1) / cash).round(5).tolist(),
           "hs300": (d.hs300 / d.hs300.iloc[0]).round(5).tolist(), "ew": ew.round(5).tolist(), "timing": float(np.prod(1 + held) - 1), "invested": first.invested.round(4).tolist(),
           "limit": np.round(d.exposure, 4).tolist(), "trades": trades,
           "open": first.open.assign(buy_day=pd.to_datetime(first.open["buy_day"]).dt.strftime("%Y-%m-%d"), ret=first.open["value"] / first.open["cost"] - 1).to_dict("records")}
    return json.loads(json.dumps(out, default=lambda x: x.item()))


def _why(d: Data, model: Model, x, i: int, z: int) -> str:
    if x.reason != "信号":
        return {"到期": f"买入满 {model.hold} 个交易日"}.get(x.reason, x.reason)
    for t in range(z - 1, max(z - 30, 0), -1):  # 停牌或跌停会推迟卖出，往前找到触发的那天
        if d.veto[t, i]:
            return "触发一票否决"
        if d.pct[t, i] < model.exit_pct:
            return f"得分降到只超过 {d.pct[t, i]:.0%} 的股票"
    return "得分下降"


def file():
    return config.data_dir() / "replay.json"


def refresh(path=None) -> dict:
    """行情有更新时重算，否则直接读上次的结果。"""
    model, f = load_model(), file()
    last = str(market(path or folder())["date"].iloc[-1].date())
    if f.exists():
        old = json.loads(f.read_text(encoding="utf-8"))
        if (old["version"], old["end"]) == (model.version, last) and "timing" in old:
            return old
    out = replay(model, path)
    f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out
