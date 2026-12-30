"""数据接口实测：逐个调用开发计划用到的接口，记录能否取到、行数、耗时、最新日期。

用法：
    pip install akshare==1.21.3
    python tools/p0_probe.py                 # 全部
    python tools/p0_probe.py --only sina,tx  # 只测指定来源
    python tools/p0_probe.py --https         # 把 http:// 请求改为 https://（只支持 HTTPS 的代理环境用）

不同来源并行、同一来源串行。东方财富 push2 行情服务器请求过快会封 IP，
因此每次调用间隔 --gap 秒，出现限流立即停止该组，不重试（其余接口记为“跳过”，不等于不可用）。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("TQDM_DISABLE", "1")
import akshare as ak  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402

CN = timezone(timedelta(hours=8))


def last_trade_day() -> str:
    """最近一个已收盘（17:00 后）的交易日，YYYYMMDD。"""
    now = datetime.now(CN)
    end = now.date() if now.hour >= 17 else now.date() - timedelta(days=1)
    days = pd.to_datetime(ak.calendar_trade_date_hist_sina()["trade_date"]).dt.date
    return max(d for d in days if d <= end).strftime("%Y%m%d")


UA = {"User-Agent": "Mozilla/5.0"}


def sina_snapshot() -> pd.DataFrame:
    """新浪全市场快照，4 并发直连，约 20 秒（AkShare 串行版约 107 秒）。"""
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"

    def page(p: int) -> list:
        r = requests.get(url, headers=UA, timeout=20, params={
            "page": p, "num": 100, "sort": "symbol", "asc": 1, "node": "hs_a", "symbol": "", "_s_r_a": "page"})
        r.raise_for_status()
        return r.json() or []

    with ThreadPoolExecutor(4) as ex:
        return pd.DataFrame([x for rows in ex.map(page, range(1, 71)) for x in rows])


def cninfo_codes() -> pd.DataFrame:
    """巨潮代码表，含已退市股票。必须带浏览器标识，否则返回 555。"""
    r = requests.get("https://www.cninfo.com.cn/new/data/szse_stock.json", headers=UA, timeout=20)
    r.raise_for_status()
    return pd.DataFrame(r.json()["stockList"])


def cninfo_notices(day: str) -> pd.DataFrame:
    """巨潮某日公告第一页，total 列为当日公告总数。"""
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    r = requests.post("https://www.cninfo.com.cn/new/hisAnnouncement/query", headers=UA, timeout=20, data={
        "pageNum": 1, "pageSize": 30, "column": "szse", "tabName": "fulltext", "seDate": f"{d}~{d}"})
    r.raise_for_status()
    j = r.json()
    return pd.DataFrame(j["announcements"] or []).assign(total=j["totalAnnouncement"])


LOCAL = {f.__name__: f for f in (sina_snapshot, cninfo_codes, cninfo_notices)}


def build(day: str) -> dict[str, list[tuple[str, str, dict]]]:
    d = datetime.strptime(day, "%Y%m%d")
    ago = lambda n: (d - timedelta(days=n)).strftime("%Y%m%d")  # noqa: E731
    ahead = (d + timedelta(days=90)).strftime("%Y%m%d")
    q = "20260930"  # 最近一个已披露完的报告期
    # (用途, 接口名, 参数)
    return {
        "sina": [
            ("交易日历", "calendar_trade_date_hist_sina", {}),
            ("指数日线", "index_zh_daily_sina", {"symbol": "sh000001"}),
            ("个股日线-前复权", "stock_zh_a_hist_sina", {"symbol": "sh600519", "adjust": "qfq"}),
            ("个股日线-不复权", "stock_zh_a_hist_sina", {"symbol": "sz300750"}),
            ("个股日线-北交所", "stock_zh_a_hist_sina", {"symbol": "bj920819"}),
            ("个股日线-退市股", "stock_zh_a_hist_sina", {"symbol": "sh600087"}),
            ("概念列表", "stock_sector_spot", {"indicator": "概念"}),
            ("概念成分", "stock_sector_detail", {"sector": "gn_hwqc"}),
            ("曾用名", "stock_info_change_name", {"symbol": "600087"}),
            ("全市场快照(直连)", "sina_snapshot", {}),
        ],
        "tx": [
            ("个股日线-前复权", "stock_zh_a_hist_tx", {"symbol": "sh600519", "start_date": "20190101", "adjust": "qfq"}),
            ("个股日线-退市股", "stock_zh_a_hist_tx", {"symbol": "sh600087", "start_date": "20100101"}),
        ],
        "ths": [
            ("个股资金流", "stock_fund_flow_individual_ths", {}),
            ("概念资金流", "stock_fund_flow_concept_ths", {}),
            ("概念指数历史", "stock_board_concept_index_ths",
             {"symbol": "人工智能", "start_date": "20240101", "end_date": day}),
        ],
        "em_datacenter": [
            ("财务指标", "stock_financial_analysis_indicator_em", {"symbol": "600519.SH"}),
            ("业绩报表", "stock_yjbb_em", {"date": q}),
            ("业绩预告", "stock_yjyg_em", {"date": q}),
            ("业绩快报", "stock_yjkb_em", {"date": q}),
            ("预约披露日", "stock_yysj_em", {"date": q}),
            ("个股估值历史", "stock_value_em", {"symbol": "600519"}),
            ("盈利预测", "stock_profit_forecast_em", {}),
            ("股东户数", "stock_zh_a_gdhs", {"symbol": q}),
            ("龙虎榜明细", "stock_lhb_detail_em", {"start_date": ago(7), "end_date": day}),
            ("龙虎榜机构", "stock_lhb_jgmmtj_em", {"start_date": ago(7), "end_date": day}),
            ("限售解禁", "stock_restricted_release_detail_em", {"start_date": day, "end_date": ahead}),
            ("股权质押", "stock_gpzy_pledge_ratio_em", {"date": "LAST_FRIDAY"}),
            ("停复牌", "stock_tfp_em", {"date": day}),
        ],
        "em_macro": [
            ("PMI", "macro_china_pmi", {}),
            ("货币供应", "macro_china_money_supply_em", {}),
            ("LPR", "interest_rate_lpr_em", {}),
            ("中美国债收益率", "bond_zh_us_yield_em", {"start_date": "20240101"}),
        ],
        "em_news": [
            ("全球快讯", "stock_news_global_em", {}),
            ("个股新闻", "stock_news_em", {"symbol": "600519"}),
            ("公告大全", "stock_notice_report", {"symbol": "风险提示", "date": day}),
        ],
        "cninfo": [
            ("公告(AkShare)", "stock_zh_a_disclosure_report_cninfo",
             {"symbol": "600519", "start_date": ago(365), "end_date": day}),
            ("公告(直连)", "cninfo_notices", {"day": day}),
            ("代码表含退市(直连)", "cninfo_codes", {}),
        ],
        "cls": [("财联社快讯", "stock_news_global_cls", {})],
        "cctv": [("新闻联播", "alternative_news_cctv", {"date": day})],
        "sse": [
            ("沪市两融", "stock_margin_detail_sse", {"date": ago(1)}),
            ("沪市退市名单", "stock_info_sh_delist", {}),
        ],
        "szse": [
            ("深市两融", "stock_margin_detail_szse", {"date": ago(1)}),
            ("深市退市名单", "stock_info_sz_delist", {}),
        ],
        "mofcom": [("社会融资", "macro_china_social_financing", {})],
        # push2ex 与 push2 是不同主机，要分开判断
        "em_push2ex": [
            ("涨停池", "stock_zt_pool_em", {"date": day}),
            ("跌停池", "stock_zt_pool_dtgc_em", {"date": day}),
            ("炸板池", "stock_zt_pool_zbgc_em", {"date": day}),
        ],
        "em_app": [
            ("人气关键词", "stock_hot_keyword_em", {"symbol": "SH600519"}),
        ],
        # 翻页最多、最容易触发封禁的放最后
        "em_push2": [
            ("个股日线", "stock_zh_a_hist_em", {"symbol": "600519", "start_date": "20190101", "adjust": "qfq"}),
            ("筹码分布(核对用)", "stock_cyq_em", {"symbol": "600519", "adjust": "qfq"}),
            ("人气榜", "stock_hot_rank_em", {}),
            ("指数日线", "index_zh_hist_em", {"symbol": "000300", "start_date": "20240101"}),
            ("板块资金流", "stock_fund_flow_sector_rank_em", {"sector_type": "概念资金流"}),
            ("概念列表", "stock_board_concept_name_em", {}),
            ("概念成分", "stock_board_concept_cons_em", {"symbol": "FIRST_CONCEPT"}),
            ("个股资金流排名", "stock_fund_flow_individual_rank_em", {"indicator": "今日"}),
            ("全市场快照", "stock_zh_a_spot_em", {}),
        ],
    }


def date_range(df: pd.DataFrame) -> tuple[str, str]:
    """取第一个像日期的列的最早和最晚值；没有则返回空。"""
    for c in df.columns:
        if any(k in str(c).lower() for k in ("日期", "date", "时间", "月份", "交易日")):
            s = df[c].dropna().astype(str)
            if len(s):
                return s.min()[:19], s.max()[:19]
    return "", ""


def probe_group(group: str, items: list, gap: float, out: Path) -> list[dict]:
    rows, stop, concept = [], "", "人工智能"
    for i, (use, name, kw) in enumerate(items):
        r = {"source": group, "use": use, "api": name}
        if stop:
            rows.append(r | {"ok": False, "error": stop})
            continue
        if i:
            time.sleep(gap if group.startswith("em_push2") else 1)
        kw = dict(kw)
        if kw.get("symbol") == "FIRST_CONCEPT":
            kw["symbol"] = concept
        if kw.get("date") == "LAST_FRIDAY":  # 质押数据按周五发布
            t = datetime.now(CN).date() - timedelta(days=5)
            kw["date"] = (t - timedelta(days=(t.weekday() - 4) % 7)).strftime("%Y%m%d")
        t0 = time.time()
        try:
            df = (LOCAL.get(name) or getattr(ak, name))(**kw)
            lo, hi = date_range(df)
            r |= {"ok": len(df) > 0, "rows": len(df), "cols": list(map(str, df.columns)), "from": lo, "to": hi}
            if len(df) == 0:
                r["error"] = "返回空表"
            if name == "stock_board_concept_name_em" and len(df):
                concept = str(df["板块名称"].iloc[0])
            df.head(200).to_csv(out / f"{group}__{name}__{use}.csv", index=False, encoding="utf-8-sig")
        except ak.RateLimitError as e:
            r |= {"ok": False, "error": f"限流: {str(e)[:120]}"}
            stop = "本组已被限流，跳过"
        except Exception as e:  # 实测脚本：任何失败都要记录而不是中断
            r |= {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        r |= {"secs": round(time.time() - t0, 1), "params": kw}
        rows.append(r)
        print(f"{'OK ' if r['ok'] else 'FAIL'} {group:14}{use:12}{name:40}"
              f"rows={r.get('rows', '-'):<7}{r['secs']}s  {r.get('to', '')} {r.get('error', '')[:110]}", flush=True)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔的来源")
    ap.add_argument("--gap", type=float, default=6, help="push2 两次调用的间隔秒数")
    ap.add_argument("--slow", action="store_true", help="加测很慢的接口（股东增减持全量，超过 9 分钟）")
    ap.add_argument("--https", action="store_true")
    ap.add_argument("--out", default="output/p0")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.https:
        raw = requests.Session.request
        requests.Session.request = lambda self, method, url, *x, **k: raw(
            self, method, url.replace("http://", "https://", 1), *x, **k)
    ak.set_timeout(30)
    day = last_trade_day()
    groups = build(day)
    if a.slow:
        groups["em_ggcg"] = [("股东增减持", "stock_ggcg_em", {})]
    if a.only:
        groups = {k: v for k, v in groups.items() if k in a.only.split(",")}
    print(f"akshare {ak.__version__} | Python {platform.python_version()} | 最近交易日 {day}")
    with ThreadPoolExecutor(len(groups)) as ex:
        results = [r for rows in ex.map(lambda kv: probe_group(*kv, a.gap, out), groups.items()) for r in rows]
    path = out / f"probe_{datetime.now(CN):%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"akshare": ak.__version__, "trade_day": day, "results": results},
                               ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    ok = sum(r["ok"] for r in results)
    print(f"\n成功 {ok}/{len(results)}，明细：{path}")


if __name__ == "__main__":
    main()
