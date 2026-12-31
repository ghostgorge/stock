"""比较卖出规则。候选和采用标准见 docs/卖出规则研究.md，先写好再运行。

    python -m tools.exit_test
"""

import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from multiprocessing import get_context

import numpy as np
import pandas as pd

from app import config
from app.backtest.outcomes import Leave
from app.backtest.portfolio import curve_metrics
from app.backtest.registry import register
from app.backtest.stats import payoff_ratio
from app.strategy.score import load_model
from app.strategy.validate import Data, portfolio, prepare, signals

RUNS = 24
RULES = {  # 名称：(组, 改动)
    "对照：波段 1.0": ("", {}),
    "满 20 日还亏就卖": ("亏着就换", {"leave": Leave(20, loss=0)}), "满 30 日还亏就卖": ("亏着就换", {"leave": Leave(30, loss=0)}),
    "满 40 日还亏就卖": ("亏着就换", {"leave": Leave(40, loss=0)}),
    "满 10 日亏超 10% 就卖": ("亏多了才换", {"leave": Leave(10, loss=0.1)}), "满 20 日亏超 10% 就卖": ("亏多了才换", {"leave": Leave(20, loss=0.1)}),
    "亏着且跌出前 10%": ("亏着的要求更高", {"leave": Leave(0, rank=0.9)}), "满 20 日亏着且跌出前 10%": ("亏着的要求更高", {"leave": Leave(20, rank=0.9)}),
    "满 20 日亏着且跌出前 5%": ("亏着的要求更高", {"leave": Leave(20, rank=0.95)}),
    "回落 15% 就卖": ("回落止盈", {"leave": Leave(trail=0.15)}), "回落 20% 就卖": ("回落止盈", {"leave": Leave(trail=0.2)}),
    "回落 25% 就卖": ("回落止盈", {"leave": Leave(trail=0.25)}),
    "亏超 25% 就卖": ("只防大亏", {"leave": Leave(loss=0.25)}),
    "最长 30 日": ("参照", {"hold": 30}), "最长 40 日": ("参照", {"hold": 40}),
}
STEPS = {"挑选 2019–2022": ("2019-01-01", "2022-12-31"), "确认 2023–2025": ("2023-01-01", "2025-12-31"), "合计 2019–2025": ("2019-01-01", "2025-12-31")}
_d: Data


def _start(d: Data) -> None:
    global _d
    _d = d


def _one(name: str) -> tuple:
    m = replace(load_model(), **RULES[name][1])
    _, runs = portfolio(_d, m, repeats=RUNS)
    return name, signals(_d, m), [r.equity for r in runs], [r.trades for r in runs]


def main(d: Data | None = None) -> None:
    d = d or prepare().data()
    assert d.p.days[-1] < np.datetime64("2026-01-01"), "不许看 2026 年"
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1), mp_context=get_context("spawn"), initializer=_start, initargs=(d,)) as pool:
        res = {n: (s, pd.concat(e, axis=1), t) for n, s, e, t in pool.map(_one, RULES)}
    rows, base = [], res["对照：波段 1.0"]
    for step, (a, b) in STEPS.items():
        for name, (s, eq, tr) in res.items():
            ms = [curve_metrics(eq.iloc[:, i][a:b]) for i in range(RUNS)]
            ref = [curve_metrics(base[1].iloc[:, i][a:b]) for i in range(RUNS)]
            t = pd.concat([x[(x["buy_day"] >= a) & (x["buy_day"] <= b)] for x in tr])
            diff = (eq[a:b].pct_change().mean(axis=1) - base[1][a:b].pct_change().mean(axis=1)).dropna()
            week = diff.groupby(np.arange(len(diff)) // 20).sum()  # 持仓会重叠，按 20 日一段算 t
            rows.append({"step": step, "group": RULES[name][0], "rule": name, "annual": np.mean([m["annual"] for m in ms]), "drawdown": np.mean([m["max_drawdown"] for m in ms]),
                         "win": (t["ret"] > 0).mean(), "payoff": payoff_ratio(t["ret"].to_numpy()), "mean": t["ret"].mean(), "days": t["days"].mean(), "trades": len(t) / RUNS,
                         "better": int(sum(m["annual"] > r["annual"] for m, r in zip(ms, ref))), "t": week.mean() / week.std() * np.sqrt(len(week)) if week.std() > 0 else np.nan})
            if step.startswith("合计"):
                register("卖出规则", name, f"{a}~{b}", {k: str(v) for k, v in RULES[name][1].items()} | {"repeats": RUNS},
                         {k: float(v) for k, v in rows[-1].items() if isinstance(v, int | float | np.floating)} | {"signal_mean": float(s["mean"]), "signal_excess": float(s["excess"])})
    out = pd.DataFrame(rows)
    r = out[out["step"].str.startswith("挑选")].set_index("rule")
    c, r = r.loc["对照：波段 1.0"], r.drop("对照：波段 1.0")
    r["pass"] = (r["annual"] >= c["annual"] + 0.01) & (r["drawdown"] >= c["drawdown"] - 0.01) & (r["payoff"] >= c["payoff"]) & (r["better"] >= 16)
    print(out.round(4).to_string(index=False))
    print("第一步通过：", r.index[r["pass"]].tolist() or "无")
    folder = config.data_dir() / "research"
    folder.mkdir(exist_ok=True)
    out.to_csv(folder / "exit_rules.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
