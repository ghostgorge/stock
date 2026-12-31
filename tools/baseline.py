"""市场基准：随便买一只股票，胜率和收益是多少。策略必须明显好于它才有意义。

用法：python tools/baseline.py（只读本地行情库，约 1 分钟）
规则：2016-01 至 2025-09，每 5 个交易日取一次全市场（不含北交所），次日开盘买入，持有 N 天按收盘价卖出。
剔除上市不足 60 日、当日成交额低于 2000 万、次日开盘涨幅 ≥ 9.5% 的。往返成本按 0.3%。
未剔除 ST，也未模拟跌停卖不出，所以真实结果会略差。2026 年数据封存，不参与。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.data.db import Database  # noqa: E402

COST = 0.003

with Database(read_only=True) as db:
    run = db.con.execute
    run("""CREATE TEMP TABLE k AS SELECT code, date, open * hfq AS o, high * hfq AS h, low * hfq AS l, close * hfq AS c,
        open, preclose, amount, row_number() OVER w AS i, count(*) OVER (PARTITION BY code) AS n
        FROM kline WHERE code NOT LIKE 'bj%' WINDOW w AS (PARTITION BY code ORDER BY date)""")
    run("""CREATE TEMP TABLE e AS SELECT a.code, a.date AS day, b.i, b.o AS px, b.n FROM k a
        JOIN k b ON b.code = a.code AND b.i = a.i + 1
        JOIN (SELECT date, row_number() OVER (ORDER BY date) AS t FROM (SELECT DISTINCT date FROM k)) d ON d.date = a.date
        WHERE d.t % 5 = 0 AND a.date BETWEEN '2016-01-01' AND '2025-09-30' AND a.i > 60 AND a.amount > 2e7
          AND b.open / b.preclose < 1.095""")
    print("持有天数  样本  胜率%  平均%  中位%  平均盈%  平均亏%  跑赢全市场平均的比例%")
    for days in (5, 10, 20, 60):
        run(f"""CREATE OR REPLACE TEMP TABLE r AS SELECT e.day, x.c / e.px - 1 - {COST} AS r FROM e
            JOIN k x ON x.code = e.code AND x.i = least(e.i + {days}, e.n)""")
        print(days, *run("""WITH m AS (SELECT *, avg(r) OVER (PARTITION BY day) AS mk FROM r)
            SELECT count(*), round(avg((r > 0)::INT) * 100, 1), round(avg(r) * 100, 2), round(median(r) * 100, 2),
              round(avg(r) FILTER (r > 0) * 100, 1), round(avg(r) FILTER (r <= 0) * 100, 1),
              round(avg((r > mk)::INT) * 100, 1) FROM m""").fetchall()[0])
        if days == 20:
            print("  逐年胜率", run("""SELECT year(day), round(avg((r > 0)::INT) * 100, 1) FROM r
                GROUP BY 1 ORDER BY 1""").fetchall())
    run("CREATE TEMP TABLE s AS SELECT *, row_number() OVER () AS id FROM e USING SAMPLE 60000 ROWS (reservoir, 42)")
    for win, loss in ((0.03, 0.20), (0.05, 0.15), (0.15, 0.05)):
        out = run(f"""WITH p AS (SELECT s.id, x.i AS j, x.o / s.px - 1 AS o, x.h / s.px - 1 AS h, x.l / s.px - 1 AS l,
              x.c / s.px - 1 AS c, x.i = least(s.i + 60, s.n) AS final
              FROM s JOIN k x ON x.code = s.code AND x.i BETWEEN s.i + 1 AND s.i + 60),
            f AS (SELECT id, j, CASE WHEN o <= -{loss} THEN o WHEN l <= -{loss} THEN -{loss}
              WHEN o >= {win} THEN o WHEN h >= {win} THEN {win} WHEN final THEN c END AS r FROM p),
            g AS (SELECT id, arg_min(r, j) - {COST} AS r FROM f WHERE r IS NOT NULL GROUP BY id)
            SELECT round(avg((r > 0)::INT) * 100, 1), round(avg(r) * 100, 2) FROM g""").fetchall()[0]
        print(f"随机买入，涨 {win:.0%} 止盈、跌 {loss:.0%} 止损、最多 60 天：胜率 {out[0]}%，每笔平均 {out[1]}%")
