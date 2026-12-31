"""政策消息：挑出国内政策新闻，归到主题，按发布级别和时间算热度。规则归类，不联网、不用大模型。"""

import math
import re
from datetime import datetime

import pandas as pd

from app.news.themes import BY_NAME, GENERIC, THEMES

HALF_LIFE = 7.0  # 热度每 7 天减半
LEVELS = {4: "中央", 3: "国务院和人大", 2: "部委", 1: "地方和交易所"}
CENTRAL = re.compile("中共中央|党中央|中央政治局|政治局会议|中央经济工作会议|中央财经委|习近平|中央深改委|全面深化改革委员会|中央农村工作会议|中央一号文件|五中全会|四中全会")
STATE = re.compile("国务院(?!国资委)|国办|国常会|全国人大|李强|政府工作报告|国家发展规划法|草案|两会")
MINISTRY = re.compile(
    "国家发展改革委|国家发改委|发改委|工业和信息化部|工信部|财政部|商务部|科技部|农业农村部|住房城乡建设部|住建部|自然资源部|生态环境部|交通运输部|水利部|文化和旅游部|文旅部|"
    "国家卫生健康委|卫健委|国家医保局|医保局|药监局|国家能源局|能源局|国家数据局|网信办|央行|中国人民银行|人民银行|金融监管总局|证监会|国资委|市场监管总局|税务总局|海关总署|"
    "国家统计局|人力资源社会保障部|人社部|教育部|民政部|公安部|国家航天局|中国民航局|民航局|国家铁路局|国铁集团|国家知识产权局|体育总局|国家林草局|应急管理部|国家粮食和物资储备局|"
    "国家烟草专卖局|外汇局|[两二三四五六七八九十]+(?:个)?部门|[两三四五六七八九十]+部委|\\d+部门|国新办|国家疾控局|国防部|司法部|最高法|最高检|外交部")
REGION = ("(?:北京|上海|天津|重庆|广东|深圳|广州|江苏|浙江|杭州|安徽|合肥|福建|山东|河南|河北|湖北|武汉|湖南|四川|成都|陕西|西安|辽宁|吉林|黑龙江|"
                   "江西|山西|云南|贵州|广西|海南|甘肃|青海|宁夏|新疆|西藏|内蒙古|雄安|粤港澳)(?:省|市|自治区)?")
LOCAL = re.compile(f"^《?{REGION}|上交所|深交所|北交所|上海证券交易所|深圳证券交易所")
LOCAL_FIRM = re.compile("股份|集团|公司|茅台|银行|钢铁|宅地|IPO|基金|上市审核|涨|跌")
MEASURE = re.compile("印发|发布|出台|意见|方案|规划|条例|办法|草案|通知|政策|行动计划|细则|纲要|若干措施|召开|部署|推进|推动|支持|加快|加强|建设|试点|实施|促进|明确|指南|规则|立法|启动|力争|打造|鼓励|批准|认定|规范|扩大|到20\\d\\d年")
DATA = re.compile("同比|环比|截至|数据显示|统计局|达到|\\d+(?:\\.\\d+)?%")
FOREIGN = re.compile(
    "^美(?![丽好的])|伊美|国际人士|多国|全球多地|驻外|\\d国|美国|美联储|美军|美以|美方|美财|美媒|特朗普|白宫|欧盟|欧洲|欧央行|英国|法国|德国|日本|韩国|朝鲜|印度|印尼|俄罗斯|俄方|俄|乌克兰|以色列|伊朗|古巴|沙特|也门|巴西|加拿大|澳大利亚|墨西哥|"
    "土耳其|匈牙利|意大利|西班牙|瑞士|越南|泰国|老挝|缅甸|柬埔寨|新加坡|马来西亚|菲律宾|联合国|北约|委内瑞拉|叙利亚|加沙|黎巴嫩|巴基斯坦|阿富汗|埃及|南非|非洲|巴拿马|克里姆林宫|"
    "哈萨克斯坦|波兰|荷兰|瑞典|挪威|芬兰|丹麦|格陵兰|希腊|阿根廷|智利|哥伦比亚|秘鲁|港股|香港|澳门|新西兰|巴以|哈马斯|卡塔尔|阿联酋|伊拉克")
CEREMONY = re.compile("会见|会谈|致电|贺信|贺电|慰问|逝世|致辞|同.{0,12}通电话|出席|吊唁|任免|外交部发言人|特使|访华|国事访问|联播快讯|国际新闻|天气|预警|节气|事故|火灾|地震|台风|强降雨|寒潮|受灾|救援|致敬|追授|纪录片|开播|颁奖|从严治党|反腐|党纪|依规治党|政治培训|学习教育|党旗|宣讲|宣介会|读者会|长征|革命|"
                      "红色|央视快评|履职故事|中国队|冬奥会|亚运会|彩排|贺新春|迎新春|马年|烈士|受贿|公诉|职务调整|议国是|暖心一瞬|见义勇为|七一勋章|劳动者之歌|政协委员|评论员文章|考察站|委员长会议|主席团|代表团审议|"
                      "中国年|春天里的中国|求是|多边主义|政协主席会议|研讨班|伟大复兴|自信的中国|列席代表|公祭|诞辰|全会精神|李希|蔡奇|韩正|平安中国|体育赛事|代表大会|民建|出版发行|党建|"
                      "党日|治党|纪律检查|记者见面会|海采|春节联欢|群众乐享")
OPINION = re.compile("^(?:机构|专家|分析|券商|研报|经济日报|人民日报|新华社|中信|中金|华泰)|首席|解读：|ETF|概念股|涨停|板块|个股|开盘|收盘|午评|早盘|盘中|盘前|龙头|指数[跌涨]|主力|资金流|\\?|？")
COMPANY = re.compile("^[^：:，,《“【]{2,12}[：:]")
MEETING = re.compile("常务会议|政治局|经济工作会议|调研|委员长会议|记者会")
TITLE, LEAD = 3.0, 1.0  # 命中标题、命中导语的分量
NEED = 2.0  # 至少一次标题命中，或导语命中两个词


def _issuer(title: str) -> int:
    for level, rx in ((4, CENTRAL), (3, STATE), (2, MINISTRY), (1, LOCAL)):
        if rx.search(title):
            return level
    return 0


def _official(head: str) -> bool:
    """标题冒号前的部分是不是发布单位，如“国家能源局：”“上海：”。“上海医药：”不是。"""
    return _issuer(head) > 1 or bool(re.fullmatch(f"《?{REGION}[：:]|.*(?:委|厅|局|政府|会议)[：:]", head) and _issuer(head))


def level(title: str, source: str = "") -> int:
    """国内政策消息的发布级别，4 最高；0 表示不是政策消息（公司新闻、海外新闻、礼宾活动、盘面评论）。"""
    if CEREMONY.search(title) or FOREIGN.search(title):
        return 0
    k = _issuer(title)
    head = COMPANY.match(title)
    official = bool(head and _official(head.group()))
    if k == 1 and not official and LOCAL_FIRM.search(title):
        k = 0
    if source == "新闻联播":  # 能上新闻联播的国内经济报道，至少按部委级看待
        return max(k, 2)
    if not official and (head or OPINION.search(title)):  # “某某公司：……”、盘面评论
        return 0
    named = official or MEASURE.search(title) or (k > 1 and DATA.search(title))  # “国家能源局：……”或有具体举措、数据
    return k if named else 0


# 标题和导语都看不出主题时，按发布部门归类
DEPARTMENTS = tuple((re.compile(k), v) for k, v in (
    ("能源局", "新能源与电力"), ("卫生健康委|卫健委|医保局|药监局|疾控局", "医药与医疗"), ("农业农村部|粮食和物资", "农业与粮食"),
    ("交通运输部|铁路局|国铁|水利部", "基建、交通与水利"), ("民航局", "低空经济与航空"), ("住房城乡建设部|住建部", "房地产"), ("生态环境部|林草局", "环保与碳中和"),
    ("数据局|网信办", "数字经济与网络安全"), ("航天局", "商业航天"), ("证监会|上交所|深交所|北交所", "资本市场"), ("国资委", "国企改革"),
    ("人民银行|央行|金融监管总局|财政部|税务总局|外汇局", "货币与财政"), ("教育部|民政部|人力资源社会保障部|人社部", "人口与民生"), ("海关总署", "外贸与开放"),
    ("文化和旅游部|文旅部|体育总局", "文化旅游与体育"), ("市场监管总局", "市场监管与营商环境"), ("知识产权局|科技部", "未来产业与科技创新"),
    ("统计局", "宏观经济")))


def themes(title: str, summary: str = "") -> dict[str, float]:
    """提到的主题 → 分量，从高到低。没有命中返回空。"""
    text = re.sub(r"^.*?(?:央视网消息|财联社\d+月\d+日电|】)", "", summary or "", count=1)
    unclear = MEETING.search(title) or all(_hits(t.words, title) < 1 for t in THEMES)
    lead = text[:400 if unclear else 160]  # 标题看不出内容的，多读一些
    out = {}
    for t in THEMES:
        s = TITLE * _hits(t.words, title) + LEAD * (_count(t.words, lead) if unclear else min(_hits(t.words, lead), 3))
        if s >= NEED:
            out[t.name] = s
    if not out and (name := next((v for k, v in DEPARTMENTS if k.search(title)), "")):
        out[name] = NEED
    return dict(sorted(out.items(), key=lambda x: -x[1]))


def _hits(words: tuple[str, ...], text: str) -> float:
    """命中的词数。较长的词更具体，分量略高；被更长的词包含的不重复算。"""
    found = [w for w in words if w in text]
    found = [w for w in found if not any(w != x and w in x for x in found)]
    return sum(0.6 if w in GENERIC else 1 + min(len(w) - 2, 4) * 0.1 for w in found)


def classify(d: pd.DataFrame) -> pd.DataFrame:
    """d：news 表的行。返回其中的政策消息，附 level、themes（主题 → 分量）、main（最主要的主题，可能为空）。"""
    d = d.assign(level=[level(t, s) for t, s in zip(d["title"], d["source"])])
    d = d[d["level"] > 0].copy()
    d["themes"] = [themes(t, s) for t, s in zip(d["title"], d["summary"])]
    d["main"] = [next(iter(x), "") for x in d["themes"]]
    return d


def _same(title: str) -> str:
    """同一件事常被多家转载，用去掉标点后的前 14 个字判断。"""
    return re.sub(r"[^\w]", "", title)[:14]


def heat(d: pd.DataFrame, now: datetime, top: int = 5) -> list[dict]:
    """各主题热度：级别 × 时间衰减之和，重复报道只算一次，每条消息最多计入两个主题。"""
    out: dict[str, dict] = {}
    seen = set()
    for r in d.sort_values(["level", "time"], ascending=False).itertuples():
        if not r.themes or _same(r.title) in seen:
            continue
        seen.add(_same(r.title))
        age = max((now - r.time).total_seconds() / 86400, 0)
        w = r.level * math.exp(-math.log(2) * age / HALF_LIFE)
        best = max(r.themes.values())
        for name in list(r.themes)[:2]:
            t = out.setdefault(name, {"theme": name, "heat": 0.0, "items": []})
            share = r.themes[name] / best
            t["heat"] += w * share
            t["items"].append({"title": r.title, "url": r.url, "source": r.source, "time": f"{r.time:%Y-%m-%d %H:%M}", "level": LEVELS[r.level],
                               "_w": w * share})
    for t in out.values():
        t["count"] = len(t["items"])
        t["heat"] = round(t["heat"], 2)
        t["items"] = [{k: v for k, v in x.items() if k != "_w"} for x in sorted(t["items"], key=lambda x: -x["_w"])[:top]]
        t |= {"concepts": BY_NAME[t["theme"]].concepts, "industries": BY_NAME[t["theme"]].industries}
    return sorted(out.values(), key=lambda t: -t["heat"])


def _count(words: tuple[str, ...], text: str) -> float:
    """命中的总次数，同一个词最多算 3 次。"""
    found = [w for w in words if w in text]
    found = [w for w in found if not any(w != x and w in x for x in found)]
    return sum((0.6 if w in GENERIC else 1) * min(text.count(w), 3) for w in found)
