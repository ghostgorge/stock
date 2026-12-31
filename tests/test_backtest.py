"""回测测试：涨跌停、停牌、T+1、除权、退市、费用都有手算用例；逐笔结果与组合回测互相核对。"""

import numpy as np
import pandas as pd
import pytest

from app.backtest.costs import FREE, Costs
from app.backtest.outcomes import Leave, Rule, outcomes
from app.backtest.panel import Sealed, from_frame, load_panel
from app.backtest.portfolio import Plan, equal_weight, lot, simulate
from app.backtest.stats import adjust, cluster_t, evaluate, p_value

DAYS = pd.bdate_range("2024-01-01", periods=12)


def frame(bars, code="sh600000", hfq=None, days=DAYS, st=False, pre=None):
    """bars：每天的 (开, 高, 低, 收)，None 为停牌。前面自动补一天平盘，让它算作老股票。"""
    hfq = hfq or [1.0] * len(bars)
    rows, last = [], pre or bars[0][0]
    prev_h = hfq[0]
    for d, b, h in zip(days, bars, hfq):
        if b is None:
            continue
        rows.append((code, d, *map(float, b), round(last * prev_h / h, 2), h, st, "主板"))
        last, prev_h = b[3], h
    return pd.DataFrame(rows, columns=["code", "date", "open", "high", "low", "close", "preclose", "hfq", "st", "board"])


def flat(price, n):
    return [(price, price * 1.01, price * 0.99, price)] * n


def one(bars, rule, costs=FREE, day=0, delisted=(), **kw):
    """第 day 天收盘选中，返回（收益, 持有天数）。另加一只一直正常交易的股票撑开日历。"""
    p = from_frame(pd.concat([frame(bars, **kw), frame(flat(5, len(DAYS)), "sz000001")]), delisted)
    o = outcomes(p, rule, costs)
    i = list(p.codes).index("sh600000")
    # 组合回测只买这一只，结果必须相同
    score = np.full(p.shape, np.nan)
    score[day, i] = 1
    t = simulate(p, score, Plan(cash=1e6, slots=1, rule=rule, costs=costs)).trades
    if np.isfinite(o.ret[day, i]) and len(t):
        assert t["ret"][0] == pytest.approx(o.ret[day, i], abs=2e-5) and t["days"][0] == o.held[day, i]
    return o.ret[day, i], o.held[day, i]


def test_hold_and_sell_at_next_open():
    r, k = one([*flat(10, 2), (10, 10.5, 9.9, 10.2), (10.4, 10.6, 10.3, 10.5), *flat(10.5, 8)], Rule(hold=2))
    assert (r, k) == (pytest.approx(0.04), 2)  # 第 1 天开盘 10 买，第 3 天开盘 10.4 卖


def test_costs_by_hand():
    c = Costs(commission=0.0003, transfer=0.00001, slippage=0.001, stamp=0.0005, min_commission=0)
    r, _ = one([*flat(10, 3), (11, 11, 10.9, 11), *flat(11, 8)], Rule(hold=2), c)
    want = 11 * 0.999 * (1 - 0.0003 - 0.00001 - 0.0005) / (10 * 1.001 * 1.00031) - 1
    assert r == pytest.approx(want, abs=1e-6)
    assert Costs().fee(1000) == pytest.approx(5.01)  # 不足 5 元按 5 元
    rates = Costs().stamp_rate(np.array(["2023-08-25", "2023-08-28"], "datetime64[D]"))
    assert rates.tolist() == [0.001, 0.0005]


def test_cannot_buy_at_limit_up_open():
    bars = [(10, 10, 10, 10), (11, 11, 10.5, 11), *flat(11, 10)]
    assert np.isnan(one(bars, Rule(hold=2))[0])


def test_cannot_buy_or_sell_when_suspended():
    assert np.isnan(one([(10, 10, 10, 10), None, *flat(10, 10)], Rule(hold=2))[0])
    r, k = one([*flat(10, 3), None, None, (10.8, 11, 10.7, 10.8), *flat(10.8, 6)], Rule(hold=2))
    assert (r, k) == (pytest.approx(0.08), 4)  # 到期日停牌，复牌开盘才卖出


def test_limit_down_all_day_blocks_selling():
    bars = [*flat(10, 3), (9, 9, 9, 9), (8.1, 8.1, 8.1, 8.1), (7.5, 8, 7.4, 7.6), *flat(7.6, 6)]
    assert one(bars, Rule(hold=2)) == (pytest.approx(-0.25), 4)
    assert one(bars, Rule(hold=9, stop=0.05)) == (pytest.approx(-0.25), 4)  # 止损也卖不出，封死两天后才成交


def test_t_plus_1_and_stop_take():
    bars = [*flat(10, 1), (10, 10.2, 9.1, 10), (10, 10.8, 9.4, 10), (9, 9.2, 8.9, 9), *flat(9, 8)]
    # 买入当天跌破止损价也不能卖；次日先碰止损按 9.5 成交
    assert one(bars, Rule(hold=8, stop=0.05)) == (pytest.approx(-0.05), 2 - 1)
    # 同一天止损止盈都碰到，按止损算
    assert one(bars, Rule(hold=8, stop=0.05, take=0.05))[0] == pytest.approx(-0.05)
    assert one(bars, Rule(hold=8, take=0.05))[0] == pytest.approx(0.05)
    # 跳空低开越过止损价，按开盘价
    assert one(bars, Rule(hold=8, stop=0.08))[0] == pytest.approx(-0.10)


def test_split_is_not_a_loss():
    bars = [*flat(10, 3), (5.1, 5.2, 5, 5.1), *flat(5.1, 8)]
    r, k = one(bars, Rule(hold=2, stop=0.05), hfq=[1, 1, 1] + [2.0] * 9)  # 第 3 天 10 送 10
    assert (r, k) == (pytest.approx(0.02), 2)


def test_delisted_stock_is_a_total_loss():
    bars = [*flat(3, 3), (1.2, 1.2, 1.1, 1.1), *([None] * 8)]
    p = from_frame(pd.concat([frame(bars, pre=3), frame(flat(5, 12), "sz000001")]), ["sh600000"])
    assert outcomes(p, Rule(hold=6), FREE).ret[0, 0] == -1
    score = np.full(p.shape, np.nan)
    score[0, 0] = 1
    res = simulate(p, score, Plan(cash=1e5, slots=1, rule=Rule(hold=6), costs=FREE))
    assert res.trades["ret"].tolist() == [-1] and res.trades["reason"].tolist() == ["退市"]


def test_unfinished_trades_are_not_counted():
    p = from_frame(frame(flat(10, 12)))
    o = outcomes(p, Rule(hold=5), FREE)
    assert np.isfinite(o.ret[:6]).all() and np.isnan(o.ret[6:]).all()


def test_leave_rules_by_hand():
    closes = [10, 10, 12, 11.5, 10.7, 9.9, 9.5, 9.4, 9.3, 9.2, 9.1, 9.0]
    bars = [(c, c, c, c) for c in closes]
    p = from_frame(frame(bars))
    held = lambda leave, pct=None: outcomes(p, Rule(hold=9, leave=leave), FREE, pct=pct).held[0, 0]  # noqa: E731
    assert held(Leave()) == 9
    assert held(Leave(trail=0.1)) == 4, "第 4 天收盘从 12 元回落 10.8%，次日开盘卖"
    assert held(Leave(loss=0)) == 5 and held(Leave(days=7, loss=0)) == 7 and held(Leave(loss=0.055)) == 7
    low = np.full(p.shape, 0.8)
    assert held(Leave(rank=0.9), low) == 5 and held(Leave(rank=0.7), low) == 9 and held(Leave(rank=0.9)) == 9, "没有排名时不卖"


def test_leave_rules_agree_between_engines():
    p = world(n=6, t=300, seed=4)
    pct = np.random.default_rng(1).random(p.shape)
    for leave in (Leave(20, loss=0), Leave(5, rank=0.3), Leave(trail=0.12), Leave(10, loss=0.08, trail=0.2)):
        r = Rule(hold=30, leave=leave)
        o = outcomes(p, r, FREE, pct=pct)
        for i in range(p.shape[1]):
            score = np.full(p.shape, np.nan)
            score[50, i] = 1
            t = simulate(p, score, Plan(cash=1e8, slots=1, rule=r, costs=FREE), pct=pct).trades
            assert len(t) == 1 and t["days"][0] == o.held[50, i] and t["ret"][0] == pytest.approx(o.ret[50, i], abs=1e-4)


def test_exit_signal():
    bars = [*flat(10, 4), (10.5, 10.6, 10.4, 10.5), *flat(10.5, 7)]
    p = from_frame(frame(bars))
    sig = np.zeros(p.shape, bool)
    sig[3] = True  # 第 3 天收盘决定卖，第 4 天开盘成交
    o = outcomes(p, Rule(hold=8), FREE, sig)
    assert (o.ret[0, 0], o.held[0, 0]) == (pytest.approx(0.05), 3)
    score = np.full(p.shape, np.nan)
    score[0] = 1
    assert simulate(p, score, Plan(cash=1e5, slots=1, rule=Rule(hold=8), costs=FREE), sig).trades["days"][0] == 3
    assert (o.ret[2, 0], o.held[2, 0]) == (pytest.approx(0.05), 1)  # 买入当天收盘出的卖出信号，次日就能执行


# ---- 组合 ----
def world(n=40, t=400, seed=0):
    g = np.random.default_rng(seed)
    days = pd.bdate_range("2022-01-03", periods=t)
    out = []
    for i in range(n):
        c = np.round(10 * np.cumprod(1 + np.clip(g.normal(0, 0.025, t), -0.099, 0.099)), 2)
        o = np.round(np.concatenate([[10], c[:-1]]) * (1 + g.normal(0, 0.005, t)), 2)
        bars = [None if g.random() < 0.01 and 0 < k else (a, max(a, b) * 1.005, min(a, b) * 0.995, b)
                for k, (a, b) in enumerate(zip(o, c))]
        h = np.where(np.arange(t) < 200, 1.0, 1.5).tolist()
        bars = [b if b is None or x == 1 else tuple(v / 1.5 for v in b) for b, x in zip(bars, h)]
        out.append(frame(bars, f"sh60{i:04d}", h, days))
    p = from_frame(pd.concat(out))
    p.universe = np.isfinite(p.close)
    return p


def test_portfolio_matches_single_trades_and_keeps_accounts():
    p = world()
    g = np.random.default_rng(1)
    score = np.where(np.isfinite(p.close), g.random(p.shape), np.nan)
    costs = Costs(min_commission=0)
    rule = Rule(hold=10, stop=0.06, take=0.15)
    res, o = simulate(p, score, Plan(1e6, 8, rule, costs)), outcomes(p, rule, costs)
    assert len(res.trades) > 150
    row = pd.Index(p.days).get_indexer(res.trades["buy_day"].to_numpy().astype("datetime64[D]")) - 1
    col = pd.Index(p.codes).get_indexer(res.trades["code"])
    seen = np.isfinite(o.ret[row, col])
    np.testing.assert_allclose(res.trades["ret"][seen], o.ret[row, col][seen], atol=5e-5)
    # 资金守恒：期末总资产 = 本金 + 已实现盈亏 + 未平仓市值 − 未平仓成本
    f = res.fills
    flow = np.where(f["side"] == "卖", 1, -1) * f["shares"] * f["price"] - f["fee"]
    cash = 1e6 + flow.sum()
    assert cash >= -1e-6 and res.equity.iloc[-1] * (1 - res.invested.iloc[-1]) == pytest.approx(cash)
    assert res.invested.max() <= 1 + 1e-9
    buys = f[f["side"] == "买"]
    assert (buys["shares"] % 100 == 0).all()
    assert (f["shares"] > 0).all()


def test_exposure_limits_new_positions():
    p = world(20, 100)
    score = np.where(np.isfinite(p.close), 1.0, np.nan)
    res = simulate(p, score, Plan(1e6, 5, Rule(hold=10), FREE), exposure=np.full(100, 0.4))
    assert 0.3 < res.invested.iloc[2:].mean() < 0.5
    assert len(simulate(p, score, Plan(), exposure=np.zeros(100)).fills) == 0


def test_lot():
    assert [lot("sh600000", x) for x in (-500, 99, 100, 250)] == [0, 0, 100, 200]
    assert [lot("sh688001", x) for x in (199, 200, 251.7)] == [0, 200, 251]


# ---- 检验方法本身 ----
def test_random_picks_have_no_edge():
    """验收：随机选股的超额接近 0，且“显著”的次数与运气相符。"""
    p = world(60, 500, seed=7)
    o = outcomes(p, Rule(hold=10), Costs())
    g = np.random.default_rng(3)
    scores = [evaluate(p.universe & (g.random(p.shape) < 0.05), o.ret, p.universe, p.days, 10) for _ in range(60)]
    assert abs(np.mean([s.excess for s in scores])) < 5e-4
    assert np.mean([abs(s.t) > 2 for s in scores]) < 0.15
    assert abs(np.mean([s.win_gain for s in scores])) < 0.005


def test_evaluate_finds_a_real_edge_and_counts_by_hand():
    ret = np.array([[0.1, -0.1, 0.0], [0.2, 0.1, np.nan], [np.nan] * 3], "float32")
    uni = np.ones((3, 3), bool)
    sig = np.zeros((3, 3), bool)
    sig[0, 0] = sig[1, 0] = sig[1, 2] = sig[2, 0] = True
    s = evaluate(sig, ret, uni, np.array(["2023-01-01", "2024-01-01", "2024-01-02"], "datetime64[D]"), 1)
    assert (s.signals, s.days, s.win) == (2, 2, 1)  # 买不进的和没结局的不计
    assert s.mean == pytest.approx(0.15) and s.base_mean == pytest.approx((0 + 0.15) / 2)
    assert s.base_win == pytest.approx((1 / 3 + 1) / 2) and s.good_years == 1


def test_cluster_t_accounts_for_overlap():
    """每天的超额来自重叠的 10 日收益时，普通 t 值会夸大约 3 倍。"""
    g = np.random.default_rng(0)
    naive, robust = [], []
    for _ in range(200):
        x = np.convolve(g.normal(size=1009), np.ones(10), "valid")
        one_ = np.ones(1000)
        naive.append(cluster_t(x, one_, 0))
        robust.append(cluster_t(x, one_, 20))
    assert np.std(naive) > 2.5 and 0.9 < np.std(robust) < 1.35


def test_multiple_testing():
    assert p_value(1.96) == pytest.approx(0.05, abs=1e-3)
    assert adjust([0.01, 0.04, 0.03, 0.5]).tolist() == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.5])


def test_equal_weight():
    p = from_frame(pd.concat([frame(flat(10, 6) + flat(11, 6)), frame(flat(5, 12), "sz000001")]))
    p.universe = np.isfinite(p.close)
    assert equal_weight(p).iloc[-1] == pytest.approx(1.05)


def test_sealed_year_cannot_be_read_by_accident(tmp_path):
    from datetime import date

    with pytest.raises(Sealed):
        load_panel(end=date(2026, 3, 1), path=tmp_path)


# ---- 因子检验 ----
def factor_world(seed=0, n=300, t=900):
    """good 预示未来收益更高，bad 相反，noise 无关；flip 前半段有效、后半段反过来。"""
    g = np.random.default_rng(seed)
    days = pd.bdate_range("2019-06-03", periods=t)
    good, noise = g.normal(size=(t // 20 + 1, n)).repeat(20, 0)[:t], g.normal(size=(t, n))
    late = (days >= "2021-01-01")[:, None]
    r = 0.002 * np.vstack([np.zeros(n), good[:-1]]) + g.normal(0, 0.02, (t, n))
    c = 10 * np.exp(np.cumsum(r, 0))
    o = np.vstack([np.full(n, 10.0), c[:-1]])
    d = pd.DataFrame({"code": np.tile([f"sh60{i:04d}" for i in range(n)], t), "date": days.repeat(n)})
    d = d.assign(open=o.ravel(), close=c.ravel(), high=np.maximum(o, c).ravel(), low=np.minimum(o, c).ravel(),
                 preclose=o.ravel(), hfq=1.0, st=False, board="科创板")
    p = from_frame(d)
    p.universe = np.isfinite(p.close)
    data = {"good": good, "bad": -good, "noise": noise, "flip": np.where(late, -good, good),
            "total_mv": np.exp(g.normal(size=(1, n))).repeat(t, 0) * 1e10}
    p.factors = lambda names: {n: data[n].astype("float32") for n in names}
    p.groups = lambda name="industry": np.tile(np.arange(n) % 10, (t, 1)).astype("int16")
    return p


def test_factor_tests_keep_real_ones_only():
    from app.backtest.factor_test import prepare
    from app.backtest.factor_test import test_factors as check

    p = factor_world()
    o = outcomes(p, Rule(hold=20), Costs(min_commission=0))
    d = check(prepare(p, o), ["good", "bad", "noise", "flip"], say=lambda _: None).set_index("factor")
    assert d["pass"].to_dict() == {"good": True, "bad": True, "noise": False, "flip": False}
    assert d["sign"]["good"] == 1 and d["sign"]["bad"] == -1 and d["top_excess_late"]["bad"] > 0.02
    assert d["bottom_excess_late"]["good"] < -0.02
    assert d["t_early"].abs().lt(3)["noise"] and d["t_early"]["good"] > 5
    assert d["t_late"]["flip"] < -2


def test_duplicate_factors_are_grouped():
    from app.backtest.factor_test import cluster, prepare, redundancy

    p = factor_world(t=500)
    b = prepare(p, outcomes(p, Rule(hold=20), FREE))
    assert cluster(redundancy(b, ["good", "noise", "bad"])) == {"good": "good", "noise": "noise", "bad": "good"}


def test_risk_rule_check():
    from app.backtest.factor_test import test_risk_rules as check

    p = factor_world(t=500)
    o = outcomes(p, Rule(hold=20), FREE)
    good = p.factor("good")
    d = check(p, {"差股票": good < -1.5, "随便": p.factor("noise") > 1}, o, crash=-0.1).set_index("rule")
    assert d["t"]["差股票"] < -3 and d["crash"]["差股票"] > d["base_crash"]["差股票"] * 1.3
    assert abs(d["t"]["随便"]) < 3


def test_neutral_removes_industry_and_size():
    from app.backtest.factor_test import neutral

    g = np.random.default_rng(0)
    ind, size, x = g.integers(0, 5, 500), g.normal(size=500), g.normal(size=500)
    out = neutral(ind * 2.0 + size * 3 + x, ind, size)
    assert np.corrcoef(out, x)[0, 1] > 0.98 and abs(np.corrcoef(out, size)[0, 1]) < 1e-6


def test_registry(tmp_path):
    from app.backtest.registry import register, trials

    f = tmp_path / "t.csv"
    for name in ("a", "a", "b"):
        register("因子", name, "2016~2025", {"hold": 20}, {"t": np.float32(1.5)}, f)
    assert len(pd.read_csv(f)) == 3 and trials("因子", f)["name"].tolist() == ["a", "b"] and trials("回测", f).empty
