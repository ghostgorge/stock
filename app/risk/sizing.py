"""仓位计算：买多少股、最多亏多少。"""

from dataclasses import dataclass

from app.backtest.costs import Costs
from app.backtest.portfolio import lot


@dataclass(frozen=True)
class Limits:
    """风控上限。"""

    risk: float = 0.01  # 单笔最多亏掉总资金的比例
    single: float = 0.20  # 单只股票上限
    group: float = 0.30  # 同一行业上限


@dataclass(frozen=True)
class Size:
    shares: int
    amount: float
    weight: float  # 占总资金
    stop_price: float | None
    max_loss: float | None  # 按止损价卖出时的亏损（含费用），跳空低开可能更多
    reason: str  # 仓位由哪一条限制决定；买不了时写明原因


def size(code: str, price: float, capital: float, stop: float | None, limits: Limits = Limits(),  # noqa: B008
         room: float = 1.0, group_room: float | None = None, slot: float | None = None) -> Size:
    """room：总仓位还剩多少（占总资金）；group_room：该行业还剩多少；slot：策略规定的每只目标仓位。"""
    options = {"单只上限": limits.single, "市场闸门的总仓位上限": room,
               "同行业上限": limits.group if group_room is None else group_room}
    if stop:
        options["单笔最大亏损"] = limits.risk / stop
    if slot:
        options["每只目标仓位"] = slot
    why = min(options, key=options.get)
    weight = max(0.0, options[why])
    c = Costs()
    px = price * (1 + c.slippage)
    n = lot(code, weight * capital / px)
    if n == 0:
        need = lot(code, 200) * px
        return Size(0, 0, 0, None, None, f"{why}为 {weight:.0%}，不够买最低一手（约 {need:,.0f} 元）" if weight > 0 else f"已到{why}")
    amount = n * px
    stop_price = round(price * (1 - stop), 2) if stop else None
    loss = None
    if stop_price:
        out = n * stop_price * (1 - c.slippage)
        loss = amount + c.fee(amount) - (out - c.fee(out, 0.0005))
    return Size(n, amount, amount / capital, stop_price, loss, why)
