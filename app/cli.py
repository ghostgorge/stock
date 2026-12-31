"""命令行：python -m app <命令>"""

import argparse
import sys
from pathlib import Path

from app import DISCLAIMER, FROZEN, config
from app.codes import normalize


def update(a) -> int:
    from app.service import logger, update_all

    say = logger()
    if not a.only:
        return 0 if update_all(say, a.workers) else 1
    from app.data.db import Database
    from app.data.update import Sources, Updater

    with Database() as db:
        src = Sources()
        try:
            result = Updater(db, src, workers=a.workers, say=say).run(a.only.split(","))
        finally:
            src.close()
    return 0 if "失败" not in result.values() else 1


def _report(db, say, extra=()) -> bool:
    from app.data.check import FAIL, OK, local_checks

    items = [*local_checks(db), *extra]
    say("\n数据体检")
    for x in items:
        say(f"{x.level}  {x.name}：{x.detail}")
    ready = all(x.level != FAIL for x in items)
    db.set_meta("ready", "1" if ready else "0")
    say("\n" + ("数据可用。" if ready else "数据不完整，暂不能用于选股。请重新运行更新。")
        + ("" if all(x.level == OK for x in items) else "“注意”项不影响使用，但结果需留意。" if ready else ""))
    return ready


def check(a) -> int:
    from app.data.check import cross_checks
    from app.data.db import Database
    from app.data.update import Sources

    with Database() as db:
        src = Sources()
        try:
            extra = cross_checks(db, src, a.samples, seed=a.seed) if a.samples else []
        finally:
            src.close()
        return 0 if _report(db, print, extra) else 1


def status(_) -> int:
    from app.data.db import Database

    with Database() as db:
        print(f"数据库：{db.path}（{Path(db.path).stat().st_size / 1e6:.0f} MB）")
        for name, table, col in (("个股日线", "daily", "date"), ("指数日线", "index_daily", "date"),
                                 ("财务指标", "finance", "report_date"), ("每日估值", "valuation", "date"),
                                 ("概念成分", "concept_member", "date"), ("个股资金流", "stock_flow", "date"),
                                 ("涨跌停池", "limit_pool", "date"), ("新闻", "news", "time"), ("公告", "notices", "day")):
            n, a_, b = db.con.execute(f"SELECT count(*), min({col}), max({col}) FROM {table}").fetchall()[0]
            print(f"{name}：{n:,} 行" + (f"，{str(a_)[:10]} 至 {str(b)[:10]}" if n else ""))
        print("\n最近一次更新")
        for r in db.con.execute("""SELECT step, status, ts, note FROM run_log
                QUALIFY row_number() OVER (PARTITION BY step ORDER BY ts DESC) = 1 ORDER BY ts""").fetchall():
            print(f"{r[1]}  {r[0]}  {r[2]:%m-%d %H:%M}  {r[3]}")
    return 0


def show(a) -> int:
    from app.data.db import Database

    code = normalize(a.code)
    with Database() as db:
        info = db.con.execute("SELECT name, board, status FROM securities WHERE code = ?", [code]).fetchall()
        d = db.df("""SELECT date AS 日期, open AS 开, high AS 高, low AS 低, close AS 收,
            round((close / preclose - 1) * 100, 2) AS "涨跌%", round(turnover * 100, 2) AS "换手%",
            round(amount / 1e8, 2) AS "成交额(亿)", round(close * hfq / max(hfq) OVER (), 2) AS 前复权收
            FROM kline WHERE code = ? ORDER BY 日期 DESC LIMIT ?""", [code, a.n])
    if not info or d.empty:
        print(f"没有 {code} 的数据")
        return 1
    print(f"{info[0][0]}（{code}，{info[0][1]}，{info[0][2]}）")
    print(d.sort_values("日期").to_string(index=False))
    return 0


def factors(a) -> int:
    """计算因子。平时接着上次算，--all 从头重算。"""
    from datetime import date

    from app.data.db import Database
    from app.factors.build import build
    from app.service import logger

    say = logger()
    since = config.FACTOR_START if a.all else date.fromisoformat(a.since + "-01") if a.since else None
    with Database() as db:
        if db.meta("ready") == "0":
            print("数据体检没有通过，请先运行 python -m app update。")
            return 1
        say("因子计算完成：" + build(db, since, workers=a.workers, say=say))
    return 0


def study(a) -> int:
    """检验随机选股、因子、排雷规则。"""
    from app.backtest.study import run
    from app.service import logger

    run(tuple(a.what) or ("random", "risk", "factors"), say=logger())
    return 0


def validate(a) -> int:
    """逐年向前检验当前策略，对照合格线。"""
    from app.service import logger
    from app.strategy.score import load_model
    from app.strategy.validate import run

    r = run(load_model(), stress=not a.quick, say=logger())
    print(r["verdict"].to_string(index=False))
    return 0


def pick(a) -> int:
    """收盘后选股，并记入跟踪账本。"""
    from datetime import date

    from app.codes import normalize
    from app.data.db import Database
    from app.service import record
    from app.strategy.pick import advise, check_holding, explain, run_day
    from app.strategy.score import load_model
    from app.strategy.view import day_text, explain_text

    model = load_model(a.strategy)
    with Database() as db:
        if db.meta("ready") == "0":
            print("数据体检没有通过，不出信号。请先运行 python -m app update。")
            return 1
        names = dict(db.con.execute("SELECT code, name FROM securities").fetchall())
    r = run_day(model, date.fromisoformat(a.date) if a.date else None)
    if a.why:
        code = normalize(a.why)
        print(explain_text(r, model, code, names.get(code, ""), explain(r, code)))
        return 0
    holding = tuple(normalize(x) for x in a.holding.replace("，", ",").split(",") if x)
    buy, watch = advise(r, model, a.capital, holding)
    print(day_text(r, model, buy, watch, names, a.capital, {c: check_holding(r, model, c) for c in holding}))
    if a.date:
        print("\n补看历史日期，不记入账本。")
        return 0
    with Database() as db:
        _, new = record(db, r, model)
    print("\n" + ("已记入跟踪账本。" if new else "今天已经记过，账本不重复记录。"))
    return 0


def track(_) -> int:
    """回填历次选股的真实结果。"""
    from app.strategy.score import load_model
    from app.tracking.ledger import Ledger
    from app.tracking.review import backfill, summary

    with Ledger() as book:
        if bad := book.verify():
            print(f"账本第 {bad} 条记录被改动过，以下统计不可信。")
        n = backfill(book, load_model())
        total, d = len(book.picks()), summary(book)
    print(f"账本共 {total} 条选股记录，本次新回填 {n} 条结果。")
    if d.empty:
        print("还没有到期的记录。选出后至少要等 6 个交易日。")
        return 0
    for c in ("胜率", "每笔平均", "同期随机"):
        d[c] = (d[c] * 100).round(2).astype(str) + "%"
    print(d.round(2).to_string(index=False))
    if d["已结束"].max() < 400:
        print("\n样本不足 400 笔，胜率还分辨不出好坏，不要据此下结论。")
    return 0


def hot(a) -> int:
    """概念热点和政策主题。"""
    from app.data.db import Database
    from app.news.digest import hot_concepts, policy_heat
    from app.strategy.pick import latest_day

    with Database() as db:
        names = dict(db.con.execute("SELECT code, name FROM securities").fetchall())
        c, p = hot_concepts(db, latest_day(), names=names), policy_heat(db)
    print("概念热度（只供参考，不参与选股打分）")
    for x in c.head(a.n).itertuples():
        lead = "、".join(f"{k['name']}{'（' + str(k['streak']) + ' 连板）' if k['streak'] > 1 else ''}" for k in x.leaders[:3])
        print(f"{x.heat:>4.0f}  {x.concept}　今日 {x.ret1:+.1%}，5 日 {x.ret5:+.1%}，涨停 {x.limit_up} 只　领涨：{lead}" + (f"　⚠ {x.warn}" if x.warn else ""))
    print("\n政策主题（近 14 天，按发布级别和时间加权）")
    for t in p[:a.n]:
        print(f"{t['heat']:>5.1f}  {t['theme']}（{t['count']} 条）")
        for i in t["items"][:2]:
            print(f"         {i['time'][5:10]} [{i['level']}] {i['title']}\n               {i['url']}")
    return 0


def ui(a) -> int:
    """打开桌面界面。"""
    from app.desktop import main

    return main(browser=a.browser, port=a.port)


def report(a) -> int:
    from app.factors.report import stock_report

    print(stock_report(normalize(a.code), a.date))
    return 0


def market(a) -> int:
    from app.factors.report import market_report

    print(market_report(a.n))
    return 0


def schedule(a) -> int:
    """每天自动更新，积累概念成分和新闻的历史。"""
    from app import schedule as task

    if sys.platform != "win32":
        print("只支持 Windows。将要执行的命令：")
        print(task.script(a.action, a.time, *task.command()))
        return 1
    try:
        if a.action == "status":
            s = task.status()
            print(s["detail"] or "没有设置自动更新")
            return 0 if s["on"] else 1
        print(task.install(a.time) if a.action == "install" else task.remove())
        return 0
    except RuntimeError as e:
        print(e)
        return 1


def alert(a) -> int:
    """检查持仓，触发卖出规则的弹桌面通知并推送到手机。"""
    from app.alerts import TEST, channels, remind

    if a.test:
        ways = channels()
        if not ways:
            raise RuntimeError("没有开启任何提醒方式。请在“设置”里打开")
        for by, send in ways.items():
            send(*TEST)
            print("已发送测试" + {"told": "桌面通知", "pushed": "手机推送"}[by])
        return 0
    remind()
    return 0


def _date(text: str):
    from datetime import date

    return date.fromisoformat(text)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="astock-cli" if FROZEN else "python -m app", description=f"A 股投研与选股。{DISCLAIMER}")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("update", help="更新数据（可随时中断，重跑会续传）")
    s.add_argument("--only", help="只更新指定步骤，逗号分隔，如 news,notices")
    s.add_argument("--workers", type=int, default=4, help="同时下载数，过大可能被封")
    s.set_defaults(fn=update)
    s = sub.add_parser("check", help="数据体检，并与东方财富、腾讯核对")
    s.add_argument("--samples", type=int, default=50, help="抽多少只股票核对历史，0 为不联网")
    s.add_argument("--seed", type=int, help="固定抽样，便于复查")
    s.set_defaults(fn=check)
    sub.add_parser("status", help="查看本地有哪些数据").set_defaults(fn=status)
    s = sub.add_parser("show", help="查看个股最近行情")
    s.add_argument("code")
    s.add_argument("-n", type=int, default=10)
    s.set_defaults(fn=show)
    s = sub.add_parser("factors", help="计算技术、筹码、基本面、资金、排雷、市场环境因子")
    s.add_argument("--since", help="从哪个月开始重算，如 2025-01；缺省为接着上次")
    s.add_argument("--all", action="store_true", help="从 2016 年起全部重算")
    s.add_argument("--workers", type=int, help="进程数，缺省为处理器数减一")
    s.set_defaults(fn=factors)
    s = sub.add_parser("study", help="用历史数据检验因子和排雷规则（2016–2025 年，2026 年封存）")
    s.add_argument("what", nargs="*", choices=["random", "risk", "factors"], help="只做其中几项，默认全部")
    s.set_defaults(fn=study)
    s = sub.add_parser("pick", help="今日选股：市场闸门、候选股、仓位")
    s.add_argument("--capital", type=float, default=100_000, help="总资金，默认 100000")
    s.add_argument("--holding", default="", help="已持有的股票，逗号分隔；会给出是否该卖")
    s.add_argument("--why", help="查看某只股票的得分明细")
    s.add_argument("--date", help="补看历史某天，如 2026-12-30")
    s.add_argument("--strategy", default="swing", help=argparse.SUPPRESS)
    s.set_defaults(fn=pick)
    s = sub.add_parser("ui", help="打开桌面界面")
    s.add_argument("--browser", action="store_true", help="用浏览器打开，不用独立窗口")
    s.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    s.set_defaults(fn=ui)
    s = sub.add_parser("hot", help="概念热点和政策主题")
    s.add_argument("-n", type=int, default=10)
    s.set_defaults(fn=hot)
    sub.add_parser("track", help="跟踪账本：历次选股后来涨跌如何").set_defaults(fn=track)
    s = sub.add_parser("validate", help="逐年向前检验策略是否达标")
    s.add_argument("--quick", action="store_true", help="不做参数浮动")
    s.set_defaults(fn=validate)
    s = sub.add_parser("report", help="个股体检：趋势、筹码、估值、业绩、资金、风险")
    s.add_argument("code")
    s.add_argument("--date", type=_date, help="查看某一天的情况，如 2025-06-30")
    s.set_defaults(fn=report)
    s = sub.add_parser("market", help="市场环境")
    s.add_argument("-n", type=int, default=10)
    s.set_defaults(fn=market)
    s = sub.add_parser("schedule", help="设置每天自动更新（Windows）")
    s.add_argument("action", choices=["install", "remove", "status"])
    s.add_argument("--time", default="21:15", help="建议 21 点以后，此时新闻联播文字稿和晚间公告已发布")
    s.set_defaults(fn=schedule)
    s = sub.add_parser("alert", help="检查持仓并弹出卖出提醒（每次更新后会自动检查）")
    s.add_argument("--test", action="store_true", help="只发一条测试通知")
    s.set_defaults(fn=alert)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        print("\n已停止，进度已保存，重新运行会继续。")
        return 130
    except RuntimeError as e:
        print(e)
        return 1
