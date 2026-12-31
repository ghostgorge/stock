"""概念热点：按当天的成分股和最近行情，算每个概念的强度、持续性、龙头梯队和过热提示。

成分股只有“现在的名单”，用它回看历史会高估热门概念，所以这里只描述当下，不参与选股打分。
"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.data.db import Database
from app.factors.build import load

# 不是题材的分组：持股机构、交易资格、股本特征等
NOT_THEME = frozenset(
    "参股金融 金融参股 专精特新 融资融券 股权激励 业绩预升 业绩预降 重组概念 信托重仓 券商重仓 社保重仓 QFII重仓 基金重仓 保险重仓 含H股 含B股 含GDR 整体上市 分拆上市 资产注入 "
    "ST板块 准ST股 摘帽概念 本月解禁 央企50 科创50 超大盘 三板精选 未股改 送转潜力 外资背景 高校背景 股期概念 出口退税 稀缺资源 恒大概念".split())
NOT_THEME_THS = NOT_THEME | frozenset("沪股通 深股通 证金持股 高股息精选 超级品牌 摘帽 举牌 新股与次新股 注册制次新股 科创次新股 参股银行 参股券商 参股保险 独角兽概念".split())
DAYS = 45  # 回看的自然日，保证有 21 个以上交易日
HOT_RISE = 0.25  # 10 日平均涨幅超过它算过热
HOT_AMOUNT = 2.0  # 成交额占比达到 20 日平均的几倍算过热


def members(db: Database, day: date | None = None) -> pd.DataFrame:
    """某天（缺省为最新）的概念成分：concept, code, date。"""
    return db.df("""SELECT concept, code, date FROM concept_member
        WHERE date = (SELECT max(date) FROM concept_member WHERE date <= coalesce(?, DATE '9999-12-31'))""", [day])


def prices(day: date, path: Path | None = None) -> pd.DataFrame:
    """近期行情。ST 股不算进概念：涨跌停幅度不同，也不在选股范围内。"""
    d = load(["close", "preclose", "amount", "limit_up", "limit_streak", "st"],
             (pd.Timestamp(day) - pd.Timedelta(days=DAYS)).date(), day, path=path)
    return d[~d["code"].isin(d.loc[(d["date"] == d["date"].max()) & d["st"].astype(bool), "code"])]


def strength(m: pd.DataFrame, d: pd.DataFrame, names: dict[str, str] | None = None, least: int = 5) -> pd.DataFrame:
    """每个概念一行，按热度从高到低。m：成分；d：prices 的结果。涨跌幅都是成分股简单平均。"""
    m = m[~m["concept"].isin(NOT_THEME)]
    d = d.sort_values("date")
    r = (d["close"] / d["preclose"] - 1).where(d["preclose"] > 0)
    wide = lambda v: d.assign(_v=v).pivot(index="date", columns="code", values="_v")  # noqa: E731
    ret, amount, up, streak = wide(r), wide(d["amount"]), wide(d["limit_up"]), wide(d["limit_streak"])
    market, whole = ret.mean(axis=1), amount.sum(axis=1)
    last_day = ret.index[-1]
    rows = []
    for name, codes in m.groupby("concept")["code"]:
        c = ret.columns.intersection(codes)
        today = ret.loc[last_day, c].dropna()
        if len(today) < least:
            continue
        x = ret[c].mean(axis=1)
        gain = lambda n, x=x: float((1 + x.iloc[-n:]).prod() - 1)  # noqa: E731
        base = lambda n: float((1 + market.iloc[-n:]).prod() - 1)  # noqa: E731
        share = amount[c].sum(axis=1) / whole
        five = (1 + ret[c].iloc[-5:].fillna(0)).prod() - 1
        s = streak.loc[last_day, c].fillna(0)
        lead = pd.DataFrame({"streak": s, "ret5": five, "today": ret.loc[last_day, c]}).dropna()
        lead = lead.sort_values(["streak", "ret5"], ascending=False).head(5)
        rows.append({
            "concept": name, "n": len(today), "ret1": float(today.mean()), "ret5": gain(5), "ret10": gain(10), "ret20": gain(20),
            "excess1": float(today.mean() - market.iloc[-1]), "excess5": gain(5) - base(5), "excess20": gain(20) - base(20),
            "up_ratio": float((today > 0).mean()), "limit_up": int(up.loc[last_day, c].fillna(0).sum()),
            "limit_up5": int(up[c].iloc[-5:].fillna(0).sum().sum()), "height": int(s.max()),
            "amount_ratio": float(share.iloc[-5:].mean() / share.iloc[-20:].mean()),
            "win_days": int((x - market).iloc[-10:].gt(0).sum()),
            "leaders": [{"code": k, "name": (names or {}).get(k, ""), "streak": int(v.streak), "ret5": float(v.ret5), "today": float(v.today)}
                        for k, v in lead.iterrows()]})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    p = lambda k: out[k].rank(pct=True)  # noqa: E731
    limits = (out["limit_up5"] / out["n"]).rank(pct=True)
    out["heat"] = ((p("excess5") * 0.35 + p("excess1") * 0.2 + limits * 0.2 + p("amount_ratio") * 0.15 + p("win_days") * 0.1) * 100).round(0)
    out["warn"] = np.where(out["ret10"] > HOT_RISE, "10 日平均已涨 " + (out["ret10"] * 100).round(0).astype(int).astype(str) + "%",
                           np.where(out["amount_ratio"] > HOT_AMOUNT, "成交过度集中", ""))
    return out.sort_values(["heat", "excess5"], ascending=False, kind="stable").reset_index(drop=True)


def flows(db: Database, day: date | None = None, keep: int = 5) -> pd.DataFrame:
    """同花顺概念当日资金流，附连续净流入天数。只有保存过快照的日子才有数据。"""
    d = db.df("""SELECT date, concept, pct, net, inflow + outflow AS amount, n, leader FROM concept_day
        WHERE source = '同花顺' AND date <= coalesce(?, DATE '9999-12-31') ORDER BY date""", [day])
    if d.empty:
        return d
    last = sorted(d["date"].unique())[-keep:]
    d = d[d["date"].isin(last)]
    sign = d.pivot(index="date", columns="concept", values="net").gt(0)
    days = sign[::-1].cumprod().sum()  # 从最近一天往回数，遇到净流出为止
    x = d[d["date"] == last[-1]].drop(columns="date")
    x = x[~x["concept"].isin(NOT_THEME_THS) & ~x["concept"].str.contains("^同花顺|^20\\d\\d|国企改革$")]
    return x.assign(days=x["concept"].map(days).fillna(0).astype(int), saved=len(last)).sort_values("net", ascending=False).reset_index(drop=True)
