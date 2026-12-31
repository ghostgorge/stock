"""把因子写成看得懂的文字：个股体检和市场环境。只陈述事实，不给买卖建议。"""

import pandas as pd

from app.factors.build import folder, load
from app.factors.risk import VETO, flags


def _num(x, fmt: str, scale: float = 1, none: str = "无数据") -> str:
    return none if x is None or pd.isna(x) else format(x * scale, fmt)


def _pct(x, digits: int = 1, sign: bool = True) -> str:
    return _num(x, f"{'+' if sign else ''}.{digits}f", 100) + ("" if x is None or pd.isna(x) else "%")


def _multiple(x) -> str:
    """市盈率等由倒数换算，亏损时不显示。"""
    return "亏损" if pd.notna(x) and x < 0 else "无数据" if pd.isna(x) or x == 0 else f"{1 / x:.1f}"


def stock_sections(code: str, day=None) -> tuple[pd.Series, list[tuple[str, list[str]]]]:
    """个股体检：（当天因子, [(维度, 几句话)]）。"""
    months = sorted(folder().glob("????-??.parquet"))
    if not months:
        raise RuntimeError("还没有因子数据，请先运行 python -m app factors")
    d = load(end=day, codes=[code], last=1)
    if d.empty:
        raise RuntimeError(f"没有 {code} 的因子数据")
    x = d.iloc[0]
    bad = [k for k, v in flags(d).iloc[0].items() if v]
    yi = lambda v: _num(v, ",.0f", 1e-8) + " 亿"  # noqa: E731
    cross = "无数据" if pd.isna(x.macd_cross) else (
        f"红柱第 {x.macd_cross:.0f} 天" if x.macd_cross > 0 else f"绿柱第 {-x.macd_cross:.0f} 天")
    cost = x.close / (1 + x.cost_dist) if pd.notna(x.cost_dist) else None
    rows = [
        ("趋势", [f"20 日 {_pct(x.ret20)}，60 日 {_pct(x.ret60)}，250 日 {_pct(x.ret250)}",
                 f"60 日涨幅强于全市场 {_pct(x.rps60, 0, False)} 的股票；所属行业近 20 日平均 {_pct(x.ind_ret20)}",
                 f"均线多头排列 {_num(x.ma_align, '.0f')}/4，距 60 日线 {_pct(x.bias60)}，"
                 f"比一年高点低 {_pct(None if pd.isna(x.high250) else -x.high250, 1, False)}",
                 f"MACD {cross}，RSI14 为 {_num(x.rsi14, '.0f')}，ADX {_num(x.adx, '.0f')}，"
                 f"日均波幅 {_pct(x.atr14, 1, False)}"]),
        ("量能", [f"换手率 {_pct(x.turnover, 2, False)}，量比 {_num(x.vol_ratio, '.2f')}，"
                 f"日均成交 {_num(x.amount20, ',.2f', 1e-8)} 亿元"]),
        ("筹码（估算）", [f"获利比例 {_pct(x.winner, 0, False)}，平均成本 {_num(cost, '.2f')}（现价 {_pct(x.cost_dist)}）",
                       f"90% 筹码集中度 {_pct(x.conc90, 1, False)}，上方 10% 以内的套牢盘 {_pct(x.trap10, 0, False)}"]),
        ("估值", [f"总市值 {yi(x.total_mv)}，市盈率 {_multiple(x.ep)}，市净率 {_multiple(x.bp)}，市销率 {_multiple(x.sp)}"]),
        ("业绩", [f"最新报告期 {x.report_date:%Y-%m-%d}（{x.report_age:.0f} 天前公告）" if pd.notna(x.report_date) else "无数据",
                 f"单季营收同比 {_pct(x.rev_yoy)}，单季扣非净利同比 {_pct(x.profit_ded_yoy)}",
                 f"净资产收益率（近 12 个月）{_pct(x.roe_ttm, 1, False)}，毛利率 {_pct(x.gross_margin, 1, False)}，"
                 f"现金流/净利润 {_num(x.cash_quality, '.2f')}，负债率 {_pct(x.debt_ratio, 0, False)}"]),
        ("资金", [f"融资余额占流通市值 {_pct(x.margin_pct, 2, False)}，近 10 日融资净买入占 {_pct(x.margin_net10, 2)}",
                 f"近 30 天龙虎榜机构净买入占流通市值 {_num(x.inst_net30, '+.2f', 100, '未上榜')}"
                 + ("%" if pd.notna(x.inst_net30) else "") + f"，股东户数较上期 {_pct(x.holders_chg)}"]),
        ("风险", [("【一票否决】" if k in VETO else "【注意】") + k for k in bad] or ["没有触发排雷规则"]),
    ]
    return x, rows


def stock_report(code: str, day=None) -> str:
    x, rows = stock_sections(code, day)
    head = f"{x.code}　{x.industry or '行业未知'}　{x.date:%Y-%m-%d}　收盘 {x.close:.2f}"
    return "\n".join([head, *(f"\n{t}\n" + "\n".join(f"  {i}" for i in items) for t, items in rows)])


def market_report(n: int = 10) -> str:
    path = folder() / "market.parquet"
    if not path.exists():
        raise RuntimeError("还没有因子数据，请先运行 python -m app factors")
    import duckdb

    with duckdb.connect() as con:
        d = con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}') ORDER BY date").df()
    x = d.iloc[-1]
    rank = lambda c: (d[c].tail(1250).rank(pct=True).iloc[-1])  # noqa: E731
    lines = [
        f"市场环境　{x.date:%Y-%m-%d}（不含北交所，{x.stocks:.0f} 只）",
        f"  上涨占比 {_pct(x.up_ratio, 0, False)}，涨跌幅中位数 {_pct(x.median_pct, 2)}",
        f"  站上 20 日线 {_pct(x.above_ma20, 0, False)}，站上 60 日线 {_pct(x.above_ma60, 0, False)}",
        f"  接近一年新高 {_pct(x.new_high, 1, False)}，接近一年新低 {_pct(x.new_low, 1, False)}",
        f"  涨停 {x.limit_up:.0f}，跌停 {x.limit_down:.0f}，炸板 {x.limit_broken:.0f}，最高 {x.max_streak:.0f} 连板，"
        f"昨日涨停今日平均 {_pct(x.after_limit_up, 2)}",
        f"  成交额 {x.amount / 1e8:,.0f} 亿，为 20 日均量的 {x.amount_ratio:.2f} 倍；"
        f"前 5% 股票占成交 {_pct(x.top5_share, 0, False)}（近五年 {_pct(rank('top5_share'), 0, False)} 分位）",
        f"  沪深300 距 60 日线 {_pct(x.hs300_bias60)}，中证1000 距 60 日线 {_pct(x.zz1000_bias60)}",
        f"  全市场盈利收益率减 10 年国债 {_pct(x.erp, 2)}（近五年 {_pct(rank('erp'), 0, False)} 分位，越高越便宜）",
        "",
    ]
    t = d.tail(n)
    show = pd.DataFrame({
        "日期": t["date"].dt.date, "上涨%": (t["up_ratio"] * 100).round(), "站上20日线%": (t["above_ma20"] * 100).round(),
        "涨停": t["limit_up"], "跌停": t["limit_down"], "成交额(亿)": (t["amount"] / 1e8).round(),
        "沪深300": t["hs300"].round(1), "中证1000": t["zz1000"].round(1)})
    return "\n".join(lines) + show.to_string(index=False)
