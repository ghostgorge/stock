"""消息面测试：政策归类达到合格线、公告分类、概念强度、每条结论都有原文链接。"""

from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.data.db import Database
from app.news import concepts, digest, policy
from app.news.notice import sort_notice
from app.news.themes import BY_NAME, THEMES

LABELS = Path(__file__).parent.parent / "research" / "policy_labels.csv"


def best(title: str) -> str:
    t = policy.themes(title, "")
    return max(t, key=t.get) if t else ""


def test_policy_labels():
    """盲测记录：词典冻结后抽样、先标注后评分，有主题的政策新闻归类准确率不低于 85%。

    仓库里不存新闻正文，所以记录里保留当时（标题加导语）的判断；下面再只用标题跑一遍现在的词典，防止以后改坏。
    """
    d = pd.read_csv(LABELS)
    d = d[~d["人工标注"].isin(["不是政策新闻", "没有对应主题"])]
    right = lambda guess: np.mean([g in x.split("|") for g, x in zip(guess, d["人工标注"])])  # noqa: E731
    assert len(d) >= 100 and d["链接"].str.startswith("https://").all()
    assert set("|".join(d["人工标注"]).split("|")) <= set(BY_NAME)
    assert right(d["程序判断"]) >= 0.85
    assert right(d["标题"].map(best)) >= 0.62  # 没有导语可读，本来就低；2026-12-31 为 0.655


@pytest.mark.parametrize("title, theme", [
    ("国务院印发人工智能产业发展行动计划", "人工智能与算力"), ("国家药监局：加快创新药审评审批", "医药与医疗"),
    ("水利部：全面推进国家水网建设", "基建、交通与水利")])
def test_theme_examples(title, theme):
    assert best(title) == theme


def test_level():
    assert policy.level("中共中央 国务院印发意见", "东方财富") == 4
    assert policy.level("某公司发布新产品", "东方财富") == 0


@pytest.mark.parametrize("title, tone", [
    ("关于控股股东增持公司股份计划的公告", "偏利好"), ("关于收到中国证监会立案告知书的公告", "偏利空"),
    ("关于召开2026年第一次临时股东会的通知", None), ("股权激励计划部分限制性股票回购注销实施公告", "偏利好"),
    ("关于持股5%以上股东权益变动触及1%刻度的提示性公告", None)])
def test_notice_tone(title, tone):
    kind, got = sort_notice(title)
    assert got == tone if tone else got not in ("偏利好", "偏利空")
    assert kind


def test_heat_counts_once_and_always_has_a_link():
    now = datetime(2026, 1, 10)
    rows = [("国务院：加快发展人工智能", now - timedelta(days=d), f"https://example.com/{d}") for d in (0, 0, 7)]
    d = pd.DataFrame({"title": [x[0] + ("算力" if i == 2 else "") for i, x in enumerate(rows)], "summary": "", "source": "东方财富",
                      "time": [x[1] for x in rows], "url": [x[2] for x in rows], "id": ["1", "2", "3"]})
    h = policy.heat(policy.classify(d), now, 8)[0]
    assert h["theme"] == "人工智能与算力" and h["count"] == 2  # 标题相同的只算一条
    assert all(i["url"].startswith("https://") for i in h["items"])
    assert h["heat"] == pytest.approx(3 * (1 + 0.5), rel=0.01)  # 国务院级别 3 分，7 天减半


def quotes(n=30, days=30):
    g = np.random.default_rng(0)
    codes, t = [f"sh60{i:04d}" for i in range(n)], pd.bdate_range("2026-01-01", periods=days)
    r = g.normal(0, 0.005, (days, n))
    r[-5:, :10] += 0.03  # 前 10 只最近 5 天走强
    c = 10 * np.exp(np.cumsum(r, 0))
    pre = np.vstack([np.full(n, 10.0), c[:-1]])
    d = pd.DataFrame({"code": np.tile(codes, days), "date": t.repeat(n), "close": c.ravel(), "preclose": pre.ravel(), "amount": 1e8,
                      "limit_up": 0.0, "limit_streak": 0.0})
    last = d["date"] == t[-1]
    d.loc[last & (d["code"] == codes[0]), ["limit_up", "limit_streak"]] = [1.0, 3.0]
    return codes, d


def test_concept_strength():
    codes, d = quotes()
    m = pd.DataFrame([{"concept": k, "code": c} for k, x in (("强", codes[:10]), ("弱", codes[10:20]), ("少", codes[:3])) for c in x])
    s = concepts.strength(m, d, {codes[0]: "龙头"}).set_index("concept")
    assert list(s.index) == ["强", "弱"]  # 不足 5 只的不算
    assert s.loc["强", "excess5"] > 0.05 > s.loc["弱", "excess5"] and s.loc["强", "limit_up"] == 1 and s.loc["强", "height"] == 3
    assert s.loc["强", "leaders"][0]["name"] == "龙头"
    now = d[d["date"] == d["date"].max()].set_index("code")
    assert s.loc["弱", "ret1"] == pytest.approx((now["close"] / now["preclose"] - 1)[codes[10:20]].mean())


def test_flows_and_context():
    db = Database(":memory:")
    for i, net in enumerate([-1, 1, 1]):
        db.add("concept_day", pd.DataFrame({"date": [date(2026, 1, 5 + i)], "source": "同花顺", "concept": "创新药", "pct": 1.0,
                                            "inflow": 2.0, "outflow": 1.0, "net": float(net), "n": 9, "leader": "甲"}))
    assert concepts.flows(db)["days"].tolist() == [2]
    db.close()
    med = BY_NAME["医药与医疗"]
    m = pd.DataFrame({"concept": [med.concepts[0]], "code": ["sh600000"], "date": date(2026, 1, 7)})
    hot = pd.DataFrame({"concept": [med.concepts[0]], "heat": [80.0], "warn": [""]})
    c = digest.context(["sh600000", "sh600001"], {}, m, hot, [{"theme": med.name, "heat": 5.0}])
    assert c["sh600000"]["concepts"][0]["heat"] == 80 and c["sh600000"]["themes"][0]["name"] == med.name
    assert c["sh600001"] == {"concepts": [], "themes": []}


def test_theme_names_are_unique():
    assert len({t.name for t in THEMES}) == len(THEMES)
