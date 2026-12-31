"""把热点、政策、公告和个股联系起来。界面、命令行和跟踪账本都从这里取。

这些信息没有可靠的历史数据，无法回测，所以只供阅读和存档，不改变选股得分。
"""

from datetime import date, datetime, timedelta

import pandas as pd

from app import config
from app.data.db import Database
from app.news import concepts, notice, policy
from app.news.themes import THEMES

POLICY_DAYS = 14


def policy_heat(db: Database, now: datetime | None = None, days: int = POLICY_DAYS, top: int = 8) -> list[dict]:
    now = now or config.now()
    d = db.df("SELECT id, source, time, title, summary, url FROM news WHERE time > ? AND time <= ?", [now - timedelta(days=days), now])
    return policy.heat(policy.classify(d), now, top) if len(d) else []


def notices(db: Database, codes: list[str] | None = None, days: int = 5, key: bool = True, limit: int = 300) -> pd.DataFrame:
    """最近的公告及分类。key=True 只要值得优先看的。"""
    d = db.df("""SELECT code, name, time, title, url, day FROM notices WHERE day > (SELECT max(day) FROM notices) - ?::INT
        ORDER BY time DESC""", [days])
    if d.empty:
        return d.assign(kind="", tone="", key=False)
    d["code"] = d["code"].map(_full)
    if codes is not None:
        d = d[d["code"].isin(codes)]
    d = notice.classify(d.dropna(subset=["code"]))
    if key:
        d = d[d["key"]]
    return d.head(limit).reset_index(drop=True)


def _full(code: str) -> str | None:
    from app.codes import with_market

    try:
        return with_market(code)
    except ValueError:  # B 股、基金
        return None


def hot_concepts(db: Database, day: date, path=None, names: dict[str, str] | None = None) -> pd.DataFrame:
    m = concepts.members(db)
    return concepts.strength(m, concepts.prices(day, path), names) if len(m) else pd.DataFrame()


def context(codes: list[str], industries: dict[str, str], members: pd.DataFrame, hot: pd.DataFrame, heat: list[dict]) -> dict[str, dict]:
    """每只股票所属的概念（带热度）和沾边的政策主题。"""
    score = dict(zip(hot["concept"], hot["heat"])) if len(hot) else {}
    warn = dict(zip(hot["concept"], hot["warn"])) if len(hot) else {}
    warm = {h["theme"]: h["heat"] for h in heat}
    own = members[members["code"].isin(codes) & ~members["concept"].isin(concepts.NOT_THEME)].groupby("code")["concept"].agg(list)
    out = {}
    for c in codes:
        mine = own.get(c, [])
        themes = [t.name for t in THEMES if t.name in warm and (industries.get(c) in t.industries or set(mine) & set(t.concepts))]
        out[c] = {
            "concepts": sorted(({"name": k, "heat": score.get(k), "warn": warn.get(k, "")} for k in mine), key=lambda x: -(x["heat"] or 0)),
            "themes": sorted(({"name": k, "heat": warm[k]} for k in themes), key=lambda x: -x["heat"])}
    return out
