"""界面需要的数据。每个函数返回可直接转成 JSON 的内容，不含网络相关代码，便于测试。"""

import io
import json
import math
import threading
import time
from collections import defaultdict
from contextlib import suppress
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app import DISCLAIMER, __version__, alerts, config
from app.codes import normalize
from app.data.db import Database
from app.factors.build import folder, load
from app.factors.chips import distribution
from app.factors.report import stock_sections
from app.factors.risk import VETO
from app.news import digest
from app.news.concepts import flows, members
from app.risk.sizing import size
from app.strategy import score
from app.strategy.pick import (
    LIMITS,
    Day,
    advise,
    check_holding,
    dimensions,
    explain,
    highlights,
    judge,
    run_day,
)
from app.strategy.score import load_model
from app.user import User

SOON = 10  # 持仓提前几个交易日提醒到期


def clean(x):
    """NaN、日期、numpy 类型转成 JSON 能表示的值。"""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray, pd.Series, pd.Index)):
        return [clean(v) for v in x]
    if x is None or x is pd.NaT or x is pd.NA:
        return None
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return round(float(x), 6) if math.isfinite(x) else None
    if isinstance(x, (datetime, pd.Timestamp)):
        return f"{x:%Y-%m-%d}" if (x.hour, x.minute, x.second) == (0, 0, 0) else f"{x:%Y-%m-%d %H:%M}"
    if isinstance(x, date):
        return x.isoformat()
    return x


def rows(d: pd.DataFrame) -> list[dict]:
    return clean(d.to_dict("records"))


class Views:
    """结果按数据版本缓存。更新把数据库占住时，用上次读到的内容。"""

    def __init__(self):
        self._cache: dict[tuple, tuple] = {}
        self._lock = threading.Lock()
        self._busy: defaultdict[tuple, threading.RLock] = defaultdict(threading.RLock)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def _memo(self, key: tuple, make, version=None, seconds: float = 1e9):
        with self._lock:
            busy = self._busy[key]
        with busy:  # 几个页面同时要同一份数据时，只算一次
            return self._load(key, make, version, seconds)

    def _load(self, key: tuple, make, version, seconds: float):
        hit = self._cache.get(key)
        if hit and hit[0] == version and time.monotonic() - hit[1] < seconds:
            return hit[2]
        try:
            value = make()
        except RuntimeError as e:
            if hit and "另一个窗口" in str(e):
                return hit[2]
            raise
        with self._lock:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[key] = (version, time.monotonic(), value)
        return value

    @staticmethod
    def _db() -> Database:
        return Database(schema=False)

    # ---- 基础 ----
    @staticmethod
    def stamp() -> int | None:
        """因子数据的版本；None 表示还没有数据。"""
        f = folder() / "market.parquet"
        return f.stat().st_mtime_ns if f.exists() else None

    def names(self) -> dict[str, str]:
        def make():
            with self._db() as db:
                return dict(db.con.execute("SELECT code, name FROM securities").fetchall())

        return self._memo(("names",), make, self.stamp(), 3600)

    def day(self, day: str | None = None) -> Day:
        if self.stamp() is None:
            raise RuntimeError("还没有数据，请先点“更新数据”。首次需要 1.5–2 小时。")
        return self._memo(("day", day), lambda: run_day(load_model(), date.fromisoformat(day) if day else None), self.stamp())

    def hot(self) -> pd.DataFrame:
        def make():
            with self._db() as db:
                return digest.hot_concepts(db, self.day().day, names=self.names())

        return self._memo(("hot",), make, self.stamp(), 600)

    def members(self) -> pd.DataFrame:
        def make():
            with self._db() as db:
                return members(db)

        return self._memo(("members",), make, self.stamp(), 600)

    def heat(self) -> list[dict]:
        def make():
            with self._db() as db:
                return digest.policy_heat(db)

        return self._memo(("heat",), make, None, 300)

    def _notices(self, days: int = 5) -> pd.DataFrame:
        def make():
            with self._db() as db:
                return digest.notices(db, None, days, key=False, limit=20_000)

        return self._memo(("notices", days), make, None, 300)

    def _name(self, code: str) -> str:
        return self.names().get(code, "")

    def warm(self) -> None:
        """打开软件时先把看板和热点算好，第一次点开就不用等。"""
        with suppress(Exception):  # 没有数据或正在更新时，页面自己会说明
            self.today()
            self.concepts()

    # ---- 状态 ----
    def status(self) -> dict:
        now = config.now()

        def make():
            from app.data.update import target_day

            if not (config.data_dir() / "market.duckdb").exists():
                return {"ready": False, "want": None, "steps": []}
            with self._db() as db:
                has = db.one("SELECT count(*) FROM information_schema.tables WHERE table_name = 'daily'") and db.one("SELECT max(date) FROM daily")
                if not has:
                    return {"ready": False, "want": None, "steps": []}
                days = [x[0] for x in db.con.execute("SELECT date FROM calendar ORDER BY date").fetchall()]
                steps = db.df("SELECT step, status, ts, note FROM run_log QUALIFY row_number() OVER (PARTITION BY step ORDER BY ts DESC) = 1 ORDER BY ts")
                from app.data.update import Updater

                steps["step"] = steps["step"].map(Updater.NAMES)
                return {"ready": db.meta("ready") != "0", "want": target_day(days, now), "steps": rows(steps)}

        x = self._memo(("status",), make, self.stamp(), 60)
        last = self.day().day if self.stamp() else None
        return clean({**x, "day": last, "empty": last is None, "stale": bool(last and x["want"] and last < x["want"]),
                      "version": __version__, "folder": str(config.data_dir()), "settled": now.time() >= config.DATA_READY,
                      "time": f"{now:%Y-%m-%d %H:%M}"})

    # ---- 今日 ----
    def gate(self) -> dict:
        r = self.day()
        checks = [{"name": c, "ok": bool(r.market[c])} for c in r.market.index if c.endswith("日线上方")]
        return {"level": r.level, "exposure": r.exposure, "vol": float(r.market["vol"]), "checks": checks}

    def today(self) -> dict:
        r, model = self.day(), load_model()
        p = self.pick()
        mine = self._mine()
        n = self._notices()
        own = n[n["code"].isin([m["code"] for m in mine]) & n["key"]].head(20) if len(n) else n
        x = self._market().iloc[-1]
        hot = self.hot()
        return clean({
            "day": r.day, "gate": self.gate(), "buy": len(p["buy"]), "watch": len(p["watch"]), "top": (p["buy"] or p["watch"])[:5],
            "sell": [h for h in p["holdings"] if h["action"] == "卖出" and not h["muted"]],
            "market": {k: x[k] for k in ("up_ratio", "median_pct", "limit_up", "limit_down", "above_ma20", "amount", "amount_ratio", "max_streak")},
            "concepts": rows(hot.head(8).drop(columns=["leaders"])) if len(hot) else [], "themes": [{**t, "items": t["items"][:1]} for t in self.heat()[:6]],
            "notices": rows(own.drop(columns=["day"])) if len(own) else [], "strategy": f"{model.name} {model.version}", "state": model.status})

    @staticmethod
    def _market() -> pd.DataFrame:
        from app.strategy.gate import market

        return market()

    # ---- 选股 ----
    def _mine(self) -> list[dict]:
        with User() as u:
            held = u.holdings()
            return held + [w for w in u.watch() if w["code"] not in {h["code"] for h in held}]

    def pick(self, day: str | None = None) -> dict:
        r, model, names = self.day(day), load_model(), self.names()
        with User() as u:
            capital, held = float(u.settings()["capital"]), u.holdings()
        codes = tuple(dict.fromkeys(h["code"] for h in held))
        buy, watch = advise(r, model, capital, codes)

        def one(a):
            x, s = r.facts.loc[a.code], r.table.loc[a.code]
            good, bad = highlights(s)
            return {"code": a.code, "name": names.get(a.code, ""), "industry": x["industry"], "close": x["close"], "pct": x["close"] / x["preclose"] - 1,
                    "rank": s["rank"], "score": s["score"], "top": s["pct"], "note": a.note, "good": good, "bad": bad,
                    "dims": dimensions(s), "shares": a.size.shares if a.size else 0, "amount": a.size.amount if a.size else 0,
                    "weight": a.size.weight if a.size else 0}

        return clean({
            "day": r.day, "gate": self.gate() if not day else {"level": r.level, "exposure": r.exposure, "vol": float(r.market["vol"]), "checks": []},
            "capital": capital, "total": r.total, "scored": len(r.table), "excluded": [{"why": k, "n": v} for k, v in r.excluded.value_counts().items()],
            "buy": [one(a) for a in buy], "watch": [one(a) for a in watch], "holdings": self._holdings(held, r, model),
            "rules": {"hold": model.hold, "exit": model.exit_pct, "slots": model.slots, "per_industry": model.per_industry, "stop": model.stop},
            "strategy": f"{model.name} {model.version}", "state": model.status})

    def _holdings(self, held: list[dict], r: Day, model) -> list[dict]:
        if not held:
            return []
        days = [x.date() for x in self._market()["date"]]
        with User() as u:
            past = u.alerts()
        out = []
        for h in held:
            price = float(r.facts.loc[h["code"], "close"]) if h["code"] in r.facts.index else None
            age = alerts.age(days, h["day"], r.day)
            kind, text = judge(r, model, h["code"], age)
            old = past.get(h["id"], [])
            muted = {x["kind"] for x in old if x["muted"]}
            live = [x for x in old if not x["muted"]]
            if not kind and live:  # 触发后没卖，得分又回升的，仍按规则卖
                kind, text = live[0]["kind"], f"{live[0]['day'][5:]} 收盘时已触发（{live[0]['text']}），还没卖"
            elif not kind and age >= model.hold - SOON:
                text += f"；再过 {model.hold - age} 个交易日到期"
            why = r.excluded.get(h["code"], "")
            out.append({**h, "name": self._name(h["code"]), "price": price, "age": age, "action": "卖出" if kind else "持有", "muted": kind in muted and not live,
                        "advice": text, "danger": why in VETO, "value": price * h["shares"] if price else None,
                        "profit": (price - h["cost"]) * h["shares"] if price else None, "gain": price / h["cost"] - 1 if price and h["cost"] else None})
        return out

    @staticmethod
    def mute(key: int, on: bool) -> None:
        alerts.scan()  # 刚记的持仓可能还没检查过
        with User() as u:
            u.mute(key, on)

    def holdings(self) -> dict:
        r, model = self.day(), load_model()
        with User() as u:
            held, watch, capital = u.holdings(), u.watch(), float(u.settings()["capital"])
        n = self._notices()

        def news(code):
            x = n[(n["code"] == code) & n["key"]].head(3) if len(n) else n
            return [{"title": t.title, "url": t.url, "kind": t.kind, "tone": t.tone, "time": t.time} for t in x.itertuples()]

        w = []
        for x in watch:
            c = x["code"]
            f = r.facts.loc[c] if c in r.facts.index else None
            w.append({**x, "name": self._name(c), "price": f["close"] if f is not None else None,
                      "pct": f["close"] / f["preclose"] - 1 if f is not None else None,
                      "rank": r.table.loc[c, "rank"] if c in r.table.index else None, "top": r.table.loc[c, "pct"] if c in r.table.index else None,
                      "why": r.excluded.get(c, "" if f is not None else "今天没有行情"), "notices": news(c)})
        h = [{**x, "notices": news(x["code"])} for x in self._holdings(held, r, model)]
        return clean({"day": r.day, "holdings": h, "watch": w, "capital": capital, "scored": len(r.table),
                      "value": sum(x["value"] or 0 for x in h), "profit": sum(x["profit"] or 0 for x in h), "exposure": r.exposure})

    # ---- 自定义筛选 ----
    # 名称 → (字段, 单位换算, 单位)。估值用倒数存，换算时单独处理
    FIELDS = {
        "close": ("收盘价", "元", 1), "total_mv": ("总市值", "亿元", 1e8), "pe": ("市盈率", "倍", 1), "pb": ("市净率", "倍", 1),
        "roe_ttm": ("净资产收益率", "%", 0.01), "gross_margin": ("毛利率", "%", 0.01), "rev_yoy": ("单季营收增速", "%", 0.01),
        "profit_ded_yoy": ("单季扣非增速", "%", 0.01), "debt_ratio": ("负债率", "%", 0.01), "ret5": ("5 日涨幅", "%", 0.01),
        "ret20": ("20 日涨幅", "%", 0.01), "ret60": ("60 日涨幅", "%", 0.01), "bias60": ("距 60 日线", "%", 0.01),
        "high250": ("距一年高点", "%", 0.01), "turnover20": ("20 日平均换手", "%", 0.01), "amount20": ("日均成交额", "亿元", 1e8),
        "vol_ratio": ("量比", "", 1), "winner": ("获利比例", "%", 0.01), "conc90": ("90% 筹码集中度", "%", 0.01),
        "holders_chg": ("股东户数变化", "%", 0.01), "rps60": ("60 日强度排名", "%", 0.01), "top": ("综合得分超过", "%", 0.01),
    }

    def fields(self) -> dict:
        r = self.day()
        hot = self.hot()
        return {"fields": [{"key": k, "name": n, "unit": u} for k, (n, u, _) in self.FIELDS.items()],
                "industries": sorted(r.facts["industry"].dropna().unique()), "concepts": sorted(hot["concept"]) if len(hot) else []}

    def screen(self, rules: list[dict], industry: str = "", concept: str = "", safe: bool = True, sort: str = "top", down: bool = True,
               limit: int = 200) -> dict:
        r = self.day()
        d = r.facts.copy()
        d["pe"], d["pb"] = 1 / d["ep"].where(d["ep"] > 0), 1 / d["bp"].where(d["bp"] > 0)
        d["top"], d["rank"] = r.table["pct"], r.table["rank"]
        d["pct"] = d["close"] / d["preclose"] - 1
        keep = pd.Series(True, d.index)
        if safe:
            keep &= ~d.index.isin(r.excluded[r.excluded.isin(VETO)].index)
        for x in rules:
            if x.get("key") not in self.FIELDS:
                raise ValueError("没有这个筛选条件")
            unit = self.FIELDS[x["key"]][2]
            v = d[x["key"]]
            for bound, op in (("min", v.ge), ("max", v.le)):
                if x.get(bound) not in (None, ""):
                    keep &= op(float(x[bound]) * unit)
        if industry:
            keep &= d["industry"] == industry
        if concept:
            m = self.members()
            keep &= d.index.isin(m.loc[m["concept"] == concept, "code"])
        d = d[keep]
        if sort not in self.FIELDS:
            sort = "top"
        d = d.sort_values(sort, ascending=not down, na_position="last", kind="stable")
        show = list(dict.fromkeys(["close", "pct", "total_mv", "pe", "pb", "roe_ttm", "profit_ded_yoy", "ret20", "top", "rank", *(x["key"] for x in rules)]))
        out = d.head(limit)[["industry", *show]].reset_index()
        out.insert(1, "name", out["code"].map(self.names()))
        return clean({"day": r.day, "count": len(d), "rows": out.to_dict("records"), "extra": [x["key"] for x in rules]})

    # ---- 个股 ----
    def search(self, text: str) -> list[dict]:
        t = text.strip().lower().replace(" ", "")
        if not t:
            return []
        live = self.day().facts.index
        hit = [(c, n) for c, n in self.names().items() if t in c or t in (n or "").lower()]
        hit.sort(key=lambda x: (x[0] not in live, not x[0][2:].startswith(t), not (x[1] or "").lower().startswith(t), x[0]))
        return [{"code": c, "name": n} for c, n in hit[:12]]

    def stock(self, code: str, days: int = 120) -> dict:
        code = normalize(code)
        r, model, names = self.day(), load_model(), self.names()
        x, sections = stock_sections(code)
        out = {"code": code, "name": names.get(code, ""), "industry": x["industry"], "board": x["board"], "day": x["date"], "close": x["close"],
               "pct": x["close"] / x["preclose"] - 1, "sections": [{"name": k, "lines": v} for k, v in sections], "scored": len(r.table),
               "score": None, "why": "", "advice": check_holding(r, model, code)}
        if code in r.table.index:
            s = r.table.loc[code]
            e = explain(r, code)
            z = size(code, float(x["close"]), self._capital(), model.stop, LIMITS, room=r.exposure, slot=1 / model.slots)
            out |= {"score": s["score"], "rank": s["rank"], "top": s["pct"], "dims": dimensions(s),
                    "factors": rows(e.rename(columns={"维度": "dim", "因子": "name", "数值": "value", "超过多少股票": "pct", "得分": "score"})),
                    "size": {"shares": z.shares, "amount": z.amount, "weight": z.weight, "reason": z.reason if r.exposure > 0 else "市场闸门关闭，不开新仓"}}
        else:
            out["why"] = r.excluded.get(code, "今天没有行情，或不在选股范围（如北交所）")
        ctx = digest.context([code], {code: x["industry"]}, self.members(), self.hot(), self.heat())[code]
        with User() as u:
            watched = any(w["code"] == code for w in u.watch())
        return clean({**out, **ctx, "watched": watched, "chart": self.chart(code, days), **self._company(code)})

    @staticmethod
    def _capital() -> float:
        with User() as u:
            return float(u.settings()["capital"])

    def chart(self, code: str, days: int = 120) -> dict:
        """前复权日线、均线、成交额，以及最后一天的筹码分布。"""
        days = min(max(days, 20), 750)
        cols = ["open", "high", "low", "close", "preclose", "hfq", "turnover", "amount", "limit_up", "limit_down"]
        start = (pd.Timestamp(self.day().day) - pd.Timedelta(days=int(days * 1.7) + 420)).date()
        d = load(cols, start, codes=[code], last=days + 250).sort_values("date").reset_index(drop=True)
        k = (d["hfq"] / d["hfq"].iloc[-1]).to_numpy()
        px = {c: d[c].to_numpy(float) * k for c in ("open", "high", "low", "close")}
        ma = {n: pd.Series(px["close"]).rolling(n, min_periods=n).mean() for n in (20, 60, 250)}
        s = slice(-days, None)
        chips = None
        x = d.tail(250).reset_index(drop=True)
        for t, mass, edges in distribution(x):
            if t == len(x) - 1 and mass.sum() > 0:
                chips = self._bins(mass, edges / x["hfq"].iloc[-1], px["close"][-1])
        return {"dates": [f"{v:%Y-%m-%d}" for v in d["date"][s]], **{c: np.round(px[c][s], 3) for c in px}, "amount": d["amount"][s],
                "pct": (d["close"] / d["preclose"] - 1)[s], "turnover": d["turnover"][s], "ma": {str(n): np.round(v[s], 3) for n, v in ma.items()}, "chips": chips}

    @staticmethod
    def _bins(mass, edges, price: float, n: int = 80) -> dict:
        """合并成等宽价格档，方便画图。"""
        c = np.concatenate([[0], np.cumsum(mass)]) / mass.sum()
        lo, hi = np.interp([0.002, 0.998], c, edges)
        lo, hi = min(lo, price * 0.95), max(hi, price * 1.05)
        g = np.linspace(lo, hi, n + 1)
        share = np.diff(np.interp(g, edges, c))
        return {"price": np.round((g[1:] + g[:-1]) / 2, 3), "share": np.round(share, 5), "step": float(g[1] - g[0]), "cost": float(np.interp(0.5, c, edges)),
                "winner": float(np.interp(price, edges, c)), "low90": float(np.interp(0.05, c, edges)), "high90": float(np.interp(0.95, c, edges))}

    def _company(self, code: str) -> dict:
        def make():
            with self._db() as db:
                f = db.df("""SELECT report_date, notice_date, revenue, net_profit_deducted AS profit, q_revenue_yoy AS rev_yoy,
                    q_net_profit_deducted_yoy AS profit_yoy, roe, gross_margin, debt_ratio FROM finance WHERE code = ?
                    QUALIFY row_number() OVER (PARTITION BY report_date ORDER BY first_seen DESC) = 1 ORDER BY report_date DESC LIMIT 13""", [code])
                u = db.df("SELECT date, kind, shares, ratio FROM unlock WHERE code = ? AND date >= ? ORDER BY date LIMIT 5", [code, self.day().day])
            f = f.sort_values("report_date").reset_index(drop=True)
            f["report_date"] = pd.to_datetime(f["report_date"])
            for c in ("revenue", "profit"):  # 报表是年内累计，换成单季
                prev = f[c].shift().where((f["report_date"].dt.year == f["report_date"].dt.year.shift()) & (f["report_date"].dt.quarter == f["report_date"].dt.quarter.shift() + 1))
                f[f"q_{c}"] = f[c].where(f["report_date"].dt.quarter == 1, f[c] - prev)
            return {"finance": rows(f.tail(12)), "unlock": rows(u)}

        x = self._memo(("company", code), make, self.stamp(), 3600)
        n = self._notices(14)
        n = n[n["code"] == code].head(20) if len(n) else n
        return {**x, "notices": rows(n[["time", "title", "url", "kind", "tone", "key"]]) if len(n) else []}

    # ---- 热点、政策 ----
    def concepts(self) -> dict:
        self.day()  # 没有数据时给出“请先更新”的提示

        def make():
            with self._db() as db:
                return flows(db)

        f = self._memo(("flows",), make, self.stamp(), 600)
        m = self.members()
        return clean({"day": self.day().day, "asof": m["date"].iloc[0] if len(m) else None, "rows": rows(self.hot()) if len(self.hot()) else [],
                      "flows": rows(f) if len(f) else []})

    def concept(self, name: str) -> dict:
        r, m = self.day(), self.members()
        codes = [c for c in m.loc[m["concept"] == name, "code"] if c in r.facts.index]
        d = r.facts.loc[codes]
        out = pd.DataFrame({"code": codes, "name": [self._name(c) for c in codes], "industry": d["industry"].to_numpy(), "close": d["close"].to_numpy(),
                            "pct": (d["close"] / d["preclose"] - 1).to_numpy(), "ret5": d["ret5"].to_numpy(), "ret20": d["ret20"].to_numpy(),
                            "streak": d["limit_streak"].to_numpy(), "amount": d["amount"].to_numpy(), "top": r.table["pct"].reindex(codes).to_numpy()})
        out["why"] = r.excluded.reindex(codes).fillna("").to_numpy()
        return clean({"name": name, "rows": out.sort_values(["streak", "ret5"], ascending=False).to_dict("records")})

    def policy(self) -> dict:
        r, m, heat = self.day(), self.members(), self.heat()
        mine = [x["code"] for x in self._mine()]
        ctx = digest.context(mine, r.facts["industry"].to_dict(), m, self.hot(), heat)
        for t in heat:
            t["mine"] = [{"code": c, "name": self._name(c)} for c in mine if t["theme"] in [x["name"] for x in ctx[c]["themes"]]]
        return clean({"days": digest.POLICY_DAYS, "themes": heat})

    def notices(self, kind: str = "", text: str = "", mine: bool = False, limit: int = 200) -> dict:
        self.day()
        n = self._notices()
        if n.empty:
            return {"kinds": [], "rows": []}
        kinds = n[n["key"]]["kind"].value_counts()
        n = n[n["kind"] == kind] if kind else n[n["key"]]
        if mine:
            n = n[n["code"].isin([x["code"] for x in self._mine()])]
        if text:
            n = n[n["title"].str.contains(text, regex=False) | n["name"].str.contains(text, regex=False) | n["code"].str.contains(text, regex=False)]
        return clean({"kinds": [{"name": k, "n": int(v)} for k, v in kinds.items()], "count": len(n), "rows": rows(n.head(limit)[["code", "name", "time", "title", "url", "kind", "tone"]])})

    # ---- 回测、账本 ----
    def backtest(self) -> dict:
        folder_ = Path(score.__file__).parent / "models"
        d = json.loads((folder_ / "swing_report.json").read_text(encoding="utf-8"))
        if self.stamp() is not None:
            h = self._market().set_index("date")["hs300"].reindex(pd.to_datetime(d["dates"])).ffill()
            d["hs300"] = (h / h.dropna().iloc[0]).round(4) if h.notna().any() else None
        sealed = json.loads((folder_ / "swing_sealed.json").read_text(encoding="utf-8"))
        return clean(d | {"state": load_model().status, "sealed": {k: sealed[k] for k in ("period", "conclusion", "total", "verdict", "months")}
                          | {"base": sealed["variants"]["定稿策略"]}})

    def accuracy(self) -> dict:
        """走势推演和综合得分准不准，来自 docs/走势推演.md 的检验。"""
        return json.loads((Path(score.__file__).parent / "models" / "forecast_2026.json").read_text(encoding="utf-8"))

    def project(self, code: str, days: int = 250) -> dict:
        from app import project as pj

        code = code if code in pj.INDEX else normalize(code)
        if self.stamp() is None:
            raise RuntimeError("还没有数据，请先点“更新数据”。")
        names = self.names() | pj.INDEX
        if code not in names:
            raise ValueError("没有这只股票")
        lib = None if code in pj.INDEX else self._memo(("experience",), pj.experience, self.stamp())
        d = self._memo(("project", code, days), lambda: pj.project(code, days, lib), self.stamp())
        like = [[x | {"name": names.get(x["code"], x["code"])} for x in v] for v in d["like"]]
        return clean(d | {"name": names.get(code, code), "like": like})

    def replay(self) -> dict:
        """模拟账户：2026 年起按规则买卖的每一笔。"""
        from app.backtest.replay import refresh

        if self.stamp() is None:
            raise RuntimeError("还没有数据，请先点“更新数据”。")
        d = self._memo(("replay",), refresh, self.stamp())
        names = self.names()
        named = lambda v: [x | {"name": names.get(x["code"], x["code"])} for x in v]  # noqa: E731
        return clean(d | {"trades": named(d["trades"]), "open": named(d["open"])})

    def trade(self, code: str, buy: date, sell: date) -> dict:
        """一笔交易前后的 K 线，按最近一天前复权。"""
        d = load(["open", "high", "low", "close", "hfq", "amount"], buy - timedelta(days=95), sell + timedelta(days=45), codes=[normalize(code)])
        if d.empty:
            raise ValueError("没有这段行情")
        k = (d["hfq"] / d["hfq"].iloc[-1]).to_numpy()
        return clean({"dates": [f"{x:%Y-%m-%d}" for x in d["date"]], **{c: (d[c].to_numpy(float) * k).round(3) for c in ("open", "high", "low", "close")},
                      "amount": d["amount"]})

    def ledger(self) -> dict:
        from app.tracking.ledger import Ledger
        from app.tracking.review import summary

        with Ledger() as b:
            bad, runs = b.verify(), pd.read_sql("SELECT * FROM runs ORDER BY day DESC LIMIT 120", b.con)
            days, late = b.con.execute("SELECT count(DISTINCT day), count(DISTINCT CASE WHEN note = '补记' THEN day END) FROM runs").fetchone()
            p, res, s = b.picks(), b.results(), summary(b)
        names = self.names() if self.stamp() else {}
        out = []
        for x in p.sort_values(["day", "rank"], ascending=[False, True]).head(300).itertuples():
            y = {int(v.horizon): {"ret": v.ret, "base": v.base, "status": v.status} for v in res[res["pick"] == x.id].itertuples()}
            out.append({"day": x.day, "code": x.code, "name": names.get(x.code, ""), "rank": x.rank, "close": x.close, "version": f"{x.strategy} {x.version}",
                        "bought": json.loads(x.detail).get("建议买入", False), "results": y})
        return clean({"broken": bad, "runs": rows(runs), "days": days, "late": late, "picks": out, "total": len(p), "summary": rows(s) if len(s) else []})

    # ---- 导出与备份 ----
    def export(self, kind: str, params: dict | None = None) -> bytes:
        if kind == "pick":
            p = self.pick()
            head = {"rank": "排名", "code": "代码", "name": "名称", "industry": "行业", "close": "收盘", "shares": "建议股数", "amount": "金额", "note": "未买入原因或提醒"}
            sheets = {"可以买入": pd.DataFrame(p["buy"], columns=list(head)).rename(columns=head),
                      "观察清单": pd.DataFrame(p["watch"], columns=list(head)).rename(columns=head).drop(columns=["建议股数", "金额"]),
                      "剔除原因": pd.DataFrame(p["excluded"], columns=["why", "n"]).rename(columns={"why": "原因", "n": "只数"})}
        elif kind == "screen":
            s = self.screen(**(params or {}), limit=6000)
            d = pd.DataFrame(s["rows"])
            for k, (_, _, unit) in self.FIELDS.items():
                if k in d:
                    d[k] = pd.to_numeric(d[k]) / unit
            if "pct" in d:
                d["pct"] = pd.to_numeric(d["pct"]) * 100
            sheets = {"筛选结果": d.rename(columns={"code": "代码", "name": "名称", "industry": "行业", "pct": "今日涨幅（%）", "rank": "综合排名",
                                              **{k: f"{n}（{u}）" if u else n for k, (n, u, _) in self.FIELDS.items()}})}
        else:
            raise ValueError("不支持的导出类型")
        sheets["说明"] = pd.DataFrame({"说明": [DISCLAIMER, "结果来自历史统计，过去有效不代表将来有效。决策和盈亏由使用者自行承担。", f"数据截至 {self.day().day}"]})
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            for name, d in sheets.items():
                d.to_excel(w, sheet_name=name, index=False)
        return buf.getvalue()

    # ---- 大模型 ----
    def ai_stock(self, code: str) -> str:
        from app import ai

        x = self.stock(code, 20)
        facts = [f"{x['name']}（{x['code']}），{x['industry']}，{x['day']} 收盘 {x['close']}"]
        facts += [f"{s['name']}：{'；'.join(s['lines'])}" for s in x["sections"]]
        facts += [f"综合得分超过 {x['top']:.0%} 的股票" if x["score"] is not None else f"未参与打分：{x['why']}"]
        facts += [f"[{i}] {n['time']} 公告：{n['title']}" for i, n in enumerate(x["notices"][:12], 1)]
        return ai.write("把这只股票的情况写成一段体检报告，指出需要留意的地方。", "\n".join(facts))

    def ai_policy(self) -> dict:
        from app import ai

        facts, links, i = [], [], 0
        for t in self.heat()[:8]:
            for x in t["items"][:4]:
                i += 1
                facts.append(f"[{i}]（{t['theme']}，{x['level']}，{x['time'][:10]}）{x['title']}")
                links.append({"n": i, "title": x["title"], "url": x["url"]})
        return {"text": ai.write("概括最近两周国内政策的重点方向，按主题分点。", "\n".join(facts)), "links": links}
