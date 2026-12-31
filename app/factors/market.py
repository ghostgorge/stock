"""市场环境：每个交易日一行，用来判断大盘适不适合开仓。"""

MARKET_SQL = """
WITH x AS (
  SELECT date, code, close / nullif(preclose, 0) - 1 AS pct, amount, bias20, bias60,
    high250, low250, limit_up, limit_down, limit_broken, limit_streak, ep * total_mv AS profit, total_mv,
    lag(limit_up) OVER (PARTITION BY code ORDER BY date) AS was_up, board
  FROM read_parquet({src}) WHERE board <> '北交所'
), r AS (
  SELECT *, row_number() OVER (PARTITION BY date ORDER BY amount DESC NULLS LAST) AS rk,
    count(*) OVER (PARTITION BY date) AS n FROM x
), b AS (
  SELECT date, count(*) AS stocks, avg((pct > 0)::INT) AS up_ratio, median(pct) AS median_pct,
    avg((bias20 > 1e-6)::INT) AS above_ma20, avg((bias60 > 1e-6)::INT) AS above_ma60,
    avg((high250 > -0.02)::INT) AS new_high, avg((low250 < 0.02)::INT) AS new_low,
    sum(limit_up)::INT AS limit_up, sum(limit_down)::INT AS limit_down, sum(limit_broken)::INT AS limit_broken,
    max(limit_streak)::INT AS max_streak, avg(pct) FILTER (WHERE was_up = 1) AS after_limit_up,
    sum(amount) AS amount, sum(amount) FILTER (WHERE rk <= n * 0.05) / sum(amount) AS top5_share,
    sum(profit) / sum(total_mv) FILTER (WHERE profit IS NOT NULL) AS market_ep
  FROM r GROUP BY date
), i AS (
  SELECT code, date, close,
    close / avg(close) OVER (w ROWS 19 PRECEDING) - 1 AS bias20,
    close / avg(close) OVER (w ROWS 59 PRECEDING) - 1 AS bias60,
    close / avg(close) OVER (w ROWS 119 PRECEDING) - 1 AS bias120,
    close / lag(close, 20) OVER w - 1 AS ret20
  FROM index_daily WHERE code IN ('sh000300', 'sh000852', 'sh000905') WINDOW w AS (PARTITION BY code ORDER BY date)
)
SELECT b.*, amount / avg(amount) OVER (ORDER BY b.date ROWS 19 PRECEDING) AS amount_ratio,
  h.close AS hs300, h.bias20 AS hs300_bias20, h.bias60 AS hs300_bias60, h.bias120 AS hs300_bias120,
  h.ret20 AS hs300_ret20,
  z.close AS zz1000, z.bias20 AS zz1000_bias20, z.bias60 AS zz1000_bias60, z.bias120 AS zz1000_bias120,
  z.ret20 AS zz1000_ret20, m.close AS zz500,
  y.cn10y / 100 AS cn10y, market_ep - y.cn10y / 100 AS erp
FROM b LEFT JOIN i h ON h.code = 'sh000300' AND h.date = b.date
  LEFT JOIN i z ON z.code = 'sh000852' AND z.date = b.date
  LEFT JOIN i m ON m.code = 'sh000905' AND m.date = b.date
  ASOF LEFT JOIN bond_yield y ON b.date >= y.date
ORDER BY b.date
"""
