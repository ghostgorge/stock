"""逐年向前检验策略，并对照合格线给出是否达标的结论。"""

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

from app import config
from app.backtest.costs import Costs
from app.backtest.outcomes import Rule, outcomes
from app.backtest.panel import Panel, load_panel, risk_flags
from app.backtest.portfolio import Plan, Result, equal_weight, simulate
from app.backtest.registry import register, trials
from app.backtest.stats import cluster_t, p_value, payoff_ratio
from app.factors.risk import VETO
from app.strategy.gate import exposure, market
from app.strategy.score import Model
from app.strategy.train import LABEL_HOLD, SHRINK, YEARS, Table, table, train, walk_forward
from app.strategy.universe import AVOID

PICKS = 5  # 评价信号时，每天取得分最高的几只
RUNS = 8  # 组合回测跑几遍
MISSED = 0.25  # 除第一遍外，每遍随机漏掉的候选股比例，用来看结果有多少是运气
# 合格线见开发计划第 1 节和第 6 节，2026-12-31 与使用者确认，不因结果而改


@dataclass
class Data:
    """检验期的行情和得分，全部按交易日对齐。"""

    p: Panel
    score: np.ndarray
    groups: np.ndarray
    exposure: np.ndarray
    hs300: pd.Series
    veto: np.ndarray  # 触发一票否决的股票日

    def __post_init__(self):
        masked = np.where(self.p.universe, self.score, np.nan)
        self.pct = pd.DataFrame(masked).rank(axis=1, pct=True).to_numpy("float32")


def cut(p: Panel, start: str, end: str) -> tuple[Panel, slice]:
    k = slice(*np.searchsorted(p.days, [np.datetime64(start), np.datetime64(end) + np.timedelta64(1, "D")]))
    names = ("days", "open", "high", "low", "close", "hfq", "can_buy", "can_sell", "universe")
    return replace(p, **{f: getattr(p, f)[k] for f in names}), k


def top(score: np.ndarray, n: int) -> np.ndarray:
    """每天得分最高的 n 只。"""
    s = np.where(np.isfinite(score), score, -np.inf)
    i = np.argpartition(-s, n, 1)[:, :n]
    out = np.zeros(s.shape, bool)
    np.put_along_axis(out, i, True, 1)
    return out & np.isfinite(score)


def exits(d: Data, m: Model) -> np.ndarray:
    """收盘后决定次日卖出：得分跌出前列，或触发一票否决。只是暂时不够活跃等原因不参与排名的，继续持有。"""
    return (d.pct < m.exit_pct) | d.veto


def rule(m: Model) -> Rule:
    return Rule(m.hold, m.stop, leave=m.leave)


def signals(d: Data, m: Model, costs: Costs | None = None, picks: int = PICKS) -> dict:
    """逐笔评价。随机对照为同一天买入、持有同样天数的全部可选股票。"""
    costs = costs or Costs()
    o = outcomes(d.p, rule(m), costs, exits(d, m), pct=d.pct)
    ok = top(d.score, picks) & np.isfinite(o.ret)
    row, col = np.nonzero(ok)
    r, held = o.ret[row, col].astype(float), o.held[row, col]
    T = d.p.shape[0]
    price = pd.DataFrame(d.p.open).bfill(limit=60).to_numpy()
    stamp = costs.stamp_rate(d.p.days)
    base, base_win = np.empty(len(r)), np.empty(len(r))
    for t, k in {(int(a), int(b)) for a, b in zip(row, held)}:
        e = min(t + 1 + k, T - 1)
        use = d.p.universe[t] & d.p.can_buy[t + 1]
        with np.errstate(invalid="ignore"):
            x = price[e, use] / d.p.open[t + 1, use] * (1 - costs.slippage) * (1 - costs.commission - costs.transfer - stamp[e]) \
                / ((1 + costs.slippage) * (1 + costs.commission + costs.transfer)) - 1
        x = np.where(np.isfinite(x), x, 0)
        i = (row == t) & (held == k)
        base[i], base_win[i] = x.mean(), (x > 0).mean()
    n = np.bincount(row, minlength=T).astype(float)
    over = np.bincount(row, r - base, minlength=T)
    over_win = np.bincount(row, (r > 0) - base_win, minlength=T)
    years = pd.Series(over).groupby(d.p.days.astype("datetime64[Y]")).sum()
    seen = pd.Series(n).groupby(d.p.days.astype("datetime64[Y]")).sum() > 0
    return {"signals": len(r), "days": int((n > 0).sum()), "win": (r > 0).mean(), "base_win": base_win.mean(),
            "win_gain": (r > 0).mean() - base_win.mean(), "mean": r.mean(), "base_mean": base.mean(), "excess": (r - base).mean(),
            "payoff": payoff_ratio(r), "held": held.mean(), "t": cluster_t(over, n, m.hold),
            "t_win": cluster_t(over_win, n, m.hold), "good_years": float((years[seen] > 0).mean())}


def portfolio(d: Data, m: Model, costs: Costs | None = None, cash: float = 100_000, repeats: int = RUNS,
              gated: bool = True) -> tuple[dict, list[Result]]:
    """组合回测。第一遍照单全买，其余各遍随机漏掉一部分候选股；指标取平均，并给出范围。"""
    score = np.where(top(d.score, m.shortlist), d.score, np.nan)
    plan = Plan(cash, m.slots, rule(m), costs or Costs(), m.per_industry)
    leave, runs = exits(d, m), []
    for k in range(repeats):
        s = score.copy()
        if k:
            s[np.random.default_rng(k).random(s.shape) < MISSED] = np.nan
        runs.append(simulate(d.p, s, plan, leave, d.exposure if gated else None, d.groups, d.pct))
    x = pd.DataFrame([r.metrics(d.hs300) for r in runs])
    x = x.rename(columns={"win": "trade_win"})
    out = {k: float(x[k].mean()) for k in ("annual", "max_drawdown", "volatility", "sharpe", "trade_win", "invested", "trades",
                                           "bench_annual", "bench_drawdown")}
    return out | {"annual_low": float(x["annual"].min()), "annual_high": float(x["annual"].max()),
                  "worst_drawdown": float(x["max_drawdown"].min())}, runs


def yearly(d: Data, runs: list[Result]) -> pd.DataFrame:
    """分年收益：策略（各遍平均）、沪深300、全市场等权。"""
    curves = {"策略": pd.concat([r.equity for r in runs], axis=1).pct_change().mean(axis=1),
              "沪深300": d.hs300.pct_change(), "全市场等权": equal_weight(d.p).pct_change()}
    return pd.DataFrame({k: (1 + v.fillna(0)).groupby(v.index.year).prod() - 1 for k, v in curves.items()})


def report(model: Model, d: Data, ew: pd.Series, runs: list[Result], variants: pd.DataFrame, years: pd.DataFrame, check: pd.DataFrame, tried: int) -> dict:
    """界面“回测”页用的汇总：只有策略自己的净值和统计结果，不含行情。"""
    daily = pd.concat([r.equity for r in runs], axis=1).pct_change().mean(axis=1).fillna(0)
    curve = (1 + daily).cumprod()
    cols = ["variant", "win", "base_win", "mean", "payoff", "held", "annual", "max_drawdown", "annual_low", "annual_high", "worst_drawdown", "invested"]
    rows = lambda x: json.loads(x.to_json(orient="records", force_ascii=False, double_precision=5))  # noqa: E731
    return {"name": model.name, "version": model.version, "tried": tried, "repeats": len(runs), "dates": [f"{x:%Y-%m-%d}" for x in curve.index],
            "curve": [round(float(x), 4) for x in curve], "ew": [round(float(x), 4) for x in ew / ew.iloc[0]],
            "variants": rows(variants[cols]), "yearly": rows(years), "verdict": rows(check)}


def verdict(s: dict, f: dict, ew_annual: float, q: float) -> pd.DataFrame:
    """逐条对照合格线。"""
    rows = [
        ("胜率", s["win"], ">=", 0.50), ("胜率比同期随机高", s["win_gain"], ">=", 0.05), ("盈亏比", s["payoff"], ">=", 1.3),
        ("每笔平均收益", s["mean"], ">=", 0.01), ("年化超额（对沪深300）", f["annual"] - f["bench_annual"], ">=", 0.05),
        ("年化超额（对全市场等权）", f["annual"] - ew_annual, ">=", 0.05), ("最大回撤", f["max_drawdown"], ">=", -0.25),
        ("最大回撤不高于沪深300", f["max_drawdown"], ">=", f["bench_drawdown"]), ("样本外信号数", s["signals"], ">=", 400),
        ("信号覆盖交易日", s["days"], ">=", 100), ("超额的 t 值", s["t"], ">=", 2), ("多重检验校正后的误判概率", q, "<=", 0.05),
        ("超额为正的年份", s["good_years"], ">=", 0.6)]
    d = pd.DataFrame(rows, columns=["item", "value", "op", "line"])
    d["pass"] = np.where(d["op"] == ">=", d["value"] >= d["line"], d["value"] <= d["line"])
    return d


@dataclass
class Study:
    """全部历史，供逐年训练和检验。"""

    p: Panel
    t: Table
    veto: np.ndarray
    groups: np.ndarray
    ret: np.ndarray  # 训练目标：扣费后 20 个交易日的收益

    def data(self, shrink: float = SHRINK, end: str = "2025-12-31", **gate) -> Data:
        score, _ = walk_forward(self.t, self.ret, self.p, shrink=shrink)
        q, k = cut(self.p, f"{YEARS[0]}-01-01", end)
        hs300 = market(self.p.path).set_index("date")["hs300"].reindex(pd.DatetimeIndex(q.days)).ffill()
        return Data(q, score[k], self.groups[k], exposure(q.days, self.p.path, **gate), hs300, self.veto[k])


def prepare(say=print) -> Study:
    say("读取行情……")
    p = load_panel()
    flags = risk_flags(p)
    veto = np.logical_or.reduce([flags[k] for k in VETO])
    p.universe = p.universe & ~np.logical_or.reduce([flags[k] for k in AVOID])
    say("计算标准分……")
    t = table(p, say=say)
    return Study(p, t, veto, p.groups(), outcomes(p, Rule(LABEL_HOLD)).ret)


# 名称 → (策略参数, 打分参数, 闸门参数)。关键参数上下浮动 20%
STRESS = {
    "卖出分位 0.56": ({"exit_pct": 0.56}, {}), "卖出分位 0.84": ({"exit_pct": 0.84}, {}),
    "最长持有 48 日": ({"hold": 48}, {}), "最长持有 72 日": ({"hold": 72}, {}),
    "持有 6 只": ({"slots": 6}, {}), "持有 10 只": ({"slots": 10}, {}),
    "收缩强度 0.16": ({}, {"shrink": 0.16}), "收缩强度 0.24": ({}, {"shrink": 0.24}),
    "波动目标 16%": ({}, {"target": 0.16}), "波动目标 24%": ({}, {"target": 0.24}),
    "均线缩短 20%": ({}, {"averages": (48, 96, 200)}), "均线延长 20%": ({}, {"averages": (72, 144, 300)}),
    "加 15% 止损": ({"stop": 0.15}, {}),
}


def run(model: Model, out: Path | None = None, stress: bool = True, say=print) -> dict:
    """完整检验一个策略，返回并保存各项结果。"""
    out = out or config.data_dir() / "research"
    out.mkdir(parents=True, exist_ok=True)
    study = prepare(say)
    d = study.data()
    period = f"{d.p.days[0]}~{d.p.days[-1]}"
    params = {k: v for k, v in asdict(model).items() if k not in ("weights", "trained", "status", "version")}

    def one(name, m, data, costs=None, gated=True):
        s = signals(data, m, costs)
        f, runs = portfolio(data, m, costs, gated=gated)
        assert not s.keys() & f.keys()
        register("策略", name, period, params | {"variant": name}, {**s, **f})
        say(f"  {name}：胜率 {s['win']:.1%}（随机 {s['base_win']:.1%}），每笔 {s['mean']:+.2%}，"
            f"年化 {f['annual']:+.1%}，回撤 {f['max_drawdown']:.1%}")
        return {"variant": name, **s, **f}, runs

    say(f"检验 {period}")
    base, runs = one(model.name, model, d)
    table_ = [base, one("滑点加倍", model, d, Costs().double_slippage())[0], one("不用闸门", model, d, gated=False)[0]]
    if stress:
        for name, (a, b) in STRESS.items():
            table_.append(one(name, replace(model, **a), study.data(**b) if b else d)[0])
    ew = equal_weight(d.p)
    ew_annual = (ew.iloc[-1] / ew.iloc[0]) ** (244 / (len(ew) - 1)) - 1
    tried = max(1, len(trials("策略")))
    q = min(1.0, p_value(base["t"]) / 2 * tried) if base["t"] > 0 else 1.0  # 单侧，按试过的策略总数从严校正
    check = verdict(base, base, ew_annual, q)
    result = {"variants": pd.DataFrame(table_), "yearly": yearly(d, runs).rename_axis("year").reset_index(),
              "verdict": check, "trades": runs[0].trades}
    for name in ("variants", "yearly", "verdict"):
        result[name].to_csv(out / f"strategy_{name}.csv", index=False, encoding="utf-8-sig")
    weights, trained = train(study.t, study.ret, study.p.days, np.datetime64("2026-01-01"))
    result["model"] = replace(model, weights=weights, trained=trained, status="已验证" if check["pass"].all() else "观察中")
    result["model"].save(out / f"model_{model.version}.json")
    text = json.dumps(report(model, d, ew, runs, result["variants"], result["yearly"], check, tried), ensure_ascii=False)
    (out / f"report_{model.version}.json").write_text(text, encoding="utf-8")
    say(f"试过 {tried} 种策略；{'全部达标' if check['pass'].all() else '未达标：' + '、'.join(check.loc[~check['pass'], 'item'])}")
    return result
