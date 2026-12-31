"""回填跟踪账本：选出来的股票后来到底怎么样，和同一天随便买相比如何。"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.backtest.outcomes import Rule, outcomes
from app.backtest.panel import load_panel
from app.backtest.stats import payoff_ratio
from app.factors.risk import VETO
from app.strategy.pick import run_day
from app.strategy.score import Model
from app.tracking.ledger import Ledger

HORIZONS = (5, 10, 20)
BY_RULE = 0  # 按策略自己的规则卖出


def backfill(book: Ledger, model: Model, path: Path | None = None) -> int:
    """给已有结局的记录填上结果，返回新填的条数。行情还不够的留空，下次再填。"""
    picks = book.picks()
    picks = picks[(picks["version"] == model.version) & (picks["strategy"] == model.name)]
    done = set(book.results()[["pick", "horizon"]].itertuples(index=False, name=None))
    todo = picks[[any((i, h) not in done for h in (*HORIZONS, BY_RULE)) for i in picks["id"]]]
    if todo.empty:
        return 0
    p = load_panel(todo["day"].min().date(), date(2200, 1, 1), unseal=True, path=path)
    leave = np.zeros(p.shape, bool)
    cols = pd.Index(p.codes).get_indexer(todo["code"].unique())
    for t, day in enumerate(p.days):  # 用当时的规则重算每天该不该卖
        r = run_day(model, pd.Timestamp(day).date(), path)
        codes = p.codes[cols]
        low = r.table["pct"].reindex(codes).to_numpy() < model.exit_pct
        veto = np.isin(r.excluded.reindex(codes).fillna("").to_numpy(str), VETO)
        leave[t, cols] = low | veto
    rows, fixed = [], {}
    for h in (*HORIZONS, BY_RULE):
        o = outcomes(p, Rule(h or model.hold, model.stop if h == BY_RULE else None), exit_signal=leave if h == BY_RULE else None,
                     settled=True)
        r, c, ok = p.index(todo.rename(columns={"day": "date"}))
        for i, a, b in zip(todo["id"].to_numpy()[ok], r[ok], c[ok]):
            if (i, h) in done or a + 1 >= len(p.days):
                continue
            if not p.can_buy[a + 1, b]:
                rows.append((int(i), h, str(p.days[a + 1]), None, None, "买不进"))
            elif np.isfinite(o.ret[a, b]):
                k = int(o.held[a, b])
                if k not in fixed:
                    fixed[k] = outcomes(p, Rule(k)).ret
                base = float(np.nanmean(np.where(p.universe[a], fixed[k][a], np.nan)))
                rows.append((int(i), h, str(p.days[min(a + 1 + k, len(p.days) - 1)]), float(o.ret[a, b]), base, "已结束"))
    book.save_results(rows)
    return len(rows)


def summary(book: Ledger) -> pd.DataFrame:
    """按版本和持有期汇总。样本少时胜率没有意义，所以总是同时给出笔数。"""
    d = book.results().merge(book.picks()[["id", "strategy", "version", "day"]].rename(columns={"day": "pick_day"}),
                             left_on="pick", right_on="id")
    if d.empty:
        return pd.DataFrame()
    out = []
    for (s, v, h), g in d.groupby(["strategy", "version", "horizon"]):
        x = g[g["status"] == "已结束"]
        r = x["ret"].astype(float)
        out.append({"策略": f"{s} {v}", "卖出方式": f"持有 {h} 日" if h else "按策略规则", "已结束": len(x), "买不进": len(g) - len(x),
                    "交易日": x["pick_day"].nunique(), "胜率": (r > 0).mean(), "每笔平均": r.mean(), "同期随机": x["base"].astype(float).mean(),
                    "盈亏比": payoff_ratio(r.to_numpy())})
    return pd.DataFrame(out)
