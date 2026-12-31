"""东方财富数据中心：财务指标、每日估值；7×24 快讯。"""

import time
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Table:
    """数据中心的一张表。key 是按日期筛选的字段；columns 为 源站字段 → 本地字段，日期字段写在 dates 里。"""

    report: str
    key: str
    columns: dict[str, str]
    dates: tuple[str, ...]
    url: str = WEB
    extra: str = ""
    code: str = "SECURITY_CODE"


TABLES = {
    # 商誉、有息负债、审计意见
    "balance": Table("RPT_F10_FINANCE_GBALANCE", "REPORT_DATE", {
        "REPORT_DATE": "report_date", "NOTICE_DATE": "notice_date", "GOODWILL": "goodwill",
        "MONETARYFUNDS": "cash", "SHORT_LOAN": "short_loan", "LONG_LOAN": "long_loan",
        "BOND_PAYABLE": "bond", "NONCURRENT_LIAB_1YEAR": "due_1y", "ACCOUNTS_RECE": "receivable",
        "INVENTORY": "inventory", "TOTAL_PARENT_EQUITY": "parent_equity", "OPINION_TYPE": "opinion",
    }, ("report_date", "notice_date"), F10, '(SECURITY_TYPE_CODE="058001001")'),
    # 业绩预告（归母净利润）
    "forecast": Table("RPT_PUBLIC_OP_NEWPREDICT", "REPORT_DATE", {
        "REPORT_DATE": "report_date", "NOTICE_DATE": "notice_date", "PREDICT_TYPE": "kind",
        "PREDICT_AMT_LOWER": "profit_low", "PREDICT_AMT_UPPER": "profit_high",
        "ADD_AMP_LOWER": "yoy_low", "ADD_AMP_UPPER": "yoy_high",
    }, ("report_date", "notice_date"), extra='(PREDICT_FINANCE_CODE="004")'),
    "holders": Table("RPT_HOLDERNUM_DET", "END_DATE", {
        "END_DATE": "end_date", "HOLD_NOTICE_DATE": "notice_date", "HOLDER_NUM": "holders",
        "HOLDER_NUM_RATIO": "change_pct"}, ("end_date", "notice_date")),
    # 解禁：shares 单位万股，ratio 为占解禁前流通股的比例
    "unlock": Table("RPT_LIFT_STAGE", "FREE_DATE", {
        "FREE_DATE": "date", "FREE_SHARES_TYPE": "kind", "CURRENT_FREE_SHARES": "shares",
        "FREE_RATIO": "ratio", "TOTAL_RATIO": "total_ratio"}, ("date",)),
    "pledge": Table("RPT_CSDC_LIST", "TRADE_DATE", {"TRADE_DATE": "date", "PLEDGE_RATIO": "ratio"}, ("date",)),
    # 两融：balance 融资余额，balance_pct 占流通市值 %，net5/net10 近 5/10 日融资净买入
    "margin": Table("RPTA_WEB_RZRQ_GGMX", "DATE", {
        "DATE": "date", "RZYE": "balance", "RZYEZB": "balance_pct", "RZJME5D": "net5", "RZJME10D": "net10",
        "RQYE": "short_balance"}, ("date",), code="SCODE"),
    # 龙虎榜机构席位
    "institution": Table("RPT_ORGANIZATION_TRADE_DETAILS", "TRADE_DATE", {
        "TRADE_DATE": "date", "NET_BUY_AMT": "net", "RATIO": "net_pct", "EXPLANATION": "reason"}, ("date",)),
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

    def table(self, name: str, start: date, end: date) -> pd.DataFrame:
        """取一张表在 start 到 end（含）之间的全部 A 股记录。"""
        t = TABLES[name]
        f10 = t.url == F10
        d = self._all(t.url, reportName=t.report, columns=",".join([t.code, *t.columns]),
                      filter=f"({t.key}>='{start}')({t.key}<='{end}'){t.extra}", sortColumns=f"{t.key},{t.code}",
                      sortTypes="1,1", source="HSF10" if f10 else "WEB", client="PC" if f10 else "WEB")
        if d.empty:
            return d
        d["code"] = d[t.code].map(_a_share)
        d = d.dropna(subset=["code"]).rename(columns=t.columns)
        text = {"kind", "opinion", "reason"}
        for c in t.columns.values():
            if c in t.dates:
                d[c] = pd.to_datetime(d[c]).dt.date
            elif c not in text:
                d[c] = pd.to_numeric(d[c], errors="coerce")
        return d[["code", *t.columns.values()]].drop_duplicates().reset_index(drop=True)

    def bond_yield(self, since: date) -> pd.DataFrame:
        """中国 10 年期国债收益率（%）。"""
        d = self._all(WEB, reportName="RPTA_WEB_TREASURYYIELD", columns="SOLAR_DATE,EMM00166466",
                      filter=f"(SOLAR_DATE>='{since}')", sortColumns="SOLAR_DATE", sortTypes=1,
                      source="WEB", client="WEB")
        if d.empty:
            return d
        return pd.DataFrame({"date": pd.to_datetime(d["SOLAR_DATE"]).dt.date,
                             "cn10y": pd.to_numeric(d["EMM00166466"], errors="coerce")}).dropna()

    def preclose(self, day: date) -> dict[str, float]:
        """某日全部 A 股的昨收（除权后），由收盘价和涨跌幅反推。用来发现哪些股票当天除权。"""
        d = self._all(WEB, reportName="RPT_VALUEANALYSIS_DET", filter=f"(TRADE_DATE='{day}')",
                      columns="SECURITY_CODE,CLOSE_PRICE,CHANGE_RATE", sortColumns="SECURITY_CODE", sortTypes=1,
                      source="WEB", client="WEB")
        if len(d) < 4000:
            raise FetchError(f"{day} 的涨跌幅只有 {len(d)} 只，不完整")
        pre = d["CLOSE_PRICE"].astype(float) / (1 + d["CHANGE_RATE"].astype(float) / 100)
        return {c: p for c, p in zip(d["SECURITY_CODE"].map(_a_share), pre) if c and p == p}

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
