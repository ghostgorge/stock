"""手机推送：把卖出提醒发到使用者自己的飞书群或企业微信群。默认关闭。

用群机器人的专属网址，谁拿到这个网址谁就能往群里发消息，所以按密钥保存，出错时也不显示。
只发送股票名称、卖出原因和日期，不发送股数、成本和金额。
"""

import time
from urllib.parse import parse_qs, urlsplit

import requests

from app.user import User

KEYWORD = "持仓"  # 飞书机器人的“自定义关键词”，每条消息的标题里都有
FEISHU, WECOM = "飞书", "企业微信"
REASONS = {19001: "网址无效，机器人可能已被删除", 19021: "机器人开了“签名校验”，请改用“自定义关键词”，填“持仓”",
           19022: "机器人开了“IP 白名单”，请改用“自定义关键词”，填“持仓”", 19024: "机器人的自定义关键词里没有“持仓”",
           93000: "网址无效，机器人可能已被删除", 45009: "发送太频繁，请稍后再试"}


def kind(url: str) -> str:
    """网址是哪一家的机器人。只认这两家的官方地址，填错了不会把持仓发到别处。"""
    x = urlsplit(url.strip())
    if x.scheme == "https" and not x.username and x.port in (None, 443):
        if x.hostname in ("open.feishu.cn", "open.larksuite.com") and len(x.path.removeprefix("/open-apis/bot/v2/hook/")) >= 8 \
                and x.path.startswith("/open-apis/bot/v2/hook/"):
            return FEISHU
        if x.hostname == "qyapi.weixin.qq.com" and x.path == "/cgi-bin/webhook/send" and parse_qs(x.query).get("key"):
            return WECOM
    raise ValueError("看不懂这个网址。请从飞书或企业微信的群机器人里复制完整的 Webhook 地址")


def send(title: str, lines: list[str]) -> None:
    """发到手机，失败时抛出 RuntimeError 说明原因。"""
    with User() as u:
        url = u.secret("push_url")
    if not url:
        raise RuntimeError("还没有设置手机推送")
    who = kind(url)
    text = "\n".join((title, *lines, "仅供学习参考，不构成投资建议"))
    text = text.encode()[:2000].decode(errors="ignore")  # 企业微信每条最多 2048 字节
    body = {"msg_type": "text", "content": {"text": text}} if who == FEISHU else {"msgtype": "text", "text": {"content": text}}
    for last in (False, True):
        try:
            r = requests.post(url, json=body, timeout=15, allow_redirects=False)
            break
        except requests.ConnectionError:
            if last:
                raise RuntimeError(f"连不上{who}，请检查网络") from None  # 原始信息里有网址，不能带出来
            time.sleep(2)
        except requests.RequestException as e:
            raise RuntimeError(f"{who}没有响应（{type(e).__name__}）") from None
    try:
        d = r.json()
        code = d["errcode"] if who == WECOM else d.get("code", d.get("StatusCode"))
    except (ValueError, KeyError, AttributeError, TypeError):
        raise RuntimeError(f"{who}返回错误 {r.status_code}") from None
    if code != 0:
        raise RuntimeError(f"{who}没有接收：{REASONS.get(code, f'错误码 {code}')}")
