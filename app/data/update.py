"""数据更新：每一步独立执行、单独记录，一步失败不影响其他步；中断后重跑会从断点继续。"""

import hashlib
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from app import config
from app.codes import board, is_old_bj, normalize
from app.data.db import Database
from app.data.http import FetchError, Http, NotFound, SourceDown
from app.data.sources import aks
from app.data.sources.cninfo import Cninfo
from app.data.sources.eastmoney import FINANCE, EastMoney
from app.data.sources.sina import Sina
from app.data.sources.tencent import Tencent

BARS = ["code", "date", "open", "high", "low", "close", "volume", "amount", "source"]


class Skip(Exception):
    """这一步现在不需要或不适合执行。"""


class Sources:
    def __init__(self, http: Http | None = None):
        http = http or Http(slow={"www.cninfo.com.cn": 0.15, "np-weblist.eastmoney.com": 0.5})
        self.sina, self.em, self.cninfo = Sina(http), EastMoney(http), Cninfo(http)
        self.tencent, self.ak = Tencent(http), aks

    def close(self) -> None:
        self.sina.close()


def target_day(days: list[date], now: datetime) -> date:
    """最近一个数据已就绪的交易日。"""
    limit = now.date() if now.time() >= config.DATA_READY else now.date() - timedelta(days=1)
    return max(d for d in days if d <= limit)


def is_settled(days: list[date], now: datetime) -> bool:
    """源站的“最新行情”此刻是否属于 target_day。交易日 8:30 到数据就绪之间不是。"""
    return now.date() not in days or not (8, 30) <= (now.hour, now.minute) < (config.DATA_READY.hour, 0)


def quarter_ends(start: date, end: date) -> list[date]:
    out = [date(y, m, d) for y in range(start.year, end.year + 1) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    return [x for x in out if start <= x <= end]


class Updater:
    STEPS = ("calendar", "securities", "daily", "turnover", "index", "finance", "valuation", "concepts",
             "concept_flow", "stock_flow", "limit_pool", "news", "notices")
    NAMES = dict(zip(STEPS, ("交易日历", "股票名单", "个股日线", "退市股换手率", "指数日线", "财务指标", "每日估值",
                             "概念成分", "概念资金流", "个股资金流", "涨跌停池", "新闻快讯", "公告")))

    def __init__(self, db: Database, src: Sources, now: datetime | None = None, workers: int = 4,
                 say: Callable[[str], None] = print):
        self.db, self.src, self.workers, self.say = db, src, workers, say
        self.now = now or config.now()
        self._snap: pd.DataFrame | None = None
        self.days: list[date] = []
        self._load_days()

    # ---- 调度 ----
    def run(self, only: list[str] | None = None) -> dict[str, str]:
        result = {}
        for step in only or self.STEPS:
            if step != "calendar" and not self.days:
                self._record("calendar", self.calendar, {})
                if not self.days:
                    self.say("没有交易日历，无法继续。请检查网络后重试。")
                    result[step] = "失败"
                    break
            self._record(step, getattr(self, step), result)
        return result

    def _record(self, step: str, fn, result: dict) -> None:
        t = time.monotonic()
        try:
            status, note = "完成", fn() or ""
        except Skip as e:
            status, note = "跳过", str(e)
        except FetchError as e:
            status, note = "失败", str(e)
        except Exception as e:  # 多半是网站改版导致解析失败，只影响这一步
            where = traceback.extract_tb(e.__traceback__)[-1]
            status, note = "失败", f"程序错误 {type(e).__name__}：{e}（{Path(where.filename).name}:{where.lineno}）"
        sec = time.monotonic() - t
        result[step] = status
        self.db.con.execute("INSERT INTO run_log VALUES (?, ?, ?, ?, ?, ?)",
                            [config.now(), self.day if self.days else None, step, status, sec, note])
        self.say(f"{status}  {self.NAMES[step]}  {sec:.0f}秒  {note}")

    def _load_days(self) -> None:
        self.days = [x[0] for x in self.db.con.execute("SELECT date FROM calendar ORDER BY date").fetchall()]
        if self.days:
            self._day_set = set(self.days)
            self.day = target_day(self.days, self.now)
            self.settled = is_settled(self._day_set, self.now)

    def _need_settled(self) -> None:
        if not self.settled:
            raise Skip(f"盘中数据未定，{config.DATA_READY:%H:%M} 后再更新")

    def _once(self, dataset: str) -> None:
        if self.db.done(dataset).get(str(self.day), (None, ""))[1] == "ok":
            raise Skip("今天已更新")

    # ---- 基础 ----
    def calendar(self) -> str:
        horizon = max(self.days, default=None)
        if horizon and horizon > self.now.date() + timedelta(days=20):
            raise Skip(f"已排到 {horizon}")
        days = self.src.sina.calendar()
        self.db.add("calendar", pd.DataFrame({"date": sorted(set(days))}), "INSERT OR REPLACE")
        self._load_days()
        return f"共 {len(days)} 天，排到 {max(days)}"

    def snapshot(self) -> pd.DataFrame:
        if self._snap is None:
            self._snap = self.src.sina.snapshot()
        return self._snap

    def securities(self) -> str:
        """名单 = 巨潮代码表（含退市）+ 新浪在市股票。"""
        live = self.snapshot()[["code", "name"]]
        before = self.db.one("SELECT count(*) FROM securities WHERE status = '在市'")
        if before and len(live) < before * 0.99:
            raise FetchError(f"在市股票从 {before} 只骤减到 {len(live)} 只，疑似名单不完整，保留旧名单")
        d = live.merge(self.src.cninfo.codes(), on="code", how="outer", suffixes=("", "_cn"))
        # 存托凭证（九号公司）不在新浪快照里，但正常交易，每天单独下载
        on = d["code"].isin(live["code"]) | d["cdr"].eq(True)
        d["status"] = on.map({True: "在市", False: "不在市"})
        d.loc[~on & d["code"].map(is_old_bj), "status"] = "旧代码"
        d["name"] = d["name"].fillna(d["name_cn"]).str.replace(" ", "")
        d["board"] = d["code"].map(board)
        old = dict(self.db.con.execute(
            "SELECT code, name FROM security_names QUALIFY row_number() OVER (PARTITION BY code ORDER BY date DESC) = 1"
        ).fetchall())
        changed = d[on & (d["name"] != d["code"].map(old))]
        with self.db.tx():
            self.db.con.execute("DELETE FROM securities")
            self.db.add("securities", d[["code", "name", "board", "status", "org_id"]])
            self.db.add("security_names", changed[["code", "name"]].assign(date=self.day))
        n = d["status"].value_counts()
        return f"在市 {n.get('在市', 0)}，不在市 {n.get('不在市', 0)}，北交所旧代码 {n.get('旧代码', 0)}（不入库）"

    # ---- 日线 ----
    def daily(self) -> str:
        status = dict(self.db.con.execute("SELECT code, status FROM securities").fetchall())
        if not status:
            raise FetchError("还没有股票名单")
        done = self.db.done("daily")
        i = self.days.index(self.day)
        prev = self.days[i - 1]
        listed = [c for c, s in status.items() if s == "在市"]
        gone = [c for c, s in status.items() if s == "不在市"]
        pending = [c for c in listed if c not in done or done[c][0] < self.day]
        appended = 0
        if pending and self.settled and self.db.meta("daily_day") == str(prev):
            ready = [c for c in pending if c in done and done[c][0] == prev]
            fast = self._append(ready)
            appended = len(fast)
            pending = [c for c in pending if c not in fast]
        todo = pending + [c for c in gone if done.get(c, (None, ""))[1] != "final"
                          and done.get(c, (date.min, ""))[0] < self.day]
        ok, failed, error = self._fetch_full(todo, set(gone))
        rows = self.db.one("SELECT count(*) FROM daily WHERE date = ?", [self.day])
        if self.settled:
            want = int((self.snapshot()["volume"] > 0).sum())
        else:
            want = len(listed)
        cover = rows / max(want, 1)
        if cover >= config.MIN_COVERAGE:
            self.db.set_meta("daily_day", self.day)
        note = f"{self.day} 有行情 {rows}/{want}（{cover:.1%}），追加 {appended}，完整下载 {ok}，失败 {failed}"
        if error:
            raise SourceDown(f"{error}。已保存 {ok} 只，重新运行会接着下载。{note}")
        if cover < config.MIN_COVERAGE:
            raise FetchError(f"覆盖率不足。{note}")
        return note

    def _append(self, codes: list[str]) -> set[str]:
        """用全市场快照补当天一行；除权和股本变动的股票另外刷新。返回处理成功的代码。"""
        snap = self.snapshot().set_index("code")
        self._verify_snapshot(snap)
        s = snap.loc[snap.index.isin(codes)].copy()
        last = self.db.df("""SELECT code, arg_max(close, date) AS last_close FROM daily GROUP BY code""")
        cap = self.db.df("SELECT code, arg_max(float_shares, date) AS cap FROM shares WHERE date <= ? GROUP BY code",
                         [self.day])  # 表里有未来日期的解禁预告
        s = s.join(last.set_index("code")).join(cap.set_index("code"))
        traded = s["volume"] > 0
        s = s[~traded | s["last_close"].notna()]  # 有成交却没有历史：交给完整下载
        traded = s["volume"] > 0
        ex = s[traded & ((s["preclose"] - s["last_close"]).abs() > 0.004)]
        moved = s[s["float_shares"].notna() & ((s["float_shares"] / s["cap"] - 1).abs() > 1e-4)]
        old_f = dict(self.db.con.execute(
            "SELECT code, arg_max(factor, date) FROM adj_factor WHERE date < ? GROUP BY code", [self.day]).fetchall())
        factors, bad = [], set()
        for c, d in self._map(self.src.sina.factors, list(ex.index)):
            if isinstance(d, Exception):
                bad.add(c)
                continue
            past = d[d["date"] <= pd.Timestamp(self.day)].sort_values("date")
            f = past["factor"].iloc[-1] if len(past) else 1.0
            if abs(ex.at[c, "last_close"] * old_f.get(c, 1.0) / f - ex.at[c, "preclose"]) > 0.0151:
                bad.add(c)  # 因子还没更新或历史不连续，改走完整下载
            else:
                factors.append(d.assign(code=c))
        shares = []
        for c, d in self._map(self.src.sina.shares, list(moved.index)):
            # 只用快照发现变动，不直接采用它的数值：实测个别股票的快照股本是错的
            if not isinstance(d, Exception):
                shares.append(d.assign(code=c))
        s = s[~s.index.isin(bad)]
        rows = s[s["volume"] > 0].reset_index().assign(date=self.day, source="新浪快照")
        with self.db.tx():
            self.db.con.execute("DELETE FROM daily WHERE date = ? AND code IN (SELECT unnest(?))",
                                [self.day, list(s.index)])
            self.db.add("daily", rows[BARS])
            if factors:
                self.db.replace("adj_factor", pd.concat(factors), "code")
            if shares:
                self.db.replace("shares", pd.concat(shares), "code")
            self.db.log("daily", [(c, self.day, "ok", None, "快照") for c in s.index])
        return set(s.index)

    def _verify_snapshot(self, snap: pd.DataFrame) -> None:
        """快照不带日期，用成交额最大的 5 只股票的日线反查，确认它确实是目标交易日的。"""
        for c in snap["amount"].nlargest(5).index:
            b = self.src.sina.bars(c).iloc[-1]
            if b["date"].date() != self.day or abs(b["close"] - snap.at[c, "close"]) > 0.004:
                raise FetchError(f"快照与 {c} 日线对不上（日线到 {b['date']:%Y-%m-%d}），源站可能尚未更新")

    def _map(self, fn, codes: list[str]):
        """并发执行，逐个给出 (代码, 结果或异常)；网站不可用时立即中止。"""
        ex = ThreadPoolExecutor(self.workers)
        jobs = {ex.submit(fn, c): c for c in codes}
        try:
            for job in as_completed(jobs):
                try:
                    yield jobs[job], job.result()
                except SourceDown:
                    raise
                except FetchError as e:
                    yield jobs[job], e
        finally:
            ex.shutdown(cancel_futures=True)

    def _fetch_full(self, codes: list[str], gone: set[str]) -> tuple[int, int, str]:
        caps = dict(self.db.con.execute(
            "SELECT code, arg_max(float_shares, date) FROM shares WHERE date <= ? GROUP BY code",
            [self.day]).fetchall())
        live = self.snapshot().set_index("code")["float_shares"] if codes else {}
        start = pd.Timestamp(config.HISTORY_START)

        def fetch(c: str):
            bars = self._clean(self.src.sina.bars(c))
            if bars.empty:
                return bars, None, None
            first = int((bars["date"] < start).sum())
            bars = bars.iloc[max(first - 1, 0):]  # 多留一行，供首日计算昨收
            if len(bars) == 1 and first:
                bars = bars.iloc[:0]  # 起点之前就退市了
            factors = self.src.sina.factors(c)
            shares = None
            if c not in gone and not (c in caps and abs(live.get(c, 0) / caps[c] - 1) < 1e-4):
                shares = self.src.sina.shares(c)
            return bars, factors, shares

        ok = failed = 0
        buf: list[tuple] = []
        t = time.monotonic()

        def flush():
            if not buf:
                return
            bars = [b.assign(code=c, source="新浪") for c, b, *_ in buf if len(b)]
            with self.db.tx():
                keys = pd.DataFrame({"code": [x[0] for x in buf]})
                self.db.con.register("_done", keys)
                self.db.con.execute("DELETE FROM daily WHERE code IN (SELECT code FROM _done)")
                self.db.con.unregister("_done")
                for table, i in (("adj_factor", 2), ("shares", 3)):
                    parts = [x[i].assign(code=x[0]) for x in buf if x[i] is not None and len(x[i])]
                    if parts:
                        self.db.replace(table, pd.concat(parts), "code")
                if bars:
                    self.db.add("daily", pd.concat(bars)[BARS])
                self.db.log("daily", [(c, self.day, self._state(c, gone, b, f), len(b), "") for c, b, f, _ in buf])
            buf.clear()

        error = ""
        try:
            for c, r in self._map(fetch, codes):
                if isinstance(r, NotFound):
                    r = (pd.DataFrame(), None, None)
                if isinstance(r, Exception):
                    failed += 1
                    continue
                buf.append((c, *r))
                ok += 1
                if len(buf) >= 100:
                    flush()
                    if ok % 500 == 0:
                        left = (time.monotonic() - t) / ok * (len(codes) - ok - failed)
                        self.say(f"    日线 {ok}/{len(codes)}，预计还需 {left / 60:.0f} 分钟")
        except SourceDown as e:
            error = str(e)
        finally:
            flush()  # 断网或按 Ctrl+C 时，已下载的也要落盘
        return ok, failed, error

    def _clean(self, bars: pd.DataFrame) -> pd.DataFrame:
        """去掉源站混入的脏数据：非交易日、停牌占位行、北交所开市前的零价格。"""
        good = (bars[["open", "high", "low", "close", "volume"]] > 0).all(axis=1)
        return bars[good & bars["date"].dt.date.isin(self._day_set)]

    def _state(self, code: str, gone: set[str], bars: pd.DataFrame, factors: pd.DataFrame | None) -> str:
        if factors is None:
            return "empty"  # 源站没有行情，多半尚未上市，以后再查
        # 不在市且停更超过 30 天才算终结，之后不再下载
        if code not in gone or (len(bars) and bars["date"].iloc[-1].date() > self.day - timedelta(days=30)):
            return "ok"
        return "final"

    def turnover(self) -> str:
        """新浪不给退市股和存托凭证的流通股本，换手率改从腾讯取。退市股只需补一次。"""
        done = self.db.done("turnover")
        d = self.db.df("""SELECT d.code, min(d.date) AS a, max(d.date) AS b, any_value(l.status) AS status
            FROM daily d JOIN fetch_log l ON l.dataset = 'daily' AND l.key = d.code
            WHERE d.code NOT IN (SELECT code FROM shares) GROUP BY d.code""")
        todo = {r.code: (r.a.date(), r.b.date()) for r in d.itertuples()
                if r.code not in done or (r.status != "final" and done[r.code][0] < self.day)}
        if not todo:
            raise Skip("已补齐")
        ok = failed = 0
        for c, r in self._map(lambda c: self.src.tencent.bars(c, *todo[c]), list(todo)):
            if isinstance(r, Exception):
                failed += 1
                continue
            r = r[r["turnover"] > 0]
            with self.db.tx():
                self.db.replace("turnover_ext", r.assign(code=c)[["code", "date", "turnover"]], "code")
                self.db.log("turnover", [(c, self.day, "ok", len(r), "")])
            ok += 1
        return f"补 {ok} 只，失败 {failed}"

    def index(self) -> str:
        done = self.db.done("index")
        todo = [c for c in config.INDEXES if done.get(c, (date.min,))[0] < self.day]
        if not todo:
            raise Skip("今天已更新")
        for c in todo:
            d = self.src.sina.bars(c)
            if d.empty or d["date"].iloc[-1].date() < self.day:
                raise FetchError(f"{config.INDEXES[c]} 尚未更新到 {self.day}")
            d = d[d["date"] <= pd.Timestamp(self.day)]
            with self.db.tx():
                self.db.replace("index_daily", d.assign(code=c), "code")
                self.db.log("index", [(c, self.day, "ok", len(d), "")])
        return f"{len(todo)} 个指数"

    # ---- 基本面 ----
    def finance(self) -> str:
        done = self.db.done("finance")
        periods = quarter_ends(config.HISTORY_START.replace(year=config.HISTORY_START.year - 1), self.now.date())
        recent = set(periods[-5:])  # 最近 5 期每天复查，捕捉新公告和修订
        todo = [p for p in periods if str(p) not in done or (p in recent and done[str(p)][0] < self.day)]
        if not todo:
            raise Skip("今天已更新")
        rows = revised = failed = 0
        with ThreadPoolExecutor(2) as ex:
            for p, job in [(p, ex.submit(self.src.em.finance, p)) for p in todo]:
                try:
                    d = job.result()
                except SourceDown:
                    raise
                except FetchError as e:
                    self.say(f"    {p} 失败：{e}")
                    failed += 1
                    continue
                a, b = self._save_finance(p, d)
                rows, revised = rows + a, revised + b
        note = f"{len(todo)} 个报告期，新增 {rows} 条，修订 {revised} 条"
        if failed:
            raise FetchError(f"{failed} 个报告期失败。{note}")
        return note

    def _save_finance(self, period: date, d: pd.DataFrame) -> tuple[int, int]:
        """只有数值变化才存新版本，旧版本保留，回测时才能还原当时看到的数字。"""
        new = old_n = 0
        with self.db.tx():
            if not d.empty:
                values = map(repr, d[["notice_date", *FINANCE.values()]].astype(object).itertuples(index=False, name=None))
                d = d.assign(hash=[hashlib.md5(v.encode()).hexdigest() for v in values], first_seen=self.now.date())
                old = dict(self.db.con.execute(
                    "SELECT code, arg_max(hash, first_seen) FROM finance WHERE report_date = ? GROUP BY code",
                    [period]).fetchall())
                d = d[d["hash"] != d["code"].map(old)]
                old_n = int(d["code"].isin(old).sum())
                new = len(d) - old_n
                self.db.con.execute("DELETE FROM finance WHERE report_date = ? AND first_seen = ? "
                                    "AND code IN (SELECT unnest(?))", [period, self.now.date(), list(d["code"])])
                self.db.add("finance", d)
            self.db.log("finance", [(str(period), self.day, "ok", new + old_n, "")])
        return new, old_n

    def valuation(self) -> str:
        self._once("valuation")
        d = self.src.em.valuation(self.day)
        if len(d) < 4000:
            raise FetchError(f"{self.day} 估值只有 {len(d)} 只，源站可能尚未更新")
        self._save_day("valuation", "valuation", d)
        return f"{len(d)} 只"

    def _save_day(self, dataset: str, table: str, d: pd.DataFrame, note: str = "") -> None:
        with self.db.tx():
            self.db.replace(table, d, "date")
            self.db.log(dataset, [(str(self.day), self.day, "ok", len(d), note)])

    # ---- 每日快照：这些数据源站不提供历史，漏一天就永远缺一天 ----
    def concepts(self) -> str:
        self._need_settled()
        self._once("concepts")
        c = self.src.sina.concepts()
        ids = dict(zip(c["concept_id"], c["concept"]))
        parts, failed = [], 0
        for cid, r in self._map(self.src.sina.concept_members, list(ids)):
            if isinstance(r, Exception):
                failed += 1
            else:
                parts.append(pd.DataFrame({"date": self.day, "concept": ids[cid], "code": r}))
        if failed > len(ids) * 0.02:
            raise FetchError(f"{failed}/{len(ids)} 个概念取不到成分")
        m = pd.concat(parts, ignore_index=True)
        real = c["concept"].map(m["concept"].value_counts())
        short = c.loc[(c["n"] < 100) & (real != c["n"]), "concept"]  # 源站列表的家数封顶显示 100，只能核对小概念
        c["n"] = real
        with self.db.tx():
            self.db.con.execute("DELETE FROM concept_day WHERE date = ? AND source = '新浪'", [self.day])
            self.db.add("concept_day", c.drop(columns="concept_id").assign(date=self.day, source="新浪"))
            self.db.replace("concept_member", m, "date")
            self.db.log("concepts", [(str(self.day), self.day, "ok", len(m), f"失败 {failed}")])
        return f"{len(ids)} 个概念，成分 {len(m)} 条，失败 {failed}" + (f"，家数对不上：{'、'.join(short[:5])}" if len(short) else "")

    def concept_flow(self) -> str:
        self._need_settled()
        self._once("concept_flow")
        d = self.src.ak.concept_flow().rename(columns={"name": "concept"})
        if len(d) < 200:
            raise FetchError(f"只有 {len(d)} 个概念，不完整")
        with self.db.tx():
            self.db.con.execute("DELETE FROM concept_day WHERE date = ? AND source = '同花顺'", [self.day])
            self.db.add("concept_day", d.assign(date=self.day, source="同花顺"))
            self.db.log("concept_flow", [(str(self.day), self.day, "ok", len(d), "")])
        return f"{len(d)} 个概念"

    def stock_flow(self) -> str:
        self._need_settled()
        self._once("stock_flow")
        d = self.src.ak.stock_flow()
        if len(d) < 4000:
            raise FetchError(f"只有 {len(d)} 只，不完整")
        self._save_day("stock_flow", "stock_flow", d.assign(code=d["code"].map(normalize), date=self.day))
        return f"{len(d)} 只"

    def limit_pool(self) -> str:
        self._once("limit_pool")
        d = self.src.ak.limit_pools(self.day)
        if d.empty:
            raise FetchError("涨跌停池为空")
        self._save_day("limit_pool", "limit_pool", d.assign(code=d["code"].map(normalize)))
        return "，".join(f"{k} {v}" for k, v in d["kind"].value_counts().items())

    # ---- 文本 ----
    def news(self) -> str:
        notes, errors = [], []
        last = self.db.one("SELECT max(time) FROM news WHERE source = '东方财富'")
        since = max(last or datetime.min, self.now - timedelta(days=30 if last else 3))
        try:
            d, complete = self.src.em.fast_news(since)
            self.db.add("news", d, "INSERT OR IGNORE")
            notes.append(f"东方财富 {len(d)}" + ("" if complete else "（更早的已取不到，中间有缺口）"))
        except FetchError as e:
            errors.append(str(e))
        try:
            d = self.src.ak.cls()
            self.db.add("news", d, "INSERT OR IGNORE")
            notes.append(f"财联社 {len(d)}")
        except FetchError as e:
            errors.append(str(e))
        end = self.now.date() - timedelta(days=0 if self.now.hour >= 21 else 1)
        done, n = self.db.done("cctv"), 0
        first = min((date.fromisoformat(k) for k in done), default=end - timedelta(days=2))
        first = max(first, end - timedelta(days=30))
        for i in range((end - first).days + 1):
            day = first + timedelta(days=i)
            if str(day) in done:
                continue
            try:
                d = self.src.ak.cctv(day)
                if d.empty:
                    raise FetchError(f"{day} 新闻联播为空")
                self.db.add("news", d, "INSERT OR IGNORE")
                self.db.log("cctv", [(str(day), day, "ok", len(d), "")])
                n += len(d)
            except FetchError as e:
                errors.append(str(e))
        notes.append(f"新闻联播 {n}")
        if errors:
            raise FetchError("；".join(errors) + "。已取得：" + "，".join(notes))
        return "，".join(notes)

    def notices(self) -> str:
        """公告按日期取，直到次日（晚间披露的公告日期是第二天）。取完整且已过期的日子不再重取。"""
        done, today = self.db.done("notices"), self.now.date()
        first = min((date.fromisoformat(k) for k in done), default=today - timedelta(days=4))
        first = max(first, today - timedelta(days=30))
        got, short = 0, []
        for i in range((today - first).days + 2):
            day = first + timedelta(days=i)
            asof, status = done.get(str(day), (date.min, ""))
            if status == "ok" and asof > day:
                continue
            d, total = self.src.cninfo.notices(day)
            self.db.add("notices", d, "INSERT OR IGNORE")
            state = "ok" if len(d) >= total else "partial"
            if state == "partial":
                short.append(f"{day} 取到 {len(d)}/{total}")
            self.db.log("notices", [(str(day), today, state, len(d), f"源站 {total}")])
            self.say(f"    公告 {day}：{len(d)}/{total}")
            got += len(d)
        return f"{got} 条" + (f"；未取全：{'，'.join(short)}" if short else "")
