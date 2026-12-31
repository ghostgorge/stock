"""排雷：把容易造成大幅亏损或退市的情形标出来。每条都给出能看懂的原因。"""

import re

import numpy as np
import pandas as pd

# 只认公司或其实际控制人、高管首次“被立案、将被处罚”；进展、结案、诉讼立案、子公司和非本公司事项不算
_NOT_OWN = re.compile(r"非本公司|非公司|子公司|参股|法律意见|专项说明|审计机构|会计师|保荐|律师|核查意见")
_PENALTY = re.compile(r"(?:行政处罚|市场禁入).{0,8}事先告知书")
_PROBE = re.compile(r"立案告知书|立案调查(?:通知|的公告|的提示性公告|的风险)|被.{0,20}立案")
_PROBE_NOT = re.compile(r"进展|结案|结果|不予|撤销|解除|终结|回复|诉讼|仲裁|法院|意见|说明|整改|致歉")
_DELIST = re.compile(r"终止上市|终止.{0,6}股票.{0,12}上市|终止.{0,2}上市的?事先告知书")
_DELIST_YES = re.compile(r"事先告知书|决定|可能|风险|整理期|摘牌|工作函")
_DELIST_NOT = re.compile(r"不存在|撤销|权证|优先股|主动终止|B股|不会|消除|吸收合并|换股|制度|预案|基金|GDR|H股|分拆|子公司")
_BOND = re.compile(r"债|转股")


def classify(title: str) -> str | None:
    """风险公告按标题归类：立案处罚、终止上市，其余返回 None。"""
    own = not _NOT_OWN.search(title)
    if own and (_PENALTY.search(title) or _PROBE.search(title) and not _PROBE_NOT.search(title)):
        return "立案处罚"
    if _DELIST.search(title) and _DELIST_YES.search(title) and not _DELIST_NOT.search(title) \
            and ("股票" in title or not _BOND.search(title)):  # 只是债券到期摘牌的不算
        return "终止上市"
    return None


# 名称 → (判断, 是否一票否决)。阈值依据见 docs/因子说明.md
def flags(d: pd.DataFrame) -> pd.DataFrame:
    """d 为因子表。返回同行数的布尔表，列名就是给用户看的原因。"""
    main = d["board"] == "主板"
    small = np.where(main, 5e8, 3e8)  # 交易类退市线：主板 5 亿，创业板和科创板 3 亿
    out = {
        "ST 或退市整理": d["st"].astype(bool),
        "股价低于 1.5 元，有面值退市风险": d["close"] < 1.5,
        "总市值接近退市线": d["total_mv"] < small * 1.5,
        "净资产为负": d["equity_negative"] == 1,
        "审计意见非标准": d["bad_opinion"] == 1,
        "一年内被立案或收到处罚告知书": d["probe_events"] > 0,
        "近期有终止上市风险公告": d["delist_events"] > 0,
        "预告亏损": d["forecast_loss"] == 1,
        "上一年度亏损": d["annual_loss"] == 1,
        "股权质押超过 50%": d["pledge_ratio"] >= 0.5,
        "商誉超过净资产一半": d["goodwill_ratio"] > 0.5,
        "30 天内解禁超过流通股 5%": d["unlock30"] >= 0.05,
        "流动性差（日均成交不足 3000 万）": d["amount20"] < 3e7,
        "上市不足 250 个交易日": d["ret250"].isna(),
    }
    return pd.DataFrame(out, index=d.index).fillna(False).astype(bool)


VETO = ("ST 或退市整理", "股价低于 1.5 元，有面值退市风险", "总市值接近退市线", "净资产为负", "审计意见非标准",
        "一年内被立案或收到处罚告知书", "近期有终止上市风险公告")
