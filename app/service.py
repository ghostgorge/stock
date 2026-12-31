"""命令行和界面共用的流程：更新、记账、回填。"""

from collections.abc import Callable
from functools import partial

from app import config
from app.backup import weekly_backup
from app.data.db import Database
from app.news.concepts import members
from app.news.digest import context, hot_concepts, policy_heat
from app.strategy.gate import market
from app.strategy.pick import TRACKED, Day, advise, ledger_rows, run_day
from app.strategy.score import Model, load_model
from app.tracking.ledger import Ledger

LEDGER_CAPITAL = 100_000  # 账本与个人资金、持仓无关，统一按这个数记


def logger(echo: Callable[[str], None] | None = None) -> Callable[[str], None]:
    """同时显示并写日志。每行立即落盘，进程被直接结束也不丢。"""
    folder = config.data_dir() / "logs"
    folder.mkdir(exist_ok=True)
    f = open(folder / f"update-{config.now():%Y%m%d}.log", "a", encoding="utf-8")

    def say(text: str) -> None:
        (echo or partial(print, flush=True))(text)
        f.write(f"{config.now():%H:%M:%S} {text}\n")
        f.flush()

    return say


def tags(db: Database, r: Day, codes: list[str]) -> dict[str, dict]:
    """随选股一起存档的概念和政策，等积累够样本再检验有没有用。"""
    hot, heat = hot_concepts(db, r.day), policy_heat(db)
    c = context(codes, r.facts["industry"].to_dict(), members(db), hot, heat)
    return {k: {"概念": [[x["name"], x["heat"]] for x in v["concepts"][:5]], "政策": [[x["name"], x["heat"]] for x in v["themes"][:3]]}
            for k, v in c.items()}


def record(db: Database, r: Day | None = None, model: Model | None = None) -> tuple[Day, bool]:
    """把最新一天的选股记入账本，返回（选股结果, 是否新写入）。"""
    model = model or load_model()
    r = r or run_day(model)
    buy, _ = advise(r, model, LEDGER_CAPITAL)
    try:
        extra = tags(db, r, list(r.table.index[:TRACKED]))
    except Exception:  # 概念和政策只是附带信息，取不到也照常记账
        extra = {}
    with Ledger() as book:
        return r, book.record(r.day, model.name, model.version, r.level, r.exposure, len(r.table), ledger_rows(r, model, buy, extra))


def catch_up(model: Model | None = None) -> int:
    """补记没开软件那几天的选股，返回补了几天。规则和权重是固定的，只用到当天收盘为止的数据；
    但毕竟是事后写入，数据也可能被源站修订过，所以账本里注明“补记”。"""
    model = model or load_model()
    days = [x.date() for x in market()["date"].tail(250)]
    with Ledger() as book:
        todo = book.missing(days[:-1], model.name, model.version)
        for d in todo:
            r = run_day(model, d)
            buy, _ = advise(r, model, LEDGER_CAPITAL)
            book.record(d, model.name, model.version, r.level, r.exposure, len(r.table), ledger_rows(r, model, buy), note="补记")
    return len(todo)


def update_all(say: Callable[[str], None], workers: int = 4) -> bool:
    """更新并检查持仓。更新出错也要检查，好让人知道今天没查成。返回是否全部成功。"""
    try:
        ok = _update(say, workers)
    except Exception:
        _remind(say)
        raise
    _remind(say)
    return ok


def _remind(say: Callable[[str], None]) -> None:
    from app.alerts import remind

    try:
        remind(say)
    except Exception as e:  # 提醒出错不能影响更新的结果，但要让人看到
        say(f"持仓提醒没有完成：{e}")


def _update(say: Callable[[str], None], workers: int) -> bool:
    """更新数据 → 体检 → 算因子 → 选股记账 → 回填结果。"""
    from app.data.check import FAIL, local_checks
    from app.data.update import Sources, Updater
    from app.factors.build import build, folder
    from app.tracking.review import backfill

    with Database() as db:
        if not db.one("SELECT count(*) FROM daily"):
            say("首次运行要下载全部历史，通常需要 1.5–2 小时。随时可以关闭，下次会接着下载。")
        src = Sources()
        try:
            result = Updater(db, src, workers=workers, say=say).run()
        finally:
            src.close()
        items = local_checks(db)
        say("\n数据体检")
        for x in items:
            say(f"{x.level}  {x.name}：{x.detail}")
        ready = all(x.level != FAIL for x in items)
        db.set_meta("ready", "1" if ready else "0")
        if not ready:
            say("\n数据不完整，暂不能用于选股。请重新运行更新。")
            return False
        if not any(folder().glob("????-??.parquet")):
            say("\n首次计算因子，约需 10 分钟，占用约 2.5 GB 硬盘。")
        say("\n因子计算完成：" + build(db, say=say))
        r, new = record(db)
        say(f"{r.day} 市场{r.level}，仓位上限 {r.exposure:.0%}。" + ("选股已记入跟踪账本。" if new else "账本里已有这一天。"))
    if n := catch_up():
        say(f"有 {n} 个交易日没有打开软件，已按当天的数据补记到账本。")
    with Ledger() as book:
        say(f"跟踪账本回填 {backfill(book, load_model())} 条结果。")
    weekly_backup(say)
    bad = [Updater.NAMES[k] for k, v in result.items() if v == "失败"]
    say("\n更新完成。" + (f"其中 {'、'.join(bad)} 没有取到，不影响选股，下次更新会补上。" if bad else ""))
    return not bad
