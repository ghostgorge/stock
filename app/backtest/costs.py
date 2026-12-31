"""交易费用。默认值见 docs/开发计划.md 第 6 节。"""

from dataclasses import dataclass, replace

import numpy as np

STAMP_CUT = np.datetime64("2023-08-28")  # 印花税由 0.1% 降到 0.05%


@dataclass(frozen=True)
class Costs:
    commission: float = 0.00025  # 佣金，买卖都收
    min_commission: float = 5.0  # 每笔最低佣金（元），只在组合回测里计算
    transfer: float = 0.00001  # 过户费，买卖都收
    slippage: float = 0.001  # 滑点，买贵卖便宜
    stamp: float | None = None  # 印花税，只在卖出时收。None 表示按历史税率

    def stamp_rate(self, dates: np.ndarray) -> np.ndarray:
        dates = np.asarray(dates, "datetime64[D]")
        if self.stamp is not None:
            return np.full(dates.shape, self.stamp)
        return np.where(dates < STAMP_CUT, 0.001, 0.0005)

    def fee(self, amount: float, stamp: float = 0.0) -> float:
        """一笔成交的费用（元），不含滑点。"""
        return max(amount * self.commission, self.min_commission) + amount * (self.transfer + stamp)

    def double_slippage(self) -> "Costs":
        return replace(self, slippage=self.slippage * 2)


FREE = Costs(commission=0, min_commission=0, transfer=0, slippage=0, stamp=0)
