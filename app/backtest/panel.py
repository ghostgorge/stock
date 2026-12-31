"""回测用的行情矩阵：行是交易日，列是股票。

只读因子文件，不占用数据库。价格都是后复权价，raw 开头的是当时的真实价格（算手数和股价门槛用）。
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from app import config
from app.factors.build import folder, load
from app.factors.risk import VETO, flags
from app.rules import limit_pct, limit_price

SEALED_FROM = date(2026, 1, 1)  # 最后一年封存，只在策略定稿后用一次
_PRICE = ["open", "high", "low", "close", "preclose", "hfq", "st", "board"]
_FLAGS = ["st", "close", "total_mv", "equity_negative", "bad_opinion", "probe_events", "delist_events", "forecast_loss",
          "annual_loss", "pledge_ratio", "goodwill_ratio", "unlock30", "amount20", "ret250", "board"]
LIQUID, SEASONED = "流动性差（日均成交不足 3000 万）", "上市不足 250 个交易日"


class Sealed(RuntimeError):
    pass


@dataclass
class Panel:
    days: np.ndarray  # datetime64[D]
    codes: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    hfq: np.ndarray
    can_buy: np.ndarray  # 当天有成交，且开盘没有封在涨停
    can_sell: np.ndarray  # 当天有成交，且不是全天封死跌停
    delisted: np.ndarray  # 每只股票：是否已退市
    worthless: np.ndarray  # 退市时是否按归零处理（ST、退市整理或股价低于 2 元；被合并的不算）
    universe: np.ndarray | None = None  # 可以考虑买入的股票日
    path: Path | None = None

    @property
    def shape(self) -> tuple[int, int]:
        return self.open.shape

    def index(self, frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(行, 列, 是否在范围内)"""
        r = pd.Index(self.days).get_indexer(frame["date"].to_numpy().astype("datetime64[D]"))
        c = pd.Index(self.codes).get_indexer(frame["code"])
        return r, c, (r >= 0) & (c >= 0)

    def matrix(self, frame: pd.DataFrame, column: str, dtype="float32", fill=np.nan) -> np.ndarray:
        r, c, ok = self.index(frame)
        out = np.full(self.shape, fill, dtype)
        out[r[ok], c[ok]] = frame[column].to_numpy()[ok]
        return out

    def factors(self, names: list[str]) -> dict[str, np.ndarray]:
        """几个因子的矩阵。一起读比逐个读快得多。"""
        d = load(names, _day(self.days[0]), _day(self.days[-1]), path=self.path)
        r, c, ok = self.index(d)
        r, c, out = r[ok], c[ok], {}
        for n in names:
            out[n] = np.full(self.shape, np.nan, "float32")
            out[n][r, c] = d[n].to_numpy(dtype="float32", na_value=np.nan)[ok]
        return out

    def factor(self, name: str) -> np.ndarray:
        return self.factors([name])[name]

    def groups(self, name: str = "industry") -> np.ndarray:
        """文字类字段转成整数编号，缺失为 -1。"""
        d = load([name], _day(self.days[0]), _day(self.days[-1]), path=self.path)
        d[name] = pd.factorize(d[name], sort=True)[0]
        return self.matrix(d, name, "int16", -1)


def _day(x) -> date:
    return pd.Timestamp(x).date()


def from_frame(d: pd.DataFrame, delisted: Iterable[str] = ()) -> Panel:
    """d：code, date, open, high, low, close, preclose, hfq, st, board。价格为当时的真实价格。"""
    d = d.sort_values(["code", "date"], kind="stable").reset_index(drop=True)
    days = np.unique(d["date"].to_numpy().astype("datetime64[D]"))
    codes = np.unique(d["code"].to_numpy().astype(str))
    raw = {k: d[k].to_numpy(float) for k in ("open", "high", "low", "close", "preclose")}
    date_, n = d["date"].to_numpy(), d.groupby("code").cumcount().to_numpy() + 1
    first = d.groupby("code")["date"].transform("min").to_numpy()
    listed = np.where(first == d["date"].min(), n + 1000, n)  # 数据第一天就有的，当作老股票
    pct = np.empty(len(d))
    for b, i in d.groupby("board").indices.items():
        pct[i] = limit_pct(b, date_[i], d["st"].to_numpy(bool)[i], listed[i])
    up, down = limit_price(raw["preclose"], pct, True), limit_price(raw["preclose"], pct, False)
    d = d.assign(_buy=raw["open"] < up - 1e-6, _sell=raw["high"] > down + 1e-6)
    for k in ("open", "high", "low", "close"):
        d[f"_{k}"] = raw[k] * d["hfq"].to_numpy(float)
    last = d.drop_duplicates("code", keep="last").set_index("code").reindex(codes)
    gone = np.isin(codes, list(delisted))
    blank = np.empty((len(days), len(codes)), "float32")
    p = Panel(days, codes, *(blank,) * 5, *(blank.astype(bool),) * 2, gone,
              gone & (last["st"].to_numpy(bool) | (last["close"].to_numpy(float) < 2)))
    for k in ("open", "high", "low", "close"):
        setattr(p, k, p.matrix(d, f"_{k}"))
    p.hfq = p.matrix(d, "hfq")
    p.can_buy, p.can_sell = (p.matrix(d, k, bool, False) for k in ("_buy", "_sell"))
    return p


def load_panel(start: date = config.FACTOR_START, end: date | None = None, unseal: bool = False,
               path: Path | None = None) -> Panel:
    """读取 start 到 end 的行情和可选股票范围。封存期的数据要明确解封才能读。"""
    path = path or folder()
    end = end or date(SEALED_FROM.year - 1, 12, 31)
    if end >= SEALED_FROM and not unseal:
        raise Sealed(f"{SEALED_FROM} 起的数据已封存，只在策略定稿后用一次")
    src = f"read_parquet('{(path / '????-??.parquet').as_posix()}')"
    with duckdb.connect() as con:  # 停止交易超过两个月的视为退市
        gone = [x[0] for x in con.execute(
            f"SELECT code FROM {src} GROUP BY code HAVING max(date) < (SELECT max(date) - 60 FROM {src})").fetchall()]
    p = from_frame(load(_PRICE, start, end, path=path).query("board != '北交所'"), gone)
    p.path = path
    out = [*VETO, LIQUID, SEASONED]
    p.universe = np.zeros(p.shape, bool)
    for d, f in _flags_by_year(p):
        p.universe |= p.matrix(d.assign(ok=~f[out].any(axis=1)), "ok", bool, False)
    return p


def risk_flags(p: Panel) -> dict[str, np.ndarray]:
    """每条排雷规则一个矩阵。"""
    out: dict[str, np.ndarray] = {}
    for d, f in _flags_by_year(p):
        for name in f.columns:
            m = p.matrix(d.assign(x=f[name]), "x", bool, False)
            out[name] = out[name] | m if name in out else m
    return out


def _flags_by_year(p: Panel):
    first, last = _day(p.days[0]), _day(p.days[-1])
    for year in range(first.year, last.year + 1):
        d = load(_FLAGS, max(first, date(year, 1, 1)), min(last, date(year, 12, 31)), path=p.path)
        d = d[d["board"] != "北交所"]
        if len(d):
            yield d[["code", "date"]], flags(d)
