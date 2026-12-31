"""使用者自己的数据：自选、持仓、设置。单独存在 user.sqlite，更新行情不会动它。"""

import base64
import json
import os
import sqlite3
import sys
from pathlib import Path

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS watch(code TEXT PRIMARY KEY, added TEXT, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS holdings(id INTEGER PRIMARY KEY, code TEXT, shares INTEGER, cost REAL, day TEXT, note TEXT DEFAULT '');
"""
DEFAULTS = {"capital": 100_000, "ai_url": "", "ai_model": "", "theme": "auto", "agreed": ""}
SECRET = "ai_key"


class User:
    def __init__(self, path: Path | None = None):
        self.path = path or config.data_dir() / "user.sqlite"
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.con.close()

    # ---- 设置 ----
    def settings(self) -> dict:
        """不含密钥本身，只说明有没有。"""
        d = {r["key"]: json.loads(r["value"]) for r in self.con.execute("SELECT * FROM settings")}
        return DEFAULTS | {k: v for k, v in d.items() if k in DEFAULTS} | {"ai_ready": bool(d.get(SECRET) and d.get("ai_url") and d.get("ai_model"))}

    def save(self, values: dict) -> None:
        rows = [(k, json.dumps(v, ensure_ascii=False)) for k, v in values.items() if k in DEFAULTS]
        if SECRET in values:
            rows.append((SECRET, json.dumps(_seal(values[SECRET]) if values[SECRET] else "")))
        with self.con:
            self.con.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", rows)
        if os.name != "nt":
            os.chmod(self.path, 0o600)

    def secret(self) -> str:
        r = self.con.execute("SELECT value FROM settings WHERE key = ?", [SECRET]).fetchone()
        return _open(json.loads(r["value"])) if r and json.loads(r["value"]) else ""

    # ---- 自选和持仓 ----
    def watch(self) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM watch ORDER BY added DESC, code")]

    def add_watch(self, code: str, note: str = "") -> None:
        with self.con:
            self.con.execute("INSERT INTO watch VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE SET note = excluded.note",
                             [code, f"{config.now():%Y-%m-%d}", note])

    def drop_watch(self, code: str) -> None:
        with self.con:
            self.con.execute("DELETE FROM watch WHERE code = ?", [code])

    def holdings(self) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM holdings ORDER BY day, id")]

    def save_holding(self, code: str, shares: int, cost: float, day: str, note: str = "", key: int | None = None) -> None:
        with self.con:
            if key:
                self.con.execute("UPDATE holdings SET code = ?, shares = ?, cost = ?, day = ?, note = ? WHERE id = ?",
                                 [code, shares, cost, day, note, key])
            else:
                self.con.execute("INSERT INTO holdings(code, shares, cost, day, note) VALUES (?, ?, ?, ?, ?)", [code, shares, cost, day, note])

    def drop_holding(self, key: int) -> None:
        with self.con:
            self.con.execute("DELETE FROM holdings WHERE id = ?", [key])


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows 自带的加密，只有同一台电脑上的同一个用户能解开。"""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    a, b = Blob(len(data), buf), Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(a), None, None, None, None, 0, ctypes.byref(b)):
        raise RuntimeError("密钥无法解密，请重新填写")
    out = ctypes.string_at(b.data, b.size)
    ctypes.windll.kernel32.LocalFree(b.data)
    return out


def _seal(text: str) -> str:
    raw = text.encode()
    return "win:" + base64.b64encode(_dpapi(raw, True)).decode() if sys.platform == "win32" else "raw:" + text


def _open(text: str) -> str:
    kind, _, body = text.partition(":")
    return _dpapi(base64.b64decode(body), False).decode() if kind == "win" else body
