"""备份和恢复：账本、自选、持仓、设置，以及以后再也下载不到的每日积累。"""

import io
import sqlite3
import tempfile
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from app import config
from app.data.db import Database

FILES = {"user.sqlite": {"settings", "watch", "holdings"}, "ledger.sqlite": {"runs", "picks", "results"}}
# 源站只给当天的内容，过期就没有了。行情、财务等可以重新下载，不备份。值为判断是否重复的列
DAILY = {"concept_member": ["date", "concept", "code"], "concept_day": ["date", "source", "concept"], "stock_flow": ["date", "code"],
         "limit_pool": ["date", "kind", "code"], "security_names": ["date", "code"], "news": ["id"]}
KEEP = 4  # 自动备份保留几份


def backup(target: Path | None = None, tag: str = "") -> Path:
    """密钥在别的电脑上解不开，恢复后要重填。"""
    folder = target or config.data_dir() / "backup"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"stock-backup-{tag}{config.now():%Y%m%d-%H%M%S-%f}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z, tempfile.TemporaryDirectory() as tmp:
        for name in FILES:
            src = config.data_dir() / name
            if src.exists():
                a, b = sqlite3.connect(src), sqlite3.connect(Path(tmp) / name)
                a.backup(b)  # 正在使用时也能得到完整的一份
                a.close()
                b.close()
                z.write(Path(tmp) / name, name)
        if (config.data_dir() / "market.duckdb").exists():
            with Database(schema=False) as db:
                for t in DAILY:
                    f = Path(tmp) / f"{t}.parquet"
                    db.con.execute(f"COPY {t} TO '{f.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
                    z.write(f, f"daily/{t}.parquet", zipfile.ZIP_STORED)
    return out


def weekly_backup(say: Callable[[str], None] = print) -> None:
    """更新完成后调用，每 7 天自动备份一次，只保留最近几份自动备份。"""
    folder = config.data_dir() / "backup"
    old = sorted(folder.glob("stock-backup-auto-*.zip"))
    if old and datetime.fromtimestamp(old[-1].stat().st_mtime) > datetime.now() - timedelta(days=7):
        return
    try:
        say(f"已自动备份到 {backup(tag='auto-')}")
        for f in old[: max(0, len(old) + 1 - KEEP)]:
            f.unlink()
    except (OSError, RuntimeError) as e:
        say(f"自动备份没有成功：{e}")


def restore(data: bytes) -> Path:
    """用备份覆盖账本、自选、持仓和设置，每日积累只补上缺的。先检查备份是否完好，并把现在的内容另存一份，返回它的位置。"""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        found = {i.filename: i for i in z.infolist()}
    except zipfile.BadZipFile as e:
        raise ValueError("这不是本软件的备份文件") from e
    if not found or not found.keys() <= FILES.keys() | {f"daily/{t}.parquet" for t in DAILY}:
        raise ValueError("这不是本软件的备份文件")
    if sum(i.file_size for i in found.values()) > 1 << 30:
        raise ValueError("备份文件过大，可能已损坏")
    with tempfile.TemporaryDirectory() as tmp:
        base, tables = [n for n in found if n in FILES], {}
        for name in base:
            (Path(tmp) / name).write_bytes(z.read(name))
            con = sqlite3.connect(Path(tmp) / name)
            try:
                ok = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            except sqlite3.DatabaseError:
                ok, have = False, set()
            finally:
                con.close()
            if not ok or not FILES[name] <= have:
                raise ValueError("备份文件已损坏，没有恢复")
        try:
            for t in DAILY:
                if f"daily/{t}.parquet" in found:
                    tables[t] = _parquet(z, t, tmp)
        except Exception as e:
            raise ValueError("备份文件已损坏，没有恢复") from e
        kept = backup()
        if tables:
            with Database() as db, db.tx():
                for t, d in tables.items():
                    same = " AND ".join(f"o.{k} = n.{k}" for k in DAILY[t])
                    db.con.register("_old", d)
                    cols = ", ".join(c for c in d.columns)
                    db.con.execute(f"INSERT INTO {t} BY NAME SELECT {cols} FROM _old n WHERE NOT EXISTS (SELECT 1 FROM {t} o WHERE {same})")
                    db.con.unregister("_old")
        for name in base:
            a, b = sqlite3.connect(Path(tmp) / name), sqlite3.connect(config.data_dir() / name)
            a.backup(b)
            a.close()
            b.close()
    return kept


def _parquet(z: zipfile.ZipFile, table: str, tmp: str) -> pd.DataFrame:
    import duckdb

    f = Path(tmp) / f"{table}.parquet"
    f.write_bytes(z.read(f"daily/{table}.parquet"))
    with duckdb.connect() as con:
        return con.execute(f"SELECT * FROM read_parquet('{f.as_posix()}')").df()
