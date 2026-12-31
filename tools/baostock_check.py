"""用 BaoStock 核对历史 ST 和停牌。要在自己的电脑上运行（云端连不上它的端口）。

先安装：   .venv\\Scripts\\python -m pip install baostock
抽查运行： .venv\\Scripts\\python tools\\baostock_check.py            （约 5 分钟）
全部核对： .venv\\Scripts\\python tools\\baostock_check.py --all      （约 2 小时，可中断，重跑会接着做）

结果写到数据目录下的 baostock.csv（逐日原始标记）和 baostock_diff.csv（不一致的日期）。
只核对，不修改数据库。
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.data.db import Database  # noqa: E402


def compare(ours: pd.DataFrame, theirs: pd.DataFrame) -> pd.DataFrame:
    """ours: code, date, st（只含有成交的日子）；theirs: code, date, tradestatus, isST。返回不一致的行。"""
    t = theirs.assign(date=pd.to_datetime(theirs["date"]), trading=theirs["tradestatus"].astype(str) == "1",
                      bs_st=theirs["isST"].astype(str) == "1").drop(columns=["tradestatus", "isST"])
    m = ours.assign(date=pd.to_datetime(ours["date"])).merge(t, on=["code", "date"], how="outer", indicator="side")
    m = m[m["code"].isin(theirs["code"])]
    kind = pd.Series("", index=m.index)
    kind[(m["side"] == "both") & (m["st"].astype("boolean") != m["bs_st"].astype("boolean"))] = "ST 不一致"
    kind[(m["side"] == "left_only") | (m["side"] == "both") & ~m["trading"].astype("boolean").fillna(True)] = "我们有成交，它没有"
    kind[(m["side"] == "right_only") & m["trading"].astype("boolean").fillna(False)] = "它有成交，我们没有"
    return m.assign(kind=kind)[kind != ""].sort_values(["code", "date"])[["code", "date", "st", "bs_st", "kind"]]


def main() -> int:
    p = argparse.ArgumentParser(description="用 BaoStock 核对历史 ST 和停牌")
    p.add_argument("--all", action="store_true", help="核对全部股票")
    a = p.parse_args()
    try:
        import baostock as bs
    except ImportError:
        print("请先安装：.venv\\Scripts\\python -m pip install baostock")
        return 1
    with Database(read_only=True) as db:
        pick = "" if a.all else """WHERE code IN (SELECT code FROM st_period USING SAMPLE reservoir(60) REPEATABLE (1))
            OR code IN (SELECT code FROM securities WHERE status <> '旧代码' USING SAMPLE reservoir(60) REPEATABLE (1))"""
        codes = [x[0] for x in db.con.execute(
            f"SELECT DISTINCT code FROM (SELECT code FROM daily {pick}) WHERE code NOT LIKE 'bj%' ORDER BY code").fetchall()]
        ours = db.df("""SELECT d.code, d.date, EXISTS (SELECT 1 FROM st_period t WHERE t.code = d.code
            AND d.date >= t.start_date AND d.date < t.end_date) AS st FROM daily d WHERE d.code IN (SELECT unnest(?))""",
                     [codes])
    raw = config.data_dir() / "baostock.csv"
    have = set(pd.read_csv(raw, usecols=["code"])["code"]) if raw.exists() else set()
    todo = [c for c in codes if c not in have]
    r = bs.login()
    if r.error_code != "0":
        print(f"连接 BaoStock 失败：{r.error_msg}")
        return 1
    try:
        for i, code in enumerate(todo, 1):
            q = bs.query_history_k_data_plus(f"{code[:2]}.{code[2:]}", "date,tradestatus,isST",
                                             start_date=str(config.HISTORY_START), frequency="d", adjustflag="3")
            rows = []
            while q.error_code == "0" and q.next():
                rows.append(q.get_row_data())
            if q.error_code != "0":
                print(f"{code} 失败：{q.error_msg}")
                continue
            if rows:
                pd.DataFrame(rows, columns=["date", "tradestatus", "isST"]).assign(code=code).to_csv(
                    raw, mode="a", header=not raw.exists(), index=False)
            if i % 20 == 0:
                print(f"{i}/{len(todo)}")
    finally:
        bs.logout()
    theirs = pd.read_csv(raw, dtype=str)
    theirs = theirs[theirs["code"].isin(codes)]
    last = pd.to_datetime(theirs["date"]).max()
    diff = compare(ours[pd.to_datetime(ours["date"]) <= last], theirs)
    out = config.data_dir() / "baostock_diff.csv"
    diff.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"核对 {theirs['code'].nunique()} 只、{len(theirs)} 个股票日，不一致 {len(diff)} 个，明细见 {out}")
    print(diff.groupby("kind").agg(天数=("date", "size"), 股票数=("code", "nunique")).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
