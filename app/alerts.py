"""持仓卖出提醒：收盘数据更新后逐只检查，触发卖出规则的弹桌面通知，设置了手机推送的也发到手机。

触发过就一直算数，直到卖出（在“自选与持仓”里删掉）：回测里触发后次日一定卖，不会因为得分又回升而反悔。
没卖的每个交易日提醒一次；可以对某只设为不再提醒，之后触发别的规则仍会提醒。
"""

import sys
from collections.abc import Callable
from datetime import date, datetime, time

from app import config, push
from app.data.db import Database
from app.factors.build import folder
from app.strategy.gate import market
from app.strategy.pick import judge, run_day
from app.strategy.score import Model, load_model
from app.user import User
from app.windows import toast

OPEN = time(9, 30)
LINES = 3  # 通知里最多列几只
TEST = ("持仓卖出提醒", ["这是一条测试通知。以后有持仓触发卖出规则时，会这样提醒你。"])


def age(days: list[date], buy: str, day: date) -> int:
    """到 day 收盘时已持有几个交易日，买入当天算 1；还没到买入日为 0。"""
    return sum(buy <= f"{d}" and d <= day for d in days)


def scan(model: Model | None = None) -> date:
    """检查上次以来的每一个交易日，把触发的规则记下来。返回数据截至哪天。重复运行不会重复记。"""
    model = model or load_model()
    days = [x.date() for x in market()["date"]]
    last = days[-1]
    with User() as u:
        held, seen = u.holdings(), u.note("checked")
    found = []
    if held:
        todo = [d for d in days if seen and f"{d}" > seen][-model.hold:] or [last]  # 没开软件的那几天也要补查
        for d in todo:
            r = run_day(model, d)
            for h in held:
                n = age(days, h["day"], d)
                if n or d == last:
                    kind, why = judge(r, model, h["code"], n)
                    if kind:
                        found.append((h["id"], kind, f"{d}", why))
    with User() as u:
        u.add_alerts(found)
        u.set_note("checked", f"{last}")
    return last


def message(items: list[dict], names: dict[str, str], last: date, sell: date | None, now: datetime) -> tuple[str, list[str]]:
    """通知的标题和正文。items 每只股票一条。"""
    def line(x):
        old = f"（{x['day'][5:]} 已触发，还没卖）" if x["day"] < f"{last}" else ""
        return f"{names.get(x['code']) or x['code'][2:]}：{x['text']}{old}"

    body = "\n".join(line(x) for x in items[:LINES]) + (f"\n还有 {len(items) - LINES} 只，请打开软件查看" if len(items) > LINES else "")
    if sell is None:
        when = "按规则在下一个交易日开盘卖出"
    elif now >= datetime.combine(sell, OPEN):
        when = f"按规则应在 {sell:%m-%d} 开盘卖出，时间已过，请尽快处理"
    else:
        when = f"按规则在 {sell:%m-%d} 开盘卖出"
    return f"{len(items)} 只持仓触发卖出规则", [body, when]


def channels() -> dict[str, Callable[[str, list[str]], None]]:
    """现在开着哪些提醒方式。键是记录“今天提醒过没有”的列名。"""
    with User() as u:
        s = u.settings()
    out = {}
    if s["notify"] and sys.platform == "win32":
        out["told"] = toast
    if s["push"]:
        out["pushed"] = push.send
    return out


def remind(say: Callable[[str], None] = print, ways: dict[str, Callable[[str, list[str]], None]] | None = None) -> None:
    """检查持仓，有该卖的就通知。数据没更新成功也通知，免得把“没收到提醒”当成“不用卖”。"""
    from app.data.update import target_day

    with User() as u:
        held = u.holdings()
    if not held:
        if (folder() / "market.parquet").exists():
            scan()  # 没有持仓时只记下检查到哪天
        return
    ways = channels() if ways is None else ways
    with Database(schema=False) as db:
        days = [x[0] for x in db.con.execute("SELECT date FROM calendar ORDER BY date").fetchall()]
        names = dict(db.con.execute("SELECT code, name FROM securities").fetchall())
        ready = db.meta("ready") != "0"
    now = config.now()
    want, last = target_day(days, now), scan() if ready else None
    told = False
    for by in ways or ("told",):  # 一种方式都没开时，仍写进更新过程里
        with User() as u:
            due = u.due(f"{last}", by) if last else []
        if not due:
            continue
        title, lines = message(due, names, last, next((d for d in days if d > last), None), now)
        if not told:
            say(f"\n{title}\n" + "\n".join(lines))
            told = True
        if by in ways and _send(by, ways[by], title, lines, say):
            with User() as u:
                u.told([x["holding"] for x in due], f"{last}", by)
    if last and not told:
        say(f"\n持仓检查完成（{last}）：没有新的卖出提醒。")
    if last is None or last < want:
        title, text = "持仓没有检查", f"{want:%m-%d} 的收盘数据没有更新成功，不知道有没有该卖的。请打开软件点“更新数据”。"
        say(f"\n{title}：{text}")
        for by, send in ways.items():
            with User() as u:
                if u.note(f"stale-{by}") != f"{want}" and _send(by, send, title, [text], say):
                    u.set_note(f"stale-{by}", f"{want}")


def _send(by: str, send, title: str, lines: list[str], say) -> bool:
    try:
        send(title, lines)
        return True
    except (RuntimeError, ValueError, OSError) as e:
        say(f"{'桌面通知没有弹出' if by == 'told' else '手机推送没有发出'}：{e}")  # 不标记为已提醒，下次更新再试
        return False
