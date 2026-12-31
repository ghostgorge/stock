"""数据底座的离线测试：用假数据源，不联网。"""

import time
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from app import config
from app.codes import board, is_old_bj, normalize
from app.data.check import FAIL, local_checks
from app.data.db import Database
from app.data.http import FetchError, Http, NotFound, SourceDown
from app.data.sources.aks import number
from app.data.sources.cninfo import Cninfo
from app.data.sources.eastmoney import FINANCE, VALUATION, EastMoney
from app.data.sources.sina import Sina
from app.data.update import Updater, is_settled, quarter_ends, target_day

DAYS = [d.date() for d in pd.bdate_range("2014-12-29", "2015-03-31")]
T = pd.Timestamp


def bars(days, closes, volume=1000.0):
    return pd.DataFrame({"date": pd.to_datetime(days), "open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": volume, "amount": 1e4})


class FakeSina:
    """sh600001 普通；sz000002 在 D2 除权 10 送 10；sh600003 已退市；bj430001 是旧代码。"""

    def __init__(self, days):
        self.days, self.calls, self.fail, self.die_after = days, [], set(), None
        self.names = {"sh600001": "甲", "sz000002": "乙"}
        self.ex_day = self.recent_dies = None
        self.cap = {"sh600001": 1e6, "sz000002": 1e6}

    def close_of(self, code, d):
        if code == "sz000002" and self.ex_day and d >= self.ex_day:
            return 5.0
        return 10.0

    def bars(self, code):
        self.calls.append(("bars", code))
        if self.die_after is not None and len(self.calls) > self.die_after:
            raise SourceDown("断网")
        if code in self.fail:
            raise FetchError("超时")
        if code == "sz301999":
            return bars([], [])
        days = [d for d in self.days if d <= date(2015, 1, 20)] if code == "sh600003" else self.days
        return bars(days, [self.close_of(code, d) for d in days])

    def recent(self, code, n):
        self.calls.append(("recent", code))
        if self.recent_dies and len([c for c in self.calls if c[0] == "recent"]) > self.recent_dies:
            time.sleep(0.2)  # 让前一只先存好
            raise SourceDown("断网")
        days = self.days[-n:]
        return bars(days, [self.close_of(code, d) for d in days]).drop(columns="amount")

    def factors(self, code):
        self.calls.append(("factors", code))
        d = pd.DataFrame({"date": [T("1900-01-01")], "factor": [1.0]})
        if code == "sz000002" and self.ex_day:
            d.loc[1] = [T(self.ex_day), 2.0]
        return d

    def shares(self, code):
        self.calls.append(("shares", code))
        return pd.DataFrame({"date": [T("2010-01-01")], "float_shares": [self.cap[code]]})

    def snapshot(self):
        d, p = self.days[-1], self.days[-2]
        rows = []
        for c, n in self.names.items():
            px, pre = self.close_of(c, d), self.close_of(c, p)
            if self.ex_day == d and c == "sz000002":
                pre = 5.0
            rows.append([c, n, px, px, px, px, 1000.0, 1e4, pre, self.cap[c]])
        return pd.DataFrame(rows, columns=["code", "name", "open", "high", "low", "close", "volume", "amount",
                                           "preclose", "float_shares"])

    def calendar(self):
        return DAYS


class FakeCninfo:
    def codes(self):
        c = ["sh600001", "sz000002", "sh600003", "sz301999", "bj430001"]
        return pd.DataFrame({"code": c, "name": ["甲", "乙", "丙退", "未上市", "旧"], "org_id": c,
                             "cdr": False})


class FakeTencent:
    """收盘价和新浪一致；wrong 里的除外。除权标记总是漏，靠东财发现。"""

    def __init__(self, sina):
        self.sina, self.wrong, self.block = sina, set(), 1

    def recent(self, code, n):
        days = self.sina.days[-n:]
        px = [self.sina.close_of(code, d) + (1 if code in self.wrong else 0) for d in days]
        return pd.DataFrame({"date": pd.to_datetime(days), "close": px, "ex": False,
                             "amount": [p * 1000 * self.block for p in px]})


class FakePreclose:
    def __init__(self, sina):
        self.sina = sina

    def preclose(self, day):
        p = max(d for d in self.sina.days if d < day)
        return {c: 5.0 if (c, day) == ("sz000002", self.sina.ex_day) else self.sina.close_of(c, p) for c in self.sina.names}


class FakeSources:
    def __init__(self, day):
        self.sina, self.cninfo = FakeSina([d for d in DAYS if d <= day]), FakeCninfo()
        self.tencent, self.em = FakeTencent(self.sina), FakePreclose(self.sina)


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "t.duckdb") as d:
        yield d


def updater(db, src, day):
    return Updater(db, src, now=datetime(day.year, day.month, day.day, 20), workers=1, say=lambda _: None)


D1, D2, D3 = date(2015, 3, 2), date(2015, 3, 3), date(2015, 3, 4)
BASE = ["calendar", "securities", "daily"]


def test_first_download(db):
    src = FakeSources(D1)
    assert set(updater(db, src, D1).run(BASE).values()) == {"完成"}
    assert db.one("SELECT count(*) FROM daily WHERE code = 'bj430001'") == 0  # 旧代码不入库
    assert db.one("SELECT max(date) FROM daily WHERE code = 'sh600003'") == date(2015, 1, 20)
    assert db.one("SELECT min(date) FROM daily WHERE code = 'sh600001'") == date(2014, 12, 31)  # 多留一行算昨收
    assert db.done("daily")["sh600003"][1] == "final"
    assert db.done("daily")["sz301999"][1] == "empty"
    assert db.meta("daily_day") == str(D1)


def test_next_day_uses_snapshot_and_handles_ex_right(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D2)
    src.sina.ex_day = D2
    assert updater(db, src, D2).run(BASE)["daily"] == "完成"
    # 已有股票只追加一行；除权的那只刷新了因子
    assert ("factors", "sz000002") in src.sina.calls and ("factors", "sh600001") not in src.sina.calls
    k = db.df("SELECT * FROM kline WHERE code = 'sz000002' ORDER BY date").iloc[-1]
    assert (k["close"], k["preclose"], k["hfq"]) == (5.0, 5.0, 2.0)
    assert k["turnover"] == pytest.approx(0.001)
    assert db.one("SELECT count(*) FROM daily WHERE date = ?", [D2]) == 2


def test_dirty_rows_are_dropped(db):
    updater(db, FakeSources(D1), D1).run(["calendar"])
    d = bars([date(2015, 2, 27), date(2015, 2, 28), D1], [10.0, 10.0, 10.0])  # 2 月 28 日是周六
    d.loc[2, "volume"] = 0
    assert updater(db, FakeSources(D1), D1)._clean(d)["date"].tolist() == [T("2015-02-27")]


def test_wrong_snapshot_shares_are_not_stored(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D2)
    snap = src.sina.snapshot()
    snap["float_shares"] = 5e5  # 快照的股本错了，股本接口仍是 100 万股
    src.sina.snapshot = lambda: snap
    updater(db, src, D2).run(BASE)
    assert ("shares", "sh600001") in src.sina.calls
    assert db.df("SELECT DISTINCT float_shares FROM shares")["float_shares"].tolist() == [1e6]


def test_missed_days_are_backfilled(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D3)  # D2 没开机，当天还有一只除权
    src.sina.ex_day = D2
    assert updater(db, src, D3).run(BASE)["daily"] == "完成"
    assert db.one("SELECT count(*) FROM daily WHERE date IN (?, ?)", [D2, D3]) == 4
    assert {f for f, _ in src.sina.calls if f in ("recent", "factors", "shares")} == {"recent", "factors"}
    assert ("bars", "sz000002") not in src.sina.calls[:-2]  # 没有重下全部历史，最后两次是核对快照的日期
    assert ("factors", "sh600001") not in src.sina.calls  # 没除权的不查
    k = db.df("SELECT * FROM kline WHERE code = 'sz000002' ORDER BY date").set_index("date")
    assert (k.loc[T(D2), "preclose"], k.loc[T(D2), "hfq"], k.loc[T(D3), "preclose"]) == (5.0, 2.0, 5.0)
    assert k.loc[T(D2), "amount"] == 5e3  # 成交额来自腾讯


def test_missed_day_filled_in_daytime(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D3)
    src.sina.cap["sh600001"] = 2e6  # 期间有解禁
    u = Updater(db, src, now=datetime(D3.year, D3.month, D3.day, 10), workers=1, say=lambda _: None)  # 盘中，今天的还没定
    assert u.day == D2 and u.run(BASE)["daily"] == "完成"
    assert db.one("SELECT max(date) FROM daily") == D2 and db.meta("daily_day") == str(D2)
    assert not [c for f, c in src.sina.calls if f == "bars" and c in src.sina.names]
    assert db.one("SELECT max(float_shares) FROM shares") == 2e6
    src = FakeSources(D3)
    src.sina.cap["sh600001"] = 2e6
    assert updater(db, src, D3).run(BASE)["daily"] == "完成"  # 晚上再更新，只追加当天
    assert not [c for f, c in src.sina.calls if f == "recent"] and db.meta("daily_day") == str(D3)


@pytest.mark.parametrize("broken", ["腾讯对不上", "含大宗交易", "因子没更新", "东财取不到"])
def test_doubtful_gap_goes_to_full_download(db, broken):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D3)
    if broken == "腾讯对不上":
        src.tencent.wrong = {"sz000002"}
    elif broken == "含大宗交易":
        src.tencent.block = 3
    elif broken == "因子没更新":
        src.em.preclose = lambda day: {"sh600001": 10.0, "sz000002": 9.0}
    else:
        def fail(day):
            raise FetchError("不完整")
        src.em.preclose = fail
    assert updater(db, src, D3).run(BASE)["daily"] == "完成"
    assert ("bars", "sz000002") in src.sina.calls
    assert db.one("SELECT count(*) FROM daily WHERE date IN (?, ?)", [D2, D3]) == 4


def test_interrupted_gap_resumes(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D3)
    src.sina.recent_dies, src.sina.die_after = 1, 0  # 补完一只后断网
    assert updater(db, src, D3).run(["daily"])["daily"] == "失败"
    assert sorted(x[1] for x in db.done("daily").values()).count("filled") == 1
    src = FakeSources(D3)
    assert updater(db, src, D3).run(["daily"])["daily"] == "完成"
    assert len([c for f, c in src.sina.calls if f == "recent"]) == 1  # 只补剩下的那只


def test_long_gap_downloads_everything(db, monkeypatch):
    monkeypatch.setattr(config, "MAX_GAP", 1)
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(date(2015, 3, 5))
    updater(db, src, date(2015, 3, 5)).run(BASE)
    assert not [c for f, c in src.sina.calls if f == "recent"] and ("bars", "sh600001") in src.sina.calls


def test_resume_after_network_loss(db):
    src = FakeSources(D1)
    src.sina.die_after = 3
    r = updater(db, src, D1).run(BASE)
    assert r["daily"] == "失败"
    saved = set(db.done("daily"))
    assert saved and db.meta("daily_day") is None
    src = FakeSources(D1)
    assert updater(db, src, D1).run(["daily"])["daily"] == "完成"
    assert not {c for f, c in src.sina.calls if f == "bars"} & (saved - {"sz301999"})  # 已完成的不重下


def test_failed_stock_is_repaired_next_day(db):
    config_min = config.MIN_COVERAGE
    config.MIN_COVERAGE = 0.5
    try:
        src = FakeSources(D1)
        src.sina.fail = {"sh600001"}
        updater(db, src, D1).run(BASE)
        updater(db, FakeSources(D2), D2).run(BASE)
    finally:
        config.MIN_COVERAGE = config_min
    assert db.one("SELECT count(*) FROM daily WHERE code = 'sh600001' AND date IN (?, ?)", [D1, D2]) == 2


def test_wrong_day_snapshot_is_rejected(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D1)  # 日历已到 D2，但源站仍是 D1 的数据
    assert updater(db, src, D2).run(["daily"])["daily"] == "失败"
    assert db.one("SELECT count(*) FROM daily WHERE date = ?", [D2]) == 0


def test_rerun_same_day_changes_nothing(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    n = db.one("SELECT count(*) FROM daily")
    src = FakeSources(D1)
    updater(db, src, D1).run(BASE)
    assert db.one("SELECT count(*) FROM daily") == n
    assert {c for f, c in src.sina.calls if f == "bars"} <= {"sz301999"}


def test_shrinking_list_is_rejected(db):
    updater(db, FakeSources(D1), D1).run(BASE)
    src = FakeSources(D2)
    del src.sina.names["sz000002"]
    assert updater(db, src, D2).run(["securities"])["securities"] == "失败"
    assert db.one("SELECT status FROM securities WHERE code = 'sz000002'") == "在市"


def test_step_crash_does_not_stop_others(db):
    src = FakeSources(D1)
    src.cninfo = None
    r = updater(db, src, D1).run(["calendar", "securities", "index"])
    assert r["securities"] == "失败" and "index" in r


def finance_rows(profit, notice="2015-04-20"):
    d = {"code": ["sh600001"], "report_date": [date(2015, 3, 31)], "notice_date": [date.fromisoformat(notice)],
         "update_date": [date.fromisoformat(notice)], "org_type": ["通用"], **{c: [None] for c in FINANCE.values()}}
    return pd.DataFrame(d | {"net_profit": [profit]})


def test_finance_keeps_revisions(db):
    p = date(2015, 3, 31)
    src = FakeSources(D1)
    updater(db, src, D1).run(["calendar"])
    for day, profit in ((date(2015, 4, 21), 100.0), (date(2015, 4, 22), 100.0), (date(2016, 4, 1), 80.0)):
        u = updater(db, src, D1)
        u.now = datetime(day.year, day.month, day.day)
        u._save_finance(p, finance_rows(profit))
    d = db.df("SELECT net_profit, effective_date FROM finance_pit ORDER BY effective_date")
    assert d["net_profit"].tolist() == [100.0, 80.0]
    assert d["effective_date"].tolist() == [T("2015-04-20"), T("2016-04-01")]  # 旧数字按公告日，修订按发现日


def test_target_day_and_settled():
    days = [date(2015, 3, 2), date(2015, 3, 3)]
    at = lambda d, h: datetime(2015, 3, d, h)  # noqa: E731
    assert target_day(days, at(3, 10)) == days[0] and target_day(days, at(3, 18)) == days[1]
    assert target_day(days, at(8, 10)) == days[1]
    assert is_settled(set(days), at(3, 7)) and not is_settled(set(days), at(3, 15))
    assert is_settled(set(days), at(3, 18)) and is_settled(set(days), at(8, 12))


def test_codes():
    assert normalize("600519.SH") == normalize("600519") == "sh600519"
    assert normalize("920819") == "bj920819" and is_old_bj("bj830779") and not is_old_bj("bj920819")
    assert [board(c) for c in ("sh688001", "sz301001", "bj920000", "sz002001")] == ["科创板", "创业板", "北交所", "主板"]
    with pytest.raises(ValueError):
        normalize("900901")


def test_number():
    assert number("1.13亿") == pytest.approx(1.13e8) and number("-6601.71万") == pytest.approx(-6.60171e7)
    assert number("6.62%") == 6.62 and number("-") is None


def test_quarter_ends():
    assert quarter_ends(date(2015, 1, 1), date(2015, 9, 30)) == [date(2015, 3, 31), date(2015, 6, 30), date(2015, 9, 30)]


# ---- 数据源解析 ----
class FakeHttp:
    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def json(self, method, url, **kw):
        self.calls.append(kw)
        return self.fn(kw)

    def get(self, url, **kw):
        return type("R", (), {"text": self.fn(kw)})()


def test_eastmoney_detects_truncated_pages():
    row = {"SECURITY_CODE": "600519", "BOARD_NAME": "白酒", **{k: 1 for k in VALUATION}}
    em = EastMoney(FakeHttp(lambda _: {"result": {"data": [row], "count": 2, "pages": 1}}))
    with pytest.raises(FetchError, match="应有 2 行"):
        em.valuation(D1)


def test_cninfo_splits_peak_days():
    """总数超过 3000 时，第 101 页会重复第 1 页，必须按板块拆分。"""
    def reply(kw):
        q = kw["data"]
        total = {"szmb": 40}.get(q.get("plate"), 0) if "plate" in q else 3010
        page = q["pageNum"] if q["pageNum"] <= 100 else 1
        base = 90000 if "plate" in q else 0
        ids = [base + (page - 1) * 30 + i for i in range(30) if (page - 1) * 30 + i < total]
        return {"totalAnnouncement": total, "announcements": [
            {"announcementId": str(i), "announcementTime": 1425340800000, "announcementTitle": "a<em>b</em>",
             "secCode": "600001", "secName": "甲", "adjunctUrl": "x.PDF", "announcementType": ""} for i in ids]}
    http = FakeHttp(reply)
    d, total = Cninfo(http).notices(D1)
    assert total == 3010 and len(d) == 3040 and d["id"].is_unique
    assert max(c["data"]["pageNum"] for c in http.calls) == 100
    assert d["title"].iloc[0] == "ab"


def test_sina_shares_and_factors():
    s = Sina(FakeHttp(lambda _: "/*x*/\nvar x=([{date:\"2015-01-05\",amount:7150},{\"date\":\"2015-02-05\",\"amount\":\"\"}]);"))
    assert s.shares("sh600519")["float_shares"].tolist() == [71500000.0]
    assert Sina(FakeHttp(lambda _: "var x=(null);")).shares("sh600087").empty
    f = Sina(FakeHttp(lambda _: 'var a={"total":1,"data":[{"d":"1900-01-01", "f":"1.5"}]}\n/* {} */')).factors("x")
    assert f["factor"].tolist() == [1.5]


def test_stock_without_any_bars_does_not_stop_the_download(db):
    """全市场总有十几只刚上市或尚未上市的股票没有行情。用真实的解析代码，不能只用假数据源。"""
    s = Sina(FakeHttp(lambda _: ""))
    s.decode = lambda _: []
    empty = s.bars("sz301698")
    assert empty.empty and pd.api.types.is_datetime64_any_dtype(empty["date"])
    src = FakeSources(D1)
    src.sina.names["sz301698"] = "新股"
    src.sina.cap["sz301698"] = 1e6
    real = src.sina.bars
    src.sina.bars = lambda c: empty if c == "sz301698" else real(c)
    updater(db, src, D1).run()
    assert db.one("SELECT count(DISTINCT code) FROM daily") >= 2
    assert db.done("daily")["sz301698"][1] == "empty"


def test_one_odd_stock_does_not_stop_the_others(db):
    src = FakeSources(D1)
    src.sina.names |= {"sz301698": "怪"}
    src.sina.cap["sz301698"] = 1e6
    real = src.sina.bars
    src.sina.bars = lambda c: None if c == "sz301698" else real(c)
    updater(db, src, D1).run()
    assert db.one("SELECT count(DISTINCT code) FROM daily") >= 2 and "sz301698" not in db.done("daily")


# ---- 联网 ----
def fake_session(http, replies):
    class S:
        def request(self, *a, **k):
            x = replies.pop(0)
            if isinstance(x, Exception):
                raise x
            return type("R", (), {"status_code": x, "ok": x < 400})()
    http._session = lambda: S()


def test_http_retries_then_succeeds():
    import requests
    h = Http(interval=0, backoff=0)
    fake_session(h, [requests.ConnectionError(), 502, 200])
    assert h.get("https://a.com/x").status_code == 200


def test_http_stops_at_once_when_blocked():
    h = Http(interval=0, backoff=0)
    left = [456, 200, 200]
    fake_session(h, left)
    with pytest.raises(SourceDown):
        h.get("https://a.com/x")
    with pytest.raises(SourceDown):
        h.get("https://a.com/y")
    assert len(left) == 2  # 被封后没有再发请求
    fake_session(h, [404])
    with pytest.raises(NotFound):
        h.get("https://b.com/x")  # 其他网站不受影响


def test_checks_fail_on_empty_and_stale(db):
    assert local_checks(db)[0].level == FAIL
    updater(db, FakeSources(D1), D1).run(BASE)
    now = datetime(2015, 3, 10, 20)
    assert {x.name: x.level for x in local_checks(db, now)}["日线新鲜度"] == FAIL


def test_schedule_script_quotes_paths():
    from pathlib import Path

    from app.schedule import script
    s = script("install", "21:15", Path("C:/Py/python.exe"), "-m app update", Path("D:/it's 股票"))
    assert "-WorkingDirectory 'D:/it''s 股票'" in s.replace("\\", "/") and "-StartWhenAvailable" in s and "-Argument '-m app update'" in s


# ---- P2 数据步骤 ----
class FakeEM:
    """按日期区间返回一行；fail 里的起始日报错。"""

    def __init__(self):
        self.asked, self.fail = [], set()

    def table(self, name, start, end):
        self.asked.append(start)
        if start in self.fail:
            raise FetchError("断网")
        return pd.DataFrame({"code": ["sh600000"], "date": [end], "ratio": [float(end.month)]})


def test_series_resumes_and_rechecks_recent(db):
    u = updater(db, FakeSources(DAYS[-1]), DAYS[-1])
    em = u.src.em = FakeEM()
    u.run(["calendar"])
    spans = {date(2015, m, 1): (date(2015, m, 1), date(2015, m, 28)) for m in (1, 2, 3)}
    em.fail = {date(2015, 2, 1)}
    with pytest.raises(FetchError):
        u._series("unlock", spans, "date", {date(2015, 3, 1)})
    em.fail, em.asked = set(), []
    u._series("unlock", spans, "date", {date(2015, 3, 1)})
    assert em.asked == [date(2015, 2, 1)]  # 只补失败的
    assert db.one("SELECT count(*) FROM unlock") == 3
    u.day += timedelta(days=1)
    em.asked = []
    u._series("unlock", spans, "date", {date(2015, 3, 1)})
    assert em.asked == [date(2015, 3, 1)]  # 第二天只复查近期
    assert db.one("SELECT count(*) FROM unlock") == 3  # 替换而不是重复


def test_st_history_is_located_from_notice_names(db):
    """只知道 1 月是普通名称、6 月是 ST，细查公告后定位到改名那天。"""
    u = updater(db, FakeSources(DAYS[-1]), DAYS[-1])
    u.run(["calendar"])
    db.add("securities", pd.DataFrame([{"code": "sh600001", "name": "ST甲", "status": "在市", "org_id": "x"}]))
    db.add("risk_events", pd.DataFrame([
        {"id": "1", "code": "600001", "name": "甲股份", "time": pd.Timestamp("2015-01-10 18:00")},
        {"id": "2", "code": "600001", "name": "*ST甲", "time": pd.Timestamp("2015-06-10 18:00")}]))
    asked = []
    seen = [(date(2015, m, d), "*ST甲" if (m, d) >= (4, 30) else "甲股份")
            for m, d in ((1, 20), (2, 3), (4, 21), (4, 30), (5, 6), (5, 29))]

    def names(code, org, a, b):
        asked.append((code, org, a, b))
        rows = [x for x in seen if a <= x[0] <= b]
        return pd.DataFrame({"code": code, "date": [x[0] for x in rows], "name": [x[1] for x in rows]})

    u.src.cninfo.names = names
    assert u.run(["st_names"]) == {"st_names": "完成"}
    assert len(asked) <= 9
    assert db.con.execute("SELECT start_date, end_date FROM st_period").fetchall() == [
        (date(2015, 4, 30), date(9999, 12, 31))]
    n = len(asked)
    u.run(["st_names"])
    assert len(asked) == n  # 缩小后的区间不再重复查


def test_eastmoney_table_maps_columns():
    row = {"SECURITY_CODE": "600000", "FREE_DATE": "2025-06-03 00:00:00", "FREE_SHARES_TYPE": "首发",
           "CURRENT_FREE_SHARES": "12.5", "FREE_RATIO": 0.1, "TOTAL_RATIO": 0.05}
    http = FakeHttp(lambda kw: {"result": {"data": [row, {**row, "SECURITY_CODE": "900901"}], "pages": 1, "count": 2}})
    d = EastMoney(http).table("unlock", date(2025, 6, 1), date(2025, 6, 30))
    assert d.to_dict("records") == [{"code": "sh600000", "date": date(2025, 6, 3), "kind": "首发", "shares": 12.5,
                                     "ratio": 0.1, "total_ratio": 0.05}]
