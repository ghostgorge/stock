"""联网：按网站限速、失败重试、被封即停。

被封（403/456 等）时本次运行不再碰该网站，不换地址绕过，也不反复重试。
"""

import threading
import time
from urllib.parse import urlsplit

import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


class FetchError(Exception):
    """一次请求失败，可稍后再试。"""


class NotFound(FetchError):
    """源站没有这项数据。"""


class SourceDown(FetchError):
    """该网站本次运行内不再可用：被封，或连续失败过多（通常是断网）。"""


class Http:
    BLOCKED = {401, 403, 418, 429, 456}

    def __init__(self, interval: float = 0.03, slow: dict[str, float] | None = None,
                 retries: int = 3, max_failures: int = 6, backoff: float = 1.0):
        self.interval, self.slow = interval, slow or {}
        self.retries, self.max_failures, self.backoff = retries, max_failures, backoff
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self._fails: dict[str, int] = {}
        self._down: dict[str, str] = {}
        self._local = threading.local()

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "s"):
            self._local.s = requests.Session()
            self._local.s.headers.update(UA)
        return self._local.s

    def _wait(self, host: str) -> None:
        with self._lock:
            t = max(time.monotonic(), self._next.get(host, 0))
            self._next[host] = t + self.slow.get(host, self.interval)
        time.sleep(max(0, t - time.monotonic()))

    def request(self, method: str, url: str, **kw) -> requests.Response:
        host = urlsplit(url).netloc
        kw.setdefault("timeout", 20)
        error = ""
        for i in range(self.retries):
            if host in self._down:
                raise SourceDown(f"{host}：{self._down[host]}")
            self._wait(host)
            try:
                r = self._session().request(method, url, **kw)
            except requests.RequestException as e:
                error = type(e).__name__
            else:
                if r.status_code in self.BLOCKED:
                    self._down[host] = f"访问被拒绝（{r.status_code}），请隔几小时再更新"
                    continue
                if r.status_code == 404:
                    raise NotFound(url)
                if r.ok:
                    self._fails[host] = 0
                    return r
                error = f"HTTP {r.status_code}"
            if i + 1 < self.retries:
                time.sleep(self.backoff * 2**i)
        with self._lock:
            self._fails[host] = self._fails.get(host, 0) + 1
            if self._fails[host] >= self.max_failures:
                self._down[host] = f"连续失败（{error}），可能是断网"
        if host in self._down:
            raise SourceDown(f"{host}：{self._down[host]}")
        raise FetchError(f"{host}：{error}")

    def get(self, url: str, **kw) -> requests.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> requests.Response:
        return self.request("POST", url, **kw)

    def json(self, method: str, url: str, **kw):
        r = self.request(method, url, **kw)
        try:
            return r.json()
        except ValueError as e:
            raise FetchError(f"{urlsplit(url).netloc}：返回的不是 JSON") from e
