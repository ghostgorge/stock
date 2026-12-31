"""逐笔结果：假如在某天收盘后选中某只股票，次日开盘买入，按规则卖出，扣费后赚多少。

一次算出全部股票日的结果，任何选股信号只要查表就能评价，并能与同一天随便买的平均结果比较。
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.backtest.costs import Costs
from app.backtest.panel import Panel


@dataclass(frozen=True)
class Leave:
    """看持有情况决定的卖出条件，收盘后判断、次日开盘卖。几条之间是“或”，None 表示不用。"""

    days: int = 0  # 持有满几个交易日以后，loss 和 rank 才起作用
    loss: float | None = None  # 收盘亏损超过这么多就卖。0 表示只要亏着就卖
    rank: float | None = None  # 亏着、且得分分位低于它就卖，比平时更严
    trail: float | None = None  # 从持有期间最高收盘价回落这么多就卖

    def __call__(self, k, gain, peak, pct):
        """k：已持有几个交易日（买入当天为 1）；gain、peak：现在和期间最高的收盘涨幅；pct：得分分位，没有排名为 NaN。"""
        out = np.zeros(np.shape(gain), bool)
        if k >= self.days:
            if self.loss is not None:
                out = out | (gain < -self.loss)
            if self.rank is not None:
                out = out | ((gain < 0) & (pct < self.rank))
        if self.trail is not None:
            out = out | ((1 + gain) <= (1 + peak) * (1 - self.trail))
        return out


@dataclass(frozen=True)
class Rule:
    """卖出规则。hold：最多持有几个交易日，到期次日开盘卖。stop、take：止损、止盈幅度（小数）。"""

    hold: int = 20
    stop: float | None = None
    take: float | None = None
    leave: Leave | None = None


@dataclass
class Outcomes:
    ret: np.ndarray  # [选中日, 股票] 扣费后收益，买不进或看不到结局的为 NaN
    held: np.ndarray  # 实际持有的交易日数
    rule: Rule


DEFAULT_COSTS = Costs()


def outcomes(p: Panel, rule: Rule, costs: Costs = DEFAULT_COSTS, exit_signal: np.ndarray | None = None,
             settled: bool = False, pct: np.ndarray | None = None) -> Outcomes:
    """exit_signal[d, i] 为真表示 d 日收盘后决定卖出，次日开盘执行。

    pct[d, i]：d 日的得分分位，rule.leave 用到。当天买入的不能当天卖（T+1）。全天封死跌停或停牌卖不出，顺延到能卖的第一个开盘。
    settled=False：最后 hold 天买入的一律不计，避免只统计到提前卖出的；回测用。
    settled=True：只要已经卖出就给结果，没卖出的为 NaN；跟踪账本用。
    止损、止盈同一天都碰到时按止损算。开盘就越过止损价的，按开盘价成交。
    """
    T, N = p.shape
    stamp = costs.stamp_rate(p.days)
    ret, held = np.full((T, N), np.nan, "float32"), np.zeros((T, N), "int16")
    # 按买入日排列：第 e 行是第 e 天开盘买入。最后 hold 天买入的看不到完整结局，不计入
    last_entry = T - 1 if settled else T - rule.hold
    if last_entry <= 1:
        return Outcomes(ret, held, rule)
    entry = p.open[:last_entry].astype("float64")
    alive = p.can_buy[:last_entry].copy()
    price = np.full(entry.shape, np.nan)
    days_held = np.zeros(entry.shape, "int16")
    pending = np.zeros(entry.shape, bool)  # 已决定卖出，等能成交
    buy = 1 + costs.slippage
    if rule.leave:
        close, peak = _filled(p.close), np.full(entry.shape, -np.inf)
    for k in range(1, rule.hold + 1):
        rows = min(last_entry, T - k)
        if rows <= 0 or not alive.any():
            break
        d = slice(k, k + rows)
        a, e, pend = alive[:rows], entry[:rows], pending[:rows]
        sell, o = p.can_sell[d], p.open[d]
        if k >= rule.hold:
            pend |= a
        if exit_signal is not None:
            pend |= a & exit_signal[k - 1: k - 1 + rows]
        if rule.leave:
            with np.errstate(invalid="ignore", divide="ignore"):
                gain = close[k - 1: k - 1 + rows] / (e * buy) - 1
                peak[:rows] = np.fmax(peak[:rows], gain)
                pend |= a & rule.leave(k, gain, peak[:rows], np.nan if pct is None else pct[k - 1: k - 1 + rows])
        out = a & pend & sell
        px = np.where(out, o, np.nan)
        rest = a & ~pend
        if rule.stop is not None:
            level = e * buy * (1 - rule.stop)
            hit = rest & (p.low[d] <= level)
            fill = hit & sell
            px = np.where(fill, np.minimum(o, level), px)
            out |= fill
            pend |= hit & ~sell
            rest &= ~hit
        if rule.take is not None:
            level = e * buy * (1 + rule.take)
            hit = rest & (p.high[d] >= level) & sell
            px = np.where(hit, np.maximum(o, level), px)
            out |= hit
        net = 1 - costs.commission - costs.transfer - stamp[d]
        price[:rows] = np.where(out, px * (1 - costs.slippage) * net[:, None], price[:rows])
        days_held[:rows][out] = k
        a &= ~out
    if settled:
        alive[max(0, T - rule.hold):] = False  # 还没到期也没卖出
    late = np.argwhere(alive)  # 到期那天卖不出的，找之后第一个能卖的开盘
    if len(late):
        e, i = late.T
        after = np.minimum(e + rule.hold + 1, T)
        d = _next_sell(p.can_sell)[after, i]
        got = d < T
        e, i, d = e[got], i[got], d[got]
        price[e, i] = p.open[d, i] * (1 - costs.slippage) * (1 - costs.commission - costs.transfer - stamp[d])
        days_held[e, i] = d - e
        alive[e, i] = False
    if settled:
        alive &= p.delisted
    if alive.any():  # 到数据末尾仍没卖掉：长期停牌的按最后收盘价，退市的可能归零
        final = _last_close(p) * (1 - costs.slippage) * (1 - costs.commission - costs.transfer - stamp[-1])
        final = np.where(p.worthless, 0.0, final)
        price = np.where(alive, final, price)
        days_held[alive] = (T - np.arange(last_entry))[:, None].repeat(N, 1)[alive]
    r = price / (entry * buy * (1 + costs.commission + costs.transfer)) - 1
    ret[: last_entry - 1] = r[1:]
    held[: last_entry - 1] = days_held[1:]
    return Outcomes(ret, held, rule)


def _filled(close: np.ndarray) -> np.ndarray:
    """停牌期间沿用停牌前的收盘价。"""
    return pd.DataFrame(close).ffill().to_numpy()


def _next_sell(can_sell: np.ndarray) -> np.ndarray:
    """[d, i]：第 d 天起（含）第一个能卖的行号，没有则为总天数。"""
    T, N = can_sell.shape
    out = np.full((T + 1, N), T, "int32")
    for d in range(T - 1, -1, -1):
        out[d] = np.where(can_sell[d], d, out[d + 1])
    return out


def _last_close(p: Panel) -> np.ndarray:
    seen = np.isfinite(p.close)
    i = p.shape[0] - 1 - seen[::-1].argmax(0)
    return p.close[i, np.arange(p.shape[1])].astype("float64")
