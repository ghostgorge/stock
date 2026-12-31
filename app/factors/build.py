"""生成全市场因子表。

结果按月存成 parquet：<数据目录>/factors/2025-06.parquet，一行是一只股票的一个交易日。
每月整体重写，重跑和补跑都不会产生重复。只补最近几个月时，结果与从头计算相同。
"""

import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Executor, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from datetime import date
from multiprocessing import get_context
from pathlib import Path

import pandas as pd

from app import config
from app.codes import with_market
from app.data.db import Database
from app.factors.chips import chips
from app.factors.fundamental import finance_events, forecast_events
from app.factors.market import MARKET_SQL
from app.factors.technical import WARMUP, technical

VERSION = "1"  # 因子算法有变化时加一，旧结果会自动从头重算
BATCH = 60  # 每个任务的股票数
KEYS = ["code", "date", "open", "high", "low", "close", "preclose", "hfq", "float_shares", "amount", "st"]

PANEL_SQL = """WITH base AS (
  SELECT p.*, s.board, p.close * p.hfq AS adj, v.industry, v.total_mv AS v_mv, v.adj AS v_adj
  FROM price p JOIN securities s USING (code)
  ASOF LEFT JOIN val v ON p.code = v.code AND p.date >= v.date
), f AS (
  SELECT b.*, f.* EXCLUDE (code, date), f.date AS report_notice
  FROM base b ASOF LEFT JOIN fin f ON b.code = f.code AND b.date >= f.date
), g AS (
  SELECT f.*, x.forecast_report, x.forecast_yoy, x.forecast_loss, x.forecast_bad
  FROM f ASOF LEFT JOIN fcst x ON f.code = x.code AND f.date >= x.date
), h AS (
  SELECT g.*, h.change_pct / 100 AS holders_chg, h.known AS holders_known
  FROM g ASOF LEFT JOIN hold h ON g.code = h.code AND g.date >= h.known
), i AS (
  SELECT h.*, m.balance_pct / 100 AS m_pct, m.net10 AS m_net, m.date AS m_date
  FROM h ASOF LEFT JOIN margin m ON h.code = m.code AND h.date > m.date  -- 次日上午才公布
), j AS (
  SELECT i.*, p.ratio / 100 AS p_ratio, p.date AS p_date
  FROM i ASOF LEFT JOIN pledge p ON i.code = p.code AND i.date > p.date + 7  -- 每周公布，留一周
), k AS (
  SELECT j.*,
    -- 市值：有历史估值就从那天按复权价推算；2018 年以前用报告期末股本（归母权益 ÷ 每股净资产）推算
    coalesce(v_mv * adj / v_adj, parent_equity / nullif(bps * report_hfq, 0) * adj) AS total_mv
  FROM j
)
SELECT
  {keys}, board, coalesce(k.industry, last_industry.industry) AS industry,
  {price_factors},
  CASE WHEN ret20 IS NOT NULL THEN percent_rank() OVER (PARTITION BY k.date, ret20 IS NULL ORDER BY ret20) END AS rps20,
  CASE WHEN ret60 IS NOT NULL THEN percent_rank() OVER (PARTITION BY k.date, ret60 IS NULL ORDER BY ret60) END AS rps60,
  CASE WHEN ret120 IS NOT NULL THEN percent_rank() OVER (PARTITION BY k.date, ret120 IS NULL ORDER BY ret120) END AS rps120,
  CASE WHEN ret250 IS NOT NULL THEN percent_rank() OVER (PARTITION BY k.date, ret250 IS NULL ORDER BY ret250) END AS rps250,
  avg(ret20) OVER (PARTITION BY k.date, coalesce(k.industry, last_industry.industry)) AS ind_ret20,
  avg(ret60) OVER (PARTITION BY k.date, coalesce(k.industry, last_industry.industry)) AS ind_ret60,
  total_mv, k.close * k.float_shares AS float_mv,
  net_profit_ttm / total_mv AS ep, net_profit_deducted_ttm / total_mv AS ep_ded,
  parent_equity / total_mv AS bp, revenue_ttm / total_mv AS sp, ocf_ttm / total_mv AS cfp,
  roe_ttm, roe_ded_ttm, gross_margin, gross_margin_chg, rev_yoy, profit_yoy, profit_ded_yoy, profit_accel, sue,
  cash_quality, accruals, debt_ratio, debt_interest, goodwill_ratio,
  report_date, date_diff('day', report_notice, k.date) AS report_age,
  CASE WHEN forecast_report > report_date OR report_date IS NULL THEN forecast_yoy END AS forecast_yoy,
  CASE WHEN k.date - holders_known <= 200 THEN holders_chg END AS holders_chg,
  CASE WHEN k.date - m_date <= 12 THEN m_pct END AS margin_pct,
  CASE WHEN k.date - m_date <= 12 THEN m_net / nullif(k.close * k.float_shares, 0) END AS margin_net10,
  (SELECT sum(net) FROM inst n WHERE n.code = k.code AND n.date BETWEEN k.date - 30 AND k.date)
    / nullif(k.close * k.float_shares, 0) AS inst_net30,
  coalesce((SELECT sum(ratio) FROM unlock u WHERE u.code = k.code AND u.date > k.date AND u.date <= k.date + 30), 0)
    AS unlock30,
  CASE WHEN k.date - p_date <= 60 THEN p_ratio ELSE 0 END AS pledge_ratio,
  coalesce(annual_loss, 0) AS annual_loss, coalesce(equity_negative, 0) AS equity_negative,
  coalesce(bad_opinion, 0) AS bad_opinion,
  CASE WHEN forecast_report > report_date THEN forecast_loss ELSE 0 END AS forecast_loss,
  CASE WHEN forecast_report > report_date THEN forecast_bad ELSE 0 END AS forecast_bad,
  (SELECT count(*) FROM probe_events e WHERE e.code = k.code AND e.date BETWEEN k.date - 365 AND k.date)
    AS probe_events,
  (SELECT count(*) FROM delist_events e WHERE e.code = k.code AND e.date BETWEEN k.date - 90 AND k.date)
    AS delist_events
FROM k LEFT JOIN last_industry ON k.code = last_industry.code
"""

HELPERS = """
CREATE OR REPLACE TEMP TABLE val AS
  SELECT v.code, v.date, v.industry, v.total_mv, k.close * k.hfq AS adj
  FROM valuation v ASOF JOIN bars k ON v.code = k.code AND v.date >= k.date WHERE v.total_mv > 0;
CREATE OR REPLACE TEMP TABLE last_industry AS SELECT code, arg_min(industry, date) AS industry FROM valuation GROUP BY code;
CREATE OR REPLACE TEMP TABLE fin AS
  SELECT e.*, coalesce(k.hfq, 1) AS report_hfq FROM fin_events e
  ASOF LEFT JOIN bars k ON e.code = k.code AND e.report_date >= k.date;
CREATE OR REPLACE TEMP TABLE hold AS
  SELECT code, coalesce(notice_date, end_date + 60) AS known, arg_max(change_pct, end_date) AS change_pct
  FROM holders GROUP BY ALL;
-- 同一天因多个原因上榜时取单日口径，避免重复累加
CREATE OR REPLACE TEMP TABLE inst AS
  SELECT code, date, arg_min(net, (contains(reason, '连续'), reason)) AS net FROM institution GROUP BY ALL;
CREATE OR REPLACE TEMP TABLE probe_events AS
  SELECT DISTINCT code, date FROM events WHERE kind = '立案处罚';
CREATE OR REPLACE TEMP TABLE delist_events AS
  SELECT DISTINCT code, date FROM events WHERE kind = '终止上市';
"""


def folder() -> Path:
    p = config.data_dir() / "factors"
    p.mkdir(exist_ok=True)
    return p


def _work(d: pd.DataFrame, keep: date) -> pd.DataFrame:
    """子进程：一批股票的技术和筹码因子，只返回 keep 及以后的行。"""
    parts = []
    for _, x in d.groupby("code", sort=False):
        x = x.reset_index(drop=True)
        n = int((x["date"] >= pd.Timestamp(keep)).sum())
        if not n:
            continue
        f = pd.concat([x[KEYS], technical(x, x["board"].iloc[0]).astype("float32"),
                       chips(x, only_last=n).astype("float32")], axis=1)
        parts.append(f.iloc[-n:])
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


class _Inline(Executor):
    """单进程执行，用于测试和内存小的电脑。"""

    def submit(self, fn, *args):
        f = Future()
        f.set_result(fn(*args))
        return f


def price_factors(db: Database, start: date, end: date, out: Path, workers: int, say: Callable) -> None:
    """逐只计算价格类因子，分批写到 out 目录。"""
    con = db.con
    con.execute("""CREATE OR REPLACE TEMP TABLE bars AS
        WITH old AS (SELECT code FROM shares GROUP BY code HAVING min(date) < ?),
        k AS (SELECT *, row_number() OVER (PARTITION BY code ORDER BY date)
                 + CASE WHEN code IN (FROM old) THEN 1000 ELSE 0 END AS listed_days FROM kline WHERE date <= ?)
        SELECT k.*, s.board, EXISTS (SELECT 1 FROM st_period t WHERE t.code = k.code AND k.date >= t.start_date
                 AND k.date < t.end_date) AS st
        FROM k JOIN securities s USING (code) ORDER BY k.code, k.date""", [config.HISTORY_START, end])
    # 停牌久的股票按自己的交易日往前数，不按日历
    codes = [x[0] for x in con.execute("SELECT DISTINCT code FROM bars WHERE date >= ? ORDER BY code",
                                       [start]).fetchall()]
    batches = [codes[i: i + BATCH] for i in range(0, len(codes), BATCH)]
    sql = """SELECT code, date, open, high, low, close, preclose, hfq, float_shares, amount, turnover, st, listed_days,
             board FROM bars WHERE code BETWEEN ? AND ? AND code IN (SELECT unnest(?))
             QUALIFY count(*) FILTER (WHERE date < ?) OVER (PARTITION BY code ORDER BY date DESC) <= ?
             ORDER BY code, date"""
    t = time.monotonic()
    # 用 spawn：与 Windows 一致，也避免复制正在使用的数据库线程
    pool = ProcessPoolExecutor(workers, mp_context=get_context("spawn")) if workers > 1 else _Inline()
    with pool as ex:
        running, i, done = {}, 0, 0
        while i < len(batches) or running:
            while i < len(batches) and len(running) < workers + 2:  # 限制在途数量，内存才不会涨
                b = batches[i]
                d = con.execute(sql, [b[0], b[-1], b, start, WARMUP]).df()
                running[ex.submit(_work, d, start)] = i
                i += 1
            for fut in wait(running, return_when=FIRST_COMPLETED).done:
                n = running.pop(fut)
                _save(con, "SELECT * FROM _d", out / f"{n:04d}.parquet", _d=fut.result())
                done += 1
                if done % 20 == 0:
                    left = (time.monotonic() - t) / done * (len(batches) - done)
                    say(f"    价格类因子 {done}/{len(batches)}，预计还需 {left / 60:.1f} 分钟")


def _save(con, sql: str, path: Path, exact: bool = False, **frames) -> int:
    """查询结果存为 parquet。因子列用单精度，NaN 和无穷一律存成空值，避免比较时被当成极大值。"""
    for name, d in frames.items():
        con.register(name, d)
    cols = []
    for name, kind, *_ in con.execute(f"DESCRIBE {sql}").fetchall():
        if kind.startswith("TIMESTAMP"):
            cols.append(f"{name}::DATE AS {name}")
        elif kind in ("DOUBLE", "FLOAT"):
            size = "DOUBLE" if exact or name in KEYS or name in ("total_mv", "float_mv") else "FLOAT"
            cols.append(f"CASE WHEN isfinite({name}) THEN {name}::{size} END AS {name}")
        else:
            cols.append(name)
    part = path.with_suffix(".part")
    con.execute(f"COPY (SELECT {', '.join(cols)} FROM ({sql})) TO '{part.as_posix()}' "
                "(FORMAT parquet, PARQUET_VERSION v2, COMPRESSION zstd)")
    for i in range(20):  # Windows 上界面正在读这个文件时不能替换，稍等再试
        try:
            os.replace(part, path)
            break
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.25)
    for name in frames:
        con.unregister(name)
    return con.execute(f"SELECT count(*) FROM read_parquet('{path.as_posix()}')").fetchall()[0][0]


def prepare_events(db: Database) -> None:
    """把财务、预告、风险公告整理成按生效日排列的临时表。"""
    from app.factors.risk import classify

    fin = db.df("""SELECT f.*, b.goodwill, b.short_loan, b.long_loan, b.bond, b.due_1y, b.parent_equity, b.opinion
        FROM finance_pit f LEFT JOIN (SELECT * FROM balance QUALIFY row_number() OVER
          (PARTITION BY code, report_date ORDER BY notice_date DESC) = 1) b USING (code, report_date)""")
    events = db.df("""SELECT code, time::DATE AS date, title FROM risk_events
        WHERE code[1] IN ('0', '3', '6') OR code[1:2] = '92'""")  # 其余是 B 股、债券或没有代码
    events["kind"] = [classify(x) for x in events["title"]]
    events["code"] = events["code"].map(with_market)
    for name, d in (("fin_events", finance_events(fin)), ("fcst", forecast_events(db.df("SELECT * FROM forecast"))),
                    ("events", events.dropna(subset=["kind"])[["code", "date", "kind"]])):
        db.con.register("_d", d)
        dates = [f"{c}::DATE AS {c}" for c in ("date", "report_date", "forecast_report") if c in d]
        db.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT * REPLACE ({', '.join(dates)}) FROM _d")
        db.con.unregister("_d")
    db.con.execute(HELPERS)


def build(db: Database, start: date | None = None, end: date | None = None, workers: int | None = None,
          say: Callable[[str], None] = print, out: Path | None = None) -> str:
    """计算 start 所在月到 end 的因子。start 缺省时从已有的最后一个月续算，没有则从头算。"""
    out = out or folder()
    last = db.one("SELECT max(date) FROM daily")
    if last is None:
        raise RuntimeError("还没有日线数据，请先更新")
    end = min(end or last, last)
    have = sorted(out.glob("????-??.parquet"))
    mark = out / "version"
    if have and (not mark.exists() or mark.read_text() != VERSION):
        say("因子算法已更新，从头计算。")
        for f in have:
            f.unlink()
        have, start = [], None
    mark.write_text(VERSION)
    if start is None:
        start = date.fromisoformat(have[-1].stem + "-01") if have else config.FACTOR_START
    start = start.replace(day=1)
    workers = workers or max(1, min(8, (os.cpu_count() or 2) - 1))
    tmp = out / "tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        try:
            price_factors(db, start, end, tmp, workers, say)
        except BrokenProcessPool as e:
            raise RuntimeError("计算进程意外退出，多半是内存不足。请关闭其他程序，"
                               "再运行 python -m app factors --workers 1") from e
        prepare_events(db)
        src = f"'{(tmp / '*.parquet').as_posix()}'"
        cols = [r[0] for r in db.con.execute(f"DESCRIBE SELECT * FROM read_parquet({src})").fetchall()]
        sql = PANEL_SQL.format(keys=", ".join(f"k.{c}" for c in KEYS),
                               price_factors=", ".join(c for c in cols if c not in KEYS))
        months = pd.period_range(start, end, freq="M")
        n = 0
        for m in months:
            a, b = m.start_time.date(), m.end_time.date()
            db.con.execute(f"CREATE OR REPLACE TEMP VIEW price AS SELECT * FROM read_parquet({src}) "
                           f"WHERE date BETWEEN DATE '{a}' AND DATE '{b}'")
            n += _save(db.con, sql + " ORDER BY code, date", out / f"{m}.parquet")
        db.con.execute("DROP VIEW IF EXISTS price")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _save(db.con, MARKET_SQL.format(src=f"'{(out / '????-??.parquet').as_posix()}'"), out / "market.parquet", exact=True)
    return f"{start:%Y-%m} 至 {end}，{n} 行，{len(months)} 个月"


def load(columns: list[str] | None = None, start: date | None = None, end: date | None = None,
         codes: list[str] | None = None, last: int | None = None, path: Path | None = None) -> pd.DataFrame:
    """读取因子。只列出需要的列会快很多。last 只取每只股票最近几天。"""
    import duckdb

    path = path or folder()
    files = sorted(path.glob("????-??.parquet"))
    if start:
        files = [f for f in files if f.stem >= f"{start:%Y-%m}"]
    if end:
        files = [f for f in files if f.stem <= f"{end:%Y-%m}"]
    if not files:
        return pd.DataFrame()
    cols = ", ".join(dict.fromkeys(["code", "date", *columns])) if columns else "*"
    where = [f"date {op} DATE '{d}'" for op, d in ((">=", start), ("<=", end)) if d]
    if codes:
        where.append(f"code IN ({', '.join(repr(c) for c in codes)})")
    tail = f"QUALIFY row_number() OVER (PARTITION BY code ORDER BY date DESC) <= {int(last)}" if last else ""
    src = ", ".join(f"'{f.as_posix()}'" for f in files)
    with duckdb.connect() as con:
        con.execute("SET enable_progress_bar = false")
        return con.execute(f"SELECT {cols} FROM read_parquet([{src}]) WHERE {' AND '.join(where) or 'true'} "
                           f"{tail} ORDER BY date, code").df()
