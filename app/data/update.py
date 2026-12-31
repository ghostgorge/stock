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
from app.codes import board, is_old_bj, is_st, normalize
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


NEWS_DAYS = 14  # 新闻联播和公告往回补这么多天，正好够“近两周”的政策热度


def quarter_ends(start: date, end: date) -> list[date]:
    out = [date(y, m, d) for y in range(start.year, end.year + 1) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    return [x for x in out if start <= x <= end]


class Updater:
    NAMES = {
        "calendar": "交易日历", "securities": "股票名单", "daily": "个股日线", "turnover": "退市股换手率",
        "index": "指数日线", "finance": "财务指标", "valuation": "每日估值",
        "concepts": "概念成分", "concept_flow": "概念资金流", "stock_flow": "个股资金流", "limit_pool": "涨跌停池",
        "news": "新闻快讯", "notices": "公告",
        "balance": "资产负债", "forecast": "业绩预告", "holders": "股东户数", "unlock": "限售解禁",
        "institution": "机构龙虎榜", "bond_yield": "国债收益率", "risk_events": "风险公告", "st_names": "ST 历史",
        "valuation_history": "历史估值", "pledge": "股权质押", "margin": "融资融券",
    }
    STEPS = tuple(NAMES)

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
        good = date.fromisoformat(self.db.meta("daily_day") or "1900-01-01")  # 全市场都齐的最后一天
        last = prev if self.settled else self.day  # 当天的一行由快照追加，之前漏掉的几天逐只补
        ready = [c for c in pending if c in done and done[c][0] >= good]
        if ready and good < last and good in self._day_set and self.days.index(last) - self.days.index(good) <= config.MAX_GAP:
            filled = {c for c in ready if done[c] == (last, "filled")}  # 上次补到一半中断的
            ready = sorted(filled | self._fill([c for c in ready if c not in filled], good, last))
        elif good != last:
            ready = []
        if ready:
            self._refresh_shares(ready)
            fast = self._append(ready) if self.settled else set(ready)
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

    def _fill(self, codes: list[str], since: date, until: date) -> set[str]:
        """只补 since 之后到 until 的日线，不重下全部历史。返回补好的代码，其余的走完整下载。

        价格和成交量用新浪，成交额用腾讯，两家收盘价要一致；除权由东财的涨跌幅反推，另用腾讯的标记补充。
        """
        days = [d for d in self.days if since < d <= until]
        n = sum(since <= d <= self.now.date() for d in self.days) + 1
        self.say(f"    漏了 {len(days)} 个交易日，只补这几天（{days[0]} 到 {days[-1]}）")
        out: set[str] = set()
        buf: list[tuple] = []

        def flush():
            if not buf:
                return
            with self.db.tx():
                self.db.con.execute("DELETE FROM daily WHERE date > ? AND date <= ? AND code IN (SELECT unnest(?))",
                                    [since, until, [x[0] for x in buf]])
                self.db.add("daily", pd.concat([b.assign(code=c, source="新浪") for c, b, _ in buf])[BARS])
                if parts := [f.assign(code=c) for c, _, f in buf if f is not None]:
                    self.db.replace("adj_factor", pd.concat(parts), "code")
                self.db.log("daily", [(c, until, "filled", len(b), "补漏") for c, b, _ in buf])
            out.update(x[0] for x in buf)
            buf.clear()

        try:
            pre = {}
            for d, p in self._map(self.src.em.preclose, days, workers=3):
                if isinstance(p, Exception):
                    raise p
                pre[pd.Timestamp(d)] = p
            last = dict(self.db.con.execute(
                "SELECT code, arg_max(close, date) FROM daily WHERE date <= ? GROUP BY code", [since]).fetchall())
            fetch = lambda c: self._missing(c, last[c], pre, n)  # noqa: E731
            for c, r in self._map(fetch, [c for c in codes if c in last], self.workers * 2):  # 两个网站各分一半
                if isinstance(r, Exception):
                    continue
                buf.append((c, *r))
                if len(buf) >= 200:
                    flush()
                    if len(out) % 1000 == 0:
                        self.say(f"    已补 {len(out)}/{len(codes)}")
        except FetchError as e:
            self.say(f"    补漏中断：{e}。剩下的改为完整下载")
        finally:
            flush()
        return out

    def _missing(self, code: str, last: float, pre: dict, n: int) -> tuple[pd.DataFrame, pd.DataFrame | None]:
        """一只股票漏掉的日线；期间除过权的，连同新的复权因子。对不上就报错，由调用方改走完整下载。"""
        a = self._clean(self.src.sina.recent(code, n))
        b = self.src.tencent.recent(code, n)
        a, b = a[a["date"].isin(list(pre))], b[b["date"].isin(list(pre))]
        d = a.merge(b, on="date", suffixes=("", "_b"))
        if not len(a) == len(b) == len(d) or ((d["close"] - d["close_b"]).abs() > 0.004).any():
            raise FetchError(f"{code} 新浪和腾讯的日线对不上")
        avg = d["amount"] / d["volume"]
        if not avg.between(d["low"] * 0.998, d["high"] * 1.002).all():  # 腾讯把北交所的大宗交易也算进成交额
            raise FetchError(f"{code} 成交额和成交量对不上")
        before = d["close"].shift(fill_value=last)  # 前一个有成交的交易日的收盘价
        want = pd.Series([pre[t].get(code) for t in d["date"]], index=d.index, dtype=float)
        if not (d["ex"] | want.isna() | ((want - before).abs() > 0.006)).any():
            return d, None
        f = self.src.sina.factors(code).sort_values("date")
        at = lambda t: f.loc[f["date"] <= t, "factor"].iloc[-1] if (f["date"] <= t).any() else 1.0  # noqa: E731
        now = d["date"].map(at)
        was = now.shift(fill_value=at(min(pre) - pd.Timedelta(days=1)))
        if ((before * was / now - want).abs() > 0.0151).any():
            raise FetchError(f"{code} 复权因子和昨收对不上")
        return d, f

    def _append(self, codes: list[str]) -> set[str]:
        """用全市场快照补当天一行；除权和股本变动的股票另外刷新。返回处理成功的代码。"""
        snap = self.snapshot().set_index("code")
        self._verify_snapshot(snap)
        s = snap.loc[snap.index.isin(codes)].copy()
        last = self.db.df("""SELECT code, arg_max(close, date) AS last_close FROM daily GROUP BY code""")
        s = s.join(last.set_index("code"))
        traded = s["volume"] > 0
        s = s[~traded | s["last_close"].notna()]  # 有成交却没有历史：交给完整下载
        traded = s["volume"] > 0
        ex = s[traded & ((s["preclose"] - s["last_close"]).abs() > 0.004)]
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
        s = s[~s.index.isin(bad)]
        rows = s[s["volume"] > 0].reset_index().assign(date=self.day, source="新浪快照")
        with self.db.tx():
            self.db.con.execute("DELETE FROM daily WHERE date = ? AND code IN (SELECT unnest(?))",
                                [self.day, list(s.index)])
            self.db.add("daily", rows[BARS])
            if factors:
                self.db.replace("adj_factor", pd.concat(factors), "code")
            self.db.log("daily", [(c, self.day, "ok", None, "快照") for c in s.index])
        return set(s.index)

    def _refresh_shares(self, codes: list[str]) -> None:
        """流通股本变了的股票，重新取股本历史。"""
        s = self.snapshot().set_index("code")["float_shares"].reindex(codes).dropna()
        cap = dict(self.db.con.execute("SELECT code, arg_max(float_shares, date) FROM shares WHERE date <= ? GROUP BY code",
                                       [self.day]).fetchall())  # 表里有未来日期的解禁预告
        moved = [c for c, x in s.items() if c in cap and abs(x / cap[c] - 1) > 1e-4]
        # 只用快照发现变动，不直接采用它的数值：实测个别股票的快照股本是错的
        parts = [d.assign(code=c) for c, d in self._map(self.src.sina.shares, moved) if not isinstance(d, Exception)]
        if parts:
            self.db.replace("shares", pd.concat(parts), "code")

    def _verify_snapshot(self, snap: pd.DataFrame) -> None:
        """快照不带日期，用成交额最大的 5 只股票的日线反查，确认它确实是目标交易日的。"""
        for c in snap["amount"].nlargest(5).index:
            b = self.src.sina.bars(c).iloc[-1]
            if b["date"].date() != self.day or abs(b["close"] - snap.at[c, "close"]) > 0.004:
                raise FetchError(f"快照与 {c} 日线对不上（日线到 {b['date']:%Y-%m-%d}），源站可能尚未更新")

    def _map(self, fn, codes: list, workers: int | None = None):
        """并发执行，逐个给出 (输入, 结果或异常)；网站不可用时立即中止。"""
        ex = ThreadPoolExecutor(workers or self.workers)
        jobs = {ex.submit(fn, c): c for c in codes}
        try:
            for job in as_completed(jobs):
                try:
                    yield jobs[job], job.result()
                except SourceDown:
                    raise
                except FetchError as e:
                    yield jobs[job], e
                except Exception as e:  # 一只股票的数据有意外，只算它失败；大面积失败由覆盖率检查拦住
                    yield jobs[job], FetchError(f"{type(e).__name__}：{e}")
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
        periods = self._periods()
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

    # ---- 按日期批量取的数据：历史取一次，近期每天复查 ----
    def _series(self, name: str, spans: dict[date, tuple[date, date]], column: str, refresh: set[date]) -> str:
        """spans：键 → 起止日期。每个键的数据整体替换，所以重跑安全。"""
        done = self.db.done(name)

        def due(k: date) -> bool:
            upto, status = done.get(str(k), (None, ""))
            if upto is None:
                return True
            # 复查近期；空结果多半是源站还没发布，两周内继续查
            return upto < self.day and (k in refresh or status == "empty" and k > self.day - timedelta(days=14))

        todo = [k for k in spans if due(k)]
        if not todo:
            raise Skip("今天已更新")
        rows = failed = 0
        t = time.monotonic()
        for n, (k, d) in enumerate(self._map(lambda k: self.src.em.table(name, *spans[k]), todo, workers=3), 1):
            if isinstance(d, Exception):
                failed += 1
                continue
            a, b = spans[k]
            with self.db.tx():
                self.db.con.execute(f"DELETE FROM {name} WHERE {column} BETWEEN ? AND ?", [a, b])
                self.db.add(name, d)
                self.db.log(name, [(str(k), self.day, "ok" if len(d) else "empty", len(d), "")])
            rows += len(d)
            if n % 100 == 0:
                self.say(f"    {self.NAMES[name]} {n}/{len(todo)}，预计还需 "
                         f"{(time.monotonic() - t) / n * (len(todo) - n) / 60:.0f} 分钟")
        if failed:
            raise FetchError(f"{failed}/{len(todo)} 批失败，重新运行会补上")
        return f"{len(todo)} 批，{rows} 行"

    def _periods(self, ahead: int = 0) -> list[date]:
        start = config.HISTORY_START.replace(year=config.HISTORY_START.year - 1)
        return quarter_ends(start, self.now.date() + timedelta(days=ahead))

    def _months(self, ahead: int = 0) -> dict[date, tuple[date, date]]:
        """{月初: (月初, 月末)}，从 FACTOR_START 到 ahead 个月之后。"""
        m = pd.date_range(config.FACTOR_START, pd.Timestamp(self.day) + pd.DateOffset(months=ahead), freq="MS")
        return {x.date(): (x.date(), (x + pd.offsets.MonthEnd()).date()) for x in m}

    def _week_ends(self) -> list[date]:
        """每周最后一个交易日，不含本周未结束的。"""
        d = pd.Series(self.days)
        d = d[d >= config.FACTOR_START]
        week = pd.to_datetime(d).dt.to_period("W")
        last = d.groupby(week).max()
        return [x for x in last if x <= self.day]

    def balance(self) -> str:
        p = self._periods()
        return self._series("balance", {x: (x, x) for x in p}, "report_date", set(p[-5:]))

    def forecast(self) -> str:
        p = self._periods(ahead=95)  # 三季报时常会预告全年
        return self._series("forecast", {x: (x, x) for x in p}, "report_date", set(p[-4:]))

    def holders(self) -> str:
        p = self._periods()
        return self._series("holders", {x: (x, x) for x in p}, "end_date", set(p[-3:]))

    def unlock(self) -> str:
        m = self._months(ahead=12)
        return self._series("unlock", m, "date", set(list(m)[-14:]))

    def institution(self) -> str:
        m = self._months()
        return self._series("institution", m, "date", set(list(m)[-1:]))

    def pledge(self) -> str:
        """源站每周公布一次。较早的历史每月取一次就够，质押比例变化很慢。"""
        w = self._week_ends()
        monthly = pd.Series(w).groupby(pd.to_datetime(pd.Series(w)).dt.to_period("M")).max()
        return self._series("pledge", {x: (x, x) for x in sorted({*monthly, *w[-4:]})}, "date", set())

    def margin(self) -> str:
        """当天数据次日上午才公布。较早的历史每周取一次。"""
        recent = [d for d in self.days if d <= self.day][-10:]
        return self._series("margin", {x: (x, x) for x in sorted({*self._week_ends(), *recent})}, "date", set())

    def bond_yield(self) -> str:
        last = self.db.one("SELECT max(date) FROM bond_yield")
        if last and last >= self.day:
            raise Skip("今天已更新")
        d = self.src.em.bond_yield((last or config.FACTOR_START) - timedelta(days=10))
        self.db.add("bond_yield", d, "INSERT OR REPLACE")
        return f"{len(d)} 天，最新 {max(d['date'])}"

    def valuation_history(self) -> str:
        """历史估值每月取最后一个交易日，用来得到各时点的总股本，月内市值由复权价推算。"""
        have = {x[0] for x in self.db.con.execute("SELECT DISTINCT date FROM valuation").fetchall()}
        d = pd.Series([x for x in self.days if date(2018, 1, 1) <= x <= self.day])
        todo = [x for x in d.groupby(pd.to_datetime(d).dt.to_period("M")).max() if x not in have]
        if not todo:
            raise Skip("已补齐")
        failed = 0
        for _, v in self._map(self.src.em.valuation, todo, workers=3):
            if isinstance(v, Exception) or v.empty:
                failed += 1
            else:
                self.db.replace("valuation", v, "date")
        if failed:
            raise FetchError(f"{failed}/{len(todo)} 个月失败，重新运行会补上")
        return f"{len(todo)} 个月"

    RISK_WORDS = ("风险警示", "立案", "行政处罚事先告知书", "终止上市")

    def risk_events(self) -> str:
        """按标题搜索历史公告：立案、处罚、戴帽摘帽、退市。ST 历史状态也由它还原。"""
        done = self.db.done("risk_events")
        q = pd.period_range(pd.Timestamp(config.HISTORY_START), pd.Timestamp(self.now.date()), freq="Q")
        jobs = [(w, p.start_time.date(), p.end_time.date()) for p in q for w in self.RISK_WORDS]
        key = lambda j: f"{j[0]}|{j[1]}"  # noqa: E731
        todo = [j for j in jobs if key(j) not in done
                or (done[key(j)][0] < self.day and j[2] >= self.day - timedelta(days=7))]
        if not todo:
            raise Skip("今天已更新")
        n = failed = 0
        for j, d in self._map(lambda j: self.src.cninfo.search(*j), todo, workers=2):
            if isinstance(d, Exception):
                self.say(f"    {d}")
                failed += 1
                continue
            with self.db.tx():
                self.db.add("risk_events", d, "INSERT OR IGNORE")
                self.db.log("risk_events", [(key(j), self.day, "ok", len(d), "")])
            n += len(d)
        if failed:
            raise FetchError(f"{failed}/{len(todo)} 批失败，重新运行会补上")
        return f"{len(todo)} 批，{n} 条"

    def st_names(self) -> str:
        """相邻两次见到的简称，一次是 ST 一次不是，就在中间二分查找，把戴帽摘帽日期定位到公告当天。"""
        done = self.db.done("st_names")
        d = self.db.df("""WITH x AS (SELECT code, date, st, lag(st) OVER w AS st0, lag(date) OVER w AS date0 FROM names
              WINDOW w AS (PARTITION BY code ORDER BY date))
            SELECT x.code, x.date0, x.date, x.st, s.org_id FROM x JOIN securities s USING (code)
            WHERE x.st <> x.st0 AND x.date - x.date0 > 1 AND s.org_id IS NOT NULL""")
        todo = {f"{r.code}|{r.date0:%Y%m%d}|{r.date:%Y%m%d}": r for r in d.itertuples()}
        todo = {k: r for k, r in todo.items() if k not in done}
        if not todo:
            raise Skip("没有新的变化")
        failed = 0

        def fetch(k: str):
            r = todo[k]
            lo, hi, found = r.date0.date(), r.date.date(), []
            before = lo  # 最后一次见到旧状态的日期
            step = timedelta(days=8)  # 变化多半紧跟在上一条公告之后，先看近处，再逐步放大
            while hi - lo > timedelta(days=1):
                mid = lo + min(step, (hi - lo + timedelta(days=1)) // 2)
                step *= 4
                n = self.src.cninfo.names(r.code, r.org_id, lo + timedelta(days=1), mid)
                found.append(n)
                new = [x == r.st for x in n["name"].map(is_st)]
                if not new:
                    lo = mid  # 这段没有公告
                elif new[-1]:
                    old = max((i for i, x in enumerate(new) if not x), default=-1)
                    hi = n["date"].iloc[old + 1]
                    if old >= 0:
                        before = n["date"].iloc[old]
                        break
                else:
                    lo = before = n["date"].iloc[-1]
            # 缩小后的区间也算查过，下次不再重复
            return (pd.concat(found).drop_duplicates() if found else None), f"{r.code}|{before:%Y%m%d}|{hi:%Y%m%d}"

        t = time.monotonic()
        for i, (k, n) in enumerate(self._map(fetch, list(todo), workers=3), 1):
            if i % 100 == 0:
                self.say(f"    ST 历史 {i}/{len(todo)}，预计还需 "
                         f"{(time.monotonic() - t) / i * (len(todo) - i) / 60:.0f} 分钟")
            if isinstance(n, Exception):
                failed += 1
                continue
            n, narrowed = n
            rows = 0 if n is None else len(n)
            with self.db.tx():
                self.db.add("name_obs", n)
                self.db.log("st_names", [(x, self.day, "ok", rows, "") for x in {k, narrowed}])
        if failed:
            raise FetchError(f"{failed}/{len(todo)} 处失败，重新运行会补上")
        n = self.db.one("SELECT count(DISTINCT code) FROM st_period")
        return f"细查 {len(todo)} 处变化，共 {n} 只股票有过 ST"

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
        first = end - timedelta(days=NEWS_DAYS)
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
                self.say(f"    新闻联播 {day}：{len(d)} 条")
            except FetchError as e:
                errors.append(str(e))
        notes.append(f"新闻联播 {n}")
        if errors:
            raise FetchError("；".join(errors) + "。已取得：" + "，".join(notes))
        return "，".join(notes)

    def notices(self) -> str:
        """公告按日期取，直到次日（晚间披露的公告日期是第二天）。取完整且已过期的日子不再重取。"""
        done, today = self.db.done("notices"), self.now.date()
        first = today - timedelta(days=NEWS_DAYS)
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
