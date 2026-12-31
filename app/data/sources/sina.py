"""新浪财经：日线、复权因子、流通股本、指数、交易日历、全市场快照、概念成分。"""

import json
import queue
import re
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from app.data.http import FetchError, Http

COMPANY = "https://finance.sina.com.cn/realstock/company"
SHARES = "https://stock.finance.sina.com.cn/stock/api/jsonp.php/var%20x=/StockService.getAmountBySymbol"
CENTER = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
RECENT = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
CONCEPTS = "https://money.finance.sina.com.cn/q/view/newFLJK.php"
OHLCV = ["open", "high", "low", "close", "volume", "amount"]


class Decoder:
    """新浪 K 线是压缩文本，用 AkShare 附带的解码脚本还原。

    JS 环境创建慢，所以放进池子复用；用完必须关闭，否则进程退出时会卡住。
    """

    def __init__(self):
        self._idle: queue.SimpleQueue = queue.SimpleQueue()
        self._all = []

    def __call__(self, text: str) -> list[dict]:
        m = re.search(r'="?([^";]*)', text)
        if not m or not m[1]:
            return []
        try:
            js = self._idle.get_nowait()
        except queue.Empty:
            import py_mini_racer
            from akshare.stock.cons import hk_js_decode

            js = py_mini_racer.MiniRacer()
            js.eval(hk_js_decode)
            self._all.append(js)
        try:
            return list(js.call("d", m[1]) or [])
        except Exception as e:  # 解码库的异常类型随版本变化
            raise FetchError(f"K 线解码失败：{e}") from e
        finally:
            self._idle.put(js)

    def close(self) -> None:
        for js in self._all:
            js.close()
        self._all.clear()
        self._idle = queue.SimpleQueue()


class Sina:
    def __init__(self, http: Http):
        self.http, self.decode = http, Decoder()

    def close(self) -> None:
        self.decode.close()

    def calendar(self) -> list:
        rows = self.decode(self.http.get(f"{COMPANY}/klc_td_sh.txt").text)
        days = [pd.Timestamp(x["date"] if isinstance(x, dict) else x).date() for x in rows]
        if len(days) < 5000:
            raise FetchError("交易日历不完整")
        return days

    def bars(self, code: str) -> pd.DataFrame:
        """不复权日线，股票和指数通用。尚未上市的返回空表。"""
        rows = self.decode(self.http.get(f"{COMPANY}/{code}/hisdata_klc2/klc_kl.js").text)
        d = pd.DataFrame(rows).reindex(columns=["date", *OHLCV])
        d["date"] = pd.to_datetime(d["date"].astype(str).str[:10])  # 空表也要是日期类型，否则后面按日期处理会报错
        d[OHLCV] = d[OHLCV].astype(float)
        return d.dropna(subset=["date", "close"]).drop_duplicates("date").sort_values("date", ignore_index=True)

    def recent(self, code: str, n: int) -> pd.DataFrame:
        """最近 n 个交易日的不复权日线，与 bars 完全一致，但没有成交额。"""
        rows = self.http.json("GET", RECENT, params={"symbol": code, "scale": 240, "ma": "no", "datalen": n})
        d = pd.DataFrame(rows or [], columns=["day", *OHLCV[:5]]).rename(columns={"day": "date"})
        d["date"] = pd.to_datetime(d["date"])
        d[OHLCV[:5]] = d[OHLCV[:5]].astype(float)
        return d.sort_values("date", ignore_index=True)

    def factors(self, code: str) -> pd.DataFrame:
        """后复权因子，只在除权日有记录。"""
        text = self.http.get(f"{COMPANY}/{code}/hfq.js").text
        m = re.search(r"\{.*\}", text.split("/*")[0], re.S)
        if not m:
            raise FetchError(f"{code} 复权因子格式异常")
        d = pd.DataFrame(json.loads(m[0]).get("data") or [], columns=["d", "f"])
        return pd.DataFrame({"date": pd.to_datetime(d["d"]), "factor": d["f"].astype(float)}).drop_duplicates("date")

    def shares(self, code: str) -> pd.DataFrame:
        """流通股本（股），只在变动日有记录。退市股没有，返回空表。"""
        text = self.http.get(SHARES, params={"symbol": code}).text
        m = re.search(r"\((\[.*\]|null)\)", text, re.S)
        if not m:
            raise FetchError(f"{code} 流通股本格式异常")
        # 部分记录的键没有引号
        raw = re.sub(r"([{,])(\w+):", r'\1"\2":', m[1])
        d = pd.DataFrame(json.loads(raw) or [], columns=["date", "amount"])
        out = pd.DataFrame({"date": pd.to_datetime(d["date"], errors="coerce"),
                            "float_shares": pd.to_numeric(d["amount"], errors="coerce") * 1e4})
        return out.dropna().query("float_shares > 0").drop_duplicates("date", keep="last")

    def _node(self, node: str, page: int) -> list[dict]:
        return self.http.json("GET", CENTER, params={
            "page": page, "num": 100, "sort": "symbol", "asc": 1, "node": node, "symbol": "", "_s_r_a": "page",
        }) or []

    def snapshot(self, workers: int = 4) -> pd.DataFrame:
        """沪深北全部 A 股的最新行情。注意：源站不给日期，由调用方确认属于哪一天。"""
        rows, start = [], 1
        with ThreadPoolExecutor(workers) as ex:
            while True:
                pages = list(ex.map(lambda p: self._node("hs_a", p), range(start, start + 20)))
                rows += [x for p in pages for x in p]
                if not pages[-1]:
                    break
                start += 20
        d = pd.DataFrame(rows).drop_duplicates("symbol")
        if len(d) < 4000:
            raise FetchError(f"全市场快照只有 {len(d)} 只，不完整")
        num = ["trade", "open", "high", "low", "settlement", "volume", "amount", "nmc", "mktcap", "turnoverratio"]
        d[num] = d[num].apply(pd.to_numeric, errors="coerce")
        # nmc 单位为万元；没有成交的股票最新价为 0，用昨收换算
        price = d["trade"].where(d["trade"] > 0, d["settlement"])
        return pd.DataFrame({
            "code": d["symbol"], "name": d["name"], "open": d["open"], "high": d["high"], "low": d["low"],
            "close": d["trade"], "volume": d["volume"], "amount": d["amount"], "preclose": d["settlement"],
            "float_shares": d["nmc"] * 1e4 / price.where(price > 0),
        }).reset_index(drop=True)

    def concepts(self) -> pd.DataFrame:
        text = self.http.get(CONCEPTS, params={"param": "class"}).content.decode("gbk", "replace")
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise FetchError("概念列表格式异常")
        rows = [v.split(",") for v in json.loads(m[0]).values()]
        return pd.DataFrame([{"concept_id": r[0], "concept": r[1], "n": int(r[2]), "pct": float(r[5]),
                              "amount": float(r[7])} for r in rows])

    def concept_members(self, concept_id: str) -> list[str]:
        out, page = [], 1
        while rows := self._node(concept_id, page):
            out += [x["symbol"] for x in rows]
            if len(rows) < 80:  # 源站每页最多 80 或 100 条
                break
            page += 1
        return list(dict.fromkeys(out))
