"""数据底座的离线测试：用假数据源，不联网。"""

from datetime import date, datetime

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
        self.ex_day = None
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


class FakeSources:
    def __init__(self, day):
        self.sina, self.cninfo = FakeSina([d for d in DAYS if d <= day]), FakeCninfo()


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
    src = FakeSources(D3)  # D2 没开机
    updater(db, src, D3).run(BASE)
    assert db.one("SELECT count(*) FROM daily WHERE date IN (?, ?)", [D2, D3]) == 4
    assert ("shares", "sh600001") not in src.sina.calls  # 股本没变就不重复下载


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

    from app.cli import schedule_script
    s = schedule_script("install", "21:15", Path("C:/Py/python.exe"), Path("D:/it's 股票"))
    assert "-WorkingDirectory 'D:/it''s 股票'" in s.replace("\\", "/") and "-StartWhenAvailable" in s
