"""本地行情库（DuckDB 单文件）。

原则：只存不复权价格和原始因子，复权价、换手率、昨收都由视图现算，避免不同口径混在一起。
"""

import time
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from app.config import data_dir, now
from app.data.sources.eastmoney import FINANCE, VALUATION

_fin = ",\n  ".join(f"{c} DOUBLE" for c in FINANCE.values())
_val = ", ".join(f"{c} DOUBLE" for c in VALUATION.values())

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta(key VARCHAR PRIMARY KEY, value VARCHAR);
CREATE TABLE IF NOT EXISTS fetch_log(dataset VARCHAR, key VARCHAR, upto DATE, status VARCHAR, rows BIGINT,
  note VARCHAR, ts TIMESTAMP, PRIMARY KEY(dataset, key));
CREATE TABLE IF NOT EXISTS run_log(ts TIMESTAMP, day DATE, step VARCHAR, status VARCHAR, seconds DOUBLE, note VARCHAR);
CREATE TABLE IF NOT EXISTS calendar(date DATE PRIMARY KEY);
CREATE TABLE IF NOT EXISTS securities(code VARCHAR PRIMARY KEY, name VARCHAR, board VARCHAR, status VARCHAR,
  org_id VARCHAR);
CREATE TABLE IF NOT EXISTS security_names(date DATE, code VARCHAR, name VARCHAR);
CREATE TABLE IF NOT EXISTS daily(code VARCHAR, date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
  volume DOUBLE, amount DOUBLE, source VARCHAR);
CREATE TABLE IF NOT EXISTS index_daily(code VARCHAR, date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
  volume DOUBLE, amount DOUBLE);
CREATE TABLE IF NOT EXISTS adj_factor(code VARCHAR, date DATE, factor DOUBLE);
CREATE TABLE IF NOT EXISTS shares(code VARCHAR, date DATE, float_shares DOUBLE);
CREATE TABLE IF NOT EXISTS turnover_ext(code VARCHAR, date DATE, turnover DOUBLE);
CREATE TABLE IF NOT EXISTS finance(code VARCHAR, report_date DATE, notice_date DATE, update_date DATE,
  org_type VARCHAR,
  {_fin},
  hash VARCHAR, first_seen DATE);
CREATE TABLE IF NOT EXISTS valuation(code VARCHAR, date DATE, industry VARCHAR, {_val});
CREATE TABLE IF NOT EXISTS concept_day(date DATE, source VARCHAR, concept VARCHAR, pct DOUBLE, amount DOUBLE,
  inflow DOUBLE, outflow DOUBLE, net DOUBLE, n BIGINT, leader VARCHAR);
CREATE TABLE IF NOT EXISTS concept_member(date DATE, concept VARCHAR, code VARCHAR);
CREATE TABLE IF NOT EXISTS stock_flow(code VARCHAR, date DATE, inflow DOUBLE, outflow DOUBLE, net DOUBLE);
CREATE TABLE IF NOT EXISTS limit_pool(date DATE, kind VARCHAR, code VARCHAR, name VARCHAR, seal_amount DOUBLE,
  first_time VARCHAR, last_time VARCHAR, breaks BIGINT, streak BIGINT, industry VARCHAR);
CREATE TABLE IF NOT EXISTS news(id VARCHAR PRIMARY KEY, source VARCHAR, time TIMESTAMP, title VARCHAR,
  summary VARCHAR, url VARCHAR, stocks VARCHAR);
CREATE TABLE IF NOT EXISTS notices(id VARCHAR PRIMARY KEY, day DATE, code VARCHAR, name VARCHAR, time TIMESTAMP,
  title VARCHAR, url VARCHAR, types VARCHAR);

CREATE TABLE IF NOT EXISTS balance(code VARCHAR, report_date DATE, notice_date DATE, goodwill DOUBLE, cash DOUBLE,
  short_loan DOUBLE, long_loan DOUBLE, bond DOUBLE, due_1y DOUBLE, receivable DOUBLE, inventory DOUBLE,
  parent_equity DOUBLE, opinion VARCHAR);
CREATE TABLE IF NOT EXISTS forecast(code VARCHAR, report_date DATE, notice_date DATE, kind VARCHAR,
  profit_low DOUBLE, profit_high DOUBLE, yoy_low DOUBLE, yoy_high DOUBLE);
CREATE TABLE IF NOT EXISTS holders(code VARCHAR, end_date DATE, notice_date DATE, holders DOUBLE, change_pct DOUBLE);
CREATE TABLE IF NOT EXISTS unlock(code VARCHAR, date DATE, kind VARCHAR, shares DOUBLE, ratio DOUBLE,
  total_ratio DOUBLE);
CREATE TABLE IF NOT EXISTS pledge(code VARCHAR, date DATE, ratio DOUBLE);
CREATE TABLE IF NOT EXISTS margin(code VARCHAR, date DATE, balance DOUBLE, balance_pct DOUBLE, net5 DOUBLE,
  net10 DOUBLE, short_balance DOUBLE);
CREATE TABLE IF NOT EXISTS institution(code VARCHAR, date DATE, net DOUBLE, net_pct DOUBLE, reason VARCHAR);
CREATE TABLE IF NOT EXISTS bond_yield(date DATE PRIMARY KEY, cn10y DOUBLE);
CREATE TABLE IF NOT EXISTS risk_events(id VARCHAR PRIMARY KEY, code VARCHAR, name VARCHAR, time TIMESTAMP,
  title VARCHAR, url VARCHAR, types VARCHAR);
CREATE TABLE IF NOT EXISTS name_obs(code VARCHAR, date DATE, name VARCHAR);

-- 各时点见到的股票简称。公告里的简称是发布当时的，所以能还原历史上的 ST
CREATE OR REPLACE VIEW names AS
WITH x AS (
  SELECT code, date, name FROM name_obs
  UNION SELECT code, date, name FROM security_names
  UNION SELECT CASE WHEN code[1] = '6' THEN 'sh' WHEN code[1] IN ('0', '3') THEN 'sz' ELSE 'bj' END || code,
    time::DATE, name FROM risk_events WHERE code[1] IN ('0', '3', '6') OR code[1:2] = '92'
)
SELECT code, date, max(name) AS name, bool_or(contains(upper(name), 'ST') OR name[1] = '退' OR name[-1] = '退') AS st
FROM x WHERE name IS NOT NULL GROUP BY code, date;

-- 历史 ST 区间（含退市整理期）：首次见到 ST 名称的日期 ≤ 当天 < 再次见到普通名称的日期
CREATE OR REPLACE VIEW st_period AS
WITH c AS (SELECT *, st IS DISTINCT FROM lag(st) OVER (PARTITION BY code ORDER BY date) AS changed FROM names),
s AS (SELECT code, st, date AS start_date, lead(date) OVER (PARTITION BY code ORDER BY date) AS end_date
  FROM c WHERE changed)
SELECT code, start_date, coalesce(end_date, DATE '9999-12-31') AS end_date FROM s WHERE st;

-- 个股日线：hfq 为后复权因子，preclose 为除权后的昨收，turnover 为换手率（小数）
CREATE OR REPLACE VIEW kline AS
WITH f AS (
  SELECT d.*, coalesce(a.factor, 1) AS hfq
  FROM daily d ASOF LEFT JOIN adj_factor a ON d.code = a.code AND d.date >= a.date
), s AS (
  SELECT f.*, x.float_shares
  FROM f ASOF LEFT JOIN shares x ON f.code = x.code AND f.date >= x.date
)
SELECT s.code, s.date, s.open, s.high, s.low, s.close, s.volume, s.amount, s.hfq, s.float_shares,
  round(lag(s.close) OVER w * lag(s.hfq) OVER w / s.hfq, 2) AS preclose,
  coalesce(s.volume / s.float_shares, t.turnover) AS turnover
FROM s LEFT JOIN turnover_ext t ON s.code = t.code AND s.date = t.date
WINDOW w AS (PARTITION BY s.code ORDER BY s.date);

-- 财务：effective_date 是“市场从哪天起能看到这个数字”。首个版本按公告日，之后的修订按我们发现的日期
CREATE OR REPLACE VIEW finance_pit AS
SELECT * EXCLUDE (hash),
  CASE WHEN row_number() OVER (PARTITION BY code, report_date ORDER BY first_seen) = 1
       THEN notice_date ELSE first_seen END AS effective_date
FROM finance;
"""


class Database:
    def __init__(self, path: Path | str | None = None, read_only: bool = False, schema: bool = True):
        """schema=False：只读取，不碰表结构。更新正在另一个线程里进行时，界面用这种方式打开。"""
        self.path = str(path or data_dir() / "market.duckdb")
        if not schema and not Path(self.path).exists():  # 只读取时不能顺手建一个空库，否则会被当成“已经下载过”
            raise RuntimeError("还没有数据，请先点“更新数据”。首次需要 1.5–2 小时。")
        until = time.monotonic() + (15 if schema else 1)  # 界面读一次不到一秒，更新时稍等就能轮到
        while True:
            try:
                self.con = duckdb.connect(self.path, read_only=read_only, config={"memory_limit": "3GB"})
                break
            except duckdb.IOException as e:
                if not any(k in str(e).lower() for k in ("lock", "being used", "另一个程序")):
                    raise
                if time.monotonic() > until:
                    raise RuntimeError("数据库正被另一个窗口使用，请等它完成后再试") from e
                time.sleep(0.2)
        if schema and not read_only:
            self.con.execute(SCHEMA)

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- 读 ----
    def df(self, sql: str, params=None) -> pd.DataFrame:
        return self.con.execute(sql, params or []).df()

    def one(self, sql: str, params=None):
        rows = self.con.execute(sql, params or []).fetchall()  # 必须取尽，否则连接被占用
        return rows[0][0] if rows else None

    def meta(self, key: str) -> str | None:
        return self.one("SELECT value FROM meta WHERE key = ?", [key])

    def done(self, dataset: str) -> dict[str, tuple[date, str]]:
        """已取过的项目：键 → (数据截至日, 状态)。"""
        rows = self.con.execute("SELECT key, upto, status FROM fetch_log WHERE dataset = ?", [dataset]).fetchall()
        return {k: (a, s) for k, a, s in rows}

    # ---- 写 ----
    def tx(self):
        return _Transaction(self.con)

    def set_meta(self, key: str, value) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", [key, str(value)])

    def add(self, table: str, d: pd.DataFrame, mode: str = "INSERT") -> None:
        """按列名写入；表里有而数据里没有的列留空。"""
        if d is None or d.empty:
            return
        self.con.register("_incoming", d)
        try:
            self.con.execute(f"{mode} INTO {table} BY NAME SELECT * FROM _incoming")
        finally:
            self.con.unregister("_incoming")

    def replace(self, table: str, d: pd.DataFrame, by: str) -> None:
        """先删掉 by 列取值相同的旧行，再写入。"""
        if d is None or d.empty:
            return
        self.con.register("_keys", d[[by]].drop_duplicates())
        try:
            self.con.execute(f"DELETE FROM {table} WHERE {by} IN (SELECT {by} FROM _keys)")
        finally:
            self.con.unregister("_keys")
        self.add(table, d)

    def log(self, dataset: str, rows: list[tuple]) -> None:
        """rows: (键, 截至日, 状态, 行数, 备注)"""
        d = pd.DataFrame(rows, columns=["key", "upto", "status", "rows", "note"])
        self.add("fetch_log", d.assign(dataset=dataset, ts=now()), "INSERT OR REPLACE")


class _Transaction:
    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN")

    def __exit__(self, kind, *_):
        self.con.execute("ROLLBACK" if kind else "COMMIT")
