"""因子测试：指标口径、筹码守恒、公告日生效、截断未来数据后结果不变。全部离线。"""

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app import rules
from app.data.db import Database
from app.factors import build as fb
from app.factors import indicators as ta
from app.factors.chips import STEP, WINDOW, chips, distribution
from app.factors.fundamental import finance_events, forecast_events
from app.factors.risk import classify, flags
from app.factors.technical import technical

START = date(2015, 1, 5)


def bars(n=700, seed=0, code="sz000001", limit=0.0999):
    """随机行情，含一次 10 送 10、停牌、涨停和一字板。"""
    g = np.random.default_rng(seed)
    days = pd.bdate_range(START, periods=n)
    r = np.clip(g.normal(0.0005, 0.03, n), -limit, limit)
    r[[100, 101, 102]] = limit
    adj = 10 * np.cumprod(1 + r)
    hfq = np.where(np.arange(n) < n // 2, 1.0, 2.0)
    c = np.round(adj / hfq, 2)
    pre = np.concatenate([[c[0]], c[:-1] * hfq[:-1] / hfq[1:]]).round(2)
    o = np.round(pre * (1 + g.normal(0, 0.01, n)), 2)
    h = np.round(np.maximum(o, c) * (1 + g.uniform(0, 0.01, n)), 2)
    low = np.round(np.minimum(o, c) * (1 - g.uniform(0, 0.01, n)), 2)
    c[101] = o[101] = h[101] = low[101] = np.floor(pre[101] * 1.1 * 100 + 0.5) / 100
    turn = g.uniform(0.002, 0.2, n)
    d = pd.DataFrame({"code": code, "date": days, "open": o, "high": h, "low": low, "close": c, "preclose": pre,
                      "hfq": hfq, "turnover": turn, "amount": turn * 1e8 * c * hfq, "st": False,
                      "listed_days": np.arange(n) + 1001, "float_shares": 1e8 * hfq})
    return d.drop(index=range(300, 320), errors="ignore").reset_index(drop=True)  # 停牌 20 天


# ---- 交易规则 ----
def test_limit_rules():
    d = np.array(["2020-08-21", "2020-08-24", "2023-04-07", "2023-04-10"], "datetime64[D]")
    no, old = np.zeros(4, bool), np.full(4, 1000)
    assert rules.limit_pct("创业板", d, no, old).tolist() == [0.10, 0.20, 0.20, 0.20]
    assert rules.limit_pct("主板", d, no, np.full(4, 3)).tolist() == [0.10, 0.10, 0.10, np.inf]
    assert rules.limit_pct("主板", d, ~no, old).tolist() == [0.05] * 4
    assert rules.limit_pct("科创板", d, ~no, old).tolist() == [0.20] * 4
    assert rules.limit_pct("北交所", d, no, np.array([1, 2, 5, 9])).tolist() == [np.inf, 0.3, 0.3, 0.3]
    after = np.array(["2026-07-03", "2026-07-06"], "datetime64[D]")
    assert rules.limit_pct("主板", after, np.ones(2, bool), np.full(2, 1000)).tolist() == [0.05, 0.10]


def test_limit_price_rounds_half_up():
    pre = np.array([10.05, 2.35, 10.0])  # 11.055→11.06，2.585→2.59
    assert rules.limit_price(pre, np.array([0.1, 0.1, np.inf]), True).tolist() == [11.06, 2.59, np.inf]
    assert rules.limit_price(np.array([10.05]), np.array([0.1]), False).tolist() == [9.05]


# ---- 指标：与按公式逐日递推的写法比较 ----
def test_indicators_match_recursive_formulas():
    d = bars(300)
    c, h, low = (d[k].to_numpy() for k in ("close", "high", "low"))

    def sma(x, n, m):
        y = [x[0]]
        for v in x[1:]:
            y.append((v * m + y[-1] * (n - m)) / n)
        return np.array(y)

    def ema(x, n):
        y = [x[0]]
        for v in x[1:]:
            y.append((2 * v + (n - 1) * y[-1]) / (n + 1))
        return np.array(y)

    dif = ema(c, 12) - ema(c, 26)
    dea = ema(dif, 9)
    assert np.allclose(ta.macd(c), (dif, dea, 2 * (dif - dea)))
    diff = np.diff(c, prepend=c[0])
    assert np.allclose(ta.rsi(c, 14)[1:], (sma(np.maximum(diff, 0), 14, 1) / sma(np.abs(diff), 14, 1) * 100)[1:])
    rsv = np.array([(c[i] - low[max(0, i - 8): i + 1].min())
                    / (h[max(0, i - 8): i + 1].max() - low[max(0, i - 8): i + 1].min()) * 100 for i in range(len(c))])
    k = sma(rsv, 3, 1)
    assert np.allclose(ta.kdj(h, low, c)[0], k)
    assert np.allclose(ta.kdj(h, low, c)[1], sma(k, 3, 1))


def test_run_length_and_cross():
    assert ta.run_length([1, 1, 0, 1, 1, 1]).tolist() == [1, 2, 0, 1, 2, 3]
    assert ta.since_cross([1, 2, -1, -1, 3]).tolist() == [1, 2, -1, -2, 1]
    assert np.isnan(ta.ref(np.arange(3.0), 5)).all()


def test_technical_ignores_splits_and_marks_limits():
    d = bars()
    f = technical(d, "主板")
    i = d.index[d["hfq"] == 2][0]
    assert abs(f["ret5"][i]) < 0.4  # 10 送 10 当天没有假跌幅
    assert abs(f["gap"][i]) < 0.1
    assert f["limit_streak"][100:103].tolist() == [1, 2, 3] or f["limit_up"][101] == 1
    assert f["ret250"][:250].isna().all() and f["ret250"][250:].notna().all()


# ---- 筹码 ----
def test_chips_match_naive_recursion():
    """与最直白的写法比较：逐日逐格递推，窗口外的天数完全不参与。"""
    d = bars(260, seed=3).iloc[:240]
    got = {t: (x.copy(), e) for t, x, e in distribution(d) if t in (0, 50, 239)}
    for t, (x, edges) in got.items():
        want = np.zeros(len(x))
        for i in range(max(0, t - WINDOW + 1), t + 1):
            o, h, low, c = (d[k].iloc[i] * d["hfq"].iloc[i] for k in ("open", "high", "low", "close"))
            v = d["turnover"].iloc[i]
            want *= 1 - v
            if h == low:
                want[np.searchsorted(edges, low, side="right") - 1] += v
                continue
            grid = np.linspace(low, h, 4001)
            mid, peak = (grid[1:] + grid[:-1]) / 2, (o + h + low + c) / 4
            w = np.where(mid <= peak, (mid - low) / max(peak - low, 1e-12), (h - mid) / max(h - peak, 1e-12))
            np.add.at(want, np.searchsorted(edges, mid, side="right") - 1, w / w.sum() * v)
        assert x.sum() == pytest.approx(want.sum(), rel=1e-6)
        assert np.abs(np.cumsum(x) - np.cumsum(want)).max() < 2e-3


def test_chips_conserve_mass_and_ignore_later_splits():
    d = bars(400, seed=5)
    keep = 1 - d["turnover"].to_numpy()
    *_, (_, x, _) = distribution(d)
    assert x.sum() == pytest.approx(1 - np.prod(keep[-WINDOW:]), rel=1e-6)
    f = chips(d)
    assert ((f["winner"] >= 0) & (f["winner"] <= 1)).all() and (f["conc70"] <= f["conc90"] + 1e-9).all()
    # 整体改变复权基准，结果只差不到一格
    g = chips(d.assign(hfq=d["hfq"] * 1.7))
    assert (f["cost_dist"] - g["cost_dist"]).abs().max() < 2 * STEP
    pd.testing.assert_frame_equal(chips(d, only_last=5).iloc[-5:], f.iloc[-5:])


# ---- 基本面 ----
def fin_row(code, report, notice, profit, seen=None, **kw):
    base = {"revenue": profit * 10, "net_profit": profit, "net_profit_deducted": profit, "ocf": profit,
            "gross_margin": 30.0, "bps": 2.0, "parent_equity": 1000.0, "total_equity": 1000.0, "total_assets": 2000.0,
            "q_revenue_yoy": 5.0, "q_net_profit_yoy": 5.0, "q_net_profit_deducted_yoy": 5.0, "debt_ratio": 50.0,
            "goodwill": None, "short_loan": None, "long_loan": 100.0, "bond": None, "due_1y": None,
            "org_type": "通用", "opinion": None}
    return {"code": code, "report_date": pd.Timestamp(report), "effective_date": pd.Timestamp(seen or notice),
            **base, **kw}


def test_finance_events_use_only_announced_numbers():
    f = pd.DataFrame([
        fin_row("a", "2019-03-31", "2019-04-20", 10), fin_row("a", "2019-12-31", "2020-04-28", 100, opinion="保留意见"),
        fin_row("a", "2020-03-31", "2020-04-28", 30), fin_row("a", "2020-06-30", "2020-08-20", 50),
        # 2021 年才发现 2019 年报被改成 40，只影响发现之后
        fin_row("a", "2019-12-31", None, 40, seen="2021-01-05", opinion="保留意见"),
        fin_row("a", "2020-09-30", "2020-10-28", 70), fin_row("a", "2021-03-31", "2021-04-28", 20),
    ])
    e = finance_events(f).set_index("date")
    assert e.loc["2020-04-28", "net_profit_ttm"] == 100 + 30 - 10  # 年报与一季报同日，取一季报
    assert e.loc["2020-04-28", "report_date"] == pd.Timestamp("2020-03-31")
    assert e.loc["2020-08-20", "bad_opinion"] == 1  # 审计意见沿用到下一份年报
    assert pd.Timestamp("2021-01-05") not in e.index  # 旧报告的修订不能盖住三季报
    assert pd.isna(e.loc["2021-04-28", "net_profit_ttm"])  # 缺 2020 年报，不能拿别的年份凑
    assert e.loc["2020-04-28", "debt_interest"] == pytest.approx(0.05)


def test_forecast_events():
    f = pd.DataFrame([
        {"code": "a", "report_date": date(2020, 12, 31), "notice_date": date(2021, 1, 20), "kind": "首亏",
         "profit_low": -5.0, "profit_high": -3.0, "yoy_low": -150.0, "yoy_high": -130.0},
        {"code": "b", "report_date": date(2020, 12, 31), "notice_date": date(2021, 1, 20), "kind": "预增",
         "profit_low": 3.0, "profit_high": None, "yoy_low": 50.0, "yoy_high": None}])
    e = forecast_events(f).set_index("code")
    assert e.loc["a", ["forecast_yoy", "forecast_loss", "forecast_bad"]].tolist() == [-1.4, 1, 1]
    assert e.loc["b", ["forecast_yoy", "forecast_loss", "forecast_bad"]].tolist() == [0.5, 0, 0]


# ---- 排雷 ----
@pytest.mark.parametrize("title, kind", [
    ("关于公司收到中国证券监督管理委员会立案告知书的公告", "立案处罚"),
    ("关于公司及相关当事人收到《行政处罚事先告知书》的公告", "立案处罚"),
    ("关于立案调查进展暨风险提示的公告", None),
    ("关于收到中国证监会结案通知书的公告", None),
    ("关于公司提起诉讼获法院立案受理的公告", None),
    ("关于公司股票可能被终止上市的风险提示公告", "终止上市"),
    ("关于收到深圳证券交易所终止上市事先告知书的公告", "终止上市"),
    ("关于可转换公司债券终止上市的公告", None),
    ("关于公司股票及可转换公司债券可能被终止上市的第四次风险提示性公告", "终止上市"),
    ("关于收到上海证券交易所拟终止股票上市事先告知书的公告", "终止上市"),
    ("关于收到中国证券监督管理委员会《行政处罚和市场禁入事先告知书》的公告", "立案处罚"),
    ("关于立案进展暨收到《行政处罚事先告知书》的公告", "立案处罚"),
    ("关于子公司收到中国证监会立案调查通知书的公告", None),
    ("关于终止分拆所属子公司至创业板上市的公告", None),
])
def test_classify(title, kind):
    assert classify(title) == kind


def test_flags():
    ok = {"board": "主板", "st": False, "close": 10.0, "total_mv": 1e10, "equity_negative": 0, "bad_opinion": 0,
          "probe_events": 0, "delist_events": 0, "forecast_loss": 0, "annual_loss": 0, "pledge_ratio": 0.1,
          "goodwill_ratio": np.nan, "unlock30": 0, "amount20": 1e8, "ret250": 0.1}
    d = pd.DataFrame([ok, {**ok, "close": 1.2}, {**ok, "board": "创业板", "total_mv": 5e8}, {**ok, "total_mv": 7e8}])
    f = flags(d)
    assert not f.iloc[0].any()
    assert [list(f.columns[f.iloc[i]]) for i in (1, 2, 3)] == [
        ["股价低于 1.5 元，有面值退市风险"], [], ["总市值接近退市线"]]


# ---- 全流程 ----
CODES = ["sh600000", "sz000001", "sz300001", "sh688001"]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """四只股票、约三年的完整数据库。返回按日期截断后生成因子的函数。"""
    root = tmp_path_factory.mktemp("factors")
    frames = {c: bars(700, seed=i, code=c) for i, c in enumerate(CODES)}

    def run(name, cut=None, base=None, workers=1):
        g = np.random.default_rng(9)
        out = root / (base or name)
        out.mkdir(exist_ok=True)
        db = Database(":memory:")
        keep = lambda d, col="date": d[pd.to_datetime(d[col]) <= pd.Timestamp(cut)] if cut else d  # noqa: E731
        db.add("securities", pd.DataFrame({"code": CODES, "name": CODES, "status": "在市",
                                           "board": ["主板", "主板", "创业板", "科创板"]}))
        for c, d in frames.items():
            d = d.assign(volume=d["turnover"] * d["float_shares"], source="测试")
            db.add("daily", keep(d)[["code", "date", "open", "high", "low", "close", "volume", "amount", "source"]])
            half = d["date"][d["hfq"] == 2].iloc[0]
            for t, v in (("adj_factor", "factor"), ("shares", "float_shares")):
                k = 1.0 if v == "factor" else 1e8
                db.add(t, keep(pd.DataFrame({"code": c, "date": [pd.Timestamp("2010-01-01"), half], v: [k, 2 * k]})))
        days = frames[CODES[0]]["date"]
        for i, code in enumerate(["sh000300", "sh000852"]):
            db.add("index_daily", keep(pd.DataFrame({"code": code, "date": days, "close": 1000.0 + i + np.arange(len(days))})))
        db.add("bond_yield", keep(pd.DataFrame({"date": days, "cn10y": 3.0 - np.arange(len(days)) / 1000})))
        rows = []
        for i, c in enumerate(CODES):
            for q in pd.date_range("2014-03-31", "2017-12-31", freq="QE"):
                p = float(1e8 * q.quarter * (1 + i + q.year - 2014) * (-1 if i == 3 else 1))
                rows.append({"code": c, "report_date": q, "notice_date": q + pd.Timedelta(days=25 + i), "bps": 2.0,
                             "net_profit": p, "net_profit_deducted": p, "revenue": abs(p) * 9, "ocf": p,
                             "gross_margin": 30.0, "total_assets": 9e9, "total_equity": 2e9, "org_type": "通用"})
        f = keep(pd.DataFrame(rows), "notice_date")
        db.add("finance", f.assign(first_seen=date(2015, 1, 1), hash="x"))
        db.add("balance", f[["code", "report_date", "notice_date"]].assign(parent_equity=2e9, goodwill=1e8,
                                                                           opinion="标准无保留意见"))
        ends = pd.Series(days[days >= "2016-06-01"]).groupby(days.dt.to_period("M")).max()
        db.add("valuation", keep(pd.DataFrame([{"code": c, "date": d, "industry": "银行" if i < 2 else "软件",
                                                "total_mv": 1e10 + i} for i, c in enumerate(CODES) for d in ends])))
        m = pd.DataFrame([{"code": c, "date": d, "balance_pct": v, "net10": v * 1e6}
                          for c in CODES[:2] for d, v in zip(days[::5], g.uniform(1, 5, len(days)))])
        db.add("margin", keep(m))
        db.add("pledge", keep(m.iloc[::4][["code", "date"]].assign(ratio=55.0)))
        db.add("institution", keep(m.iloc[::7][["code", "date"]].assign(net=1e6, net_pct=1.0, reason="涨幅偏离")))
        db.add("holders", keep(f[["code", "report_date", "notice_date"]].rename(columns={"report_date": "end_date"})
                               .assign(holders=1000.0, change_pct=-3.0), "notice_date"))
        db.add("forecast", keep(pd.DataFrame([{"code": CODES[3], "report_date": date(2016, 12, 31), "kind": "续亏",
                                               "notice_date": date(2017, 1, 16), "profit_high": -1.0}]), "notice_date"))
        db.add("risk_events", keep(pd.DataFrame([
            {"id": "1", "code": "600000", "name": "ST浦发", "time": datetime(2016, 5, 3, 18), "title": "收到立案告知书"},
            {"id": "2", "code": "600000", "name": "浦发银行", "time": datetime(2016, 8, 1, 18), "title": "撤销风险警示"},
            {"id": "3", "code": "", "name": "", "time": datetime(2016, 8, 1, 18), "title": "收到立案告知书"},
        ]), "time"))
        # 解禁日程事先公布，不随截断变化
        db.add("unlock", pd.DataFrame([{"code": CODES[0], "date": date(2017, 3, 10), "ratio": 0.2}]))
        fb.build(db, workers=workers, say=lambda _: None, out=out)
        db.close()
        return fb.load(path=out), _market(out)

    return run


def _market(out):
    import duckdb

    with duckdb.connect() as con:
        return con.execute(f"SELECT * FROM read_parquet('{(out / 'market.parquet').as_posix()}') ORDER BY date").df()


def test_truncating_the_future_changes_nothing(world):
    """核心验收：去掉某天以后的全部数据，那天及以前的因子必须一个数都不变。"""
    full, market = world("full")
    cut = pd.Timestamp("2017-02-20")
    part, part_market = world("cut", cut=cut)
    assert part["date"].max() == cut and len(part) > 1000
    pd.testing.assert_frame_equal(full[full["date"] <= cut].reset_index(drop=True), part, check_exact=True)
    pd.testing.assert_frame_equal(market[market["date"] <= cut].reset_index(drop=True), part_market, check_exact=True)


def test_incremental_equals_full(world):
    full, market = world("full")
    world("inc", cut="2017-01-16")
    inc, inc_market = world("inc2", base="inc", workers=2)  # 接着最后一个月续算
    pd.testing.assert_frame_equal(full, inc, check_exact=False, rtol=1e-6)
    pd.testing.assert_frame_equal(market, inc_market, check_exact=False, rtol=1e-6)


def test_panel_values(world):
    d, market = world("full")
    x = d.set_index(["code", "date"]).sort_index()
    at = lambda c, day: x.loc[(c, pd.Timestamp(day))]  # noqa: E731
    # ST 由公告里的简称还原
    assert at("sh600000", "2016-05-02")["st"] == False and at("sh600000", "2016-05-03")["st"] == True  # noqa: E712
    assert at("sh600000", "2016-08-01")["st"] == False  # noqa: E712
    assert at("sh600000", "2016-05-03")["probe_events"] == 1 and at("sh600000", "2017-05-05")["probe_events"] == 0
    # 2016 年 6 月以前没有估值，用 归母权益/每股净资产 × 股价；之后用估值按复权价推算
    split = pd.bdate_range(START, periods=351)[-1]  # 这天 10 送 10，股本翻倍而市值不跳
    for day, shares in ((split - pd.Timedelta(days=3), 1e9), (split, 2e9)):
        a = at("sz000001", day)
        assert a["total_mv"] / a["close"] == pytest.approx(shares, rel=0.01)
    b = d[(d["code"] == "sz000001") & (d["date"] > "2016-07-01")]
    ratio = b["total_mv"] / (b["close"] * b["hfq"])
    change = (ratio / ratio.iloc[0]).round(9).groupby(b["date"].dt.to_period("M")).nunique()
    assert (change <= 2).all()
    # 财务从公告日起可见
    q3 = date(2016, 9, 30) + timedelta(days=25 + 1)
    assert at("sz000001", q3 - timedelta(days=1))["report_date"] == pd.Timestamp("2016-06-30")
    assert at("sz000001", q3)["report_date"] == pd.Timestamp("2016-09-30")
    assert at("sh688001", "2017-01-16")["forecast_loss"] == 1  # 年报出来前按预告
    assert at("sh688001", "2017-02-06")["forecast_loss"] == 0
    assert at("sh600000", "2017-02-08")["unlock30"] == pytest.approx(0.2)
    assert at("sh600000", "2017-03-10")["unlock30"] == 0
    assert market["stocks"].max() == 4 and market["erp"].notna().any()
    assert not d.select_dtypes("number").isin([np.inf, -np.inf]).any().any()


def test_baostock_compare():
    from tools.baostock_check import compare

    ours = pd.DataFrame({"code": "sz000001", "date": ["2020-01-02", "2020-01-03", "2020-01-06"], "st": [False, True, True]})
    theirs = pd.DataFrame({"code": "sz000001", "date": ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-08"],
                           "tradestatus": ["1", "1", "0", "1", "0"], "isST": ["0", "0", "1", "1", "1"]})
    d = compare(ours, theirs)
    assert d["kind"].tolist() == ["ST 不一致", "我们有成交，它没有", "它有成交，我们没有"]
