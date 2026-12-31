"""腾讯证券：日线备用源，用于交叉核对，以及补退市股的换手率。"""

import json
from datetime import date

import pandas as pd

from app.data.http import FetchError, Http

URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"


class Tencent:
    def __init__(self, http: Http):
        self.http = http

    def bars(self, code: str, start: date, end: date) -> pd.DataFrame:
        """不复权日线和换手率（小数）。单次最多 640 条，按两年一段取。"""
        rows = []
        for y in range(start.year, end.year + 1, 2):
            rows += self._get(code, f"{y}-01-01", f"{y + 1}-12-31", 640)
        cols = ["date", "open", "close", "high", "low", "volume", "_", "turnover", "amount"]
        d = pd.DataFrame([r[:9] for r in rows], columns=cols).drop(columns="_").drop_duplicates("date")
        d["date"] = pd.to_datetime(d["date"])
        d[d.columns[1:]] = d[d.columns[1:]].apply(pd.to_numeric, errors="coerce")
        d["turnover"] /= 100
        d["amount"] *= 1e4
        d = d[(d["date"] >= pd.Timestamp(start)) & (d["date"] <= pd.Timestamp(end))]
        return d.sort_values("date", ignore_index=True)

    def recent(self, code: str, n: int) -> pd.DataFrame:
        """最近 n 个交易日的收盘价、成交额（元）和是否除权。除权标记会漏，只能作补充。"""
        rows = [(r[0], r[2], r[8], bool(r[6])) for r in self._get(code, "", "", n)]
        d = pd.DataFrame(rows, columns=["date", "close", "amount", "ex"])
        d["date"] = pd.to_datetime(d["date"])
        d["close"], d["amount"] = d["close"].astype(float), d["amount"].astype(float) * 1e4
        return d

    def _get(self, code: str, start: str, end: str, n: int) -> list[list]:
        text = self.http.get(URL, params={"_var": "k", "param": f"{code},day,{start},{end},{n},"}).text
        try:
            return json.loads(text[text.index("=") + 1:])["data"][code].get("day") or []
        except (ValueError, KeyError, TypeError) as e:
            raise FetchError(f"腾讯 {code} 返回格式异常") from e
