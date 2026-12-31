"""逐个检验因子和排雷规则有没有用。

分两段：前半段只用来决定因子的方向（越大越好还是越小越好），后半段检验这个方向是否仍然成立。
每 5 个交易日取一次截面，避免重复计算几乎相同的数据。
"""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from app.backtest.outcomes import Outcomes
from app.backtest.panel import Panel
from app.backtest.stats import adjust, cluster_t, evaluate, p_value

STEP = 5
SPLIT = np.datetime64("2021-01-01")

# 因子 → 中文名。只列打分可能用到的，单纯的价格、日期不列
FACTORS = {
    "ret5": "5 日涨幅", "ret20": "20 日涨幅", "ret60": "60 日涨幅", "ret120": "120 日涨幅", "mom250_20": "一年动量（去近月）",
    "ind_ret20": "行业 20 日涨幅", "ind_ret60": "行业 60 日涨幅", "bias20": "距 20 日线", "bias60": "距 60 日线",
    "bias250": "距 250 日线", "ma_align": "均线多头排列", "slope20": "20 日线斜率", "slope60": "60 日线斜率",
    "macd_hist": "MACD 柱", "macd_dif": "MACD DIF", "adx": "ADX", "rsi14": "RSI14", "boll_pos": "布林位置", "boll_width": "布林带宽",
    "high250": "距一年高点", "low250": "距一年低点", "box60": "60 日箱体高度", "break20": "突破 20 日高点", "break60": "突破 60 日高点",
    "close_pos": "收盘在日内位置", "gap": "跳空", "atr14": "日均波幅", "vol20": "20 日波动率", "vol60": "60 日波动率",
    "max_ret20": "近月最大单日涨幅", "turnover20": "20 日换手率", "vol_ratio": "量比", "vol5_60": "5/60 日放量", "up_vol20": "上涨日成交占比",
    "pv_corr20": "量价相关", "amount20": "日均成交额", "illiq20": "非流动性", "limit_up20": "近月涨停次数",
    "winner": "获利比例", "cost_dist": "现价距成本", "conc90": "90% 集中度", "conc70": "70% 集中度", "trap10": "上方 10% 套牢盘",
    "trap30": "上方 10–30% 套牢盘", "peak_dist": "筹码峰距离", "chip_cover": "换手覆盖",
    "total_mv": "总市值", "float_mv": "流通市值", "ep": "市盈率倒数", "ep_ded": "扣非市盈率倒数", "bp": "市净率倒数", "sp": "市销率倒数",
    "cfp": "现金流市值比", "roe_ttm": "净资产收益率", "roe_ded_ttm": "扣非净资产收益率", "gross_margin": "毛利率",
    "gross_margin_chg": "毛利率变化", "rev_yoy": "营收增速", "profit_yoy": "净利增速", "profit_ded_yoy": "扣非增速",
    "profit_accel": "增速加快", "sue": "盈利惊喜", "cash_quality": "现金流质量", "accruals": "应计利润", "debt_ratio": "负债率",
    "debt_interest": "有息负债率", "goodwill_ratio": "商誉占比", "report_age": "财报新旧", "forecast_yoy": "预告增速",
    "margin_pct": "融资余额占比", "margin_net10": "融资净买入", "inst_net30": "机构龙虎榜净买", "holders_chg": "股东户数变化",
    "pledge_ratio": "质押比例", "unlock30": "未来 30 天解禁",
}


def ranks(x: np.ndarray) -> np.ndarray:
    """0–1 排名，相同值取平均。"""
    return (pd.Series(x).rank().to_numpy() - 0.5) / len(x)


def neutral(y: np.ndarray, group: np.ndarray, size: np.ndarray) -> np.ndarray:
    """去掉行业平均和市值的影响后剩下的部分。"""
    g = group - group.min()
    n = np.maximum(np.bincount(g), 1)
    out = y - (np.bincount(g, y) / n)[g]
    s = size - (np.bincount(g, size) / n)[g]
    d = float(s @ s)
    return out - s * float(out @ s) / d if d > 0 else out


@dataclass
class Base:
    """各因子共用的数据，只算一次。"""

    p: Panel
    rows: np.ndarray  # 取样的日期行号
    forward: dict[int, np.ndarray]  # 持有天数 → 次日开盘到 N 天后开盘的涨跌（不计费用），只含取样行
    industry: np.ndarray
    size: np.ndarray
    result: Outcomes  # 扣费后的逐笔结果，只含取样行


def prepare(p: Panel, o: Outcomes, horizons=(5, 10, 20, 60)) -> Base:
    T = p.shape[0]
    rows = np.arange(STEP - 1, T - o.rule.hold - 1, STEP)
    price = pd.DataFrame(p.open).bfill(limit=20).to_numpy()  # 停牌的按复牌开盘价
    forward = {}
    for h in horizons:
        f = np.full((len(rows), p.shape[1]), np.nan, "float32")
        ok = rows + 1 + h < T
        with np.errstate(invalid="ignore"):
            f[ok] = price[rows[ok] + 1 + h] / p.open[rows[ok] + 1] - 1
        f[~p.can_buy[rows + 1]] = np.nan
        forward[h] = f
    with np.errstate(invalid="ignore", divide="ignore"):
        size = np.log(p.factor("total_mv"))[rows]
    return Base(p, rows, forward, p.groups()[rows], size, Outcomes(o.ret[rows], o.held[rows], o.rule))


def ic_series(b: Base, f: np.ndarray, target: np.ndarray, neutralize: bool) -> np.ndarray:
    """每个取样日的秩相关系数。f 已是取样行。"""
    out = np.full(len(b.rows), np.nan)
    ok = b.p.universe[b.rows] & np.isfinite(f) & np.isfinite(target) & np.isfinite(b.size)
    for t in range(len(b.rows)):
        m = ok[t]
        if m.sum() < 200:
            continue
        x, y = f[t, m], ranks(target[t, m])
        if x.min() == x.max():
            continue
        x = ranks(x)
        if neutralize:
            x = neutral(x, b.industry[t, m].astype(int), b.size[t, m].astype(float))
        s = x.std()
        if s > 1e-9:
            out[t] = float(((x - x.mean()) * (y - y.mean())).mean() / s / y.std())
    return out


def mean_t(x: np.ndarray, lag: int) -> tuple[float, float]:
    x = x[np.isfinite(x)]
    if len(x) < 20:
        return float("nan"), float("nan")
    return float(x.mean()), cluster_t(x, np.ones(len(x)), lag)


def top_mask(b: Base, f: np.ndarray, share: float = 0.1) -> np.ndarray:
    """每个取样日因子值最高的一部分股票。并列时用固定的伪随机数打散，避免偏向代码靠前的。"""
    ok = b.p.universe[b.rows] & np.isfinite(f) & np.isfinite(b.result.ret)
    noise = np.random.default_rng(0).random(f.shape[1])
    out = np.zeros(f.shape, bool)
    for t in range(len(b.rows)):
        i = np.flatnonzero(ok[t])
        n = int(len(i) * share)
        if n:
            out[t, i[np.lexsort((noise[i], f[t, i]))[-n:]]] = True
    return out


def test_factor(b: Base, name: str, f: np.ndarray, horizon: int = 20) -> dict:
    """f 已是取样行。市值类因子只去掉行业影响，行业类因子只去掉市值影响，否则会把自己去掉。"""
    if name in ("total_mv", "float_mv"):
        b = replace(b, size=np.where(np.isfinite(b.size), 0, np.nan))
    elif name.startswith("ind_"):
        b = replace(b, industry=np.zeros_like(b.industry))
    days = b.p.days[b.rows]
    early = days < SPLIT
    lag = max(1, horizon // STEP)
    ic = ic_series(b, f, b.forward[horizon], True)
    raw = ic_series(b, f, b.forward[horizon], False)
    ic1, t1 = mean_t(ic[early], lag)
    ic2, t2 = mean_t(ic[~early], lag)
    sign = 1.0 if not ic1 < 0 else -1.0
    out = {"factor": name, "name": FACTORS.get(name, name), "sign": int(sign), "ic_early": ic1 * sign, "t_early": t1 * sign,
           "ic_late": ic2 * sign, "t_late": t2 * sign, "raw_ic_late": mean_t(raw[~early], lag)[0] * sign,
           "cover": float(np.isfinite(f[b.p.universe[b.rows]]).mean())}
    yearly = pd.Series(ic * sign).groupby(days.astype("datetime64[Y]").astype(int) + 1970).mean()
    out["good_years"] = float((yearly.dropna() > 0).mean())
    for h, target in b.forward.items():
        out[f"ic{h}"] = mean_t(ic_series(b, f, target, True)[~early], max(1, h // STEP))[0] * sign
    for side, w in (("top", sign), ("bottom", -sign)):  # 最好的和最差的 10%，按真实撮合扣费
        picked = top_mask(b, f * w)
        for part, m in (("early", early), ("late", ~early)):
            s = evaluate(picked[m], b.result.ret[m], b.p.universe[b.rows][m], days[m], lag)
            stats = {f"{side}_{k}_{part}": getattr(s, k) for k in ("signals", "win", "win_gain", "excess", "mean", "payoff", "t")}
            assert not out.keys() & stats.keys()
            out |= stats
    return out


def test_factors(b: Base, names=None, say=print) -> pd.DataFrame:
    names = list(names or FACTORS)
    chunks = [names[i: i + 8] for i in range(0, len(names), 8)]

    def work(chunk):
        data = {n: x[b.rows] for n, x in b.p.factors(chunk).items()}
        return [test_factor(b, n, x) for n, x in data.items()]

    rows = []
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for r in pool.map(work, chunks):
            rows += r
            say(f"    因子检验 {len(rows)}/{len(names)}")
    d = pd.DataFrame(rows)
    # 后半段的方向是事先定好的，用单侧检验；同时试了几十个，按误判比例校正
    one_side = [p_value(t) / 2 if t > 0 else 1 - p_value(t) / 2 for t in d["t_late"].fillna(0)]
    d["q"] = adjust(np.array(one_side))
    d["pass"] = (d["t_early"].abs() >= 2) & (d["q"] <= 0.05) & (d["good_years"] >= 0.6)
    return d.sort_values("t_late", ascending=False).reset_index(drop=True)


def redundancy(b: Base, names: list[str], every: int = 24) -> pd.DataFrame:
    """因子之间的平均秩相关，用来找出重复的。"""
    data = [x[b.rows][::every] for i in range(0, len(names), 8) for x in b.p.factors(names[i: i + 8]).values()]
    uni = b.p.universe[b.rows][::every]
    total = np.zeros((len(names),) * 2)
    for t in range(len(uni)):
        x = pd.DataFrame({n: a[t, uni[t]] for n, a in zip(names, data)}).rank().corr(min_periods=200)
        total += x.fillna(0).to_numpy()
    return pd.DataFrame(total / len(uni), names, names)


def cluster(corr: pd.DataFrame, limit: float = 0.6) -> dict[str, str]:
    """因子 → 它所属一组的代表。names 应按重要性从高到低排列，每组以排在最前的为代表。"""
    heads, out = [], {}
    for n in corr.columns:
        near = [h for h in heads if abs(corr.loc[n, h]) >= limit]
        out[n] = max(near, key=lambda h: abs(corr.loc[n, h])) if near else n
        if not near:
            heads.append(n)
    return out


def test_risk_rules(p: Panel, flags_by_name: dict[str, np.ndarray], o: Outcomes, crash: float = -0.3) -> pd.DataFrame:
    """每条排雷规则：命中的股票后来是否更差，尤其是大亏是否更多。基准为当天全部能买进的股票。"""
    lag = max(1, o.rule.hold // STEP)
    rows = np.arange(STEP - 1, p.shape[0] - o.rule.hold - 1, STEP)
    days, ret = p.days[rows], o.ret[rows]
    every = np.isfinite(ret)
    lost = np.where(every, (ret <= crash).astype("float32"), np.nan)
    out = []
    for name, f in flags_by_name.items():
        s = evaluate(f[rows], ret, every, days, lag)
        c = evaluate(f[rows], lost, every, days, lag)
        out.append({"rule": name, "signals": s.signals, "mean": s.mean, "base_mean": s.base_mean, "excess": s.excess, "t": s.t,
                    "win": s.win, "base_win": s.base_win, "crash": c.mean, "base_crash": c.base_mean, "t_crash": c.t,
                    "good_years": 1 - s.good_years})
    return pd.DataFrame(out)
