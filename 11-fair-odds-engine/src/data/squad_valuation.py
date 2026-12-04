"""国家队 26 人大名单德转身价（Transfermarkt 基准，单位：百万欧元 M€）与对数贝叶斯先验锚。

核心精算作用：
解决洲际大赛与世界杯跨大洲球队平时极少交手导致的『预选赛虐菜虚高 / 旅欧强队低估』汇率失真问题。
实证计量公式（Peeters 2018 / Starlizard 先验逻辑）：
    prior_log_strength = beta_mv * ln(Squad_Value_MEUR / Median_Tournament_Value_MEUR)
其中 beta_mv = 0.165，世界杯/洲际大赛中位基准身价取 120.0 M€。
"""

from __future__ import annotations

import math

MEDIAN_INTL_VALUE_MEUR = 120.0
MV_LOG_SLOPE = 0.22

# 主流国家队 26 人常态大名单德转参考总身价（单位：百万欧元 M€，覆盖中英文标准队名）
NATIONAL_TEAM_SQUAD_VALUES_MEUR: dict[str, float] = {
    # 欧洲超一流与一流
    "英格兰": 1320.0, "England": 1320.0,
    "法国": 1240.0, "France": 1240.0,
    "西班牙": 1120.0, "Spain": 1120.0,
    "葡萄牙": 980.0, "Portugal": 980.0,
    "德国": 830.0, "Germany": 830.0,
    "荷兰": 780.0, "Netherlands": 780.0,
    "意大利": 710.0, "Italy": 710.0,
    "比利时": 510.0, "Belgium": 510.0,
    "挪威": 470.0, "Norway": 470.0,
    "丹麦": 360.0, "Denmark": 360.0,
    "土耳其": 340.0, "Turkey": 340.0,
    "乌克兰": 320.0, "Ukraine": 320.0,
    "瑞典": 340.0, "Sweden": 340.0,
    "克罗地亚": 290.0, "Croatia": 290.0,
    "瑞士": 265.0, "Switzerland": 265.0,
    "奥地利": 250.0, "Austria": 250.0,
    "塞尔维亚": 245.0, "Serbia": 245.0,
    "波兰": 210.0, "Poland": 210.0,
    "苏格兰": 205.0, "Scotland": 205.0,
    "捷克": 175.0, "Czechia": 175.0,
    "希腊": 170.0, "Greece": 170.0,
    "匈牙利": 165.0, "Hungary": 165.0,
    "格鲁吉亚": 160.0, "Georgia": 160.0,
    "斯洛伐克": 145.0, "Slovakia": 145.0,
    "斯洛文尼亚": 140.0, "Slovenia": 140.0,
    "罗马尼亚": 95.0, "Romania": 95.0,
    "爱尔兰": 150.0, "Ireland": 150.0,
    "威尔士": 145.0, "Wales": 145.0,
    "芬兰": 42.0, "Finland": 42.0,
    "冰岛": 55.0, "Iceland": 55.0,
    # 南美与中北美
    "巴西": 1060.0, "Brazil": 1060.0,
    "阿根廷": 890.0, "Argentina": 890.0,
    "乌拉圭": 480.0, "Uruguay": 480.0,
    "哥伦比亚": 350.0, "Colombia": 350.0,
    "厄瓜多尔": 235.0, "Ecuador": 235.0,
    "巴拉圭": 135.0, "Paraguay": 135.0,
    "智利": 85.0, "Chile": 85.0,
    "秘鲁": 42.0, "Peru": 42.0,
    "委内瑞拉": 68.0, "Venezuela": 68.0,
    "玻利维亚": 16.0, "Bolivia": 16.0,
    "美国": 295.0, "USA": 295.0,
    "加拿大": 195.0, "Canada": 195.0,
    "墨西哥": 190.0, "Mexico": 190.0,
    "哥斯达黎加": 28.0, "Costa Rica": 28.0,
    "巴拿马": 26.0, "Panama": 26.0,
    "牙买加": 95.0, "Jamaica": 95.0,
    # 非洲劲旅（大量五大联赛主力，防低估关键！）
    "摩洛哥": 390.0, "Morocco": 390.0,
    "尼日利亚": 350.0, "Nigeria": 350.0,
    "科特迪瓦": 290.0, "Ivory Coast": 290.0,
    "塞内加尔": 275.0, "Senegal": 275.0,
    "阿尔及利亚": 195.0, "Algeria": 195.0,
    "喀麦隆": 165.0, "Cameroon": 165.0,
    "埃及": 135.0, "Egypt": 135.0,
    "加纳": 180.0, "Ghana": 180.0,
    "马里": 140.0, "Mali": 140.0,
    "突尼斯": 65.0, "Tunisia": 65.0,
    "南非": 32.0, "South Africa": 32.0,
    # 亚足联与大洋洲（防亚预赛刷分虚高关键！）
    "日本": 295.0, "Japan": 295.0,
    "韩国": 190.0, "South Korea": 190.0,
    "伊朗": 52.0, "Iran": 52.0,
    "澳大利亚": 48.0, "Australia": 48.0,
    "乌兹别克斯坦": 38.0, "Uzbekistan": 38.0,
    "沙特": 32.0, "沙特阿拉伯": 32.0, "Saudi Arabia": 32.0,
    "阿联酋": 28.0, "UAE": 28.0,
    "印尼": 26.0, "印度尼西亚": 26.0, "Indonesia": 26.0,
    "卡塔尔": 22.0, "Qatar": 22.0,
    "约旦": 18.0, "Jordan": 18.0,
    "伊拉克": 16.0, "Iraq": 16.0,
    "中国": 11.0, "国足": 11.0, "China": 11.0,
    "巴林": 10.0, "Bahrain": 10.0,
    "阿曼": 9.5, "Oman": 9.5,
    "泰国": 10.0, "Thailand": 10.0,
    "朝鲜": 6.5, "North Korea": 6.5,
    "科威特": 6.0, "Kuwait": 6.0,
    "吉尔吉斯斯坦": 7.5,
    "巴勒斯坦": 8.5,
    "新西兰": 36.0, "New Zealand": 36.0,
}


def get_national_squad_value_meur(team_name: str, default_meur: float = 45.0) -> float:
    """查询国家队 26 人参考总身价（百万欧），未知队伍给予中等偏下保守先验 45M€。"""
    clean = (team_name or "").strip()
    if clean in NATIONAL_TEAM_SQUAD_VALUES_MEUR:
        return NATIONAL_TEAM_SQUAD_VALUES_MEUR[clean]
    for k, val in NATIONAL_TEAM_SQUAD_VALUES_MEUR.items():
        if len(k) >= 2 and (k in clean or clean in k):
            return val
    return default_meur


def squad_value_to_log_prior(value_meur: float, median_meur: float = MEDIAN_INTL_VALUE_MEUR) -> float:
    """将 26 人总身价（百万欧）映射为对数攻防实力先验偏移，截断于 [-0.55, +0.48] 防极端溢出。"""
    v = max(2.5, float(value_meur))
    raw = MV_LOG_SLOPE * math.log(v / median_meur)
    return max(-0.55, min(0.48, raw))


def build_national_team_priors(teams: list[str]) -> dict[str, float]:
    """为国家队池批量构建基于 26 人德转身价的对数实力先验锚。"""
    return {t: squad_value_to_log_prior(get_national_squad_value_meur(t)) for t in teams}
