"""封存检验：用从没看过的一年检验定稿的策略，只能做一次。规则事先写在 docs/封存检验.md。

    python -m tools.sealed_test --rehearse   用 2025 年演练，权重只用 2024 年底以前的数据，不碰封存数据
    python -m tools.sealed_test --unseal     打开 2026 年，结果写进 app/strategy/models/swing_sealed.json
"""

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.backtest.costs import Costs
from app.backtest.outcomes import Rule, outcomes
from app.backtest.panel import load_panel, risk_flags
from app.backtest.portfolio import equal_weight
from app.backtest.registry import register
from app.factors.risk import VETO
from app.strategy.gate import exposure, market
from app.strategy.score import load_model
from app.strategy.train import LABEL_HOLD, table, train
from app.strategy.universe import AVOID
from app.strategy.validate import Data, cut, portfolio, signals

OUT = Path(__file__).parents[1] / "app/strategy/models/swing_sealed.json"


def judge(s: dict, f: dict, ew_annual: float) -> tuple[pd.DataFrame, str]:
    """逐条对照合格线，并按事先约定的规则下结论。"""
    d = pd.DataFrame([
        ("胜率", s["win"], 0.50), ("胜率比同期随机高", s["win_gain"], 0.05), ("盈亏比", s["payoff"], 1.3),
        ("每笔平均收益", s["mean"], 0.01), ("年化超额（对沪深300）", f["annual"] - f["bench_annual"], 0.05),
        ("年化超额（对全市场等权）", f["annual"] - ew_annual, 0.05), ("最大回撤", f["max_drawdown"], -0.25),
        ("最大回撤不高于沪深300", f["max_drawdown"], f["bench_drawdown"]), ("信号数", s["signals"], 400),
        ("信号覆盖交易日", s["days"], 100)], columns=["item", "value", "line"])
    d["pass"] = d["value"] >= d["line"]
    if d["pass"].all():
        return d, "通过"
    return d, "部分通过" if s["excess"] > 0 and s["win_gain"] > 0 and f["max_drawdown"] >= -0.25 else "未通过"


def main() -> None:
    a = argparse.ArgumentParser()
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--rehearse", action="store_true")
    g.add_argument("--unseal", action="store_true")
    unseal = a.parse_args().unseal
    if unseal and OUT.exists():
        raise SystemExit("封存数据已经用过一次，不能再用来检验")
    year = 2026 if unseal else 2025
    model = load_model()
    print("读取行情……", flush=True)
    p = load_panel(date(year - 1, 1, 1) if unseal else date(2016, 1, 1), date(year, 12, 31), unseal=unseal)
    flags = risk_flags(p)
    veto = np.logical_or.reduce([flags[k] for k in VETO])
    p.universe = p.universe & ~np.logical_or.reduce([flags[k] for k in AVOID])
    t = table(p)
    if unseal:  # 直接用随软件发布的权重，它只用 2026 年以前就有结局的样本训练
        weights = model.weights
        assert model.trained.split("~")[1] < "2026"
    else:
        weights, trained = train(t, outcomes(p, Rule(LABEL_HOLD)).ret, p.days, np.datetime64(f"{year}-01-01"))
        print("演练用的训练区间", trained)
    rows = np.flatnonzero(p.days >= np.datetime64(f"{year}-01-01"))
    score = t.scores(np.array([weights[n] for n in t.names], "float32"), rows, p.shape)
    q, k = cut(p, f"{year}-01-01", f"{year}-12-31")
    hs300 = market(p.path).set_index("date")["hs300"].reindex(pd.DatetimeIndex(q.days)).ffill()
    d = Data(q, score[k], p.groups()[k], exposure(q.days, p.path), hs300, veto[k])

    period, name = f"{q.days[0]}~{q.days[-1]}", "封存检验" if unseal else "封存检验演练"
    result = {}
    for label, costs, gated in (("定稿策略", Costs(), True), ("滑点加倍", Costs().double_slippage(), True), ("不用闸门", Costs(), False)):
        s = signals(d, model, costs)
        f, runs = portfolio(d, model, costs, gated=gated)
        result[label] = s | f
        register(name, label, period, {"version": model.version}, s | f)
        if label == "定稿策略":
            base, first = (s, f), runs
    ew = equal_weight(q)
    ew_annual = float((ew.iloc[-1] / ew.iloc[0]) ** (244 / (len(ew) - 1)) - 1)
    check, conclusion = judge(*base, ew_annual)
    daily = {"策略": pd.concat([r.equity for r in first], axis=1).pct_change().mean(axis=1), "沪深300": hs300.pct_change(), "全市场等权": ew.pct_change()}
    curve = pd.DataFrame(daily).fillna(0).add(1).cumprod()
    months = pd.DataFrame(daily).fillna(0).add(1).groupby(lambda x: f"{x:%Y-%m}").prod().sub(1).rename_axis("month").reset_index()
    months["仓位"] = pd.concat([r.invested for r in first], axis=1).mean(axis=1).groupby(lambda x: f"{x:%Y-%m}").mean().to_numpy()
    out = {"period": period, "version": model.version, "conclusion": conclusion, "ew_annual": ew_annual,
           "total": {c: float(curve[c].iloc[-1] - 1) for c in curve}, "verdict": check.to_dict("records"), "variants": result,
           "months": months.to_dict("records"), "dates": [f"{x:%Y-%m-%d}" for x in curve.index], "curve": curve[["策略", "全市场等权"]].round(4).to_dict("list")}  # 指数逐日点位属于行情，不进仓库
    text = json.dumps(out, ensure_ascii=False, default=lambda x: x.item(), indent=None)
    if unseal:
        OUT.write_text(text + "\n", encoding="utf-8")
    pd.set_option("display.unicode.east_asian_width", True)
    pd.set_option("display.width", 200)
    print(name, period, conclusion, out["total"], f"等权年化 {ew_annual:.1%}")
    print(check.to_string(), pd.DataFrame(result).to_string(), months.round(3).to_string(), sep="\n")


if __name__ == "__main__":
    main()
