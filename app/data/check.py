"""数据体检。任何一项“不通过”都不应该出选股信号。"""

import random
from dataclasses import dataclass
from datetime import date

import pandas as pd

from app import config
from app.data.db import Database
from app.data.http import FetchError
from app.data.update import Sources, target_day

OK, WARN, FAIL = "通过", "注意", "不通过"


@dataclass
class Item:
    name: str
    level: str
    detail: str


def local_checks(db: Database, now=None) -> list[Item]:
    """只用本地数据，不联网。"""
    out = []

    def add(name, level, detail):
        out.append(Item(name, level, detail))

    days = [x[0] for x in db.con.execute("SELECT date FROM calendar ORDER BY date").fetchall()]
    if not days or not db.one("SELECT count(*) FROM daily"):
        return [Item("本地数据", FAIL, "还没有数据，请先运行更新")]
    day = target_day(days, now or config.now())

    # 新鲜度与覆盖率
    last = db.one("SELECT max(date) FROM daily")
    add("日线新鲜度", OK if last >= day else FAIL, f"最新 {last}，应为 {day}")
    n = db.one("SELECT count(*) FROM daily WHERE date = ?", [day])
    ref = db.one("SELECT count(*) FROM valuation v JOIN daily d USING (code, date) WHERE v.date = ?", [day])
    total = db.one("SELECT count(*) FROM valuation WHERE date = ?", [day])
    if total:
        # 估值表含停牌股，停牌股没有当日行情，用东财与新浪的交集占比衡量
        cover = ref / total
        add("当日覆盖率", OK if cover >= config.MIN_COVERAGE else FAIL, f"{ref}/{total}（{cover:.1%}，停牌股计入分母）")
    else:
        add("当日覆盖率", WARN, f"日线 {n} 只，缺少当日估值，无法核对")
    idx = db.one("SELECT count(*) FROM index_daily WHERE date = ?", [day])
    add("指数", OK if idx == len(config.INDEXES) else FAIL, f"{idx}/{len(config.INDEXES)} 个更新到 {day}")

    # 结构错误
    dup = db.one("SELECT count(*) FROM (SELECT 1 FROM daily GROUP BY code, date HAVING count(*) > 1)")
    add("重复行", OK if not dup else FAIL, f"{dup} 组")
    off = db.one("SELECT count(*) FROM daily WHERE date NOT IN (SELECT date FROM calendar)")
    add("非交易日数据", OK if not off else FAIL, f"{off} 行")
    bad = db.one("""SELECT count(*) FROM daily WHERE close <= 0 OR low <= 0 OR volume < 0
        OR high < greatest(open, close, low) - 0.001 OR low > least(open, close, high) + 0.001""")
    rows = db.one("SELECT count(*) FROM daily")
    add("价格自相矛盾", OK if not bad else WARN if bad < rows * 1e-4 else FAIL, f"{bad}/{rows} 行")

    # 市场级缺口：某个交易日的股票数比前后明显少
    gaps = db.df("""WITH n AS (SELECT c.date, count(d.code) AS n FROM calendar c LEFT JOIN daily d ON c.date = d.date
          WHERE c.date BETWEEN ? AND ? GROUP BY c.date),
        m AS (SELECT *, median(n) OVER (ORDER BY date ROWS BETWEEN 10 PRECEDING AND 10 FOLLOWING) AS mid FROM n)
        SELECT date FROM m WHERE n < mid * 0.95 ORDER BY date""", [config.HISTORY_START, day])
    late = gaps[gaps["date"] >= "2016-07-01"]  # 2015 年股灾期间曾有上千只股票停牌，属正常
    add("整日缺口", OK if late.empty else WARN, "、".join(f"{d:%Y-%m-%d}" for d in late["date"][:8]) or
        f"无（2016 年中以前有 {len(gaps)} 天因大面积停牌偏少）")

    # 复权错误会表现为超出涨跌幅限制的跳变。长期停牌后复牌、北交所开市前不受此限制，不算
    jump = db.df("""WITH k AS (SELECT code, date, close / preclose - 1 AS r,
            row_number() OVER (PARTITION BY code ORDER BY date) AS i,
            date - lag(date) OVER (PARTITION BY code ORDER BY date) AS gap,
            count(*) OVER (PARTITION BY code) AS total FROM kline)
        SELECT k.code, k.date, k.r FROM k JOIN securities s USING (code)
        WHERE k.gap <= 30 AND NOT (s.board = '北交所' AND k.date < '2021-11-15') AND k.i > 6 AND k.total - k.i > 40 AND s.status = '在市' AND abs(k.r) >
          CASE WHEN s.board = '北交所' THEN 0.305 WHEN s.board = '科创板' THEN 0.205
               WHEN s.board = '创业板' AND k.date >= '2020-08-24' THEN 0.205 ELSE 0.107 END
        ORDER BY abs(k.r) DESC""")
    codes = jump["code"].nunique()
    top = "，".join(f"{r.code} {r.date:%Y-%m-%d} {r.r:+.0%}" for r in jump.head(3).itertuples())
    add("超限涨跌（疑似复权错误）", OK if jump.empty else WARN, f"{len(jump)} 次，涉及 {codes} 只" + (f"：{top}" if top else ""))

    no_turn = db.one("SELECT count(*) FROM kline WHERE turnover IS NULL OR turnover > 1.5")
    add("换手率缺失或异常", OK if no_turn < rows * 0.005 else WARN, f"{no_turn}/{rows} 行")

    # 基本面与快照
    late_fin = db.one("SELECT count(*) FROM finance WHERE notice_date IS NULL OR notice_date < report_date")
    fin = db.one("SELECT count(*) FROM finance")
    add("财报公告日", OK if fin and late_fin < fin * 0.001 else WARN, f"{fin} 条，公告日缺失或早于报告期 {late_fin} 条")
    for dataset, name in (("concepts", "概念成分"), ("concept_flow", "概念资金流"), ("stock_flow", "个股资金流"),
                          ("limit_pool", "涨跌停池")):
        got = {date.fromisoformat(k) for k, (_, s) in db.done(dataset).items() if s == "ok"}
        want = [d for d in days if got and min(got) <= d <= day]
        miss = [d for d in want if d not in got]
        level = WARN if miss or not got else OK
        add(f"{name}快照", level, f"已积累 {len(got)} 天" + (f"，缺 {len(miss)} 天（最近 {miss[-1]}）" if miss else ""))
    part = db.df("SELECT key, rows, note FROM fetch_log WHERE dataset = 'notices' AND status = 'partial'")
    add("公告完整性", OK if part.empty else WARN,
        "全部取全" if part.empty else "，".join(f"{r.key} {r.rows} 条/{r.note}" for r in part.tail(3).itertuples()))
    return out


def cross_checks(db: Database, src: Sources, samples: int = 50, start: date = date(2018, 1, 1),
                 seed: int | None = None) -> list[Item]:
    """与另外两个独立来源核对：东方财富全市场收盘价、腾讯抽样历史日线。"""
    out = []
    day = db.one("SELECT max(date) FROM valuation")
    d = db.df("""SELECT d.code, d.close AS a, v.close AS b FROM daily d JOIN valuation v USING (code, date)
        WHERE date = ?""", [day])
    diff = d[(d["a"] - d["b"]).abs() > 0.0051]
    out.append(Item("全市场收盘价（对东方财富）", OK if len(d) and diff.empty else FAIL,
                    f"{day} 核对 {len(d)} 只，不一致 {len(diff)} 只 {diff['code'].tolist()[:5] or ''}"))

    codes = [x[0] for x in db.con.execute("""SELECT code FROM securities WHERE code IN
        (SELECT code FROM daily WHERE date >= ?) ORDER BY code""", [start]).fetchall()]
    codes = random.Random(seed).sample(codes, min(samples, len(codes)))
    rows = wrong = only = failed = 0
    notes = []
    for c in codes:
        mine = db.df("SELECT date, open, high, low, close FROM daily WHERE code = ? AND date >= ?", [c, start])
        try:
            ref = src.tencent.bars(c, start, mine["date"].max().date())
        except FetchError:
            failed += 1
            continue
        m = mine.merge(ref, on="date", how="outer", suffixes=("", "_t"), indicator=True)
        both = m[m["_merge"] == "both"]
        w = pd.concat([(both[k] - both[k + "_t"]).abs() > 0.0051 for k in ("open", "high", "low", "close")],
                      axis=1).any(axis=1)
        o = int((m["_merge"] != "both").sum())
        rows, wrong, only = rows + len(both), wrong + int(w.sum()), only + o
        if w.any() or o:
            notes.append(f"{c}（价格不同 {int(w.sum())} 天，单边缺 {o} 天）")
    bad = (wrong + only) / max(rows, 1)
    level = FAIL if not rows or bad > 0.001 else WARN if wrong or only or failed else OK
    out.append(Item("历史日线抽样（对腾讯）", level,
                    f"{len(codes) - failed} 只共 {rows} 行，价格不同 {wrong}，单边缺 {only}，取数失败 {failed}"
                    + (f"：{'、'.join(notes[:4])}" if notes else "")))
    return out
