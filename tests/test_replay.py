"""推演复盘：推演不能用到以后的行情，模拟账户账要对得上，漏记的日子补记并注明，下载不回来的数据能从备份找回。"""

import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import backup, project, service
from app.api import server
from app.backtest import forecast as F
from app.backtest import replay
from app.data.db import Database
from app.strategy.gate import market
from app.strategy.score import load_model
from app.tracking.ledger import Ledger
from tools.demo import make


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    return folder, make(folder)


@pytest.fixture
def home(world, monkeypatch):
    monkeypatch.setenv("STOCK_DATA_DIR", str(world[0]))
    for f in ("ledger.sqlite", "user.sqlite"):
        (world[0] / f).unlink(missing_ok=True)
    return world[0]


def source(days: int = 1500, n: int = 40, seed: int = 3) -> F.Source:
    g = np.random.default_rng(seed)
    log = np.cumsum(g.normal(0, 0.02, (days, n)), 0).astype("float32")
    d = np.arange(np.datetime64("2018-01-01"), np.datetime64("2018-01-01") + np.timedelta64(days, "D"))
    return F.Source(d, np.array([f"c{i:02d}" for i in range(n)]), np.ones((days, n), bool), log, F.volatility(log), {"a": g.normal(size=(days, n)).astype("float32")})


def test_forecast_ignores_everything_after_the_day():
    s, t = source(), 1200
    lib, cols = F.library(s, 5), np.arange(5)
    assert t > F.BASE, "标准化只用最早 900 天，推演日要在这之后"
    a = F.run(s, lib, t, cols)
    assert (lib.end[a["pick"]] <= s.days[t]).all(), "相似时刻的“后来”必须在推演日前走完"
    log = s.log.copy()
    log[t + 1:] += 5 * np.random.default_rng(9).normal(size=log[t + 1:].shape)  # 把以后的行情改得面目全非
    other = F.Source(s.days, s.codes, s.ok, log, F.volatility(log), {"a": np.where(np.arange(len(log))[:, None] > t, 99, s.extra["a"]).astype("float32")})
    b = F.run(other, F.library(other, 5), t, cols)
    for k in ("mid", "low", "high", "up"):
        np.testing.assert_allclose(a[k], b[k], rtol=1e-4, atol=1e-5)
    assert (a["low"] <= a["mid"]).all() and (a["mid"] <= a["high"]).all()
    assert not np.allclose(a["actual"], b["actual"])


def test_similar_moments_are_spread_over_days():
    s = source()
    p = F.run(s, lib := F.library(s, 5), 1400, np.array([0]))["pick"][0]
    assert len(set(p)) == F.NEAREST and pd.Series(lib.day[p]).value_counts().max() <= F.PER_DAY


def test_accuracy_counts_only_finished_days():
    f = {k: np.full((4, F.AHEAD), v) for k, v in {"mid": 0.0, "mean": 0.01, "low": -0.05, "high": 0.05}.items()}
    f["actual"] = np.repeat(np.array([[0.02], [-0.10], [0.04], [np.nan]]), F.AHEAD, 1)
    r = F.accuracy(np.arange(4), f, 20)
    assert r["n"] == 3 and r["cover"] == pytest.approx(2 / 3) and r["error"] == pytest.approx(0.16 / 3)


def test_project_page_matches_a_direct_run(home, monkeypatch):
    monkeypatch.setattr(F, "NEAREST", 20)
    monkeypatch.setattr(project, "experience", lambda: lib)
    d, s = project._stock("sh600003", 200)
    p = replay.load_panel(d["date"].iloc[0].date(), d["date"].iloc[-1].date(), unseal=True)
    lib = F.library(F.stocks(p), 5)
    monkeypatch.setattr(F.nearest, "__defaults__", (20,))
    r = project.project("sh600003", 80)
    assert len(r["days"]) == 80 == len(r["mid"]) == len(r["actual"]) and np.isnan(r["actual"][-1]) and np.isfinite(r["actual"][0])
    close = dict(zip(r["bars"]["dates"], r["bars"]["close"]))
    now, later = r["days"][0], r["bars"]["dates"][r["bars"]["dates"].index(r["days"][0]) + F.AHEAD]
    assert r["actual"][0] == pytest.approx(close[later] / close[now] - 1, abs=1e-3)


def test_simulated_account_adds_up(home, monkeypatch):
    monkeypatch.setattr(replay, "START", market()["date"].iloc[-120].date())
    monkeypatch.setattr(replay, "WARMUP", market()["date"].iloc[0].date())
    monkeypatch.setattr(replay.replay, "__defaults__", (None, None, 100_000))
    monkeypatch.setattr(replay.data, "__defaults__", (replay.START, None, print))
    (home / "replay.json").unlink(missing_ok=True)
    r = replay.refresh()
    assert r["trades"] and len(r["dates"]) == len(r["equity"]) == len(r["hs300"]) == 120
    floating = sum(x["value"] - x["cost"] for x in r["open"])
    assert sum(x["pnl"] for x in r["trades"]) + floating == pytest.approx((r["equity"][-1] - 1) * r["cash"], abs=60)
    for x in r["trades"]:
        assert x["buy"] < x["sell"] and len(x["buy"]) == 10 and x["worst"] <= x["ret"] <= x["best"] and x["reason"]
    monkeypatch.setattr(replay, "replay", lambda *_: pytest.fail("行情没变不该重算"))
    assert replay.refresh() == r
    with TestClient(server.create("k"), base_url="http://127.0.0.1", headers={"x-token": "k"}) as c:
        assert c.get("/api/replay").json()["trades"][0]["name"].startswith("测试")
        x = r["trades"][0]
        d = c.get(f"/api/trade/{x['code']}?buy={x['buy']}&sell={x['sell']}").json()
        assert {x["buy"], x["sell"]} <= set(d["dates"])
        assert c.get("/api/accuracy").json()["2026"]["20"]["n"] > 6000
        assert c.get("/api/project/abc").status_code == 400


def test_missed_days_are_added_and_marked(home):
    days, m = [x.date() for x in market()["date"].tail(6)], load_model()
    assert service.catch_up(m) == 0, "从没记过账就没有可补的"
    with Ledger() as b:
        b.record(days[1], m.name, m.version, "测试", 1.0, 0, [])
    assert service.catch_up(m) == 3 and service.catch_up(m) == 0
    with Ledger() as b:
        runs = dict(b.con.execute("SELECT day, note FROM runs").fetchall())
        assert runs == {days[1].isoformat(): "", **{d.isoformat(): "补记" for d in days[2:5]}} and b.verify() is None


def test_daily_snapshots_survive_a_lost_database(home):
    f = backup.backup()
    with Database() as db:
        before = db.df("SELECT * FROM concept_member ORDER BY ALL")
        db.con.execute("DELETE FROM concept_member WHERE concept = '免税店'")
        db.con.execute("DELETE FROM news")
    backup.restore(f.read_bytes())
    backup.restore(f.read_bytes())  # 恢复两次也不会重复
    with Database(schema=False) as db:
        pd.testing.assert_frame_equal(db.df("SELECT * FROM concept_member ORDER BY ALL"), before)
        assert db.one("SELECT count(*) FROM news") == 2


def test_automatic_backup_runs_weekly_and_keeps_four(home):
    folder = home / "backup"
    said = []
    for _ in range(6):
        for x in folder.glob("stock-backup-auto-*.zip"):
            t = x.stat().st_mtime - 8 * 86400
            os.utime(x, (t, t))
        backup.weekly_backup(said.append)
    backup.weekly_backup(said.append)
    assert len(said) == 6 and len(list(Path(folder).glob("stock-backup-auto-*.zip"))) == backup.KEEP
