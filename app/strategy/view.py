"""把选股结果写成看得懂的文字。"""

import pandas as pd

from app import DISCLAIMER
from app.strategy.pick import Advice, Day, dimensions, highlights
from app.strategy.score import Model


def _title(model: Model) -> str:
    return f"策略：{model.name} {model.version}（{model.status}）"


def _line(r: Day, a: Advice, names: dict[str, str]) -> str:
    x, s = r.facts.loc[a.code], r.table.loc[a.code]
    return f"{s['rank']:>3.0f}  {a.code}  {names.get(a.code, '')}　{x['industry'] or '行业未知'}　收盘 {x['close']:.2f}"


def day_text(r: Day, model: Model, buy: list[Advice], watch: list[Advice], names: dict[str, str], capital: float,
             holding: dict[str, str] | None = None) -> str:
    checks = [c for c in r.market.index if c.endswith("日线上方")]
    yes = [c for c in checks if r.market[c]]
    out = [f"{r.day}　{_title(model)}", "",
           f"① 市场闸门：{r.level}，总仓位上限 {r.exposure:.0%}",
           f"   {len(yes)}/{len(checks)} 项趋势条件满足；近 20 日年化波动率 {r.market['vol']:.0%}",
           *(f"   {'✓' if c in yes else '✗'} {c}" for c in checks),
           f"② 股票池：{r.total} 只中剔除 {len(r.excluded)} 只，{len(r.table)} 只参与打分"]
    out += [f"   {n:>5} 只  {k}" for k, n in r.excluded.value_counts().head(5).items()]
    if holding:
        out += ["", "③ 已持有的股票", *(f"   {c}  {names.get(c, '')}　{t}" for c, t in holding.items())]
    out += ["", f"④ 可以买入（明天开盘）：{len(buy)} 只" if buy else "④ 可以买入：无"]
    for a in buy:
        good, bad = highlights(r.table.loc[a.code])
        out += [_line(r, a, names),
                f"       买 {a.size.shares:,} 股，约 {a.size.amount:,.0f} 元（占 {a.size.weight:.1%}）"
                + (f"；止损价 {a.size.stop_price}" if a.size.stop_price else ""),
                f"       加分：{'、'.join(good)}" + (f"；扣分：{'、'.join(bad)}" if bad else "")]
        if a.note:
            out.append(f"       注意：{a.note}")
    if watch:
        out += ["", "⑤ 观察清单（得分靠前但今天不买）"] + [f"{_line(r, a, names)}　{a.note}" for a in watch[:10]]
    total = sum(a.size.amount for a in buy)
    out += ["", f"合计约 {total:,.0f} 元，占 {total / capital:.0%}。" if buy else "",
            f"卖出规则：得分跌出前 {1 - model.exit_pct:.0%}、触发一票否决、或持满 {model.hold} 个交易日，次日开盘卖出。"
            + ("" if model.stop else "没有价格止损，单只最多可能亏掉全部投入。"),
            f"以上由历史数据统计得出。{DISCLAIMER}" + ("该策略尚未达到全部合格线。" if model.status != "已验证" else "")]
    return "\n".join(x for i, x in enumerate(out) if x or i < len(out) - 3)


def explain_text(r: Day, model: Model, code: str, name: str, d: pd.DataFrame, n: int = 15) -> str:
    x = r.table.loc[code]
    parts = "　".join(f"{k} {v:+.3f}" for k, v in sorted(dimensions(x).items(), key=lambda t: -abs(t[1])))
    t = d.head(n).copy()
    t["数值"] = t["数值"].map(lambda v: "无数据" if pd.isna(v) else f"{v:.4g}")
    t["超过多少股票"] = t["超过多少股票"].map(lambda v: "—" if pd.isna(v) else f"{v:.0%}")
    t["得分"] = t["得分"].map("{:+.4f}".format)
    return "\n".join([f"{r.day}　{code} {name}　{_title(model)}",
                      f"总分 {x['score']:+.3f}，超过 {x['pct']:.1%} 的股票，排第 {x['rank']:.0f} / {len(r.table)}", "",
                      f"各维度：{parts}", "", f"贡献最大的 {len(t)} 个因子（共 {len(d)} 个；得分已扣除行业和市值影响）", t.to_string(index=False)])
