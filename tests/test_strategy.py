"""选股测试：打分可追溯且与历史回测一致、不看未来、闸门、仓位、账本不可改、结果回填。"""

import sqlite3

import numpy as np
import pandas as pd
import pytest

from app.backtest.outcomes import Rule, outcomes
from app.backtest.panel import from_frame, load_panel
from app.risk.sizing import Limits, size
from app.strategy import pick, train
from app.strategy.gate import gate
from app.strategy.score import NAMES, Model, load_model, score_day, standardize
from app.strategy.view import day_text, explain_text
from app.tracking.ledger import Ledger
from app.tracking.review import backfill, summary


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """假的因子库：260 只股票、2023 年 10 月起 160 个交易日。bp 真的能预示涨跌。"""
    import duckdb

    path = tmp_path_factory.mktemp("factors")
    g = np.random.default_rng(0)
    days, n = pd.bdate_range("2023-10-02", periods=160), 260
    codes = [f"sh60{i:04d}" for i in range(n)]
    good = g.normal(size=n)
    r = 0.002 * good + g.normal(0, 0.015, (160, n))
    c = np.round(20 * np.exp(np.cumsum(r, 0)), 2)
    pre = np.vstack([np.full(n, 20.0), c[:-1]])
    o = np.round(pre * (1 + g.normal(0, 0.002, (160, n))), 2)
    d = pd.DataFrame({"code": np.tile(codes, 160), "date": days.repeat(n), "open": o.ravel(), "close": c.ravel(),
                      "high": np.maximum(o, c).ravel(), "low": np.minimum(o, c).ravel(), "preclose": pre.ravel(), "hfq": 1.0,
                      "st": False, "board": "主板", "industry": np.tile([f"行业{i % 12}" for i in range(n)], 160)})
    extra = {k: g.normal(size=len(d)) for k in NAMES}
    extra |= {"total_mv": np.tile(np.exp(g.normal(size=n)) * 2e10, 160), "bp": np.tile(good, 160), "amount20": np.full(len(d), 1e8),
              "unlock30": np.zeros(len(d)), "goodwill_ratio": np.zeros(len(d)), "pledge_ratio": np.zeros(len(d)),
              "ret250": np.zeros(len(d)), "limit_up": np.zeros(len(d))}
    extra |= {k: np.zeros(len(d)) for k in ("equity_negative", "bad_opinion", "probe_events", "delist_events", "forecast_loss",
                                            "annual_loss")}
    d = d.assign(**extra)
    d.loc[d["code"] == codes[0], "st"] = True
    d.loc[(d["code"] == codes[1]), "bp"] = np.nan
    idx = pd.DataFrame({"date": days, "hs300": np.linspace(3000, 4000, 160), "zz500": np.linspace(5000, 6000, 160)})
    with duckdb.connect() as con:
        for m, x in d.groupby(d["date"].dt.strftime("%Y-%m")):
            con.register("x", x)
            con.execute(f"COPY (SELECT * REPLACE (date::DATE AS date) FROM x) TO '{(path / f'{m}.parquet').as_posix()}' (FORMAT parquet)")
        con.register("idx", idx)
        con.execute(f"COPY (SELECT * FROM idx) TO '{(path / 'market.parquet').as_posix()}' (FORMAT parquet)")
    return path


MODEL = Model("波段", "t", {"bp": 0.6, "ret20": -0.3, "total_mv": -0.1})


# ---- 打分 ----
def test_standardize_removes_industry_and_size():
    g = np.random.default_rng(0)
    ind, sz, x = g.integers(0, 6, 600), g.normal(size=600), g.normal(size=600)
    z = standardize(np.column_stack([ind * 3 + sz * 2 + x, x, np.full(600, 1.0)]), ["bp", "total_mv", "ep"], ind, sz)
    assert abs(np.corrcoef(z[:, 0], sz)[0, 1]) < 1e-3 and all(abs(z[ind == k].mean(0)[0]) < 0.05 for k in range(6))
    assert np.std(z[:, 0]) == pytest.approx(1, abs=1e-3) and (z[:, 2] == 0).all()  # 全都一样的因子不起作用


def test_missing_factor_counts_as_zero(world):
    r = pick.run_day(MODEL, path=world)
    assert r.table.loc["sh600001", "bp"] == 0 and np.isfinite(r.table["score"]).all()


def test_score_is_traceable_and_repeatable(world):
    a, b = pick.run_day(MODEL, path=world), pick.run_day(MODEL, path=world)
    pd.testing.assert_frame_equal(a.table, b.table)
    x = a.table.iloc[0]
    assert sum(pick.dimensions(x).values()) == pytest.approx(x["score"], abs=1e-5)
    d = pick.explain(a, a.table.index[0])
    assert d["得分"].sum() == pytest.approx(x["score"], abs=1e-5) and set(d["维度"]) == {"估值", "技术"}
    assert "sh600000" not in a.table.index and a.excluded["sh600000"] == "ST 或退市整理"
    with pytest.raises(RuntimeError, match="ST 或退市整理"):
        pick.explain(a, "sh600000")


def test_history_and_daily_scores_are_identical(world, monkeypatch):
    """回测里的得分必须和每日选股算出来的一样。"""
    p = load_panel(pd.Timestamp("2023-10-02").date(), path=world, unseal=True, end=pd.Timestamp("2024-12-31").date())
    t = train.table(p, workers=1, say=lambda _: None)
    w = np.array([MODEL.weights.get(n, 0) for n in NAMES], "float32")
    s = t.scores(w, [100], p.shape)[100]
    r = pick.run_day(MODEL, pd.Timestamp(p.days[100]).date(), world)
    live = r.table["score"].reindex(p.codes).to_numpy()
    np.testing.assert_allclose(s, live, atol=2e-3)  # 历史标准分用半精度保存


def test_training_never_sees_the_test_period(world):
    p = load_panel(pd.Timestamp("2023-10-02").date(), path=world, unseal=True, end=pd.Timestamp("2024-12-31").date())
    t = train.table(p, workers=1, say=lambda _: None)
    ret = outcomes(p, Rule(20)).ret
    monkey = ret.copy()
    cutoff = p.days[120]
    a, period = train.train(t, ret, p.days, cutoff)
    monkey[120 - 21:] = 9  # 截止日之后才知道的结果全部改掉
    b, _ = train.train(t, monkey, p.days, cutoff)
    assert a == b and train.train(t, monkey, p.days, p.days[150])[0] != a and np.datetime64(period.split("~")[1]) < p.days[99]
    assert max(a, key=lambda k: abs(a[k])) == "bp" and a["bp"] > 0


# ---- 闸门 ----
def test_gate():
    n = 400
    up = pd.DataFrame({"date": pd.bdate_range("2022-01-03", periods=n), "hs300": np.linspace(3000, 5000, n), "zz500": np.linspace(3000, 5000, n)})
    assert gate(up).iloc[-1][["level", "exposure"]].tolist() == ["强", 1.0]
    down = up.assign(hs300=up["hs300"][::-1].to_numpy(), zz500=up["zz500"][::-1].to_numpy())
    assert gate(down).iloc[-1][["level", "exposure"]].tolist() == ["极弱", 0.0]
    wild = up["hs300"] * np.where(np.arange(n) % 2, 1.0, 1.04)
    assert 0 < gate(up.assign(hs300=wild, zz500=wild)).iloc[-2]["exposure"] < 0.5
    pd.testing.assert_frame_equal(gate(up.assign(hs300=wild))[:300], gate(up.assign(hs300=wild)[:300]))  # 不看未来
    with pytest.raises(RuntimeError, match="中证500"):
        gate(up.drop(columns="zz500"))


# ---- 仓位 ----
def test_size():
    a = size("sh600000", 10, 100_000, None, slot=0.125)
    assert (a.shares, a.reason) == (1200, "每只目标仓位") and a.stop_price is None
    b = size("sh600000", 10, 100_000, 0.08, slot=0.2)
    assert b.reason == "单笔最大亏损" and b.weight <= 0.125 and b.max_loss < 1100 and b.stop_price == 9.2
    assert size("sh600000", 10, 100_000, None, room=0.05, slot=0.125).shares == 400
    assert size("sh600519", 1500, 100_000, None, slot=0.125).shares == 0
    assert "不够买最低一手" in size("sh600519", 1500, 100_000, None, slot=0.125).reason
    assert size("sh688001", 50, 100_000, None, slot=0.125).shares == 249
    assert size("sh600000", 10, 100_000, None, Limits(single=0.05)).weight <= 0.05


def test_advice_respects_limits(world):
    r = pick.run_day(MODEL, path=world)
    buy, watch = pick.advise(r, MODEL, 100_000)
    assert r.exposure == 1 and 0 < len(buy) <= MODEL.slots
    assert pd.Series([r.facts.loc[a.code, "industry"] for a in buy]).value_counts().max() <= MODEL.per_industry
    assert sum(a.size.amount for a in buy) <= 100_000 and len(buy) + len(watch) == MODEL.shortlist
    held = tuple(a.code for a in buy[:6])
    assert len(pick.advise(r, MODEL, 100_000, held)[0]) == MODEL.slots - 6
    r.exposure = 0
    none, all_ = pick.advise(r, MODEL, 100_000)
    assert none == [] and {a.note for a in all_} == {"市场闸门关闭，不开新仓"}


def test_holding_advice(world):
    r = pick.run_day(MODEL, path=world)
    assert pick.check_holding(r, MODEL, "sh600000").startswith("卖出：ST")
    assert pick.check_holding(r, MODEL, r.table.index[0]).startswith("继续持有")
    assert pick.check_holding(r, MODEL, r.table.index[-1]).startswith("卖出：得分")
    assert "没有行情" in pick.check_holding(r, MODEL, "sh999999")


def test_text(world):
    r = pick.run_day(MODEL, path=world)
    buy, watch = pick.advise(r, MODEL, 100_000)
    text = day_text(r, MODEL, buy, watch, {buy[0].code: "测试股份"}, 100_000, {"sh600000": "卖出"})
    assert "测试股份" in text and "总仓位上限 100%" in text and "尚未达到全部合格线" in text
    code = buy[0].code
    assert "超过" in explain_text(r, MODEL, code, "测试股份", pick.explain(r, code))


# ---- 账本 ----
def test_ledger_cannot_be_changed(tmp_path):
    f = tmp_path / "ledger.sqlite"
    row = {"code": "sh600000", "rank": 1, "score": 1.5, "close": 10.0, "hold": 60, "stop": None, "detail": {"估值": 1}}
    with Ledger(f) as b:
        day = pd.Timestamp("2026-01-05").date()
        assert b.record(day, "波段", "1", "强", 1, 100, [row, {**row, "code": "sh600001", "rank": 2}])
        assert not b.record(day, "波段", "1", "强", 1, 100, [{**row, "code": "sh600002"}])  # 同一天不能重写
        assert b.record(pd.Timestamp("2026-01-06").date(), "波段", "1", "极弱", 0, 0, [])  # 空清单也留记录
        assert len(b.picks()) == 2 and b.verify() is None
        for sql in ("UPDATE picks SET score = 9", "DELETE FROM picks", "DELETE FROM runs"):
            with pytest.raises(sqlite3.IntegrityError, match="不能修改或删除"):
                b.con.execute(sql)
        b.con.rollback()
    con = sqlite3.connect(f)
    con.execute("DROP TRIGGER picks_update")
    con.execute("UPDATE picks SET code = 'sz000001' WHERE id = 2")
    con.commit()
    con.close()
    with Ledger(f) as b:
        assert b.verify() == 2


def test_backfill(world, tmp_path):
    days = pd.bdate_range("2023-10-02", periods=160)
    with Ledger(tmp_path / "l.sqlite") as b:
        for i in (90, 145, 159):
            r = pick.run_day(MODEL, days[i].date(), world)
            buy, _ = pick.advise(r, MODEL, 100_000)
            b.record(r.day, MODEL.name, MODEL.version, r.level, r.exposure, len(r.table), pick.ledger_rows(r, MODEL, buy))
        assert backfill(b, MODEL, world) > 0
        x = b.results().merge(b.picks()[["id", "day", "code"]], left_on="pick", right_on="id")
        assert set(x["day_y"].dt.date) == {days[90].date(), days[145].date()}  # 最后一天选的还没有结果
        one = x[(x["day_y"] == days[90]) & (x["horizon"] == 10)].iloc[0]
        p = load_panel(days[0].date(), days[-1].date(), unseal=True, path=world)
        assert one["ret"] == pytest.approx(outcomes(p, Rule(10)).ret[90, list(p.codes).index(one["code"])], abs=1e-6)
        assert one["day_x"] == str(days[101].date())
        assert not ((x["day_y"] == days[145]) & (x["horizon"] == 20)).any()  # 还没到期的不填
        assert backfill(b, MODEL, world) == 0  # 重复运行不变
        s = summary(b)
        assert set(s["卖出方式"]) >= {"持有 5 日", "持有 10 日", "持有 20 日"}


def test_settled_outcomes_only_report_finished_trades():
    d = pd.DataFrame({"code": "sh600000", "date": pd.bdate_range("2024-01-01", periods=10), "open": 10.0, "high": 10.0, "low": 10.0,
                      "close": 10.0, "preclose": 10.0, "hfq": 1.0, "st": False, "board": "主板"})
    p = from_frame(d)
    sig = np.zeros(p.shape, bool)
    sig[7] = True
    o = outcomes(p, Rule(8), exit_signal=sig, settled=True)
    assert np.isfinite(o.ret[:7, 0]).all() and np.isnan(o.ret[7:, 0]).all() and o.held[0, 0] == 7
    assert np.isnan(outcomes(p, Rule(8), exit_signal=sig).ret[2:, 0]).all()


def test_released_model_is_complete():
    m = load_model()
    assert set(m.weights) == set(NAMES) and sum(abs(v) for v in m.weights.values()) == pytest.approx(1, abs=0.01)
    assert m.trained.split("~")[1] < "2026-01-01" and m.status in ("观察中", "已验证")


def test_score_day_percentile():
    g = np.random.default_rng(0)
    d = pd.DataFrame({"bp": g.normal(size=300), "ret20": g.normal(size=300), "total_mv": np.exp(g.normal(size=300)), "industry": "一"})
    s = score_day(d, MODEL.weights)
    assert s["pct"].max() == 1 and s["score"].idxmax() == s["pct"].idxmax()
