"""基本面因子。只用当时已公告的数字：每条记录从公告日起生效，之前的日期看不到它。"""

import numpy as np
import pandas as pd

YTD = ["revenue", "net_profit", "net_profit_deducted", "ocf"]


def finance_events(fin: pd.DataFrame) -> pd.DataFrame:
    """财务报表 → “从 date 起，市场知道的最新财务状况”。

    fin 来自 finance_pit 并左连 balance：code, report_date, effective_date, YTD 各列、bps、parent_equity 等。
    同一报告期的修订各占一行；计算某行的滚动 12 个月数据时，只用当时已生效的旧报告。
    """
    d = fin.dropna(subset=["effective_date"]).sort_values(["code", "effective_date", "report_date"], kind="stable")
    d = d.reset_index(drop=True)
    q = pd.to_datetime(d["report_date"])
    d["_q"] = q.dt.year * 4 + q.dt.quarter - 1
    # 迟到的旧报告不能覆盖已知的新报告
    d["_newest"] = d["_q"] >= d.groupby("code")["_q"].cummax()

    old = d[["code", "_q", "effective_date", "gross_margin", *YTD]]
    base = d[["code", "_q", "effective_date"]].assign(_i=np.arange(len(d)))

    def known(back) -> pd.DataFrame:
        """每行往前 back 个季度的那份报告，取当时已生效的最新版本。"""
        left = base.assign(_q=base["_q"] - back).sort_values("effective_date", kind="stable")
        m = pd.merge_asof(left, old.sort_values("effective_date", kind="stable"), on="effective_date", by=["code", "_q"])
        return m.sort_values("_i").reset_index(drop=True)

    quarter = d["_q"] % 4  # 0 = 一季报
    last_year = known(4)
    annual = known(quarter + 1)
    prev = known(1)
    is_annual, is_q1 = (quarter == 3).to_numpy(), (quarter == 0).to_numpy()
    out = pd.DataFrame({"code": d["code"], "date": pd.to_datetime(d["effective_date"]),
                        "report_date": pd.to_datetime(d["report_date"]), "_newest": d["_newest"], "_q": d["_q"]})
    for c in YTD:
        out[f"{c}_ttm"] = np.where(is_annual, d[c], d[c] + annual[c] - last_year[c])
        out[f"_{c}_q"] = np.where(is_q1, d[c], d[c] - prev[c])
    equity = d["parent_equity"].where(d["parent_equity"].notna(), d["total_equity"])
    positive = equity.where(equity > 0)
    assets = d["total_assets"].where(d["total_assets"] > 0)
    out["bps"], out["parent_equity"] = d["bps"], equity
    out["roe_ttm"] = out["net_profit_ttm"] / positive
    out["roe_ded_ttm"] = out["net_profit_deducted_ttm"] / positive
    out["gross_margin"] = d["gross_margin"] / 100
    out["gross_margin_chg"] = (d["gross_margin"] - last_year["gross_margin"]) / 100
    for a, b in (("rev_yoy", "q_revenue_yoy"), ("profit_yoy", "q_net_profit_yoy"),
                 ("profit_ded_yoy", "q_net_profit_deducted_yoy"), ("debt_ratio", "debt_ratio")):
        out[a] = d[b] / 100
    out["cash_quality"] = (out["ocf_ttm"] / out["net_profit_ttm"]).where(out["net_profit_ttm"] > 0).clip(-5, 5)
    out["accruals"] = (out["net_profit_ttm"] - out["ocf_ttm"]) / assets
    has = d["parent_equity"].notna()  # 有资产负债明细时，空白的商誉和借款才表示 0
    out["goodwill_ratio"] = d["goodwill"].fillna(0).where(has) / positive
    debt = d[["short_loan", "long_loan", "bond", "due_1y"]]
    out["debt_interest"] = debt.fillna(0).sum(axis=1).where(has & (d["org_type"] == "通用")) / assets
    out["equity_negative"] = np.where(equity.isna(), np.nan, equity < 0)
    out["annual_loss"] = np.where(is_annual, d["net_profit"], annual["net_profit"])
    out["annual_loss"] = np.where(out["annual_loss"].isna(), np.nan, out["annual_loss"] < 0)

    # 审计意见只在年报里有，沿用到下一份年报
    opinion = d["opinion"].where(is_annual & d["opinion"].notna())
    bad = opinion.map(lambda x: np.nan if pd.isna(x) else float(x != "标准无保留意见"))
    out["bad_opinion"] = bad.groupby(d["code"]).ffill()

    out = out[out["_newest"]]
    # 盈利惊喜：单季净利同比增量 ÷ 过去 8 个季度同比增量的标准差
    first = out.drop_duplicates(["code", "_q"]).copy()
    g = first.groupby("code")
    gain = first["_net_profit_q"] - g["_net_profit_q"].shift(4)
    gain = gain.where(first["_q"] - g["_q"].shift(4) == 4)
    spread = gain.groupby(first["code"]).transform(lambda x: x.shift(1).rolling(8, min_periods=4).std())
    first["sue"] = (gain / spread.where(spread > 0)).clip(-10, 10)
    first["profit_accel"] = first["profit_ded_yoy"] - g["profit_ded_yoy"].shift(1)
    out = out.merge(first[["code", "_q", "sue", "profit_accel"]], on=["code", "_q"], how="left")
    out = out[[c for c in out if not c.startswith("_")]]
    # 同一天公告多份报告（年报和一季报常同日），取最新一期
    return out.drop_duplicates(["code", "date"], keep="last").reset_index(drop=True)


FORECAST_BAD = {"首亏", "续亏", "增亏", "预减", "略减"}


def forecast_events(f: pd.DataFrame) -> pd.DataFrame:
    """业绩预告：从公告日起生效，正式报告出来后由使用方按 forecast_report 判断是否过期。"""
    if f.empty:
        return pd.DataFrame(columns=["code", "date", "forecast_report", "forecast_yoy", "forecast_loss", "forecast_bad"])
    f = f.dropna(subset=["notice_date"]).sort_values(["code", "notice_date", "report_date"], kind="stable")
    high = f["profit_high"].where(f["profit_high"].notna(), f["profit_low"])
    return pd.DataFrame({
        "code": f["code"], "date": pd.to_datetime(f["notice_date"]),
        "forecast_report": pd.to_datetime(f["report_date"]),
        "forecast_yoy": (f[["yoy_low", "yoy_high"]].mean(axis=1) / 100).clip(-10, 10),
        "forecast_loss": np.where(high.notna(), high < 0, f["kind"].isin(["首亏", "续亏", "增亏"])).astype(float),
        "forecast_bad": f["kind"].isin(FORECAST_BAD).astype(float),
    }).drop_duplicates(["code", "date"], keep="last").reset_index(drop=True)
