"""东方财富数据中心：财务指标、每日估值；7×24 快讯。"""

import time
from datetime import date, datetime

import pandas as pd

from app.codes import with_market
from app.data.http import FetchError, Http

F10 = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
WEB = "https://datacenter-web.eastmoney.com/api/data/v1/get"
NEWS = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"

# 源站字段 → 本地字段（金额单位元，比率单位 %）
FINANCE = {
    "EPSJB": "eps", "EPSKCJB": "eps_deducted", "BPS": "bps", "MGJYXJJE": "ocf_per_share",
    "TOTALOPERATEREVE": "revenue", "MLR": "gross_profit", "PARENTNETPROFIT": "net_profit",
    "KCFJCXSYJLR": "net_profit_deducted", "TOTALOPERATEREVETZ": "revenue_yoy",
    "PARENTNETPROFITTZ": "net_profit_yoy", "KCFJCXSYJLRTZ": "net_profit_deducted_yoy",
    "DJD_TOI_YOY": "q_revenue_yoy", "DJD_DPNP_YOY": "q_net_profit_yoy",
    "DJD_DEDUCTDPNP_YOY": "q_net_profit_deducted_yoy", "DJD_TOI_QOQ": "q_revenue_qoq",
    "DJD_DPNP_QOQ": "q_net_profit_qoq", "ROEJQ": "roe", "ROEKCJQ": "roe_deducted", "ROIC": "roic",
    "ZZCJLL": "roa", "XSMLL": "gross_margin", "XSJLL": "net_margin", "JYXJLYYSR": "ocf_to_revenue",
    "LD": "current_ratio", "SD": "quick_ratio", "XJLLB": "cash_ratio", "ZCFZL": "debt_ratio",
    "ZZCZZTS": "asset_days", "CHZZTS": "inventory_days", "YSZKZZTS": "receivable_days",
    "TOTAL_ASSETS_PK": "total_assets", "LIABILITY": "total_liabilities", "TOTAL_EQUITY_PK": "total_equity",
    "NETCASH_OPERATE_PK": "ocf", "NETCASH_INVEST_PK": "icf", "NETCASH_FINANCE_PK": "fcf",
}
VALUATION = {
    "CLOSE_PRICE": "close", "TOTAL_MARKET_CAP": "total_mv", "NOTLIMITED_MARKETCAP_A": "float_mv",
    "TOTAL_SHARES": "total_shares", "FREE_SHARES_A": "float_shares", "PE_TTM": "pe_ttm", "PE_LAR": "pe_static",
    "PB_MRQ": "pb", "PS_TTM": "ps_ttm", "PCF_OCF_TTM": "pcf_ttm",
}


def _a_share(code: str) -> str | None:
    try:
        return with_market(code)
    except ValueError:
        return None  # B 股等


class EastMoney:
    def __init__(self, http: Http):
        self.http = http

    def _all(self, url: str, **params) -> pd.DataFrame:
        """取全部分页，并核对行数等于源站总数。"""
        rows, page = [], 1
        while True:
            j = self.http.json("GET", url, timeout=40, params={"pageNumber": page, "pageSize": 5000, **params})
            res = j.get("result")
            if not res:
                if page == 1 and j.get("code") == 9201:  # 源站明确回答“数据为空”
                    return pd.DataFrame()
                raise FetchError(f"东方财富 {params['reportName']}：{j.get('message')}")
            rows += res["data"] or []
            if page >= res["pages"]:
                break
            page += 1
        if len(rows) != res["count"]:
            raise FetchError(f"东方财富 {params['reportName']}：应有 {res['count']} 行，实际 {len(rows)} 行")
        return pd.DataFrame(rows)

    def finance(self, period: date) -> pd.DataFrame:
        """某个报告期全部 A 股的主要财务指标。"""
        keys = ["SECURITY_CODE", "ORG_TYPE", "REPORT_DATE", "NOTICE_DATE", "UPDATE_DATE"]
        d = self._all(F10, reportName="RPT_F10_FINANCE_MAINFINADATA", columns=",".join(keys + list(FINANCE)),
                      filter=f"(REPORT_DATE='{period}')(SECURITY_TYPE_CODE=\"058001001\")",
                      sortColumns="SECUCODE", sortTypes=1, source="HSF10", client="PC")
        if d.empty:
            return d
        d["code"] = d["SECURITY_CODE"].map(_a_share)
        d = d.dropna(subset=["code"]).rename(columns={"ORG_TYPE": "org_type", **FINANCE})
        for c in ("REPORT_DATE", "NOTICE_DATE", "UPDATE_DATE"):
            d[c.lower()] = pd.to_datetime(d[c]).dt.date
        fields = list(FINANCE.values())
        d[fields] = d[fields].apply(pd.to_numeric, errors="coerce")
        cols = ["code", "report_date", "notice_date", "update_date", "org_type", *fields]
        return d[cols].drop_duplicates("code", keep="last").reset_index(drop=True)

    def valuation(self, day: date) -> pd.DataFrame:
        """某日全部 A 股的收盘价、市值、股本、估值和所属行业。"""
        d = self._all(WEB, reportName="RPT_VALUEANALYSIS_DET", filter=f"(TRADE_DATE='{day}')",
                      columns=",".join(["SECURITY_CODE", "BOARD_NAME", *VALUATION]),
                      sortColumns="SECURITY_CODE", sortTypes=1, source="WEB", client="WEB")
        if d.empty:
            return d
        d["code"] = d["SECURITY_CODE"].map(_a_share)
        d = d.dropna(subset=["code"]).rename(columns={"BOARD_NAME": "industry", **VALUATION})
        d["date"] = day
        return d[["code", "date", "industry", *VALUATION.values()]].drop_duplicates("code").reset_index(drop=True)

    def fast_news(self, since: datetime, max_pages: int = 100) -> tuple[pd.DataFrame, bool]:
        """从现在往回翻页到 since。返回（快讯，是否翻到了 since）。"""
        rows, end = [], ""
        for _ in range(max_pages):
            j = self.http.json("GET", NEWS, params={
                "client": "web", "biz": "web_724", "fastColumn": "102", "sortEnd": end, "pageSize": 200,
                "req_trace": int(time.time() * 1000)})
            data = j.get("data") or {}
            page = data.get("fastNewsList") or []
            rows += page
            if not page or pd.Timestamp(page[-1]["showTime"]) <= since:
                break
            if data.get("sortEnd") in (None, "", end):
                break
            end = data["sortEnd"]
        if not rows:
            raise FetchError("东方财富快讯为空")
        d = pd.DataFrame(rows).drop_duplicates("code")
        t = pd.to_datetime(d["showTime"])
        out = pd.DataFrame({
            "id": "em" + d["code"].astype(str), "source": "东方财富", "time": t, "title": d["title"],
            "summary": d["summary"], "url": "https://finance.eastmoney.com/a/" + d["code"].astype(str) + ".html",
            "stocks": d["stockList"].map(lambda x: ",".join(x or [])),
        })
        return out[t >= since].reset_index(drop=True), bool(t.min() <= since)
