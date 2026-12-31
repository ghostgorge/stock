"""本地网页服务。只监听本机，并要求每个请求带上启动时随机生成的令牌，其他网页和程序读不到数据。"""

import os
import re
import secrets
import shutil
import sys
import threading
from collections import deque
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import DISCLAIMER, config, push
from app.alerts import TEST
from app.api.views import Views
from app.backup import backup, restore
from app.codes import normalize
from app.user import User
from app.windows import toast

WEB = Path(__file__).parent.parent / "web"
CSP = ("default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")  # Vue 在浏览器里编译模板需要 unsafe-eval


class Job:
    """后台更新。同一时间只跑一个，界面随时能查进度。"""

    def __init__(self, views: Views):
        self.views, self.lines, self.state, self.error = views, deque(maxlen=400), "空闲", ""
        self.started = self.finished = None
        self.step, self.part = 0, None
        self._lock = threading.Lock()

    def say(self, text: str) -> None:
        for x in str(text).split("\n"):
            if not x.strip():
                continue
            self.lines.append(x)
            if re.match("(完成|跳过|失败)  ", x):
                self.step, self.part = self.step + 1, None
            elif m := re.match(r"    .*?(\d+)/(\d+)(?:，预计还需 ([\d.]+) 分钟)?$", x):
                self.part = int(m[1]), int(m[2]), m[3] and float(m[3])

    def progress(self) -> dict | None:
        """做到第几步、这一步做了多少。步骤有长有短，“个股日线”约占首次更新的一半以上，所以不折算成总百分比。"""
        from app.data.update import Updater

        if self.state != "进行中":
            return None
        names = [*Updater.NAMES.values(), "体检、算因子和选股"]
        done, total, left = self.part or (None, None, None)
        return {"step": min(self.step + 1, len(names)), "steps": len(names), "name": names[min(self.step, len(names) - 1)], "done": done, "total": total,
                "left": left, "minutes": int((config.now() - self.started).total_seconds() // 60)}

    def start(self) -> bool:
        with self._lock:
            if self.state == "进行中":
                return False
            self.state, self.error, self.started, self.finished = "进行中", "", config.now(), None
            self.lines.clear()
            self.step, self.part = 0, None
        threading.Thread(target=self._run, daemon=True, name="update").start()
        return True

    def _run(self) -> None:
        from app.service import logger, update_all

        state = "失败"
        try:
            state = "完成" if update_all(logger(self.say)) else "部分失败"
        except Exception as e:  # 任何错误都要让界面看到，不能让线程悄悄退出
            self.error = f"{type(e).__name__}：{e}" if not isinstance(e, RuntimeError) else str(e)
            self.say(self.error)
        finally:
            self.views.clear()
            self.state, self.finished = state, config.now()

    def info(self) -> dict:
        f = lambda t: f"{t:%H:%M:%S}" if t else None  # noqa: E731
        return {"state": self.state, "lines": list(self.lines), "error": self.error, "progress": self.progress(), "started": f(self.started), "finished": f(self.finished)}


class Rule(BaseModel):
    key: str
    min: float | None = None
    max: float | None = None


class Screen(BaseModel):
    rules: list[Rule] = Field(default=[], max_length=30)
    industry: str = ""
    concept: str = ""
    safe: bool = True
    sort: str = "top"
    down: bool = True


class Watch(BaseModel):
    code: str
    note: str = Field("", max_length=200)


class Holding(BaseModel):
    id: int | None = None
    code: str
    shares: int = Field(gt=0, le=1_000_000_000)
    cost: float = Field(gt=0, le=1_000_000)
    day: date
    note: str = Field("", max_length=200)


class Settings(BaseModel):
    capital: float | None = Field(None, ge=1000, le=1e10)
    ai_url: str | None = Field(None, max_length=300)
    ai_model: str | None = Field(None, max_length=100)
    ai_key: str | None = Field(None, max_length=400)
    theme: str | None = Field(None, pattern="^(auto|light|dark)$")
    agreed: str | None = Field(None, max_length=20)
    notify: bool | None = None
    push_url: str | None = Field(None, max_length=400)


class Location(BaseModel):
    path: str = Field(max_length=400)


def create(token: str | None = None, views: Views | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = token or secrets.token_urlsafe(24)
    v = views or Views()
    job = Job(v)
    app.state.token, app.state.job, app.state.views = token, job, v

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # 防 DNS 重绑定：Host 必须是本机。防跨站：接口必须带令牌头，别的网页拿不到
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            return JSONResponse({"error": "拒绝访问"}, 403)
        path = request.url.path
        if path.startswith("/api/") and not secrets.compare_digest(request.headers.get("x-token", "").encode(), token.encode()):
            return JSONResponse({"error": "令牌不对，请重新打开软件"}, 403)
        if path == "/" and not secrets.compare_digest(request.query_params.get("t", "").encode(), token.encode()):
            return HTMLResponse("<meta charset=utf-8><p>请从软件里打开这个页面。</p>", 403)
        r = await call_next(request)
        r.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                          "Cache-Control": "no-store"})
        return r

    @app.exception_handler(RuntimeError)
    def known(_, e):
        return JSONResponse({"error": str(e)}, 409)

    @app.exception_handler(ValueError)
    def wrong(_, e):
        return JSONResponse({"error": str(e)}, 400)

    @app.exception_handler(RequestValidationError)
    def invalid(_, e):
        return JSONResponse({"error": "填写的内容不对：" + "、".join(sorted({str(x["loc"][-1]) for x in e.errors()}))}, 422)

    @app.exception_handler(Exception)
    def crash(_, e):
        return JSONResponse({"error": f"出错了：{type(e).__name__}：{e}"}, 500)

    @app.get("/")
    def index():
        return HTMLResponse((WEB / "index.html").read_text(encoding="utf-8").replace("{{token}}", token))

    # 数据量不大，普通函数会在线程池里执行，不会互相卡住
    for name, fn in {"status": v.status, "today": v.today, "pick": v.pick, "fields": v.fields, "concepts": v.concepts, "policy": v.policy,
                     "backtest": v.backtest, "ledger": v.ledger, "holdings": v.holdings, "replay": v.replay, "accuracy": v.accuracy}.items():
        app.add_api_route(f"/api/{name}", _plain(fn), methods=["GET"])

    @app.get("/api/search")
    def search(q: str):
        return v.search(q)

    @app.get("/api/stock/{code}")
    def stock(code: str, days: int = 120):
        return v.stock(code, days)

    @app.get("/api/project/{code}")
    def project(code: str, days: int = 250):
        return v.project(code, days)

    @app.get("/api/trade/{code}")
    def trade(code: str, buy: date, sell: date):
        return v.trade(code, buy, sell)

    @app.get("/api/concept")
    def concept(name: str):
        return v.concept(name)

    @app.get("/api/notices")
    def notices(kind: str = "", text: str = "", mine: bool = False):
        return v.notices(kind, text.strip(), mine)

    @app.post("/api/screen")
    def screen(s: Screen):
        return v.screen(**s.model_dump())

    def _file(data: bytes, name: str) -> Response:
        folder = config.data_dir() / "export"
        folder.mkdir(exist_ok=True)
        p = folder / f"{name}-{config.now():%Y%m%d-%H%M%S}.xlsx"
        p.write_bytes(data)
        return JSONResponse({"path": str(p)})

    @app.post("/api/export/pick")
    def export_pick():
        return _file(v.export("pick"), "选股")

    @app.post("/api/export/screen")
    def export_screen(s: Screen):
        return _file(v.export("screen", s.model_dump()), "筛选")

    @app.post("/api/update")
    def update():
        return {"started": job.start()}

    @app.get("/api/job")
    def progress():
        return job.info()

    @app.post("/api/watch")
    def add_watch(w: Watch):
        with User() as u:
            u.add_watch(normalize(w.code), w.note)
        return {"ok": True}

    @app.delete("/api/watch/{code}")
    def drop_watch(code: str):
        with User() as u:
            u.drop_watch(normalize(code))
        return {"ok": True}

    @app.post("/api/holding")
    def save_holding(h: Holding):
        if h.day > config.now().date():
            raise ValueError("买入日期不能晚于今天")
        with User() as u:
            u.save_holding(normalize(h.code), h.shares, h.cost, h.day.isoformat(), h.note, h.id)
        return {"ok": True}

    @app.delete("/api/holding/{key}")
    def drop_holding(key: int):
        with User() as u:
            u.drop_holding(key)
        return {"ok": True}

    @app.post("/api/holding/{key}/mute/{on}")
    def mute(key: int, on: bool):
        v.mute(key, on)
        return {"ok": True}

    @app.post("/api/alert/test")
    def test_alert():
        toast(*TEST)
        return {"ok": True}

    @app.post("/api/push/test")
    def test_push():
        push.send(*TEST)
        return {"ok": True}

    @app.get("/api/settings")
    def settings():
        from app import schedule

        with User() as u:
            s = u.settings()
        return s | {"auto": schedule.status(), "folder": str(config.data_dir()), "disclaimer": DISCLAIMER}

    @app.get("/api/start")
    def start():
        """首次使用向导要的内容。"""
        with User() as u:
            s = u.settings()
        d = config.data_dir()
        return {"agreed": s["agreed"], "capital": s["capital"], "disclaimer": DISCLAIMER, "folder": str(d), "free": shutil.disk_usage(d).free,
                "can_move": not config.has_data(d) and not os.environ.get("STOCK_DATA_DIR"), "auto": sys.platform == "win32"}

    @app.post("/api/location")
    def location(x: Location):
        d = config.move_to(x.path)
        v.clear()
        return {"folder": str(d), "free": shutil.disk_usage(d).free}

    @app.post("/api/settings")
    def save_settings(s: Settings):
        with User() as u:
            x = s.model_dump(exclude_unset=True, exclude_none=True)
            if "push_url" in x:
                x["push_url"] = x["push_url"].strip()
                x["push"] = push.kind(x["push_url"]) if x["push_url"] else ""
            u.save(x)
        return {"ok": True}

    @app.post("/api/schedule/{on}")
    def auto(on: bool):
        from app import schedule

        return {"text": schedule.install() if on else schedule.remove()}

    @app.post("/api/backup")
    def make_backup():
        return {"path": str(backup())}

    @app.post("/api/restore")
    async def restore_backup(request: Request):
        if job.state == "进行中":
            raise RuntimeError("正在更新数据，等更新完成后再恢复")
        data = await request.body()
        if len(data) > 200 << 20:
            raise ValueError("文件过大")
        kept = await run_in_threadpool(restore, data)
        v.clear()
        return {"kept": str(kept)}

    @app.post("/api/ai/stock/{code}")
    def ai_stock(code: str):
        return {"text": v.ai_stock(code)}

    @app.post("/api/ai/policy")
    def ai_policy():
        return v.ai_policy()

    app.mount("/", StaticFiles(directory=WEB), name="web")
    return app


def _plain(fn):
    def view():
        return fn()

    return view
