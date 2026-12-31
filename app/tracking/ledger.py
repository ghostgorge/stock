"""跟踪账本：每次选股自动记下，之后回填真实结果。

存在单独的 SQLite 文件里。选股记录写入后不能修改或删除（由数据库触发器保证），
每条还带上一条的校验码，绕过程序改动文件也能查出来。
"""

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

import pandas as pd

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(day TEXT, strategy TEXT, version TEXT, created TEXT, level TEXT, exposure REAL,
  candidates INTEGER, note TEXT, PRIMARY KEY(day, strategy, version));
CREATE TABLE IF NOT EXISTS picks(id INTEGER PRIMARY KEY, day TEXT, strategy TEXT, version TEXT, code TEXT, rank INTEGER,
  score REAL, close REAL, hold INTEGER, stop REAL, detail TEXT, prev TEXT, hash TEXT,
  UNIQUE(day, strategy, version, code));
CREATE TABLE IF NOT EXISTS results(pick INTEGER, horizon INTEGER, day TEXT, ret REAL, base REAL, status TEXT,
  PRIMARY KEY(pick, horizon));
"""
LOCKED = "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_{op} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT, '账本记录不能修改或删除'); END;"
    for t in ("runs", "picks") for op in ("update", "delete"))


class Ledger:
    def __init__(self, path: Path | None = None):
        self.con = sqlite3.connect(path or config.data_dir() / "ledger.sqlite")
        self.con.executescript(SCHEMA + LOCKED)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.con.close()

    def record(self, day: date, strategy: str, version: str, level: str, exposure: float, candidates: int,
               picks: list[dict], note: str = "") -> bool:
        """记下一次选股，空清单也记。同一天同一版本只认第一次，返回是否新写入。

        picks 每项含 code, rank, score, close, hold, stop, detail。
        """
        key = (day.isoformat(), strategy, version)
        with self.con:
            if self.con.execute("SELECT 1 FROM runs WHERE (day, strategy, version) = (?, ?, ?)", key).fetchone():
                return False
            self.con.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (*key, f"{config.now():%Y-%m-%d %H:%M:%S}", level, exposure, candidates, note))
            prev = self.con.execute("SELECT hash FROM picks ORDER BY id DESC LIMIT 1").fetchone()
            prev = prev[0] if prev else ""
            for x in picks:
                row = (*key, x["code"], int(x["rank"]), float(x["score"]), float(x["close"]), int(x["hold"]),
                       x.get("stop"), json.dumps(x.get("detail", {}), ensure_ascii=False, sort_keys=True))
                h = _hash(prev, row)
                self.con.execute("INSERT INTO picks(day, strategy, version, code, rank, score, close, hold, stop, detail, "
                                 "prev, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (*row, prev, h))
                prev = h
        return True

    def missing(self, days: list[date], strategy: str, version: str) -> list[date]:
        """第一次记账以后，days 里还没有记过的日子。"""
        have = {x[0] for x in self.con.execute("SELECT day FROM runs WHERE (strategy, version) = (?, ?)", (strategy, version))}
        return [d for d in days if have and d.isoformat() > min(have) and d.isoformat() not in have]

    def verify(self) -> int | None:
        """返回第一条被改动过的记录编号；None 表示完好。"""
        prev = ""
        for i, *row, p, h in self.con.execute(
                "SELECT id, day, strategy, version, code, rank, score, close, hold, stop, detail, prev, hash "
                "FROM picks ORDER BY id"):
            if p != prev or h != _hash(prev, tuple(row)):
                return i
            prev = h
        return None

    def picks(self) -> pd.DataFrame:
        return pd.read_sql("SELECT * FROM picks ORDER BY id", self.con, parse_dates=["day"])

    def results(self) -> pd.DataFrame:
        return pd.read_sql("SELECT * FROM results", self.con)

    def save_results(self, rows: list[tuple]) -> None:
        """rows：(pick, horizon, day, ret, base, status)。行情修订后可以重算，所以允许覆盖。"""
        with self.con:
            self.con.executemany("INSERT OR REPLACE INTO results VALUES (?, ?, ?, ?, ?, ?)", rows)


def _hash(prev: str, row: tuple) -> str:
    return hashlib.sha256((prev + json.dumps(row, ensure_ascii=False)).encode()).hexdigest()
