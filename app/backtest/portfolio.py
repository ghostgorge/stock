"""组合回测：有本金、手数、仓位和现金限制的逐日模拟。"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.backtest.costs import Costs
from app.backtest.outcomes import Rule
from app.backtest.panel import Panel


@dataclass(frozen=True)
class Plan:
    cash: float = 100_000
    slots: int = 5  # 最多同时持有几只，每只的目标仓位 = 总资产 ÷ slots
    rule: Rule = field(default_factory=Rule)
    costs: Costs = field(default_factory=Costs)
    per_group: int | None = None  # 同一行业最多同时持有几只


@dataclass
class Result:
    equity: pd.Series  # 每日收盘后的总资产
    invested: pd.Series  # 每日仓位比例
    trades: pd.DataFrame  # code, buy_day, sell_day, days, ret, pnl, reason
    fills: pd.DataFrame  # 每一笔成交：day, code, side, shares, price, fee
    open: pd.DataFrame  # 最后一天还持有的：code, buy_day, days, shares, price, value, cost

    def metrics(self, benchmark: pd.Series | None = None) -> dict:
        return {**curve_metrics(self.equity, benchmark), "invested": float(self.invested.mean()),
                "trades": len(self.trades), "win": float((self.trades["ret"] > 0).mean()) if len(self.trades) else np.nan}


def curve_metrics(equity: pd.Series, benchmark: pd.Series | None = None) -> dict:
    r = equity.pct_change().dropna()
    years = len(r) / 244
    annual = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    out = {"annual": float(annual), "max_drawdown": float((equity / equity.cummax() - 1).min()),
           "volatility": float(r.std() * 244**0.5),
           "sharpe": float(r.mean() / r.std() * 244**0.5) if r.std() > 0 else np.nan}
    if benchmark is not None:
        b = curve_metrics(benchmark.reindex(equity.index).ffill())
        out |= {"bench_annual": b["annual"], "excess": out["annual"] - b["annual"],
                "bench_drawdown": b["max_drawdown"]}
    return out


def equal_weight(p: Panel) -> pd.Series:
    """可选股票的等权净值，每日再平衡，不计费用。"""
    c = pd.DataFrame(p.close).ffill().to_numpy()
    with np.errstate(invalid="ignore"):
        r = c[1:] / c[:-1] - 1
    held = p.universe[:-1] & np.isfinite(r)
    n = held.sum(1)
    day = np.where(n > 0, np.nansum(np.where(held, r, 0), 1) / np.maximum(n, 1), 0)
    return pd.Series(np.concatenate([[1.0], np.cumprod(1 + day)]), index=pd.DatetimeIndex(p.days))


def lot(code: str, shares: float) -> int:
    """向下取到可申报的股数：科创板 200 股起、1 股递增，其余 100 股一手。"""
    n = max(0, int(shares + 1e-6))
    if code[2:5] in ("688", "689"):
        return n if n >= 200 else 0
    return n // 100 * 100


@dataclass
class _Position:
    i: int
    shares: float
    entry: int  # 买入日的行号
    cost: float  # 含费用的总成本
    level: float  # 买入价（后复权，含滑点），止损止盈以它为准
    hfq: float  # 上次见到的复权因子
    price: float  # 最近收盘价（真实价格）
    pending: str = ""
    group: int = -1
    gain: float = -np.inf  # 最近收盘的涨幅（后复权）和持有期间的最高值
    peak: float = -np.inf


def simulate(p: Panel, score: np.ndarray, plan: Plan | None = None, exit_signal: np.ndarray | None = None,
             exposure: np.ndarray | None = None, groups: np.ndarray | None = None, pct: np.ndarray | None = None) -> Result:
    """score[d, i]：d 日收盘后的得分，NaN 表示不选；空出的仓位在次日开盘按得分从高到低买入。

    exposure[d]：d 日收盘后决定的总仓位上限（0–1），只限制新开仓。
    pct[d, i]：d 日的得分分位，rule.leave 用到。
    groups[d, i]：行业编号，配合 plan.per_group 限制行业集中度。
    除权按“红利再投入”处理：持股数随复权因子增加，不扣红利税。
    卖出先于买入，开盘卖出的钱当天可以再买；盘中止损的钱次日才用。
    """
    plan = plan or Plan()
    rule, costs = plan.rule, plan.costs
    T, _ = p.shape
    stamp = costs.stamp_rate(p.days)
    cash, held, trades, fills = float(plan.cash), {}, [], []
    equity, invested = np.empty(T), np.zeros(T)
    last_seen = p.shape[0] - 1 - np.isfinite(p.close)[::-1].argmax(0)

    def sell(q: _Position, d: int, price: float, reason: str) -> None:
        nonlocal cash
        px = price * (1 - costs.slippage)
        amount = q.shares * px
        fee = costs.fee(amount, stamp[d]) if amount > 0 else 0.0
        cash += amount - fee
        trades.append((p.codes[q.i], p.days[q.entry], p.days[d], d - q.entry, (amount - fee) / q.cost - 1,
                       amount - fee - q.cost, reason))
        fills.append((p.days[d], p.codes[q.i], "卖", q.shares, px, fee))
        del held[q.i]

    for d in range(T):
        for q in list(held.values()):  # 除权
            h = p.hfq[d, q.i]
            if np.isfinite(h) and h != q.hfq:
                q.shares *= h / q.hfq
                q.hfq = float(h)
        for q in list(held.values()):  # 开盘卖出
            k = d - q.entry
            if not q.pending and k >= rule.hold:
                q.pending = "到期"
            if not q.pending and exit_signal is not None and k and exit_signal[d - 1, q.i]:
                q.pending = "信号"
            if not q.pending and rule.leave and k and rule.leave(k, q.gain, q.peak, np.nan if pct is None else pct[d - 1, q.i]):
                q.pending = "持有规则"
            if q.pending and p.can_sell[d, q.i]:
                sell(q, d, p.open[d, q.i] / q.hfq, q.pending)
            elif p.delisted[q.i] and d > last_seen[q.i]:
                sell(q, d, 0.0 if p.worthless[q.i] else q.price, "退市")
        # 开盘买入
        if d and len(held) < plan.slots and np.isfinite(score[d - 1]).any():
            total = equity[d - 1]
            room = total * (1.0 if exposure is None else float(exposure[d - 1])) \
                - sum(q.shares * q.price for q in held.values())
            order = np.argsort(-score[d - 1], kind="stable")
            for i in order[: int(np.isfinite(score[d - 1]).sum())]:
                if len(held) >= plan.slots:
                    break
                if i in held or not p.can_buy[d, i]:
                    continue
                g = -1 if groups is None else groups[d - 1, i]
                if plan.per_group and sum(q.group == g for q in held.values()) >= plan.per_group:
                    continue
                h = float(p.hfq[d, i])
                px = float(p.open[d, i]) / h * (1 + costs.slippage)
                budget = min(total / plan.slots, cash, room)
                if budget < total / plan.slots / 2:  # 剩余额度太小就不开仓，免得只能挑低价股凑数
                    break
                n = lot(p.codes[i], budget / px)
                while n and n * px + costs.fee(n * px) > cash + 1e-6:
                    n = lot(p.codes[i], n - (1 if p.codes[i][2:5] in ("688", "689") else 100))
                if not n:
                    continue
                fee = costs.fee(n * px)
                cash -= n * px + fee
                room -= n * px
                held[i] = _Position(int(i), n, d, n * px + fee, float(p.open[d, i]) * (1 + costs.slippage), h, px,
                                    group=int(g))
                fills.append((p.days[d], p.codes[i], "买", n, px, fee))
        # 盘中止损止盈，当天买入的不能卖
        if rule.stop is not None or rule.take is not None:
            for q in list(held.values()):
                if d == q.entry or q.pending or not np.isfinite(p.low[d, q.i]):
                    continue
                o, ok = p.open[d, q.i], p.can_sell[d, q.i]
                if rule.stop is not None and p.low[d, q.i] <= q.level * (1 - rule.stop):
                    if ok:
                        sell(q, d, min(o, q.level * (1 - rule.stop)) / q.hfq, "止损")
                    else:
                        q.pending = "止损"
                elif rule.take is not None and ok and p.high[d, q.i] >= q.level * (1 + rule.take):
                    sell(q, d, max(o, q.level * (1 + rule.take)) / q.hfq, "止盈")
        value = 0.0
        for q in held.values():
            if np.isfinite(p.close[d, q.i]):
                q.price = float(p.close[d, q.i]) / q.hfq
                q.gain = float(p.close[d, q.i]) / q.level - 1
                q.peak = max(q.peak, q.gain)
            value += q.shares * q.price
        equity[d] = cash + value
        invested[d] = value / equity[d] if equity[d] > 0 else 0
    idx = pd.DatetimeIndex(p.days)
    return Result(pd.Series(equity, idx), pd.Series(invested, idx),
                  pd.DataFrame(trades, columns=["code", "buy_day", "sell_day", "days", "ret", "pnl", "reason"]),
                  pd.DataFrame(fills, columns=["day", "code", "side", "shares", "price", "fee"]),
                  pd.DataFrame([(p.codes[q.i], p.days[q.entry], T - 1 - q.entry, q.shares, q.price, q.shares * q.price, q.cost)
                                for q in held.values()], columns=["code", "buy_day", "days", "shares", "price", "value", "cost"]))
