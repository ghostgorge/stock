"""界面后台测试：数据正确、只有本机带令牌才能访问、更新不阻塞、大模型不外泄。用假数据，不联网。"""

import io
import json
import threading
import time
import zipfile
from datetime import timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import ai, config
from app.api import server, views
from app.data.db import Database
from app.user import User
from tools.demo import make


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    return folder, make(folder)


@pytest.fixture
def client(world, monkeypatch):
    monkeypatch.setenv("STOCK_DATA_DIR", str(world[0]))
    for f in ("user.sqlite", "ledger.sqlite"):
        (world[0] / f).unlink(missing_ok=True)
    app = server.create("secret")
    with TestClient(app, base_url="http://127.0.0.1", headers={"x-token": "secret"}, raise_server_exceptions=False) as c:
        c.job, c.codes = app.state.job, world[1]
        yield c


def get(c, path):
    r = c.get("/api/" + path)
    assert r.status_code == 200, r.text
    return r.json()


# ---- 访问控制 ----
def test_only_local_requests_with_token(client):
    assert client.get("/api/status", headers={"x-token": "wrong"}).status_code == 403
    assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/").status_code == 403 and client.get("/?t=wrong").status_code == 403
    r = client.get("/?t=secret")
    assert 'content="secret"' in r.text and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert client.get("/js/app.js").status_code == 200 and client.get("/../api/server.py").status_code == 404


def test_page_files_are_complete_and_offline():
    web = Path(server.WEB)
    text = "".join(p.read_text(encoding="utf-8") for p in [web / "index.html", *web.glob("js/*.js"), *web.glob("css/*.css")])
    assert "//cdn" not in text and "@import url" not in text
    for f in ("vue.js", "echarts.js", "vue.LICENSE.txt", "echarts.LICENSE.txt", "echarts.NOTICE.txt"):
        assert (web / "vendor" / f).stat().st_size > 100


# ---- 各页数据 ----
def test_today_and_pick(client):
    s = get(client, "status")
    assert not s["empty"] and s["ready"]
    t = get(client, "today")
    assert t["gate"]["exposure"] > 0 and t["buy"] > 0 and t["themes"][0]["items"][0]["url"].startswith("https://")
    p = get(client, "pick")
    assert 0 < len(p["buy"]) <= p["rules"]["slots"]
    assert sum(x["amount"] for x in p["buy"]) <= p["capital"] * p["gate"]["exposure"]
    assert p["scored"] + sum(x["n"] for x in p["excluded"]) == p["total"]
    x = p["buy"][0]
    assert sum(x["dims"].values()) == pytest.approx(x["score"], abs=1e-3)


def test_capital_changes_the_shares(client):
    a = get(client, "pick")["buy"][0]["shares"]
    assert client.post("/api/settings", json={"capital": 1_000_000}).status_code == 200
    b = get(client, "pick")["buy"][0]["shares"]
    assert a * 9 <= b <= a * 11
    assert client.post("/api/settings", json={"capital": -5}).status_code == 422


def test_stock_page(client):
    code = client.codes[0]
    d = get(client, f"stock/{code[2:]}?days=60")
    k = d["chart"]
    assert d["name"] == "测试00" and len(k["dates"]) == len(k["close"]) == len(k["ma"]["250"]) == 60
    assert k["close"][-1] == d["close"] and sum(k["chips"]["share"]) == pytest.approx(1, abs=0.01)
    below = sum(s for p, s in zip(k["chips"]["price"], k["chips"]["share"]) if p <= d["close"])
    assert k["chips"]["winner"] == pytest.approx(below, abs=0.05)
    q = d["finance"][-1]
    assert q["q_profit"] == pytest.approx(1e8)  # 年内累计换成单季
    assert d["notices"][0]["tone"] == "偏利好" and any(x["name"] == "人工智能与算力" for x in d["themes"])
    assert client.get("/api/stock/600999").status_code == 409


def test_screen_matches_the_rules(client):
    d = client.post("/api/screen", json={"rules": [{"key": "pe", "min": 5, "max": 8}], "industry": "行业2", "sort": "pe", "down": False}).json()
    assert d["rows"] and all(5 <= x["pe"] <= 8 and x["industry"] == "行业2" for x in d["rows"])
    assert [x["pe"] for x in d["rows"]] == sorted(x["pe"] for x in d["rows"])
    assert client.post("/api/screen", json={"rules": [{"key": "不存在"}]}).status_code == 400


def test_other_pages(client):
    assert {x["concept"] for x in get(client, "concepts")["rows"]} == {"AIGC概念", "机器人概念", "创新药", "免税店"}
    assert len(get(client, "concept?name=创新药")["rows"]) == 15
    assert {t["theme"] for t in get(client, "policy")["themes"]} >= {"人工智能与算力", "医药与医疗"}
    assert get(client, "notices?text=立案")["rows"][0]["tone"] == "偏利空"
    b = get(client, "backtest")
    assert len(b["curve"]) == len(b["dates"]) == len(b["ew"]) and len(b["verdict"]) == 13
    assert get(client, "ledger")["broken"] is None
    assert get(client, "search?q=测试0")[0]["code"] in client.codes and get(client, "search?q=%20") == []


# ---- 自选和持仓 ----
def test_holdings(client):
    code, day = client.codes[3], "2020-01-02"
    body = {"code": code[2:], "shares": 1000, "cost": 10, "day": day}
    assert client.post("/api/holding", json=body).status_code == 200
    assert client.post("/api/holding", json={**body, "day": "2999-01-01"}).status_code == 400
    assert client.post("/api/holding", json={**body, "shares": 0}).status_code == 422
    client.post("/api/watch", json={"code": client.codes[0]})
    d = get(client, "holdings")
    h = d["holdings"][0]
    assert h["profit"] == pytest.approx((h["price"] - 10) * 1000) and h["action"] == "卖出" and "达到上限" in h["advice"]
    assert d["watch"][0]["notices"][0]["kind"]
    assert code not in [x["code"] for x in get(client, "pick")["buy"]]  # 已持有的不再建议买
    assert client.delete(f"/api/holding/{h['id']}").json() == {"ok": True} and not get(client, "holdings")["holdings"]


def test_export_and_backup(client, world):
    p = client.post("/api/export/pick").json()["path"]
    assert pd.read_excel(io.BytesIO(Path(p).read_bytes()), sheet_name="可以买入")["建议股数"].gt(0).all()
    p = client.post("/api/export/screen", json={"rules": [{"key": "roe_ttm", "min": 1}]}).json()["path"]
    assert "净资产收益率（%）" in pd.read_excel(p).columns
    get(client, "ledger")
    client.post("/api/watch", json={"code": client.codes[0]})
    with zipfile.ZipFile(client.post("/api/backup").json()["path"]) as z:
        assert {n for n in z.namelist() if not n.startswith("daily/")} == {"ledger.sqlite", "user.sqlite"}
        assert "daily/concept_member.parquet" in z.namelist()


def test_restore_brings_everything_back_and_rejects_bad_files(client):
    from app.service import record
    from app.tracking.ledger import Ledger

    with Database(schema=False) as db:
        record(db)
    with User() as u:
        u.add_watch(client.codes[0])
    saved = Path(client.post("/api/backup").json()["path"]).read_bytes()
    with User() as u:
        u.drop_watch(client.codes[0])
        u.add_watch(client.codes[1])
    r = client.post("/api/restore", content=saved)
    assert r.status_code == 200, r.text
    with User() as u, Ledger() as book:
        assert [x["code"] for x in u.watch()] == [client.codes[0]]
        assert len(book.picks()) and book.verify() is None
    now = client.post("/api/restore", content=Path(r.json()["kept"]).read_bytes())  # 恢复前的内容也留着，能再换回来
    assert now.status_code == 200
    with User() as u:
        assert [x["code"] for x in u.watch()] == [client.codes[1]]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("user.sqlite", b"broken")
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("../evil.txt", b"x")
    for bad in (b"hello", buf.getvalue(), other.getvalue(), saved[: len(saved) // 2]):
        assert client.post("/api/restore", content=bad).status_code == 400
    with User() as u:
        assert [x["code"] for x in u.watch()] == [client.codes[1]]


def test_first_run_chooses_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("STOCK_DATA_DIR", raising=False)
    monkeypatch.setattr(config, "home", lambda: tmp_path / "home")
    with TestClient(server.create("t"), base_url="http://127.0.0.1", headers={"x-token": "t"}) as c:
        s = c.get("/api/start").json()
        assert s["agreed"] == "" and s["can_move"] and "不构成任何投资建议" in s["disclaimer"]
        c.post("/api/settings", json={"capital": 50_000})
        assert c.post("/api/location", json={"path": "relative/path"}).status_code == 400
        r = c.post("/api/location", json={"path": str(tmp_path / "别的 盘")})
        assert r.status_code == 200 and config.data_dir() == tmp_path / "别的 盘"
        assert c.post("/api/settings", json={"agreed": "1.0"}).json() == {"ok": True}
        s = c.get("/api/start").json()
        assert s["agreed"] == "1.0" and s["capital"] == 50_000 and s["folder"] == str(tmp_path / "别的 盘")
        (config.data_dir() / "market.duckdb").write_bytes(bytes(2_000_000))
        assert not c.get("/api/start").json()["can_move"]
        assert c.post("/api/location", json={"path": str(tmp_path / "x")}).status_code == 409


def test_opening_does_not_block_choosing_folder(tmp_path, monkeypatch):
    """1.0.0 的缺陷：打开软件就建了空库，之后换位置总说“已经下载过数据”，向导走不下去。"""
    monkeypatch.delenv("STOCK_DATA_DIR", raising=False)
    monkeypatch.setattr(config, "home", lambda: tmp_path / "home")
    app = server.create("t")
    with TestClient(app, base_url="http://127.0.0.1", headers={"x-token": "t"}) as c:
        app.state.views.warm()
        assert c.get("/api/start").json()["can_move"] and c.get("/api/status").json()["empty"]
        assert not (tmp_path / "home" / "market.duckdb").exists()
        Database(tmp_path / "home" / "market.duckdb").close()  # 1.0.0 已经留下空库的，也要能换
        assert c.get("/api/start").json()["can_move"]
        assert c.post("/api/location", json={"path": str(tmp_path / "别的盘")}).status_code == 200
        assert c.get("/api/status").json()["folder"] == str(tmp_path / "别的盘")


def test_progress_shows_step_and_time_left():
    j = server.Job(None)
    assert j.info()["progress"] is None
    j.state, j.started = "进行中", config.now() - timedelta(minutes=65)
    j.say("首次运行要下载全部历史，通常需要 1.5–2 小时。")
    assert (j.progress()["step"], j.progress()["name"], j.progress()["minutes"]) == (1, "交易日历", 65)
    for x in ("完成  交易日历  5秒  共 9039 天", "完成  股票名单  13秒  在市 5587", "    日线 1200/5949，预计还需 48 分钟"):
        j.say(x)
    p = j.progress()
    assert (p["step"], p["name"], p["done"], p["total"], p["left"]) == (3, "个股日线", 1200, 5949, 48)
    j.say("失败  个股日线  900秒  断网，已完成 1200/5949")
    assert j.progress()["step"] == 4 and j.progress()["done"] is None
    for _ in range(40):
        j.say("跳过  公告  0秒  今天已更新")
    assert j.progress()["name"] == "体检、算因子和选股"


def test_sealed_result_is_shown_as_is(client):
    s = get(client, "backtest")["sealed"]
    assert s["conclusion"] == "部分通过" and [x["item"] for x in s["verdict"] if not x["pass"]] == ["盈亏比", "每笔平均收益"]


# ---- 更新 ----
def test_update_runs_in_background_and_pages_still_work(client, monkeypatch):
    hold, entered = threading.Event(), threading.Event()

    def slow(say):
        with Database() as db:  # 和真的更新一样，全程占用数据库
            db.con.execute("BEGIN")
            db.con.execute("INSERT INTO run_log VALUES (now()::TIMESTAMP, current_date, 'x', '完成', 0, '')")
            say("正在下载")
            entered.set()
            hold.wait(20)
            db.con.execute("ROLLBACK")
        return True

    monkeypatch.setattr("app.service.update_all", slow)
    assert client.post("/api/update").json() == {"started": True} and entered.wait(5)
    assert client.post("/api/update").json() == {"started": False}  # 不会同时跑两个
    assert get(client, "job")["lines"] == ["正在下载"]
    t = time.monotonic()
    for x in ("status", "today", "pick", "concepts", "policy", "holdings", f"stock/{client.codes[5]}"):
        get(client, x)
    assert time.monotonic() - t < 10
    hold.set()
    for _ in range(100):
        if get(client, "job")["state"] != "进行中":
            break
        time.sleep(0.05)
    assert get(client, "job")["state"] == "完成"


def test_update_failure_is_shown(client, monkeypatch):
    def broken(say):
        raise RuntimeError("网络断开")

    monkeypatch.setattr("app.service.update_all", broken)
    client.post("/api/update")
    for _ in range(100):
        if (j := get(client, "job"))["state"] != "进行中":
            break
        time.sleep(0.05)
    assert j["state"] == "失败" and j["error"] == "网络断开"


def test_empty_folder_guides_the_user(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_DATA_DIR", str(tmp_path))
    with TestClient(server.create("t"), base_url="http://127.0.0.1", headers={"x-token": "t"}) as c:
        assert c.get("/api/status").json()["empty"] is True
        for x in ("today", "pick", "fields", "concepts", "concept?name=a", "policy", "notices", "holdings", "stock/600519", "search?q=a"):
            r = c.get("/api/" + x)
            assert r.status_code == 409 and "更新" in r.json()["error"], x
        assert c.get("/api/backtest").json()["curve"] and c.get("/api/ledger").json()["picks"] == []


def test_ledger_keeps_concepts_and_policy(client):
    from app.service import record
    from app.tracking.ledger import Ledger

    with Database() as db:
        r, new = record(db)
        assert new and not record(db, r)[1]
    with Ledger() as b:
        d = [json.loads(x) for x in b.picks()["detail"]]
        assert b.verify() is None and all({"概念", "政策", "维度"} <= set(x) for x in d)


# ---- 大模型 ----
class Reply:
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"content": " 报告 "}}]}


def test_ai_is_off_by_default_and_never_leaks(client, monkeypatch):
    r = client.post("/api/ai/policy")
    assert r.status_code == 409 and "设置" in r.json()["error"]
    client.post("/api/settings", json={"ai_url": "https://llm.example/v1", "ai_model": "m", "ai_key": "sk-secret", "capital": 7654321})
    client.post("/api/holding", json={"code": client.codes[0], "shares": 13579, "cost": 9, "day": "2020-01-02", "note": "私人备注"})
    s = client.get("/api/settings")
    assert s.json()["ai_ready"] and "sk-secret" not in s.text
    sent = {}
    monkeypatch.setattr(ai.requests, "post", lambda url, **kw: sent.update(url=url, **kw) or Reply())
    assert client.post(f"/api/ai/stock/{client.codes[0]}").json() == {"text": "报告"}
    text = json.dumps(sent["json"], ensure_ascii=False)
    assert sent["url"] == "https://llm.example/v1/chat/completions" and "测试00" in text
    assert not any(x in text for x in ("7654321", "13579", "私人备注", "sk-secret"))
    assert client.post("/api/ai/policy").json()["links"][0]["url"].startswith("https://")
    client.post("/api/settings", json={"ai_url": "http://llm.example/v1"})
    assert "https" in client.post("/api/ai/policy").json()["error"]  # 不明文传密钥
    client.post("/api/settings", json={"ai_key": ""})
    assert not get(client, "settings")["ai_ready"]


def test_ai_errors_do_not_show_the_key(client, monkeypatch):
    client.post("/api/settings", json={"ai_url": "https://llm.example", "ai_model": "m", "ai_key": "sk-secret"})

    def boom(*_, **kw):
        raise ai.requests.ConnectionError(f"failed {kw['headers']}")

    monkeypatch.setattr(ai.requests, "post", boom)
    r = client.post("/api/ai/policy")
    assert r.status_code == 409 and "sk-secret" not in r.text


def test_secret_round_trip(tmp_path):
    with User(tmp_path / "u.sqlite") as u:
        u.save({"ai_key": "密钥abc"})
        assert u.secret() == "密钥abc"
    if config.os.name == "nt":
        assert b"abc" not in (tmp_path / "u.sqlite").read_bytes()


def test_clean():
    x = views.clean({"a": float("nan"), "b": pd.Timestamp("2026-01-02"), "c": pd.Series([1.0, None]), 1: pd.NaT})
    assert x == {"a": None, "b": "2026-01-02", "c": [1.0, None], "1": None}
