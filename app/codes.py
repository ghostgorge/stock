"""股票代码：全项目统一用 sh600519 / sz000001 / bj920000 这种带市场前缀的写法。"""


def with_market(code: str) -> str:
    """600519 → sh600519。只处理 A 股代码。"""
    c = str(code).strip().zfill(6)
    if c[0] == "6":
        return "sh" + c
    if c[0] in "03":
        return "sz" + c
    if c[:2] in ("92", "83", "87", "43", "88"):
        return "bj" + c
    raise ValueError(f"不是 A 股代码：{code}")


def normalize(text: str) -> str:
    """接受 600519、sh600519、600519.SH 等写法。"""
    t = text.strip().lower()
    if len(t) == 9 and t[6] == ".":
        t = t[7:] + t[:6]
    return t if t[:2] in ("sh", "sz", "bj") else with_market(t)


def is_old_bj(code: str) -> bool:
    """北交所 2025 年换号前的旧代码。源站仍返回旧行情，和新代码 920xxx 重复，必须排除。"""
    return code[:4] in ("bj83", "bj87", "bj43", "bj88")


def board(code: str) -> str:
    if code[:2] == "bj":
        return "北交所"
    if code[2:5] in ("688", "689"):
        return "科创板"
    if code[2:5] in ("300", "301", "302"):
        return "创业板"
    return "主板"


def is_st(name: str) -> bool:
    """简称是否表示风险警示或退市整理。与数据库视图 names 的判断一致。"""
    return "ST" in name.upper() or name.startswith("退") or name.endswith("退")
