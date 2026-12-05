"""雷速体育『赛事推荐页』（https://www.leisu.com/guide）SSR 解析与体彩双源智能合并器。

核心价值：
1. 补充体彩未开售的主流及次主流焦点赛事（如部分亚冠二级、欧联/欧协联附加场次、周末五大联赛提前场、澳超/沙职/巴甲等）；
2. 提取主客队所属**国内联赛及实时积分排名标签**（如 `韩K联 5`、`新加坡联 2`、`中超 7`、`意甲 6`），为库内样本稀少的跨洲杯赛球队提供精准的联赛梯度+排名先验，彻底杜绝未知弱旅被误判高 EV；
3. 提取页面内置的**赛前有利/不利情报摘要**，供看板直接展示与风控复核。
"""

from __future__ import annotations

from datetime import date, datetime
import json
import logging
from pathlib import Path
import re
import time
from typing import Any
import requests
from bs4 import BeautifulSoup

from .schema import bjt_now_naive, bjt_today
from .sporttery_realtime import (
    DEFAULT_NEUTRAL_COMPETITIONS,
    LEAGUE_STRENGTH_PRIOR,
    UpcomingFixture,
    pool_for_competition,
)

logger = logging.getLogger(__name__)

LEISU_GUIDE_URL = "https://www.leisu.com/guide"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 雷速赛事简称 -> 系统统一标准简称
LEISU_COMP_ALIAS = {
    "欧联": "欧罗巴",
    "亚冠二级": "亚冠乙",
    "韩K联": "韩职",
    "日职联": "日职",
    "日职乙": "日乙",
    "巴西甲": "巴甲",
    "沙特联": "沙职",
    "美职业": "美职",
}

# 雷速常见球队译名 -> 体彩/数据库标准全称映射（补充自动子串模糊对齐）
LEISU_TEAM_ALIAS = {
    "淡滨尼流浪者": "淡宾尼士流浪",
    "塞尔塔": "维戈塞尔塔",
    "比尔森胜利": "比尔森",
    "雅盖隆": "比亚韦斯托克",
    "云达不莱梅": "云达不来梅",
    "巴黎圣日耳曼": "巴黎圣日尔曼",
    "曼联": "曼彻斯特联",
    "曼城": "曼彻斯特城",
    "热刺": "托特纳姆热刺",
    "埃尔沃斯贝格": "埃尔沃斯堡",
    "狼队": "伍尔弗汉普顿",
    "名古屋鲸鱼": "名古屋鲸八",
    "新泻天鹅": "新潟天鹅",
    "西悉尼流浪者": "西悉尼漫步者",
    "埃因霍温": "PSV埃因霍温",
}

# 扩展次级/区域联赛层级先验（用于从雷速 `新加坡联 2` / `中超 7` / `希腊超 2` 标签推断未知杯赛球队真实底蕴）
EXTENDED_DOMESTIC_PRIORS: dict[str, float] = {
    **LEAGUE_STRENGTH_PRIOR,
    "中超": -0.18,
    "土超": 0.01,
    "希腊超": -0.04,
    "捷甲": -0.04,
    "奥甲": -0.04,
    "瑞士超": -0.05,
    "丹麦超": -0.04,
    "苏超": -0.05,
    "波兰甲": -0.10,
    "克亚联": -0.10,
    "匈甲": -0.12,
    "以超": -0.12,
    "塞浦甲": -0.14,
    "保甲": -0.18,
    "斯亚甲": -0.18,
    "亚美超": -0.28,
    "芬超": -0.18,
    "葡甲": -0.16,
    "香港超": -0.52,
    "新加坡联": -0.58,
    "柬埔超": -0.68,
}


def infer_prior_from_ranking_tag(rank_tag: str) -> float | None:
    """从雷速排名标签（如 `'新加坡联 2'`、`'中超 7'`、`'英超 5'`）解析联赛层级 + 名次微调先验。"""
    s = (rank_tag or "").strip()
    if not s:
        return None
    m = re.match(r"^([^\d\s]+)\s*(\d+)?$", s)
    if not m:
        return None
    lg_raw = m.group(1).strip()
    lg_std = LEISU_COMP_ALIAS.get(lg_raw, lg_raw)
    base = EXTENDED_DOMESTIC_PRIORS.get(lg_std)
    if base is None:
        return None
    rank_num = int(m.group(2)) if m.group(2) else 10
    # 联赛榜首奖励约 +0.12，榜尾惩罚约 -0.12
    rank_adj = max(-0.14, min(0.14, (10.0 - rank_num) * 0.015))
    return round(base + rank_adj, 4)


def parse_leisu_guide_html(html: str, ref_year: int | None = None) -> list[UpcomingFixture]:
    """解析 `https://www.leisu.com/guide` HTML，提取全部待赛推荐场次、联赛排名与有利/不利情报。"""
    ref_today = bjt_today()
    year = ref_year or ref_today.year
    soup = BeautifulSoup(html, "html.parser")
    fixtures: list[UpcomingFixture] = []

    for date_block in soup.find_all("div", class_="guide-match-date"):
        dt_header = date_block.find("div", class_="match-date")
        dt_text = dt_header.get_text(" ", strip=True) if dt_header else ""
        m_md = re.search(r"(\d{1,2})-(\d{1,2})", dt_text)
        if m_md:
            month, day = int(m_md.group(1)), int(m_md.group(2))
        else:
            month, day = ref_today.month, ref_today.day

        eff_year = year
        if ref_year is None:
            if ref_today.month == 12 and month == 1:
                eff_year = year + 1
            elif ref_today.month == 1 and month == 12:
                eff_year = year - 1

        for card in date_block.find_all("div", class_="guide-match-list"):
            ml = card.find("div", class_="match-list")
            if not ml:
                continue
            t_el = ml.find("p", class_="time")
            comp_el = ml.find("a", class_="comp-name")
            h_box = ml.find("div", class_="match-home")
            a_box = ml.find("div", class_="match-away")
            if not (t_el and comp_el and h_box and a_box):
                continue

            time_str = t_el.get_text(strip=True)
            comp_raw = comp_el.get_text(strip=True)
            comp = LEISU_COMP_ALIAS.get(comp_raw, comp_raw)
            # 跳过青少年如 U17 等无成年队样本赛事
            if "U17" in comp or "U19" in comp or "U16" in comp:
                continue

            h_name_el = h_box.find("a", class_="name")
            a_name_el = a_box.find("a", class_="name")
            if not (h_name_el and a_name_el):
                continue
            home_raw = h_name_el.get_text(strip=True)
            away_raw = a_name_el.get_text(strip=True)

            h_rk_el = h_box.find("p", class_="ranking")
            a_rk_el = a_box.find("p", class_="ranking")
            h_rk = h_rk_el.get_text(" ", strip=True) if h_rk_el else ""
            a_rk = a_rk_el.get_text(" ", strip=True) if a_rk_el else ""

            live_a = ml.find("a", href=re.compile(r"detail-(\d+)"))
            ls_id = re.search(r"detail-(\d+)", live_a["href"]).group(1) if live_a else f"{month}{day}_{home_raw}"

            hm_match = re.match(r"(\d{1,2}):(\d{2})", time_str)
            hh, mm = (int(hm_match.group(1)), int(hm_match.group(2))) if hm_match else (20, 0)
            try:
                kickoff = datetime(eff_year, month, day, hh, mm)
            except ValueError:
                kickoff = bjt_now_naive().replace(second=0, microsecond=0)

            # 提取赛前优劣势情报（若有展开块）
            intel_parts: list[str] = []
            pc = card.find("div", class_="pros-cons")
            if pc:
                for side_cls, prefix in (("home-p-c", f"【{home_raw}】"), ("away-p-c", f"【{away_raw}】")):
                    s_div = pc.find("div", class_=side_cls)
                    if not s_div:
                        continue
                    pros = [p.get_text(strip=True) for p in (s_div.find("div", class_="pros-box") or s_div).find_all("p", class_="report-list")] if s_div.find("div", class_="pros-box") else []
                    cons = [p.get_text(strip=True) for p in (s_div.find("div", class_="cons-box") or s_div).find_all("p", class_="report-list")] if s_div.find("div", class_="cons-box") else []
                    if pros:
                        intel_parts.append(f"{prefix}有利：{' '.join(pros)}")
                    if cons:
                        intel_parts.append(f"{prefix}不利：{' '.join(cons)}")

            fixtures.append(
                UpcomingFixture(
                    match_id=f"LS_{ls_id}",
                    match_num_str=f"雷速#{ls_id[-4:]}",
                    competition=comp,
                    pool_code=pool_for_competition(comp),
                    kickoff_time=kickoff,
                    home_team=home_raw,
                    away_team=away_raw,
                    home_rank=h_rk,
                    away_rank=a_rk,
                    had_odds=None,
                    hhad_line=None,
                    hhad_odds=None,
                    ou25_implied_odds=None,
                    is_neutral_default=(comp in DEFAULT_NEUTRAL_COMPETITIONS),
                    source_tag="雷速推荐",
                    leisu_intel="\n".join(intel_parts),
                )
            )
    return fixtures


def fetch_leisu_guide_fixtures(
    cache_dir: str | Path | None = None,
    use_cache_first: bool = True,
    timeout_sec: int = 7,
    cache_ttl_sec: int = 600,
) -> list[UpcomingFixture]:
    """拉取或读取本地缓存的雷速推荐页赛事列表（缓存超过 10 分钟自动联网换新）。"""
    c_path = (Path(cache_dir) / "leisu_guide_cache.html") if cache_dir else None
    html: str | None = None

    if use_cache_first and c_path and c_path.exists() and c_path.stat().st_size > 1000:
        if (time.time() - c_path.stat().st_mtime) < cache_ttl_sec:
            html = c_path.read_text(encoding="utf-8", errors="replace")

    if not html:
        try:
            resp = requests.get(
                LEISU_GUIDE_URL,
                headers={"User-Agent": UA, "Referer": "https://www.leisu.com/"},
                timeout=timeout_sec,
            )
            resp.raise_for_status()
            html = resp.text
            if c_path and len(html) > 2000:
                c_path.write_text(html, encoding="utf-8")
        except Exception as exc:
            logger.warning("拉取雷速推荐页失败，尝试回退缓存: %s", exc)
            if c_path and c_path.exists():
                html = c_path.read_text(encoding="utf-8", errors="replace")
            else:
                return []

    return parse_leisu_guide_html(html)


def _match_db_team_name(raw_name: str, db_teams: set[str]) -> str:
    """将雷速队名智能对齐到数据库已有标准队名（精确命中 -> 别名表 -> 包含匹配）。"""
    clean = (raw_name or "").strip()
    if clean in db_teams:
        return clean
    aliased = LEISU_TEAM_ALIAS.get(clean)
    if aliased and aliased in db_teams:
        return aliased
    # 剥离常见前后缀后做安全子串匹配（长度 >= 2）
    core = re.sub(r"(FC|CF|流浪者|胜利|竞技|联)$", "", clean).strip()
    if len(core) >= 2:
        candidates = [t for t in db_teams if (core in t or t in clean) and len(t) >= 2]
        if len(candidates) == 1:
            return candidates[0]
    if len(clean) >= 3:
        pref3 = [t for t in db_teams if len(t) >= 3 and t[:3] == clean[:3]]
        if len(pref3) == 1:
            return pref3[0]
    return aliased or clean


def _teams_overlap(a1: str, a2: str) -> bool:
    if a1 == a2:
        return True
    s1 = LEISU_TEAM_ALIAS.get(a1, a1)
    s2 = LEISU_TEAM_ALIAS.get(a2, a2)
    if s1 == s2:
        return True
    c1 = s1[:2]
    c2 = s2[:2]
    return len(c1) >= 2 and (c1 in s2 or c2 in s1)


def merge_sporttery_and_leisu(
    sporttery_list: list[UpcomingFixture],
    leisu_list: list[UpcomingFixture],
    known_db_teams: set[str] | None = None,
) -> list[UpcomingFixture]:
    """合并体彩在售赛事与雷速推荐页赛事：
    - 同一场次（开球时间相差 <= 90 分钟且主队或客队吻合）：保留体彩编号与实时赔率，融合雷速联赛排名标签与赛前情报，标记为『体彩+雷速』；
    - 雷速独有场次（体彩未开售的欧战、亚冠二级、周末五大联赛提前场等）：对齐数据库标准队名后追加，标记为『雷速推荐』。
    """
    db_set = known_db_teams or set()
    merged: list[UpcomingFixture] = list(sporttery_list)

    for ls in leisu_list:
        ls_h = _match_db_team_name(ls.home_team, db_set) if db_set else ls.home_team
        ls_a = _match_db_team_name(ls.away_team, db_set) if db_set else ls.away_team

        matched_st: UpcomingFixture | None = None
        for st_fx in merged:
            if st_fx.source_tag == "雷速推荐":
                continue
            dt_diff_min = abs((st_fx.kickoff_time - ls.kickoff_time).total_seconds()) / 60.0
            both_overlap = _teams_overlap(st_fx.home_team, ls_h) and _teams_overlap(st_fx.away_team, ls_a)
            same_comp_one = (
                st_fx.competition == ls.competition
                and (_teams_overlap(st_fx.home_team, ls_h) or _teams_overlap(st_fx.away_team, ls_a))
            )
            if dt_diff_min <= 90 and (both_overlap or same_comp_one):
                matched_st = st_fx
                break

        if matched_st is not None:
            matched_st.source_tag = "体彩+雷速"
            # 优先采用雷速提供的国内联赛及名次标签（如『新加坡联 2』『中超 7』），便于跨洲先验锚定
            if ls.home_rank:
                matched_st.home_rank = ls.home_rank
            if ls.away_rank:
                matched_st.away_rank = ls.away_rank
            if ls.leisu_intel and not matched_st.leisu_intel:
                matched_st.leisu_intel = ls.leisu_intel
        else:
            ls.home_team = ls_h
            ls.away_team = ls_a
            merged.append(ls)

    merged.sort(key=lambda f: (f.kickoff_time, 0 if "体彩" in f.source_tag else 1, f.match_num_str))
    return merged
