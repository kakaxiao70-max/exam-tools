"""赔率全自动拉取与雷速文本一键智能解析器（告别手动逐格填盘）。

三大免手敲通道：
1. 官方公开接口通道 (`TheOddsAPIClient`)：接入 `https://the-odds-api.com/` (免费档每月 500 次请求)，
   原生优先拉取 **Pinnacle（平博）** 的实时 `1X2 胜平负` + `亚盘 Spreads` + `大小球 Totals`；
2. 雷速/网页复制粘贴 0.1 秒智能解析 (`parse_pasted_odds_text`)：
   支持在雷速三合一页/亚盘页/欧赔页直接框选复制（甚至 `Ctrl+A` 整页复制自动定位『平博』行），
   自动将『受半球/一球 -> +0.75』『受一球/球半 -> +1.25』『3/3.5 -> 3.25』及香港盘净水位（`0.76 -> 1.76`）精准填入全部 12 个字段；
3. 体彩在售盘口自动带入 (`autofill_from_upcoming_fixture`)：
   当所选主客队命中今日体彩待赛列表时，自动预填实时欧赔。
"""


from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any
import unicodedata
import requests

from .schema import to_bjt_aware
from .sporttery_realtime import UpcomingFixture

logger = logging.getLogger(__name__)

ALLOWED_AH_GRID = [
    -2.5, -2.25, -2.0, -1.75, -1.5, -1.25, -1.0, -0.75, -0.5, -0.25,
    0.0,
    0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5,
]
ALLOWED_OU_GRID = [1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5, 3.75, 4.0]

# 中文亚盘标准词根 -> 绝对值档位
CN_AH_MAGNITUDE: dict[str, float] = {
    "两球半/三球": 2.75,
    "两球/两球半": 2.25,
    "球半/两球": 1.75,
    "球半/两": 1.75,
    "一球/球半": 1.25,
    "一/球半": 1.25,
    "半球/一球": 0.75,
    "半/一": 0.75,
    "平手/半球": 0.25,
    "平/半": 0.25,
    "两球半": 2.5,
    "两球": 2.0,
    "二球": 2.0,
    "球半": 1.5,
    "一球": 1.0,
    "半球": 0.5,
    "平手": 0.0,
}

# 常见菠菜机构名称（用于在整页粘贴文本中精准截取『平博』段落）
OTHER_BOOKMAKERS_RE = re.compile(
    r"(皇冠|Bet365|365|威廉希尔|威廉|立博|利记|韦德|澳彩|澳门|易胜博|明陞|金宝博|盈禾|10BET|12BET|188BET|竞彩官方|香港马会|Interwetten|Bwin)",
    re.IGNORECASE,
)

# 赛事代码/中文简称 -> The Odds API 官方 sport_key 映射
SPORT_KEY_MAP: dict[str, list[str]] = {
    "E0": ["soccer_epl"],
    "英超": ["soccer_epl"],
    "E1": ["soccer_efl_champ"],
    "英冠": ["soccer_efl_champ"],
    "SP1": ["soccer_spain_la_liga"],
    "西甲": ["soccer_spain_la_liga"],
    "D1": ["soccer_germany_bundesliga"],
    "德甲": ["soccer_germany_bundesliga"],
    "D2": ["soccer_germany_bundesliga2"],
    "德乙": ["soccer_germany_bundesliga2"],
    "I1": ["soccer_italy_serie_a"],
    "意甲": ["soccer_italy_serie_a"],
    "F1": ["soccer_france_ligue_one"],
    "法甲": ["soccer_france_ligue_one"],
    "N1": ["soccer_netherlands_eredivisie"],
    "荷甲": ["soccer_netherlands_eredivisie"],
    "P1": ["soccer_portugal_primeira_liga"],
    "葡超": ["soccer_portugal_primeira_liga"],
    "JPN": ["soccer_japan_j_league"],
    "日职": ["soccer_japan_j_league"],
    "韩职": ["soccer_korea_kleague1"],
    "BRA": ["soccer_brazil_campeonato"],
    "巴甲": ["soccer_brazil_campeonato"],
    "USA": ["soccer_usa_mls"],
    "美职": ["soccer_usa_mls"],
    "澳超": ["soccer_australia_aleague"],
    "沙职": ["soccer_saudi_arabia_pro_league"],
    "阿甲": ["soccer_argentina_primera_division"],
    "ARG": ["soccer_argentina_primera_division"],
    "SWE": ["soccer_sweden_allsvenskan"],
    "瑞超": ["soccer_sweden_allsvenskan"],
    "NOR": ["soccer_norway_eliteserien"],
    "挪超": ["soccer_norway_eliteserien"],
    "解放者杯": ["soccer_conmebol_copa_libertadores"],
    "欧冠": ["soccer_uefa_champs_league"],
    "欧罗巴": ["soccer_uefa_europa_league"],
    "欧协联": ["soccer_uefa_europa_conference_league"],
    "世界杯": ["soccer_fifa_world_cup"],
    "欧国联": ["soccer_uefa_nations_league"],
    "世预赛": [
        "soccer_fifa_world_cup_qualifiers_europe",
        "soccer_fifa_world_cup_qualifiers_south_america",
    ],
}

# 中英主流俱乐部与国家队双向标准化词典（供中文引擎库无缝匹配 The Odds API 英文队名）
CN_TO_EN_TEAM_ALIASES: dict[str, list[str]] = {
    # 英超
    "阿森纳": ["arsenal"],
    "曼城": ["manchester city", "man city"],
    "曼彻斯特城": ["manchester city", "man city"],
    "利物浦": ["liverpool"],
    "切尔西": ["chelsea"],
    "曼联": ["manchester united", "man utd"],
    "曼彻斯特联": ["manchester united", "man utd"],
    "热刺": ["tottenham", "tottenham hotspur"],
    "托特纳姆热刺": ["tottenham", "tottenham hotspur"],
    "纽卡斯尔": ["newcastle", "newcastle united"],
    "维拉": ["aston villa"],
    "阿斯顿维拉": ["aston villa"],
    "布莱顿": ["brighton"],
    "布赖顿": ["brighton"],
    "纽卡斯尔联": ["newcastle", "newcastle united"],
    "伯恩利": ["burnley"],
    "莱切斯特城": ["leicester"],
    "莱斯特城": ["leicester"],
    "赫尔城": ["hull"],
    "谢菲尔德联": ["sheffield utd", "sheffield united"],
    "卢顿": ["luton"],
    "西汉姆联": ["west ham"],
    "伯恩茅斯": ["bournemouth"],
    "富勒姆": ["fulham"],
    "水晶宫": ["crystal palace"],
    "布伦特福德": ["brentford"],
    "埃弗顿": ["everton"],
    "诺丁汉森林": ["nottingham forest"],
    "伍尔弗汉普顿": ["wolverhampton", "wolves"],
    "狼队": ["wolverhampton", "wolves"],
    "桑德兰": ["sunderland"],
    "利兹联": ["leeds"],
    "南安普敦": ["southampton"],
    "米德尔斯堡": ["middlesbrough"],
    "伊普斯维奇": ["ipswich"],
    "考文垂": ["coventry"],
    "普雷斯顿": ["preston", "preston north end"],
    "西布朗": ["west brom", "west bromwich"],
    "诺维奇": ["norwich"],
    "沃特福德": ["watford"],
    "布莱克本": ["blackburn"],
    "斯托克城": ["stoke", "stoke city"],
    "斯旺西": ["swansea"],
    "女王公园巡游者": ["qpr", "queens park rangers"],
    "米尔沃尔": ["millwall"],
    "谢周三": ["sheffield wednesday", "sheffield wed"],
    "布里斯托尔城": ["bristol city"],
    "朴茨茅斯": ["portsmouth"],
    "卡迪夫城": ["cardiff"],
    "德比郡": ["derby", "derby county"],
    "牛津联": ["oxford", "oxford united"],
    "普利茅斯": ["plymouth"],
    # 西甲
    "皇马": ["real madrid"],
    "皇家马德里": ["real madrid"],
    "巴萨": ["barcelona"],
    "巴塞罗那": ["barcelona"],
    "马竞": ["atletico madrid"],
    "马德里竞技": ["atletico madrid"],
    "毕尔巴鄂": ["athletic bilbao", "athletic club"],
    "毕尔巴鄂竞技": ["athletic bilbao", "athletic club"],
    "皇家社会": ["real sociedad"],
    "比利亚雷亚尔": ["villarreal"],
    "贝蒂斯": ["real betis"],
    "皇家贝蒂斯": ["real betis"],
    "维戈塞尔塔": ["celta vigo", "celta"],
    "塞维利亚": ["sevilla"],
    "赫罗纳": ["girona"],
    "瓦伦西亚": ["valencia"],
    "巴伦西亚": ["valencia"],
    "奥萨苏纳": ["osasuna"],
    "巴列卡诺": ["rayo vallecano", "vallecano"],
    "阿拉维斯": ["alaves", "deportivo alaves"],
    "赫塔费": ["getafe"],
    "西班牙人": ["espanyol", "espanol"],
    "马洛卡": ["mallorca"],
    "埃尔切": ["elche"],
    "拉斯帕尔马斯": ["las palmas"],
    "皇家奥维耶多": ["real oviedo", "oviedo"],
    # 德甲
    "拜仁": ["bayern munich", "bayern munchen"],
    "拜仁慕尼黑": ["bayern munich", "bayern munchen"],
    "勒沃库森": ["bayer leverkusen", "leverkusen"],
    "多特蒙德": ["borussia dortmund", "dortmund"],
    "莱比锡红牛": ["rb leipzig", "leipzig"],
    "斯图加特": ["vfb stuttgart", "stuttgart"],
    "法兰克福": ["eintracht frankfurt", "frankfurt"],
    "弗赖堡": ["freiburg"],
    "霍芬海姆": ["hoffenheim"],
    "美因茨": ["mainz"],
    "门兴": ["borussia monchengladbach", "gladbach", "monchengladbach"],
    "门兴格拉德巴赫": ["borussia monchengladbach", "gladbach", "monchengladbach"],
    "沃尔夫斯堡": ["wolfsburg"],
    "奥格斯堡": ["augsburg"],
    "圣保利": ["st pauli", "fc st pauli"],
    "波鸿": ["bochum"],
    "基尔": ["holstein kiel", "kiel"],
    "不来梅": ["werder bremen"],
    "云达不来梅": ["werder bremen"],
    "海登海姆": ["heidenheim"],
    "纽伦堡": ["nurnberg", "nuernberg"],
    "柏林联合": ["union berlin"],
    "汉堡": ["hamburger", "hamburg"],
    "科隆": ["koln", "cologne"],
    "帕德博恩": ["paderborn"],
    "沙尔克04": ["schalke"],
    "埃尔沃斯堡": ["elversberg"],
    "比勒费尔德": ["arminia bielefeld", "bielefeld"],
    "德累斯顿": ["dynamo dresden", "dresden"],
    "汉诺威96": ["hannover", "hannover 96"],
    "卡尔斯鲁厄": ["karlsruher", "karlsruhe"],
    "杜塞尔多夫": ["fortuna dusseldorf", "dusseldorf"],
    "柏林赫塔": ["hertha berlin", "hertha bsc", "hertha"],
    "凯泽斯劳滕": ["kaiserslautern"],
    "达姆施塔特": ["darmstadt", "darmstadt 98"],
    "布伦瑞克": ["eintracht braunschweig", "braunschweig"],
    "马格德堡": ["magdeburg"],
    "菲尔特": ["greuther furth", "furth"],
    "普鲁士明斯特": ["preussen munster", "munster"],
    "莫尔德": ["molde"],
    "维京": ["viking"],
    "特尔斯达": ["telstar"],
    "阿尔梅勒城": ["almere city", "almere"],
    "东京FC": ["fc tokyo", "tokyo"],
    "FC东京": ["fc tokyo", "tokyo"],
    "格罗宁根": ["groningen"],
    "威廉二世": ["willem ii"],
    "威尼斯": ["venezia"],
    "布雷斯特": ["brest"],
    "巴黎FC": ["paris fc"],
    "莱万特": ["levante"],
    "麦克阿瑟FC": ["macarthur"],
    "中央海岸水手": ["central coast mariners"],
    # 意甲
    "国际米兰": ["inter milan", "internazionale"],
    "国米": ["inter milan"],
    "AC米兰": ["ac milan", "milan"],
    "尤文图斯": ["juventus"],
    "那不勒斯": ["napoli"],
    "亚特兰大": ["atalanta"],
    "罗马": ["as roma", "roma"],
    "拉齐奥": ["lazio"],
    "佛罗伦萨": ["fiorentina"],
    "博洛尼亚": ["bologna"],
    "都灵": ["torino"],
    "科莫": ["como"],
    "帕尔马": ["parma"],
    "萨索洛": ["sassuolo"],
    "卡利亚里": ["cagliari"],
    "乌迪内斯": ["udinese"],
    "热那亚": ["genoa"],
    "莱切": ["lecce"],
    "维罗纳": ["verona", "hellas verona"],
    "克雷莫纳": ["cremonese"],
    # 法甲 & 欧战主流
    "巴黎圣曼": ["paris saint germain", "psg", "paris sg"],
    "巴黎圣日尔曼": ["paris saint germain", "psg", "paris sg"],
    "摩纳哥": ["as monaco", "monaco"],
    "马赛": ["marseille"],
    "里尔": ["lille"],
    "里昂": ["lyon"],
    "雷恩": ["rennes"],
    "尼斯": ["nice"],
    "朗斯": ["lens", "rc lens"],
    "斯特拉斯堡": ["strasbourg"],
    "欧塞尔": ["auxerre"],
    "图卢兹": ["toulouse"],
    "南特": ["nantes"],
    "昂热": ["angers"],
    "勒阿弗尔": ["le havre"],
    "洛里昂": ["lorient"],
    "阿贾克斯": ["ajax"],
    "埃因霍温": ["psv eindhoven", "psv"],
    "PSV埃因霍温": ["psv eindhoven", "psv"],
    "费耶诺德": ["feyenoord"],
    "阿尔克马尔": ["az alkmaar", "az"],
    "奈梅亨": ["nec nijmegen", "nec"],
    "特温特": ["fc twente", "twente"],
    "海伦芬": ["heerenveen", "sc heerenveen"],
    "前进之鹰": ["go ahead eagles"],
    "坎布尔": ["cambuur", "sc cambuur"],
    "乌得勒支": ["fc utrecht", "utrecht"],
    "兹沃勒": ["pec zwolle", "zwolle"],
    "鹿特丹斯巴达": ["sparta rotterdam"],
    "福图纳锡塔德": ["fortuna sittard"],
    "布雷达": ["nac breda"],
    "赫拉克勒斯": ["heracles"],
    "本菲卡": ["benfica", "sl benfica"],
    "波尔图": ["porto", "fc porto"],
    "葡萄牙体育": ["sporting lisbon", "sporting cp"],
    "里斯本竞技": ["sporting lisbon", "sporting cp"],
    "布拉加": ["sc braga", "braga"],
    "吉马良斯": ["vitoria guimaraes", "vitoria sc"],
    "法马利康": ["famalicao"],
    "里奥阿维": ["rio ave"],
    "吉维森特": ["gil vicente"],
    "圣克拉拉": ["santa clara"],
    "摩雷伦斯": ["moreirense"],
    "阿尔维卡": ["alverca"],
    "阿马多拉": ["estrela", "estrela amadora"],
    "埃斯托里尔": ["estoril"],
    "阿罗卡": ["arouca"],
    "罗德兹": ["rodez"],
    "奥勒松": ["aalesund", "aalesunds"],
    "凯尔特人": ["celtic"],
    "流浪者": ["rangers"],
    "格拉斯哥流浪": ["rangers"],
    "萨格勒布迪纳摩": ["dinamo zagreb"],
    "奥林匹亚科斯": ["olympiacos", "olympiakos"],
    "比尔森": ["viktoria plzen", "plzen"],
    "比尔森胜利": ["viktoria plzen", "plzen"],
    "布拉格斯巴达": ["sparta prague"],
    "布拉格斯拉维亚": ["slavia prague"],
    "格拉茨风暴": ["sturm graz"],
    "比亚韦斯托克": ["jagiellonia"],
    "雅盖隆": ["jagiellonia"],
    "贝西克塔斯": ["besiktas"],
    "贝尔谢巴工人": ["beer sheva", "hapoel beer sheva"],
    "萨尔茨堡": ["salzburg"],
    "萨尔茨堡红牛": ["salzburg"],
    "阿拉拉特亚美尼亚": ["ararat armenia", "ararat"],
    "波兹南莱赫": ["lech poznan"],
    "索非亚列夫斯基": ["levski sofia"],
    "克里特OFI": ["ofi crete"],
    "安德莱赫特": ["anderlecht"],
    "托伦斯": ["torreense"],
    "费伦茨瓦罗斯": ["ferencvaros"],
    "采列": ["celje"],
    "奥莫尼亚": ["omonoia"],
    "利勒斯特罗姆": ["lillestrom"],
    "图恩": ["thun"],
    "加拉塔萨雷": ["galatasaray"],
    "费内巴切": ["fenerbahce"],
    "圣吉罗斯": ["union st gilloise", "union saint gilloise", "royale union"],
    "布鲁日": ["club brugge"],
    "哥本哈根": ["fc copenhagen", "kobenhavn"],
    "博德闪耀": ["bodo glimt"],
    "中日德兰": ["midtjylland"],
    "马尔默": ["malmo"],
    "佐加顿斯": ["djurgarden"],
    "巴塞尔": ["basel"],
    "年轻人": ["young boys"],
    "卢加诺": ["lugano"],
    "华沙莱吉亚": ["legia warsaw", "legia"],
    "帕纳辛纳科斯": ["panathinaikos"],
    "塞萨洛尼基": ["paok"],
    "雅典AEK": ["aek athens"],
    "阿德莱德联": ["adelaide united"],
    "奥克兰FC": ["auckland", "auckland fc"],
    "墨尔本城": ["melbourne city"],
    "墨尔本胜利": ["melbourne victory"],
    "悉尼FC": ["sydney fc"],
    "西悉尼流浪者": ["western sydney", "western sydney wanderers"],
    "西悉尼漫步者": ["western sydney", "western sydney wanderers"],
    "珀斯光荣": ["perth glory"],
    "惠灵顿凤凰": ["wellington phoenix"],
    "布里斯班狮吼": ["brisbane roar"],
    "纽卡斯尔喷气机": ["newcastle jets"],
    "西部联": ["western united"],
    # 亚洲/美洲主流
    "神户胜利船": ["vissel kobe"],
    "广岛三箭": ["sanfrecce hiroshima"],
    "町田泽维亚": ["machida zelvia"],
    "大阪钢巴": ["gamba osaka"],
    "大阪樱花": ["cerezo osaka"],
    "鹿岛鹿角": ["kashima antlers"],
    "横滨水手": ["yokohama f marinos", "yokohama marinos"],
    "川崎前锋": ["kawasaki frontale"],
    "浦和红钻": ["urawa red diamonds", "urawa reds"],
    "名古屋鲸鱼": ["nagoya grampus"],
    "名古屋鲸八": ["nagoya grampus"],
    "冈山绿雉": ["fagiano okayama", "okayama"],
    "水户蜀葵": ["mito hollyhock"],
    "新潟天鹅": ["albirex niigata", "niigata"],
    "新泻天鹅": ["albirex niigata", "niigata"],
    "福冈黄蜂": ["avispa fukuoka"],
    "柏太阳神": ["kashiwa reysol"],
    "京都不死鸟": ["kyoto sanga"],
    "湘南海洋": ["shonan bellmare"],
    "东京绿茵": ["tokyo verdy"],
    "蔚山HD": ["ulsan", "ulsan hd"],
    "全北现代": ["jeonbuk", "jeonbuk motors"],
    "浦项制铁": ["pohang steelers", "pohang"],
    "首尔FC": ["fc seoul", "seoul"],
    "江原FC": ["gangwon", "gangwon fc"],
    "仁川联": ["incheon united", "incheon"],
    "光州FC": ["gwangju", "gwangju fc"],
    "安养FC": ["anyang", "fc anyang"],
    "济州联": ["jeju united", "jeju"],
    "水原FC": ["suwon fc"],
    "大邱FC": ["daegu", "daegu fc"],
    "帕尔梅拉斯": ["palmeiras"],
    "弗拉门戈": ["flamengo"],
    "博塔弗戈": ["botafogo"],
    "圣保罗": ["sao paulo"],
    "科林蒂安": ["corinthians"],
    "国际队": ["internacional"],
    "米内罗竞技": ["atletico mineiro"],
    "格雷米奥": ["gremio"],
    # 国家队
    "法国": ["france"],
    "西班牙": ["spain"],
    "英格兰": ["england"],
    "阿根廷": ["argentina"],
    "巴西": ["brazil"],
    "德国": ["germany"],
    "葡萄牙": ["portugal"],
    "荷兰": ["netherlands"],
    "意大利": ["italy"],
    "比利时": ["belgium"],
    "克罗地亚": ["croatia"],
    "摩洛哥": ["morocco"],
    "日本": ["japan"],
    "韩国": ["south korea", "korea republic"],
    "中国": ["china"],
    "美国": ["usa", "united states"],
    "哥伦比亚": ["colombia"],
    "乌拉圭": ["uruguay"],
    "澳大利亚": ["australia"],
    "伊朗": ["iran"],
    "沙特": ["saudi arabia"],
}


@dataclass
class ParsedOddsBundle:
    """标准化自动填盘数据包（所有水位均已统一换算为十进制含本赔率，亚盘线均为『主队视角』）。"""

    source_label: str = ""
    open_1x2: tuple[float, float, float] | None = None
    live_1x2: tuple[float, float, float] | None = None
    open_ah_line: float | None = None
    live_ah_line: float | None = None
    live_ah_odds: tuple[float, float] | None = None
    live_ou_line: float | None = None
    live_ou_odds: tuple[float, float] | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def has_any(self) -> bool:
        return any(
            x is not None
            for x in (
                self.open_1x2,
                self.live_1x2,
                self.open_ah_line,
                self.live_ah_line,
                self.live_ah_odds,
                self.live_ou_line,
                self.live_ou_odds,
            )
        )


def _snap_to_grid(val: float, grid: list[float]) -> float:
    return min(grid, key=lambda g: abs(g - val))


def _to_decimal_pair(w1: float, w2: float) -> tuple[float, float] | None:
    """自动识别香港盘净水位（如 0.76 / 0.91）并加 1 转为十进制含本赔率（1.76 / 1.91）。"""
    if 0.35 <= w1 <= 1.42 and 0.35 <= w2 <= 1.42 and 1.45 <= (w1 + w2) <= 2.12:
        return (round(1.0 + w1, 3), round(1.0 + w2, 3))
    if 1.43 <= w1 <= 2.75 and 1.43 <= w2 <= 2.75 and 3.45 <= (w1 + w2) <= 4.15:
        return (round(w1, 3), round(w2, 3))
    return None


def parse_chinese_or_split_line(token: str) -> tuple[str, float] | None:
    """解析中文盘口词（如『受一球/球半』『半球』）或斜杠分盘（如『3/3.5』『-0.5/1』）。

    返回:
        `('ah', home_line)` 或 `('ou', total_line)`，无法识别返回 `None`。
    """
    t = (token or "").strip().replace(" ", "")
    if not t:
        return None

    # 1. 中文亚盘词（精确优先长词匹配）
    is_receive = t.startswith("受让") or t.startswith("受")
    core_cn = re.sub(r"^(受让|受|让)", "", t)
    if core_cn in CN_AH_MAGNITUDE:
        mag = CN_AH_MAGNITUDE[core_cn]
        if mag == 0.0:
            return ("ah", 0.0)
        signed = +mag if is_receive else -mag
        return ("ah", _snap_to_grid(signed, ALLOWED_AH_GRID))

    # 2. 显式大小球前缀（如『大3/3.5』『大小2.5/3』）
    m_ou_pref = re.match(r"^(?:大小|大|小)(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)$", t)
    if m_ou_pref:
        val = _eval_split_number(m_ou_pref.group(1))
        if val is not None and 1.5 <= val <= 4.5:
            return ("ou", _snap_to_grid(val, ALLOWED_OU_GRID))

    # 3. 显式带受字或正负号的数字亚盘（如『受0.5/1』『-1/1.5』『+1.25』）
    m_signed = re.match(r"^(受让|受|[+-])(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)$", t)
    if m_signed:
        pref, num_str = m_signed.group(1), m_signed.group(2)
        mag = _eval_split_number(num_str)
        if mag is not None and 0.0 <= mag <= 3.0:
            sign = 1.0 if pref in ("+", "受", "受让") else -1.0
            return ("ah", _snap_to_grid(sign * mag if mag > 0 else 0.0, ALLOWED_AH_GRID))

    # 4. 无符号纯数字或斜杠分盘（如『3/3.5』『2.5/3』『0.5/1』『2.75』）
    m_plain = re.match(r"^(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)$", t)
    if m_plain:
        val = _eval_split_number(m_plain.group(1))
        if val is None:
            return None
        # >= 1.75 且在 [1.75, 4.25] 的无符号盘口在三合一/大小球页中为大小球线
        if 1.75 <= val <= 4.25 and abs(val * 4 - round(val * 4)) < 1e-6:
            return ("ou", _snap_to_grid(val, ALLOWED_OU_GRID))
        # <= 1.5 的无符号季度盘口（如 0 / 0/0.5 / 0.5/1）默认为主让亚盘
        if 0.0 <= val <= 1.5 and abs(val * 4 - round(val * 4)) < 1e-6:
            return ("ah", _snap_to_grid(-val if val > 0 else 0.0, ALLOWED_AH_GRID))

    return None


def _eval_split_number(s: str) -> float | None:
    if "/" in s:
        parts = s.split("/")
        if len(parts) != 2:
            return None
        try:
            a, b = float(parts[0]), float(parts[1])
            return 0.5 * (a + b)
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def _extract_bookmaker_focus_text(raw_text: str) -> tuple[str, str]:
    """若用户整页复制了多机构表格，自动截取所有『平博/Pinnacle』（或次选『皇冠/365』）行段合并。"""
    for bm_kw, bm_label in (("平博", "平博 Pinnacle"), ("pinnacle", "平博 Pinnacle"), ("皇冠", "皇冠 Crown"), ("bet365", "Bet365")):
        matches = list(re.finditer(re.escape(bm_kw), raw_text, flags=re.IGNORECASE))
        if matches:
            chunks: list[str] = []
            for m in matches:
                tail = raw_text[m.end() : m.end() + 320]
                nxt = OTHER_BOOKMAKERS_RE.search(tail)
                seg = tail[: nxt.start()] if nxt else tail
                chunks.append(seg)
            return ("\n".join(chunks), f"雷速粘贴解析 ({bm_label})")
    return (raw_text, "雷速/网页粘贴智能解析")


def parse_pasted_odds_text(raw_text: str) -> ParsedOddsBundle:
    """从用户复制粘贴的任意雷速平博行或整页文本中，一站式提取欧赔初/临、亚盘初/临（含受让正负号+含本换算）与大小球。"""
    clean_input = (raw_text or "").strip()
    if not clean_input:
        return ParsedOddsBundle()

    work_text, src_label = _extract_bookmaker_focus_text(clean_input)
    bundle = ParsedOddsBundle(source_label=src_label)

    # 预处理：剔除时间戳（如 11-26 17:45）、返还率百分数（如 94.8%）、凯利指数标签干扰
    scrubbed = re.sub(r"\b\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}\b", " ", work_text)
    scrubbed = re.sub(r"\b\d{1,2}:\d{2}\b", " ", scrubbed)
    scrubbed = re.sub(r"\d+(?:\.\d+)?%", " ", scrubbed)

    # 1. 扫描所有『水位1 + 盘口词 + 水位2』三元组（覆盖亚盘与大小球）
    triplet_pat = re.compile(
        r"(\d+\.\d+)\s+"
        r"((?:受让|受|让|大小|大|小)?(?:两球半/三球|两球/两球半|球半/两球|球半/两|一球/球半|一/球半|半球/一球|半/一|平手/半球|平/半|两球半|两球|二球|球半|一球|半球|平手|[+-]?\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?))"
        r"\s+(\d+\.\d+)"
    )

    ah_records: list[tuple[float, tuple[float, float], str]] = []  # (home_line, (dec_h, dec_a), tag_ctx)
    ou_records: list[tuple[float, tuple[float, float], str]] = []  # (ou_line, (dec_o, dec_u), tag_ctx)
    consumed_spans: list[tuple[int, int]] = []

    for m in triplet_pat.finditer(scrubbed):
        w1 = float(m.group(1))
        mid_tok = m.group(2)
        w2 = float(m.group(3))
        parsed_ln = parse_chinese_or_split_line(mid_tok)
        dec_pair = _to_decimal_pair(w1, w2)
        if parsed_ln is None or dec_pair is None:
            continue
        kind, line_val = parsed_ln
        ctx_window = scrubbed[max(0, m.start() - 12) : min(len(scrubbed), m.end() + 12)]
        tag = "live" if ("即" in ctx_window or "临" in ctx_window or "终" in ctx_window) else ("open" if "初" in ctx_window else "")
        consumed_spans.append((m.start(), m.end()))
        if kind == "ah":
            ah_records.append((line_val, dec_pair, tag))
        else:
            ou_records.append((line_val, dec_pair, tag))

    if ah_records:
        open_ah = next((r for r in ah_records if r[2] == "open"), ah_records[0])
        live_ah = next((r for r in reversed(ah_records) if r[2] == "live"), ah_records[-1])
        bundle.open_ah_line = open_ah[0]
        bundle.live_ah_line = live_ah[0]
        bundle.live_ah_odds = live_ah[1]
        bundle.notes.append(
            f"亚盘：初盘 `{bundle.open_ah_line:+.2f}` -> 临场 `{bundle.live_ah_line:+.2f}` "
            f"(含本水位 `{bundle.live_ah_odds[0]:.2f} / {bundle.live_ah_odds[1]:.2f}`)"
        )

    if ou_records:
        live_ou = next((r for r in reversed(ou_records) if r[2] == "live"), ou_records[-1])
        bundle.live_ou_line = live_ou[0]
        bundle.live_ou_odds = live_ou[1]
        bundle.notes.append(
            f"大小球：临场 `{bundle.live_ou_line:.2f}` "
            f"(含本水位 大 `{bundle.live_ou_odds[0]:.2f}` / 小 `{bundle.live_ou_odds[1]:.2f}`)"
        )

    # 2. 将已识别为亚盘/大小球的区间涂白，剩余浮点数扫描合法 1X2 欧赔三元组
    chars = list(scrubbed)
    for st_i, ed_i in consumed_spans:
        for k in range(st_i, ed_i):
            chars[k] = " "
    rem_text = "".join(chars)

    pat_1x2 = re.compile(r"(\d+\.\d+)\s+(\d+\.\d+)\s+(\d+\.\d+)")
    one_x_two_records: list[tuple[tuple[float, float, float], str]] = []
    for m in pat_1x2.finditer(rem_text):
        o1, o2, o3 = float(m.group(1)), float(m.group(2)), float(m.group(3))
        if not (1.03 <= o1 <= 50.0 and 2.10 <= o2 <= 22.0 and 1.03 <= o3 <= 50.0):
            continue
        inv_sum = (1.0 / o1) + (1.0 / o2) + (1.0 / o3)
        if not (0.98 <= inv_sum <= 1.22):
            continue
        ctx_window = rem_text[max(0, m.start() - 12) : min(len(rem_text), m.end() + 12)]
        tag = "live" if ("即" in ctx_window or "临" in ctx_window or "终" in ctx_window) else ("open" if "初" in ctx_window else "")
        one_x_two_records.append(((round(o1, 2), round(o2, 2), round(o3, 2)), tag))

    if one_x_two_records:
        open_1x2 = next((r for r in one_x_two_records if r[1] == "open"), one_x_two_records[0])
        live_1x2 = next((r for r in reversed(one_x_two_records) if r[1] == "live"), one_x_two_records[-1])
        bundle.open_1x2 = open_1x2[0]
        bundle.live_1x2 = live_1x2[0]
        bundle.notes.append(
            f"欧赔：初盘 `{bundle.open_1x2[0]:.2f}/{bundle.open_1x2[1]:.2f}/{bundle.open_1x2[2]:.2f}` "
            f"-> 临场 `{bundle.live_1x2[0]:.2f}/{bundle.live_1x2[1]:.2f}/{bundle.live_1x2[2]:.2f}`"
        )

    return bundle


def autofill_from_upcoming_fixture(fx: UpcomingFixture) -> ParsedOddsBundle:
    """从今日实时待赛对象（如中国体彩在售单关/串关盘口）提取自动预填包。"""
    b = ParsedOddsBundle(source_label=f"{fx.source_tag} ({fx.match_num_str})")
    if fx.had_odds:
        b.open_1x2 = fx.had_odds
        b.live_1x2 = fx.had_odds
        b.notes.append(f"已自动带入体彩实时胜平负：`{fx.had_odds[0]:.2f} / {fx.had_odds[1]:.2f} / {fx.had_odds[2]:.2f}`")
    return b


def _norm_en_name(s: str) -> str:
    folded = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()


def _team_matches_api_name(local_team: str, api_team_en: str) -> bool:
    api_norm = _norm_en_name(api_team_en)
    if not api_norm:
        return False
    # 1. 若本地本身是英文队名（五大联赛/日巴美长库）
    loc_norm = _norm_en_name(local_team)
    if loc_norm and (loc_norm == api_norm or loc_norm in api_norm or api_norm in loc_norm):
        return True
    # 2. 中文队名查双语别名表
    candidates = CN_TO_EN_TEAM_ALIASES.get(local_team.strip(), [])
    for cand in candidates:
        c_norm = _norm_en_name(cand)
        if c_norm and (c_norm == api_norm or c_norm in api_norm or api_norm in c_norm):
            return True
    return False


def get_config_file_path(data_dir: str | Path) -> Path:
    p = Path(data_dir) / "raw_live"
    p.mkdir(parents=True, exist_ok=True)
    return p / "odds_api_config.json"


def load_saved_odds_api_key(data_dir: str | Path) -> str:
    env_k = os.environ.get("THE_ODDS_API_KEY", "").strip()
    if env_k:
        return env_k
    try:
        import streamlit as st
        sec_k = str(st.secrets.get("THE_ODDS_API_KEY", "")).strip()
        if sec_k:
            return sec_k
    except Exception:
        pass
    cfg_p = get_config_file_path(data_dir)
    if cfg_p.exists():
        try:
            obj = json.loads(cfg_p.read_text(encoding="utf-8"))
            return str(obj.get("the_odds_api_key", "")).strip()
        except Exception:
            return ""
    return ""


def save_odds_api_key(data_dir: str | Path, api_key: str) -> None:
    cfg_p = get_config_file_path(data_dir)
    cfg_p.write_text(
        json.dumps({"the_odds_api_key": (api_key or "").strip()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


class TheOddsAPIClient:
    """The Odds API 官方 v4 客户端（优先提取 Pinnacle 平博 1X2 + 亚盘 Spreads + 大小球 Totals，自带 10 分钟本地缓存省额度）。"""

    BASE_URL = "https://api.the-odds-api.com/v4/sports"
    BOOKMAKER_PRIORITY = [
        ("pinnacle", "Pinnacle 平博"),
        ("onexbet", "1xBet"),
        ("betfair_ex_eu", "Betfair 必发"),
        ("marathonbet", "Marathonbet"),
        ("williamhill", "威廉希尔"),
        ("unibet_eu", "Unibet"),
    ]

    def __init__(self, data_dir: str | Path, api_key: str | None = None, cache_ttl_sec: int = 1800):
        self.data_dir = Path(data_dir)
        self.cache_path = self.data_dir / "raw_live" / "the_odds_api_cache.json"
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.api_key = (api_key if api_key is not None else load_saved_odds_api_key(self.data_dir)).strip()
        self.cache_ttl_sec = cache_ttl_sec
        self.remaining_requests: str | None = None

    def _load_cache(self) -> dict[str, Any]:
        if not self.cache_path.exists():
            return {}
        try:
            return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_cache(self, cache_obj: dict[str, Any]) -> None:
        try:
            self.cache_path.write_text(json.dumps(cache_obj, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            logger.debug("写入 Odds API 缓存失败: %s", exc)

    @staticmethod
    def _event_kickoff_matches(ev: dict[str, Any], expected_kickoff: datetime | None, tol_hours: float = 20.0) -> bool:
        if expected_kickoff is None:
            return True
        raw_ct = str(ev.get("commence_time") or "").strip()
        if not raw_ct:
            return True
        try:
            ev_bjt = to_bjt_aware(datetime.fromisoformat(raw_ct.replace("Z", "+00:00"))).replace(tzinfo=None)
            exp_bjt = to_bjt_aware(expected_kickoff).replace(tzinfo=None)
            return abs((ev_bjt - exp_bjt).total_seconds()) <= tol_hours * 3600.0
        except Exception:
            return True

    def lookup_cached_only(
        self,
        home_team: str,
        away_team: str,
        expected_kickoff: datetime | None = None,
    ) -> ParsedOddsBundle | None:
        """零额度消耗：仅从本地已缓存的 The Odds API 赛事池（含近 36 小时历史快照）匹配指定对阵的平博盘口。"""
        cache = self._load_cache()
        for k, entry in cache.items():
            if k == "_rolling_events_36h" or not isinstance(entry, dict):
                continue
            self.remaining_requests = entry.get("remaining", self.remaining_requests)
            for ev in (entry.get("events") or []):
                if (
                    _team_matches_api_name(home_team, str(ev.get("home_team", "")))
                    and _team_matches_api_name(away_team, str(ev.get("away_team", "")))
                    and self._event_kickoff_matches(ev, expected_kickoff)
                ):
                    return self._extract_event_bundle(ev)
        # 回退查找近 36 小时快照（昨日完场比赛复盘时依然保留赛前平博盘口，且 0 消耗！）
        snap_map = cache.get("_rolling_events_36h") or {}
        if isinstance(snap_map, dict):
            now = time.time()
            for item in snap_map.values():
                if not isinstance(item, dict) or (now - float(item.get("saved_ts", 0))) > 36 * 3600:
                    continue
                ev = item.get("ev") or {}
                if (
                    _team_matches_api_name(home_team, str(ev.get("home_team", "")))
                    and _team_matches_api_name(away_team, str(ev.get("away_team", "")))
                    and self._event_kickoff_matches(ev, expected_kickoff)
                ):
                    return self._extract_event_bundle(ev)
        return None

    def sync_competitions_batch(self, competitions: set[str], force_refresh: bool = False) -> dict[str, Any]:
        """按今日实际存在的赛事集合批量预热一次平博盘口（同一联赛 18 场球仅消耗 1 次请求，极省额度）。"""
        sport_keys: list[str] = []
        for comp in sorted(competitions):
            for sk in SPORT_KEY_MAP.get(comp, []):
                if sk not in sport_keys:
                    sport_keys.append(sk)
        total_events = 0
        synced_keys: list[str] = []
        for sk in sport_keys:
            try:
                evs = self.fetch_sport_events(sk, force_refresh=force_refresh)
                total_events += len(evs)
                synced_keys.append(sk)
            except (PermissionError, ValueError):
                raise
            except Exception as exc:
                logger.warning("批量同步 %s 跳过: %s", sk, exc)
        return {
            "synced_sport_keys": synced_keys,
            "total_events": total_events,
            "remaining": self.remaining_requests,
        }

    def get_cached_remaining_requests(self) -> str | None:
        """从本地缓存读取最近一次记录的 The Odds API 剩余额度（零网络请求）。"""
        if self.remaining_requests is not None:
            return str(self.remaining_requests)
        cache = self._load_cache()
        latest_ts = -1.0
        latest_rem: str | None = None
        for entry in cache.values():
            if not isinstance(entry, dict):
                continue
            rem = entry.get("remaining")
            ts = float(entry.get("ts", 0.0) or 0.0)
            if rem is not None and ts >= latest_ts:
                latest_ts = ts
                latest_rem = str(rem)
        return latest_rem

    def estimate_targeted_sync_cost(
        self,
        fixtures: list[Any],
        force_refresh: bool = False,
        markets_count: int = 3,
    ) -> dict[str, Any]:
        """预估本次定向刷新平博将消耗的 The Odds API 额度（regions=eu × 3 markets = 每未缓存联赛 3 额度；命中 20 分钟缓存为 0 额度）。"""
        sport_keys: list[str] = []
        for fx in fixtures or []:
            comp = str(getattr(fx, "competition", "") or "")
            for sk in SPORT_KEY_MAP.get(comp, []):
                if sk not in sport_keys:
                    sport_keys.append(sk)

        cache = self._load_cache()
        now = time.time()
        cached_cnt = 0
        to_fetch_cnt = 0
        for sk in sport_keys:
            entry = cache.get(sk)
            is_fresh = bool(not force_refresh and isinstance(entry, dict) and (now - float(entry.get("ts", 0))) < self.cache_ttl_sec)
            if is_fresh:
                cached_cnt += 1
            else:
                to_fetch_cnt += 1

        return {
            "leagues_total": len(sport_keys),
            "leagues_cached": cached_cnt,
            "leagues_to_fetch": to_fetch_cnt,
            "estimated_credits": to_fetch_cnt * max(1, int(markets_count)),
            "cached_remaining": self.get_cached_remaining_requests(),
        }

    def sync_fixtures_targeted(self, fixtures: list[Any], force_refresh: bool = False) -> dict[str, Any]:
        """按用户精准筛选/勾选的具体场次列表定向刷新平博盘口（自动裁剪时间窗与联赛集合，杜绝刷到次日无关联赛浪费额度）。"""
        if not fixtures:
            return {"synced_sport_keys": [], "matched_fixtures": 0, "total_events": 0, "remaining": self.remaining_requests}

        from datetime import timedelta, timezone

        bjt_tz = timezone(timedelta(hours=8))
        # 按 sport_key 归组目标场次，仅请求目标场次实际涉及的联赛，并收缩各自 UTC 开球时间窗
        sk_to_fxs: dict[str, list[Any]] = {}
        for fx in fixtures:
            comp = str(getattr(fx, "competition", "") or "")
            s_keys = SPORT_KEY_MAP.get(comp, [])
            for sk in s_keys:
                sk_to_fxs.setdefault(sk, []).append(fx)

        total_events = 0
        matched_cnt = 0
        synced_keys: list[str] = []

        for sk, fx_group in sk_to_fxs.items():
            ko_utcs = []
            for fx in fx_group:
                ko = getattr(fx, "kickoff_time", None)
                if isinstance(ko, datetime):
                    ko_aware = ko.replace(tzinfo=bjt_tz) if ko.tzinfo is None else ko.astimezone(bjt_tz)
                    ko_utcs.append(ko_aware.astimezone(timezone.utc))

            t_from = (min(ko_utcs) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ") if ko_utcs else None
            t_to = (max(ko_utcs) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ") if ko_utcs else None

            try:
                evs = self.fetch_sport_events(
                    sk,
                    force_refresh=force_refresh,
                    commence_from_utc=t_from,
                    commence_to_utc=t_to,
                    only_update_fixtures=fx_group,
                )
                total_events += len(evs)
                synced_keys.append(sk)
                for fx in fx_group:
                    if any(
                        _team_matches_api_name(fx.home_team, str(ev.get("home_team", "")))
                        and _team_matches_api_name(fx.away_team, str(ev.get("away_team", "")))
                        for ev in evs
                    ):
                        matched_cnt += 1
            except (PermissionError, ValueError):
                raise
            except Exception as exc:
                logger.warning("定向同步 %s 跳过: %s", sk, exc)

        return {
            "synced_sport_keys": synced_keys,
            "matched_fixtures": matched_cnt,
            "total_events": total_events,
            "remaining": self.remaining_requests,
        }

    def fetch_sport_events(
        self,
        sport_key: str,
        force_refresh: bool = False,
        commence_from_utc: str | None = None,
        commence_to_utc: str | None = None,
        only_update_fixtures: list[Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.api_key:
            raise ValueError("尚未配置 The Odds API Key")

        cache = self._load_cache()
        entry = cache.get(sport_key)
        now = time.time()
        if not force_refresh and entry and (now - float(entry.get("ts", 0))) < self.cache_ttl_sec:
            self.remaining_requests = entry.get("remaining")
            return entry.get("events", [])

        req_params: dict[str, Any] = {
            "apiKey": self.api_key,
            "regions": "eu",
            "markets": "h2h,spreads,totals",
            "oddsFormat": "decimal",
        }
        if commence_from_utc:
            req_params["commenceTimeFrom"] = commence_from_utc
        if commence_to_utc:
            req_params["commenceTimeTo"] = commence_to_utc

        resp = requests.get(
            f"{self.BASE_URL}/{sport_key}/odds",
            params=req_params,
            timeout=12,
        )
        if resp.status_code == 401:
            raise PermissionError("The Odds API Key 无效或未激活（HTTP 401）")
        if resp.status_code == 429:
            raise RuntimeError("The Odds API 本月免费请求额度已用尽（HTTP 429）")
        resp.raise_for_status()

        self.remaining_requests = resp.headers.get("x-requests-remaining")
        events = resp.json()
        if isinstance(events, list):
            # 若指定了目标场次列表，则仅将匹配目标场次的最新盘口覆盖进本地缓存，既不抹掉其他已缓存比赛，也不混入无关场次
            kept_events = events
            if only_update_fixtures:
                kept_events = [
                    ev
                    for ev in events
                    if any(
                        _team_matches_api_name(fx.home_team, str(ev.get("home_team", "")))
                        and _team_matches_api_name(fx.away_team, str(ev.get("away_team", "")))
                        for fx in only_update_fixtures
                    )
                ]

            old_events = (entry.get("events") or []) if isinstance(entry, dict) else []
            merged_by_id: dict[str, dict[str, Any]] = {}
            for o_ev in old_events:
                if isinstance(o_ev, dict):
                    oid = str(o_ev.get("id") or f"{o_ev.get('home_team')}_{o_ev.get('away_team')}")
                    merged_by_id[oid] = o_ev
            for n_ev in kept_events:
                if isinstance(n_ev, dict):
                    nid = str(n_ev.get("id") or f"{n_ev.get('home_team')}_{n_ev.get('away_team')}")
                    merged_by_id[nid] = n_ev

            cache[sport_key] = {"ts": now, "remaining": self.remaining_requests, "events": list(merged_by_id.values())}
            # 同步维护近 36 小时赛前平博快照池（方便次日复盘昨日比赛时仍能自动带出平博赛前盘口）
            snap = cache.get("_rolling_events_36h")
            if not isinstance(snap, dict):
                snap = {}
            snap = {k: v for k, v in snap.items() if isinstance(v, dict) and (now - float(v.get("saved_ts", 0))) <= 36 * 3600}
            for ev in kept_events:
                ev_id = str(ev.get("id") or f"{ev.get('home_team')}_{ev.get('away_team')}")
                snap[ev_id] = {"saved_ts": now, "ev": ev}
            cache["_rolling_events_36h"] = snap
            self._save_cache(cache)
            return kept_events
        return []

    def fetch_match_pinnacle_odds(
        self,
        home_team: str,
        away_team: str,
        league_or_comp: str = "GLOBAL_CLUB",
        force_refresh: bool = False,
    ) -> ParsedOddsBundle | None:
        """按赛事精准查找指定主客队的平博（Pinnacle）实时欧赔、亚盘与大小球。"""
        sport_keys = SPORT_KEY_MAP.get(league_or_comp)
        if not sport_keys:
            # GLOBAL_CLUB 默认优先扫欧冠、欧罗巴、欧协联与五大联赛
            if league_or_comp == "GLOBAL_INTL":
                sport_keys = ["soccer_fifa_world_cup", "soccer_uefa_nations_league", "soccer_fifa_world_cup_qualifiers_europe"]
            else:
                sport_keys = [
                    "soccer_uefa_europa_league",
                    "soccer_uefa_champs_league",
                    "soccer_uefa_europa_conference_league",
                    "soccer_epl",
                    "soccer_spain_la_liga",
                    "soccer_germany_bundesliga",
                    "soccer_italy_serie_a",
                    "soccer_france_ligue_one",
                    "soccer_japan_j_league",
                ]

        for sk in sport_keys:
            try:
                events = self.fetch_sport_events(sk, force_refresh=force_refresh)
            except (PermissionError, ValueError):
                raise
            except Exception as exc:
                logger.warning("查询 %s 盘口跳过: %s", sk, exc)
                continue

            for ev in events:
                api_h = str(ev.get("home_team", ""))
                api_a = str(ev.get("away_team", ""))
                if _team_matches_api_name(home_team, api_h) and _team_matches_api_name(away_team, api_a):
                    return self._extract_event_bundle(ev)
        return None

    def _extract_event_bundle(self, ev: dict[str, Any]) -> ParsedOddsBundle:
        api_h = str(ev.get("home_team", ""))
        api_a = str(ev.get("away_team", ""))
        bms_by_key = {str(b.get("key", "")): b for b in (ev.get("bookmakers") or [])}

        chosen_bm: dict[str, Any] | None = None
        chosen_label = ""
        for b_key, b_name in self.BOOKMAKER_PRIORITY:
            if b_key in bms_by_key:
                chosen_bm = bms_by_key[b_key]
                chosen_label = b_name
                break
        if chosen_bm is None and bms_by_key:
            first_k = next(iter(bms_by_key))
            chosen_bm = bms_by_key[first_k]
            chosen_label = str(chosen_bm.get("title", first_k))

        if chosen_bm is None:
            return ParsedOddsBundle(source_label="The Odds API (暂无开盘机构)")

        rem_note = f" | 剩余免费额度 {self.remaining_requests} 次" if self.remaining_requests is not None else ""
        bundle = ParsedOddsBundle(source_label=f"The Odds API · {chosen_label}{rem_note}")

        for mkt in chosen_bm.get("markets") or []:
            m_key = mkt.get("key")
            outcomes = mkt.get("outcomes") or []
            if m_key == "h2h":
                oh = next((float(o["price"]) for o in outcomes if o.get("name") == api_h), None)
                oa = next((float(o["price"]) for o in outcomes if o.get("name") == api_a), None)
                od = next((float(o["price"]) for o in outcomes if str(o.get("name", "")).lower() == "draw"), None)
                if oh and od and oa:
                    bundle.open_1x2 = (round(oh, 2), round(od, 2), round(oa, 2))
                    bundle.live_1x2 = (round(oh, 2), round(od, 2), round(oa, 2))
                    bundle.notes.append(f"1X2 ({chosen_label})：`{oh:.2f} / {od:.2f} / {oa:.2f}`")
            elif m_key == "spreads":
                h_out = next((o for o in outcomes if o.get("name") == api_h), None)
                a_out = next((o for o in outcomes if o.get("name") == api_a), None)
                if h_out and a_out and "point" in h_out:
                    ln = _snap_to_grid(float(h_out["point"]), ALLOWED_AH_GRID)
                    hp, ap = round(float(h_out["price"]), 2), round(float(a_out["price"]), 2)
                    bundle.open_ah_line = ln
                    bundle.live_ah_line = ln
                    bundle.live_ah_odds = (hp, ap)
                    bundle.notes.append(f"亚盘 ({chosen_label})：主 `{ln:+.2f}` @ `{hp:.2f} / {ap:.2f}`")
            elif m_key == "totals":
                o_out = next((o for o in outcomes if str(o.get("name", "")).lower() == "over"), None)
                u_out = next((o for o in outcomes if str(o.get("name", "")).lower() == "under"), None)
                if o_out and u_out and "point" in o_out:
                    t_ln = _snap_to_grid(float(o_out["point"]), ALLOWED_OU_GRID)
                    op, up = round(float(o_out["price"]), 2), round(float(u_out["price"]), 2)
                    bundle.live_ou_line = t_ln
                    bundle.live_ou_odds = (op, up)
                    bundle.notes.append(f"大小球 ({chosen_label})：`{t_ln:.2f}` 大 `{op:.2f}` / 小 `{up:.2f}`")

        return bundle
