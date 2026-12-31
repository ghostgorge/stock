"""持仓卖出提醒：该提醒的不漏，不重复打扰，没查成也要说。用假数据，不联网。"""

from datetime import date, datetime
from xml.dom.minidom import parseString

import pandas as pd
import pytest

from app import alerts, config, schedule, windows
from app.api import server
from app.data.db import Database
from app.strategy.gate import market
from app.strategy.pick import judge, run_day
from app.strategy.score import load_model
from app.user import User
from tools.demo import make


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("alerts")
    return folder, make(folder)


@pytest.fixture
def home(world, monkeypatch):
    monkeypatch.setenv("STOCK_DATA_DIR", str(world[0]))
    (world[0] / "user.sqlite").unlink(missing_ok=True)
    days = [x.date() for x in market()["date"]]
    monkeypatch.setattr(config, "now", lambda: datetime.combine(days[-1], datetime.min.time()).replace(hour=21, minute=15))
    return days


class Box(list):
    def __call__(self, title, lines):
        self.append((title, "\n".join(lines)))


def own(code, day, key=None):
    with User() as u:
        u.save_holding(code, 1000, 10, f"{day}", key=key)
        return u.holdings()[-1]["id"]


def run(box):
    said = []
    alerts.remind(said.append, box)
    return "\n".join(said)


def test_rules_and_age(home):
    r, m = run_day(load_model()), load_model()
    top, low = r.table.index[0], r.table.index[-1]
    assert judge(r, m, top, 5)[0] == "" and judge(r, m, low, 5)[0] == "得分"
    assert judge(r, m, top, m.hold - 1)[0] == "" and judge(r, m, top, m.hold)[0] == "到期"
    assert judge(r, m, low, 0)[0] == "", "刚买入还没有收盘数据，不该提醒"
    assert judge(r, m, "sh999999", m.hold)[0] == "到期" and judge(r, m, "sh999999", 3)[0] == ""
    assert alerts.age(home, f"{home[-1]}", home[-1]) == 1 and alerts.age(home, f"{home[-5]}", home[-1]) == 5
    assert alerts.age(home, "2999-01-01", home[-1]) == 0


def test_due_date_matches_the_backtest(home):
    """回测里第 entry 天买入，第 entry + hold 天开盘卖出，所以提醒应在前一天收盘后发出。"""
    m = load_model()
    entry = len(home) - m.hold  # 今天是买入后第 hold - 1 天的收盘，持有满 hold 日
    assert alerts.age(home, f"{home[entry]}", home[-1]) == m.hold
    assert alerts.age(home, f"{home[entry + 1]}", home[-1]) == m.hold - 1


def test_one_notice_a_day_until_sold(home, world, monkeypatch):
    r, box = run_day(load_model()), Box()
    top, low = r.table.index[0], r.table.index[-1]
    own(top, home[-3])
    assert "没有新的卖出提醒" in run(box) and not box
    key = own(low, home[-3])
    run(box)
    run(box)  # 同一天更新两次只提醒一次
    assert len(box) == 1 and box[0][0] == "1 只持仓触发卖出规则" and "测试" in box[0][1] and "开盘卖出" in box[0][1]
    assert "1000" not in box[0][1], "通知会显示在锁屏上，不能有股数"
    with User() as u:  # 假装是昨天触发、昨天提醒过的
        u.con.execute("UPDATE alerts SET day = ?, told = ?", [f"{home[-2]}", f"{home[-2]}"])
        u.con.commit()
    run(box)
    assert len(box) == 2 and "已触发，还没卖" in box[1][1]
    with User() as u:
        u.drop_holding(key)
        assert not u.alerts()
    own(top, home[-3])  # 编号会重复使用，不能沿用旧提醒
    run(box)
    assert len(box) == 2


def test_missed_days_are_checked_and_signals_do_not_fade(home):
    """中间几天没开软件：那几天触发过的要补上，哪怕今天得分又回来了。"""
    m, box = load_model(), Box()
    now, past = run_day(m), {d: run_day(m, d) for d in home[-20:-1]}
    code, first = next((c, d) for c in now.table.index if not judge(now, m, c, 5)[0] for d in past if judge(past[d], m, c, 5)[0])
    key = own(code, home[-25])
    with User() as u:
        u.set_note("checked", f"{home[home.index(first) - 1]}")
    run(box)
    assert f"{first:%m-%d} 已触发，还没卖" in box[0][1]
    from app.api.views import Views

    h = Views().holdings()["holdings"][0]
    assert h["action"] == "卖出" and f"{first:%m-%d} 收盘时已触发" in h["advice"] and not h["muted"]
    own(code, home[-1], key)  # 改了买入日，之前的提醒作废
    assert Views().holdings()["holdings"][0]["action"] == "持有"


def test_mute_only_covers_that_rule(home):
    from fastapi.testclient import TestClient

    r, box = run_day(load_model()), Box()
    key = own(r.table.index[-1], home[-3])
    with TestClient(server.create("t"), base_url="http://127.0.0.1", headers={"x-token": "t"}) as c:
        assert c.post(f"/api/holding/{key}/mute/true", json={}).status_code == 200
        h = c.get("/api/holdings").json()["holdings"][0]
        assert h["action"] == "卖出" and h["muted"] and not c.get("/api/today").json()["sell"]
        run(box)
        assert not box
        with User() as u:
            u.add_alerts([(key, "否决", f"{home[-1]}", "净资产为负")])
        run(box)
        assert len(box) == 1 and "净资产为负" in box[0][1]
        c.post(f"/api/holding/{key}/mute/true", json={})
        c.post(f"/api/holding/{key}/mute/false", json={})
        assert c.get("/api/today").json()["sell"][0]["code"] == r.table.index[-1]
        assert c.post("/api/settings", json={"notify": False}).status_code == 200 and c.get("/api/settings").json()["notify"] is False
    with User() as u:
        u.con.execute("UPDATE alerts SET told = ''")
        u.con.commit()
    run(box)
    assert len(box) == 1, "关掉通知后不再弹"


def test_failed_notice_is_tried_again(home):
    own(run_day(load_model()).table.index[-1], home[-3])

    def broken(*_):
        raise RuntimeError("Windows 关闭了本软件的通知")

    assert "桌面通知没有弹出：Windows 关闭了" in run(broken)
    box = Box()
    run(box)
    assert len(box) == 1


def test_silence_never_means_safe(home, monkeypatch):
    """数据没更新成功时要说“没有检查”，一天一次。"""
    box = Box()
    own(run_day(load_model()).table.index[0], home[-3])
    later = next(d for d in pd.bdate_range(home[-1], periods=3).date if d > home[-1])
    monkeypatch.setattr(config, "now", lambda: datetime(later.year, later.month, later.day, 21, 15))
    run(box)
    run(box)
    assert [x[0] for x in box] == ["持仓没有检查"] and f"{later:%m-%d}" in box[0][1]
    with Database() as db:
        db.set_meta("ready", "0")
    try:
        with User() as u:
            u.set_note("stale", "")
        own(run_day(load_model()).table.index[-1], home[-3])
        run(box)
        assert [x[0] for x in box[1:]] == ["持仓没有检查"], "体检没过的数据不能用来判断"
    finally:
        with Database() as db:
            db.set_meta("ready", "1")


def test_update_always_ends_with_a_check(home, monkeypatch):
    from app import service

    calls, said = [], []
    monkeypatch.setattr("app.alerts.remind", lambda say: calls.append(1))
    monkeypatch.setattr(service, "_update", lambda say, w: True)
    assert service.update_all(said.append) and calls == [1]

    def broken(*_):
        raise RuntimeError("网络断开")

    monkeypatch.setattr(service, "_update", broken)
    with pytest.raises(RuntimeError, match="网络断开"):
        service.update_all(said.append)
    assert calls == [1, 1]
    monkeypatch.setattr("app.alerts.remind", broken)
    monkeypatch.setattr(service, "_update", lambda say, w: True)
    assert service.update_all(said.append) and "持仓提醒没有完成：网络断开" in said[-1]


def test_message_wording():
    x = [{"code": f"sh60000{i}", "day": "2026-12-30", "text": "得分低"} for i in range(5)]
    last, sell = date(2026, 12, 30), date(2026, 12, 31)
    title, (body, when) = alerts.message(x, {"sh600000": "甲"}, last, sell, datetime(2026, 12, 30, 21))
    assert title.startswith("5 只") and body.startswith("甲：得分低\n600001：") and body.endswith("还有 2 只，请打开软件查看") and when == "按规则在 12-31 开盘卖出"
    assert "尽快处理" in alerts.message(x, {}, last, sell, datetime(2026, 12, 31, 10))[1][1]


def test_toast_text_cannot_become_code():
    bad = "'); Remove-Item C:\\ <&\"$x"
    xml = windows.toast_xml(bad, [bad], "来源")
    assert parseString(xml).getElementsByTagName("text")[0].firstChild.data == bad
    assert "Remove-Item" not in windows.toast_script(xml)
    assert "%1" not in windows.launcher()
    assert "Register-ScheduledTask" in schedule.script("install", "21:15", *schedule.command())
