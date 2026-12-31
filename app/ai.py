"""可选的大模型：把已经算好的事实写成通顺的文字。默认关闭。

用使用者自己填的接口（兼容 OpenAI 的 /chat/completions 格式，国内多数服务都支持）。
只发送公开的行情统计、公告标题和新闻标题，不发送持仓、资金和自选；返回的文字不参与打分。
"""

import requests

from app.user import User

RULES = ("你是 A 股研究助理。只根据给出的事实写，不得补充事实之外的数据、消息或预测，不推荐买卖，不给目标价。"
         "引用某条公告或新闻时，在句末用方括号写它的编号，如 [2]。用简体中文，先写一句总结，再分点说明，不超过 400 字。")


def write(task: str, facts: str, timeout: float = 90) -> str:
    with User() as u:
        s, key = u.settings(), u.secret()
    if not s["ai_ready"]:
        raise RuntimeError("还没有设置大模型。请在“设置”里填写接口地址、模型名和密钥。")
    url = s["ai_url"].rstrip("/")
    if not url.startswith("https://") and not url.startswith(("http://127.0.0.1", "http://localhost")):
        raise RuntimeError("接口地址必须以 https:// 开头，否则密钥会明文传输")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    try:
        r = requests.post(url, timeout=timeout, headers={"Authorization": f"Bearer {key}"}, allow_redirects=False,
                          json={"model": s["ai_model"], "messages": [{"role": "system", "content": RULES},
                                                                     {"role": "user", "content": f"{task}\n\n事实：\n{facts}"}]})
    except requests.RequestException as e:
        raise RuntimeError(f"连不上大模型接口（{type(e).__name__}）") from None  # 不带原始信息，避免泄露密钥
    if r.status_code != 200:
        raise RuntimeError({401: "密钥无效", 402: "账户余额不足", 404: "接口地址或模型名不对", 429: "请求太频繁或额度用完"}.get(
            r.status_code, f"接口返回错误 {r.status_code}"))
    try:
        return r.json()["choices"][0]["message"]["content"].strip()
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        raise RuntimeError("接口返回的内容看不懂，请确认它兼容 OpenAI 格式") from None
