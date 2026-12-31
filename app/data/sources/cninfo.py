"""巨潮资讯：股票代码表（含已退市）和公告。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pandas as pd

from app.codes import with_market
from app.data.http import FetchError, Http

BASE = "https://www.cninfo.com.cn/new"
PAGE, MAX_PAGES = 30, 100  # 第 101 页起源站会悄悄重复返回第 1 页
PLATES = ("szmb", "szcy", "shmb", "shkcp", "bj")


class Cninfo:
    def __init__(self, http: Http):
        self.http = http

    def codes(self) -> pd.DataFrame:
        rows = self.http.json("GET", f"{BASE}/data/szse_stock.json")["stockList"]
        d = pd.DataFrame(rows)
        d = d[d["category"].isin(["A股", "CDR"])]
        if len(d) < 5000:
            raise FetchError("巨潮代码表不完整")
        return pd.DataFrame({"code": d["code"].map(with_market), "name": d["zwjc"], "org_id": d["orgId"],
                             "cdr": d["category"] == "CDR"})

    def _query(self, day: date | str, page: int, **extra) -> dict:
        return self.http.json("POST", f"{BASE}/hisAnnouncement/query", data={
            "pageNum": page, "pageSize": PAGE, "column": "szse", "tabName": "fulltext",
            "seDate": day if isinstance(day, str) else f"{day}~{day}", **extra})

    def _pages(self, day: date | str, **extra) -> tuple[list[dict], int]:
        first = self._query(day, 1, **extra)
        total = first["totalAnnouncement"] or 0
        rows = list(first["announcements"] or [])
        last = min(-(-total // PAGE), MAX_PAGES)
        with ThreadPoolExecutor(3) as ex:
            for j in ex.map(lambda p: self._query(day, p, **extra), range(2, last + 1)):
                rows += j["announcements"] or []
        return rows, total

    def notices(self, day: date) -> tuple[pd.DataFrame, int]:
        """某日全部公告。返回（公告，源站总数），两者不等说明没取全。"""
        rows, total = self._pages(day)
        if total > PAGE * MAX_PAGES:  # 年报、季报高峰日：按板块拆，再正反两个方向取
            for plate in PLATES:
                part, n = self._pages(day, plate=plate)
                rows += part
                if n > PAGE * MAX_PAGES:
                    rows += self._pages(day, plate=plate, sortName="time", sortType="asc")[0]
        if not rows:
            return pd.DataFrame(), total
        return self._frame(rows).assign(day=day), total

    def search(self, keyword: str, start: date, end: date) -> pd.DataFrame:
        """按标题搜索一段时间内的公告。"""
        rows, total = self._pages(f"{start}~{end}", searchkey=keyword, isHLtitle="true")
        if total > PAGE * MAX_PAGES:
            raise FetchError(f"“{keyword}” {start} 至 {end} 有 {total} 条，超过可取上限，请缩短时间段")
        if not rows:
            return pd.DataFrame()
        d = self._frame(rows)
        if len(d) < total * 0.99:
            raise FetchError(f"“{keyword}” {start} 至 {end} 应有 {total} 条，实际 {len(d)} 条")
        return d

    def names(self, code: str, org_id: str, start: date, end: date) -> pd.DataFrame:
        """某公司一段时间内最新 30 条公告发布当时的股票简称，按日期升序。"""
        rows = self._query(f"{start}~{end}", 1, stock=f"{code[2:]},{org_id}")["announcements"]
        if not rows:
            return pd.DataFrame(columns=["code", "date", "name"])
        d = self._frame(rows).sort_values("time")
        return pd.DataFrame({"code": code, "date": d["time"].dt.date, "name": d["name"]}).drop_duplicates()

    @staticmethod
    def _frame(rows: list[dict]) -> pd.DataFrame:
        d = pd.DataFrame(rows).drop_duplicates("announcementId")
        t = pd.to_datetime(d["announcementTime"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai")
        title = d["announcementTitle"].str.replace(r"</?em>", "", regex=True)
        return pd.DataFrame({
            "id": d["announcementId"], "code": d["secCode"], "name": d["secName"],
            "time": t.dt.tz_localize(None), "title": title,
            "url": "https://static.cninfo.com.cn/" + d["adjunctUrl"].fillna(""),
            "types": d["announcementType"],
        }).reset_index(drop=True)
