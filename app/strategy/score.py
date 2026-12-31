"""多因子打分。回测和每日选股用同一套函数，得分可以逐项拆开看。

每个因子当天在可选股票里排名，去掉行业平均和市值大小的影响，再标准化；
得分 = 各因子标准分 × 权重之和。缺数据的因子记 0 分，既不加也不减。
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from app.backtest.factor_test import FACTORS
from app.backtest.outcomes import Leave

DIMENSIONS = {
    "技术": ("ret5 ret20 ret60 ret120 mom250_20 ind_ret20 ind_ret60 bias20 bias60 bias250 ma_align slope20 slope60 macd_hist "
           "macd_dif adx rsi14 boll_pos boll_width high250 low250 box60 break20 break60 close_pos gap atr14 vol20 vol60 "
           "max_ret20 limit_up20"),
    "量能": "turnover20 vol_ratio vol5_60 up_vol20 pv_corr20 amount20 illiq20",
    "筹码": "winner cost_dist conc90 conc70 trap10 trap30 peak_dist chip_cover holders_chg",
    "估值": "total_mv float_mv ep ep_ded bp sp cfp",
    "业绩": ("roe_ttm roe_ded_ttm gross_margin gross_margin_chg rev_yoy profit_yoy profit_ded_yoy profit_accel sue cash_quality "
           "accruals debt_ratio debt_interest report_age forecast_yoy"),
    "资金": "margin_pct margin_net10 inst_net30",
    "风险": "goodwill_ratio pledge_ratio unlock30",
}
DIMENSION = {f: d for d, names in DIMENSIONS.items() for f in names.split()}
NAMES = list(FACTORS)
assert set(DIMENSION) == set(NAMES)


def standardize(x: np.ndarray, names: list[str], industry: np.ndarray, size: np.ndarray) -> np.ndarray:
    """x：同一天的 [股票, 因子]；industry：行业编号；size：总市值的对数。返回同形状的标准分，缺失为 0。

    市值类因子只去行业影响，行业类因子只去市值影响，否则会把自己去掉。
    """
    x = pd.DataFrame(x)
    n = x.notna().sum().to_numpy()
    r = ((x.rank().to_numpy() - 0.5) / np.maximum(n, 1) - 0.5).astype("float64")
    ok = np.isfinite(r)
    r = np.where(ok, r, 0)
    size = np.where(np.isfinite(size), size, np.nanmedian(size) if np.isfinite(size).any() else 0)[:, None]
    no_size = np.array([k in ("total_mv", "float_mv") for k in names])
    no_group = np.array([k.startswith("ind_") for k in names])
    _, g = np.unique(industry, return_inverse=True)
    g = np.eye(g.max() + 1)[g]  # [股票, 行业]
    s = ok * size

    def center(v):
        whole = v - ok * v.sum(0) / np.maximum(n, 1)
        within = v - ok * (g @ ((g.T @ v) / np.maximum(g.T @ ok, 1)))
        return np.where(no_group, whole, within)

    r, s = center(r), center(s)
    beta = np.where(no_size, 0, (r * s).sum(0) / np.maximum((s * s).sum(0), 1e-12))
    r -= s * beta
    sd = np.sqrt((r * r).sum(0) / np.maximum(n, 1))
    return np.where(ok & (sd > 1e-9), r / np.maximum(sd, 1e-9), 0).astype("float32")


@dataclass(frozen=True)
class Model:
    """一套完整的策略：打分权重和买卖规则。跟踪记录里会写明用的是哪一版。"""

    name: str
    version: str
    weights: dict[str, float]
    hold: int = 60  # 最多持有几个交易日
    exit_pct: float = 0.7  # 得分低于这个分位就卖（0.7 = 跌出前 30%）
    stop: float | None = None  # 价格止损幅度。检验中止损降低收益且不减少回撤，默认不用
    leave: Leave | None = None  # 看持有情况决定的卖出条件
    slots: int = 8  # 满仓时持有几只
    per_industry: int = 2  # 同一行业最多几只
    shortlist: int = 30  # 每天只考虑得分最高的几只
    trained: str = ""  # 训练数据的区间
    status: str = "观察中"

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_model(name: str = "swing") -> Model:
    d = json.loads((Path(__file__).parent / "models" / f"{name}.json").read_text(encoding="utf-8"))
    return Model(**d | {"leave": Leave(**d["leave"]) if d.get("leave") else None})


def score_day(d: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    """d：某一天可选股票的因子表。返回每个因子的得分贡献，外加 score 和 pct（当天超过了多少股票，0–1）。"""
    names = list(weights)
    with np.errstate(invalid="ignore", divide="ignore"):
        size = np.log(d["total_mv"].to_numpy("float64", na_value=np.nan))
    x = d[names].to_numpy("float32", na_value=np.nan)
    z = standardize(x, names, pd.factorize(d["industry"])[0], size)
    out = pd.DataFrame(z * np.array(list(weights.values()), "float32"), d.index, names)
    out["score"] = out.sum(axis=1)
    out["pct"] = out["score"].rank(pct=True)
    return out
