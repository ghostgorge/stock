"""检验走势推演：预期和实际差多少。方法见 docs/走势推演.md，2026 年只算一次。

    python -m tools.forecast_test
"""

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app import config
from app.backtest import forecast as F
from app.backtest.panel import load_panel
from app.backtest.replay import refresh
from app.strategy.gate import market

OUT = Path(__file__).parents[1] / "app/strategy/models/forecast_2026.json"


def sample(s: F.Source, lib: F.Library, start: str, end: str, step: int, n: int | None, seed: int = 0) -> tuple[np.ndarray, dict]:
    rng, days, parts = np.random.default_rng(seed), [], []
    a, b = np.searchsorted(s.days, [np.datetime64(start), np.datetime64(end) + np.timedelta64(1, "D")])
    for t in range(a, b, step):
        c = s.usable(t)
        c = c if n is None or len(c) <= n else rng.choice(c, n, False)
        parts.append(F.run(s, lib, t, c))
        days.append(np.repeat(s.days[t], len(c)))
    return np.concatenate(days), {k: np.concatenate([x[k] for x in parts]) for k in ("mid", "low", "high", "mean", "up", "actual")}


def main() -> None:
    if OUT.exists():
        raise SystemExit("2026 年已经算过一次")
    last = market()["date"].iloc[-1].date()
    p = load_panel(date(2016, 1, 1), last, unseal=True)
    s = F.stocks(p)
    lib = F.library(s)
    print("经验库", len(lib.x), flush=True)
    result = {"library": len(lib.x), "end": str(last)}
    for name, args in (("2019–2025", ("2019-01-01", "2025-11-28", 10, 60)), ("2026", ("2026-01-01", str(last), 5, 150))):
        d, f = sample(s, lib, *args)
        result[name] = {str(h): F.accuracy(d, f, h) for h in (5, 10, 20)}
        print(name, json.dumps(result[name], ensure_ascii=False), flush=True)
        if name == "2026":
            m = pd.DataFrame({"month": d.astype("datetime64[M]").astype(str), "预期": f["mean"][:, -1], "实际": f["actual"][:, -1]}).dropna()
            result["months"] = m.groupby("month").mean().reset_index().to_dict("records")

    import duckdb

    with duckdb.connect(str(config.data_dir() / "market.duckdb"), read_only=True) as con:
        d = con.execute("SELECT code, date, close FROM index_daily WHERE date >= '2005-01-01' AND code <> 'bj899050'").df()
    i = F.indexes(d)
    il = F.library(i, step=2)
    k = np.flatnonzero(i.codes == "sh000300")
    for name, a, b in (("沪深300 2019–2025", "2019-01-01", "2025-11-28"), ("沪深300 2026", "2026-01-01", str(last))):
        t0, t1 = np.searchsorted(i.days, [np.datetime64(a), np.datetime64(b) + np.timedelta64(1, "D")])
        parts = [F.run(i, il, t, k) for t in range(t0, t1)]
        f = {c: np.concatenate([x[c] for x in parts]) for c in ("mid", "low", "high", "mean", "actual")}
        result[name] = {str(h): F.accuracy(i.days[t0:t1], f, h) for h in (5, 10, 20)}
        print(name, json.dumps(result[name], ensure_ascii=False), flush=True)

    rows = []
    for x in refresh()["trades"]:
        t = int(np.searchsorted(s.days, np.datetime64(x["buy"][:10]))) - 1  # 前一天收盘后决定买
        c = np.flatnonzero(s.codes == x["code"])
        f = F.run(s, lib, t, c)
        rows.append({"code": x["code"], "buy": x["buy"][:10], "expect": f["mean"][0, -1], "low": f["low"][0, -1], "high": f["high"][0, -1],
                     "up": f["up"][0, -1], "actual": f["actual"][0, -1], "ret": x["ret"]})
    d = pd.DataFrame(rows)
    print(d.round(3).to_string())
    result["trades"] = {"n": len(d), "expect": d["expect"].mean(), "actual": d["actual"].mean(), "cover": ((d["actual"] >= d["low"]) & (d["actual"] <= d["high"])).mean(),
                        "error": (d["actual"] - d["expect"]).abs().mean(), "corr": d["actual"].corr(d["expect"])}
    print(result["trades"])
    OUT.write_text(json.dumps(result, ensure_ascii=False, default=lambda x: x.item(), indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
