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
            a, b = f"{y}-01-01", f"{y + 1}-12-31"
            text = self.http.get(URL, params={"_var": "k", "param": f"{code},day,{a},{b},640,"}).text
            try:
                data = json.loads(text[text.index("=") + 1:])["data"][code]
            except (ValueError, KeyError, TypeError) as e:
                raise FetchError(f"腾讯 {code} 返回格式异常") from e
            rows += data.get("day") or []
        cols = ["date", "open", "close", "high", "low", "volume", "_", "turnover", "amount"]
        d = pd.DataFrame([r[:9] for r in rows], columns=cols).drop(columns="_").drop_duplicates("date")
        d["date"] = pd.to_datetime(d["date"])
        d[d.columns[1:]] = d[d.columns[1:]].apply(pd.to_numeric, errors="coerce")
        d["turnover"] /= 100
        d["amount"] *= 1e4
        d = d[(d["date"] >= pd.Timestamp(start)) & (d["date"] <= pd.Timestamp(end))]
        return d.sort_values("date", ignore_index=True)
