"""每日选股：市场闸门 → 股票池 → 打分 → 仓位，结果写进跟踪账本。只用当天收盘时已知的数据。"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from app.backtest.factor_test import FACTORS
from app.factors.build import load
from app.factors.risk import VETO
from app.risk.sizing import Limits, Size, size
from app.strategy.gate import gate, market
from app.strategy.score import DIMENSION, Model, score_day
from app.strategy.universe import reasons

TRACKED = 5  # 每天记入账本的只数，与检验时评价的一致
LIMITS = Limits()


@dataclass
class Day:
    """某一天的选股结果。"""

    day: date
    level: str
    exposure: float
    market: pd.Series
    total: int  # 当天有行情的股票数（不含北交所）
    table: pd.DataFrame  # 全部可选股票，按得分从高到低，含各因子贡献
    excluded: pd.Series  # 不可选的股票 → 原因
    facts: pd.DataFrame  # 当天因子表，以代码为索引


def latest_day(path: Path | None = None) -> date:
    d = market(path)["date"]
    return d.iloc[-1].date()


def run_day(model: Model, day: date | None = None, path: Path | None = None) -> Day:
    m = market(path)
    day = day or m["date"].iloc[-1].date()
    g = gate(m).set_index("date")
    if pd.Timestamp(day) not in g.index:
        raise RuntimeError(f"{day} 不是交易日，或还没有这一天的数据")
    d = load(None, day, day, path=path).set_index("code")
    d = d[d["board"] != "北交所"]
    why = reasons(d)
    s = score_day(d[why == ""], model.weights).sort_values("score", ascending=False, kind="stable")
    s.insert(0, "rank", range(1, len(s) + 1))
    x = g.loc[pd.Timestamp(day)]
    return Day(day, x["level"], float(x["exposure"]), x, len(d), s, why[why != ""], d)


def dimensions(row: pd.Series) -> dict[str, float]:
    """各维度贡献合计，加起来等于总分。"""
    x = row[[c for c in row.index if c in DIMENSION]].astype(float)
    return x.groupby(DIMENSION).sum().to_dict()


def highlights(row: pd.Series, n: int = 3) -> tuple[list[str], list[str]]:
    """加分最多和扣分最多的几个因子。"""
    x = row[[c for c in row.index if c in DIMENSION]].astype(float).sort_values()
    return [FACTORS[k] for k in x.index[::-1][:n] if x[k] > 0], [FACTORS[k] for k in x.index[:2] if x[k] < 0]


@dataclass
class Advice:
    code: str
    size: Size | None  # None 表示进观察清单
    note: str


def advise(r: Day, model: Model, capital: float, holding: tuple[str, ...] = ()) -> tuple[list[Advice], list[Advice]]:
    """（可以买的, 观察清单及原因）。holding 为已持有的股票，占用仓位和行业名额。"""
    target = 1 / model.slots
    room = r.exposure - target * len(holding)
    industry = r.facts["industry"]
    used = [industry.get(c) for c in holding]
    buy, watch = [], []
    for code, _ in r.table.head(model.shortlist).iterrows():
        x = r.facts.loc[code]
        if code in holding:
            watch.append(Advice(code, None, "已持有"))
        elif r.exposure <= 0:
            watch.append(Advice(code, None, "市场闸门关闭，不开新仓"))
        elif room < target / 2 or len(buy) + len(holding) >= model.slots:
            watch.append(Advice(code, None, "仓位已满"))
        elif used.count(x["industry"]) >= model.per_industry:
            watch.append(Advice(code, None, f"同行业（{x['industry']}）已有 {model.per_industry} 只"))
        else:
            z = size(code, float(x["close"]), capital, model.stop, LIMITS, room=room, slot=target)
            if not z.shares:
                watch.append(Advice(code, None, z.reason))
                continue
            buy.append(Advice(code, z, "今日涨停，明天可能买不进" if x["limit_up"] == 1 else ""))
            used.append(x["industry"])
            room -= target
    return buy, watch


def judge(r: Day, model: Model, code: str, age: int | None = None) -> tuple[str, str]:
    """已持有的股票触发了哪条卖出规则、原因是什么；没有触发时第一项为空。与回测的卖出条件一致。

    age：到当天收盘已持有几个交易日，买入当天算 1；0 表示买入后还没有收盘数据；None 表示不知道。
    """
    why = r.excluded.get(code, "")
    if why in VETO:
        return "否决", why
    if age is not None and age >= model.hold:
        return "到期", f"已持有 {age} 个交易日，达到上限 {model.hold} 日"
    if code not in r.facts.index:
        return "", "今天没有行情（停牌或代码有误），继续持有并留意公告"
    if age == 0:
        return "", "继续持有：买入后还没有新的收盘数据"
    if why:
        return "", f"继续持有：今天不参与排名（{why}）"
    p = r.table.loc[code, "pct"]
    if p < model.exit_pct:
        return "得分", f"得分只超过 {p:.0%} 的股票，低于 {model.exit_pct:.0%}"
    return "", f"继续持有：得分超过 {p:.0%} 的股票；买入满 {model.hold} 个交易日时卖出"


def check_holding(r: Day, model: Model, code: str) -> str:
    """已持有的股票该不该卖。"""
    kind, text = judge(r, model, code)
    return f"卖出：{text}" if kind else text


def ledger_rows(r: Day, model: Model, buy: list[Advice], extra: dict[str, dict] | None = None) -> list[dict]:
    """extra：代码 → 附带存档的信息（概念、政策），将来用来检验它们有没有用。"""
    chosen = {a.code for a in buy}
    out = []
    for code, x in r.table.head(TRACKED).iterrows():
        out.append({"code": code, "rank": x["rank"], "score": round(float(x["score"]), 5), "hold": model.hold, "stop": model.stop,
                    "close": float(r.facts.loc[code, "close"]),
                    "detail": {"维度": {k: round(v, 4) for k, v in dimensions(x).items()}, "建议买入": code in chosen,
                               **(extra or {}).get(code, {})}})
    return out


def explain(r: Day, code: str) -> pd.DataFrame:
    """一只股票的得分明细：每个因子的原始数值、今天的排名、加了多少分。"""
    if code not in r.table.index:
        why = r.excluded.get(code, "今天没有行情")
        raise RuntimeError(f"{code} 不在可选范围：{why}")
    x = r.table.loc[code]
    names = [c for c in r.table.columns if c in DIMENSION]
    pool = r.facts.loc[r.table.index, names]
    d = pd.DataFrame({"维度": [DIMENSION[n] for n in names], "因子": [FACTORS[n] for n in names],
                      "数值": pool.loc[code].to_numpy(), "超过多少股票": pool.rank(pct=True).loc[code].to_numpy(),
                      "得分": x[names].to_numpy(float)})
    return d.sort_values("得分", key=abs, ascending=False, kind="stable").reset_index(drop=True)
