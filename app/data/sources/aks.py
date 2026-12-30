"""经 AkShare 取的数据：这些网站有签名或网页解析，用现成实现更稳。"""

import hashlib
import os
import re
from datetime import date

import pandas as pd

from app.data.http import FetchError

HTTP = re.compile(r"^http://(tv\.cctv\.com|data\.10jqka\.com\.cn)")
UNITS = {"万": 1e4, "亿": 1e8}


def _ak():
    os.environ.setdefault("TQDM_DISABLE", "1")
    import akshare
    import requests

    if not getattr(requests.Session.request, "_https", False):
        raw = requests.Session.request

        def request(self, method, url, *a, **kw):
            # AkShare 对这两个网站用明文 http，改为加密连接
            return raw(self, method, HTTP.sub(r"https://\1", url), *a, **kw)

        request._https = True
        requests.Session.request = request
    return akshare


def _call(name: str, **kw) -> pd.DataFrame:
    try:
        return getattr(_ak(), name)(**kw)
    except Exception as e:  # AkShare 会抛出各种异常，统一成“取数失败”
        raise FetchError(f"{name}：{type(e).__name__} {str(e)[:120]}") from e


def number(x) -> float | None:
    """1.13亿 → 113000000；6.62% → 6.62；- → None。"""
    s = str(x).strip().replace(",", "").rstrip("%")
    unit = UNITS.get(s[-1:], 1)
    try:
        return float(s.rstrip("万亿")) * unit
    except ValueError:
        return None


def news_id(prefix: str, *parts) -> str:
    return prefix + hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()[:16]


def cctv(day: date) -> pd.DataFrame:
    """新闻联播文字稿。只存摘要，不存全文。"""
    d = _call("alternative_news_cctv", date=f"{day:%Y%m%d}")
    if d.empty:
        return d
    return pd.DataFrame({
        "id": [news_id("tv", day, t) for t in d["title"]], "source": "新闻联播",
        "time": pd.Timestamp(day) + pd.Timedelta(hours=19), "title": d["title"],
        "summary": d["content"].str[:500], "url": f"https://tv.cctv.com/lm/xwlb/day/{day:%Y%m%d}.shtml", "stocks": "",
    }).drop_duplicates("id")


def cls() -> pd.DataFrame:
    """财联社快讯，每次只有最近 20 条。"""
    d = _call("stock_news_global_cls", symbol="全部")
    t = pd.to_datetime(d["发布日期"].astype(str) + " " + d["发布时间"].astype(str))
    title = d["标题"].where(d["标题"].astype(bool), d["内容"].str[:60])
    return pd.DataFrame({"id": [news_id("cls", *x) for x in zip(t, d["内容"])], "source": "财联社", "time": t,
                         "title": title, "summary": d["内容"].str[:500], "url": "https://www.cls.cn/telegraph",
                         "stocks": ""}).drop_duplicates("id")


def concept_flow() -> pd.DataFrame:
    """同花顺概念当日资金流，单位元。"""
    d = _call("stock_fund_flow_concept_ths")
    return pd.DataFrame({
        "name": d["行业"], "pct": d["行业-涨跌幅"].map(number), "inflow": d["流入资金"].astype(float) * 1e8,
        "outflow": d["流出资金"].astype(float) * 1e8, "net": d["净额"].astype(float) * 1e8, "n": d["公司家数"],
        "leader": d["领涨股"]}).drop_duplicates("name")


def stock_flow() -> pd.DataFrame:
    """同花顺个股当日资金流，单位元。约需 2 分钟。"""
    d = _call("stock_fund_flow_individual_ths")
    return pd.DataFrame({
        "code": d["股票代码"].astype(str).str.zfill(6), "inflow": d["流入资金"].map(number),
        "outflow": d["流出资金"].map(number), "net": d["净额"].map(number)}).drop_duplicates("code")


def limit_pools(day: date) -> pd.DataFrame:
    """涨停、跌停、炸板池（不含 ST）。保存它是为了连板数和封板时间，这些无法由日线算出。"""
    out = []
    for kind, fn, cols in (
        ("涨停", "stock_zt_pool_em", ("封板资金", "首次封板时间", "最后封板时间", "炸板次数", "连板数")),
        ("跌停", "stock_zt_pool_dtgc_em", ("封单资金", None, "最后封板时间", "开板次数", "连续跌停")),
        ("炸板", "stock_zt_pool_zbgc_em", (None, "首次封板时间", None, "炸板次数", None)),
    ):
        d = _call(fn, date=f"{day:%Y%m%d}")
        if d.empty:
            continue
        x = pd.DataFrame({"date": day, "kind": kind, "code": d["代码"].astype(str).str.zfill(6), "name": d["名称"]})
        for name, c in zip(("seal_amount", "first_time", "last_time", "breaks", "streak"), cols):
            x[name] = d[c] if c else None
        x["industry"] = d["所属行业"]
        out.append(x)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()
