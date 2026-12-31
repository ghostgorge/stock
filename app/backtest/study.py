"""P3 的三项研究：随机选股对照、因子检验、排雷规则检验。结果存成表格，并逐项登记。"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app import config
from app.backtest.factor_test import cluster, prepare, redundancy, test_factors, test_risk_rules
from app.backtest.outcomes import DEFAULT_COSTS, Rule, outcomes
from app.backtest.panel import load_panel, risk_flags
from app.backtest.registry import register
from app.backtest.stats import evaluate


def random_check(p, o, trials: int = 100, share: float = 0.02, seed: int = 0) -> pd.DataFrame:
    """随机选股的超额应接近 0。明显偏离说明回测本身有问题。"""
    g = np.random.default_rng(seed)
    rows = []
    for _ in range(trials):
        s = evaluate(p.universe & (g.random(p.shape) < share), o.ret, p.universe, p.days, o.rule.hold)
        rows.append({"win": s.win, "mean": s.mean, "payoff": s.payoff, "excess": s.excess, "win_gain": s.win_gain, "t": s.t})
    return pd.DataFrame(rows)


def run(what: tuple[str, ...] = ("random", "factors", "risk"), out: Path | None = None, say=print) -> dict[str, pd.DataFrame]:
    out = out or config.data_dir() / "research"
    out.mkdir(parents=True, exist_ok=True)
    say("读取行情……")
    p = load_panel()
    rule = Rule(hold=20)
    o = outcomes(p, rule, DEFAULT_COSTS)
    period = f"{p.days[0]}~{p.days[-1]}"
    say(f"  {period}，{p.shape[1]} 只股票，日均可选 {p.universe.sum(1).mean():.0f} 只")
    result = {}
    if "random" in what:
        say("随机选股对照……")
        d = result["random"] = random_check(p, o)
        register("随机对照", "随机 2%", period, {"hold": 20}, d.mean().to_dict())
    if "risk" in what:
        say("检验排雷规则……")
        d = result["risk"] = test_risk_rules(p, risk_flags(p), o)
        for r in d.to_dict("records"):
            register("排雷", r["rule"], period, {"hold": 20, "crash": -0.3}, r)
    if "factors" in what:
        say("检验因子……")
        b = prepare(p, o)
        d = result["factors"] = test_factors(b, say=say)
        good = d.loc[d["pass"], "factor"].tolist()
        if good:
            d["group"] = d["factor"].map(cluster(redundancy(b, good)))
        for r in d.to_dict("records"):
            register("因子", r["factor"], period, {"hold": 20, "split": "2021-01-01"}, r)
    for name, d in result.items():
        d.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    say(f"结果已存到 {out}（{date.today()}）")
    return result
