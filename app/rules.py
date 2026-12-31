"""A 股交易规则：涨跌幅限制按板块、日期、是否 ST 和上市天数取值。"""

import numpy as np

GEM_REFORM = np.datetime64("2020-08-24")  # 创业板改为 20%，新股前 5 日不限
MAIN_REFORM = np.datetime64("2023-04-10")  # 主板注册制，新股前 5 日不限
ST_REFORM = np.datetime64("2026-07-06")  # 主板 ST 由 5% 改为 10%
NO_LIMIT = np.inf


def limit_pct(board: str, dates: np.ndarray, st: np.ndarray, listed_days: np.ndarray) -> np.ndarray:
    """每一天的涨跌幅限制（小数），不设限的为 inf。listed_days 从 1 起，1 表示上市首日。"""
    dates = dates.astype("datetime64[D]")
    if board == "北交所":
        return np.where(listed_days <= 1, NO_LIMIT, 0.30)
    if board == "科创板":
        return np.where(listed_days <= 5, NO_LIMIT, 0.20)
    if board == "创业板":
        new = dates >= GEM_REFORM
        pct = np.where(new, 0.20, np.where(st, 0.05, 0.10))
        return np.where(new & (listed_days <= 5) | (listed_days <= 1), NO_LIMIT, pct)
    pct = np.where(st & (dates < ST_REFORM), 0.05, 0.10)
    return np.where((dates >= MAIN_REFORM) & (listed_days <= 5) | (listed_days <= 1), NO_LIMIT, pct)


def limit_price(preclose: np.ndarray, pct: np.ndarray, up: bool) -> np.ndarray:
    """涨跌停价，四舍五入到分。不设限的返回 ±inf。"""
    raw = preclose * (1 + pct if up else 1 - pct)
    with np.errstate(invalid="ignore"):
        return np.where(np.isinf(pct), np.inf if up else -np.inf, np.floor(raw * 100 + 0.5 + 1e-6) / 100)
