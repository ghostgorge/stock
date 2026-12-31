"""用独立的开源回测引擎 AKQuant 核对我们的撮合、涨跌停、停牌、T+1 和费用。

先安装：.venv\\Scripts\\python -m pip install akquant
运行：  .venv\\Scripts\\python tools\\akquant_check.py [股票数，默认 40]

策略：收盘价上穿 20 日均线，次日开盘买；下穿则次日开盘卖。每只股票单独跑，本金 1 亿，每次用一半
（AKQuant 下单时按前一天收盘价检查资金，满仓会因低开被拒单，与撮合无关）。
行情用后复权价，两边的涨跌停价来自同一份规则。逐笔比较成交日、方向、股数、价格、费用。

三处规则取舍不同，核对时让 AKQuant 按我们的做法来：
1. 开盘涨停买不进的委托，我们当天作废；它会一直挂着，隔天再买。
2. 开盘跌停但盘中打开的，我们按跌停价卖出；它当天拒单。
3. 加上滑点后略微越过涨跌停价的，我们仍按这个更差的价格成交；它拒单。

另有一处没有对齐：停牌期间它不接受报单，所以复牌后晚一天才卖出；我们在复牌当天开盘卖。
"""

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.backtest.costs import Costs  # noqa: E402
from app.backtest.outcomes import Rule  # noqa: E402
from app.backtest.panel import from_frame  # noqa: E402
from app.backtest.portfolio import Plan, simulate  # noqa: E402
from app.factors.build import load  # noqa: E402
from app.rules import limit_pct, limit_price  # noqa: E402

CASH = 100_000_000


def ours(p, i: int, costs: Costs):
    c = pd.Series(p.close[:, i].astype(float)).dropna()
    above = (c > c.rolling(20).mean()) & c.rolling(20).mean().notna()
    up, down = above & ~above.shift(1, fill_value=False), ~above & above.shift(1, fill_value=False)
    score, leave = np.full(p.shape, np.nan), np.zeros(p.shape, bool)
    score[up.index[up], i], leave[down.index[down], i] = 1, True
    r = simulate(p, score, Plan(CASH, 2, Rule(hold=10**6), costs), leave)
    return r, set(p.days[up.index[up]].astype(str)), set(p.days[down.index[down]].astype(str))


def theirs(bars: pd.DataFrame, buys: set, sells: set, size: dict, costs: Costs):
    import akquant as aq

    class Cross(aq.Strategy):
        def on_start(self):
            self.leaving = False

        def on_bar(self, bar):
            day = pd.Timestamp(bar.timestamp, unit="ns", tz="UTC").tz_convert("Asia/Shanghai").strftime("%Y-%m-%d")
            self.cancel_all_orders()  # 当天没成交的作废
            have = self.get_position(bar.symbol)
            if have > 0:
                self.leaving |= day in sells
                if self.leaving:  # 没卖掉的每天重报
                    self.sell(bar.symbol, have)
            else:
                self.leaving = False
                if day in buys:
                    self.buy(bar.symbol, size.get(day, 100))  # 股数沿用我们的，只核对撮合

    return aq.run_backtest(
        data=bars, strategy=Cross, symbols=bars["symbol"].iloc[0], initial_cash=CASH, fill_policy=aq.NextOpen(),
        commission_rate=costs.commission, min_commission=costs.min_commission, transfer_fee_rate=costs.transfer,
        stamp_tax_schedule=aq.CN_STOCK_STAMP_TAX_SCHEDULE, slippage={"type": "percent", "value": costs.slippage},
        lot_size=100, default_sellable_after_days=1, show_progress=False, timezone="Asia/Shanghai",
        market_rules=aq.MarketRulesConfig(enforce_tick_size=False, price_limit_missing="allow"))


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    d = load(["open", "high", "low", "close", "preclose", "hfq", "st", "board"], date(2019, 1, 1), date(2025, 12, 31))
    d = d[d["board"].isin(["主板", "创业板"])]
    codes = d["code"].unique()
    pick = sorted(np.random.default_rng(1).choice(codes, n, replace=False))
    d = d[d["code"].isin(pick) | (d["code"] == "sh600519")]
    p = from_frame(d)
    # 全部换成后复权价并把因子设为 1，两边都不涉及除权
    p.hfq = np.where(np.isfinite(p.hfq), 1.0, np.nan).astype("float32")
    costs, bad, total = Costs(), 0, 0
    for i, code in enumerate(p.codes):
        res, buys, sells = ours(p, i, costs)
        f = res.fills
        prev = dict(zip(p.days[1:].astype(str), p.days[:-1].astype(str)))
        size = {prev[str(x)[:10]]: int(s) for x, s, k in zip(f["day"], f["shares"], f["side"]) if k == "买"}
        x = d[d["code"] == code].sort_values("date")
        first = x["date"].min() == d["date"].min()
        pct = limit_pct(x["board"].iloc[0], x["date"].to_numpy(), x["st"].to_numpy(bool),
                        np.arange(1, len(x) + 1) + (1000 if first else 0))
        pre, h = x["preclose"].to_numpy(float), x["hfq"].to_numpy(float)
        x = x.assign(limit_up=limit_price(pre, pct, True) * h, limit_down=limit_price(pre, pct, False) * h, volume=1e12,
                     **{k: x[k] * x["hfq"] for k in ("open", "high", "low", "close")})
        x = x.set_index("date").reindex(pd.DatetimeIndex(p.days))
        x = x.loc[x["close"].first_valid_index(): x["close"].last_valid_index()]
        gap = x["close"].isna()  # 停牌日补成零成交的平盘
        x["close"] = x["close"].ffill()
        for k in ("open", "high", "low"):
            x[k] = x[k].fillna(x["close"])
        x["volume"] = np.where(gap, 0, x["volume"])
        slip = 1 + 2 * costs.slippage
        x["limit_up"] = np.where(x["open"] < x["limit_up"] * (1 - 1e-6), x["limit_up"] * slip, x["limit_up"])
        x["limit_down"] = np.where(x["high"] > x["limit_down"] * (1 + 1e-6), x["limit_down"] / slip, x["limit_down"])
        x[["limit_up", "limit_down"]] = x[["limit_up", "limit_down"]].replace([np.inf, -np.inf], np.nan).ffill()
        bars = x.reset_index(names="date").assign(symbol=code)[
            ["date", "open", "high", "low", "close", "volume", "symbol", "limit_up", "limit_down"]]
        t = theirs(bars, buys, sells, size, costs)
        a = [(str(r.day)[:10], r.side, int(r.shares), r.price, r.fee) for r in f.itertuples()]
        b = fills_of(t)
        same = len(a) == len(b) and all(u[:3] == v[:3] and np.isclose(u[3], v[3], rtol=1e-5)
                                        and np.isclose(u[4], v[4], rtol=1e-4, atol=0.02) for u, v in zip(a, b))
        final = float(t.equity_curve.iloc[-1])
        same &= bool(np.isclose(final, res.equity.iloc[-1], rtol=1e-4))
        total += len(a)
        if not same:
            bad += 1
            k = next((j for j, (u, v) in enumerate(zip(a, b)) if u[:3] != v[:3] or not np.isclose(u[3], v[3], rtol=1e-5)),
                     min(len(a), len(b)))
            odd = f"首个差异：我们 {a[k: k + 1]}，AKQuant {b[k: k + 1]}"
            print(f"{code} 不一致：我们 {len(a)} 笔、期末 {res.equity.iloc[-1]:.0f}；AKQuant {len(b)} 笔、{final:.0f} {odd}")
    print(f"核对 {len(p.codes)} 只股票、{total} 笔成交，不一致的股票 {bad} 只")
    return bad > 0


def fills_of(t) -> list:
    out = []
    for x in t.executions_df.itertuples():
        day = pd.Timestamp(x.timestamp).tz_convert("Asia/Shanghai").strftime("%Y-%m-%d")
        out.append((day, "买" if "buy" in str(x.side).lower() else "卖", int(round(x.quantity)), x.price, x.commission))
    return out


if __name__ == "__main__":
    raise SystemExit(main())
