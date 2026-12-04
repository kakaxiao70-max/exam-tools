"""跨库真实单场射门 xG 映射与 Understat 预期进球同步器。

核心解决痛点：
体彩实时接口（`GLOBAL_CLUB`）仅返回完场比分（如 `2:1`），无单场射门、射正与 `NPxG`，
导致全球俱乐部池中五大联赛及欧战球队无法获得真实射门质量 `NPxG` 与『运气偏差 (G - xG)』。

双层解决方案（离线优先、零网络阻塞、零未来穿越）：
1. **跨库双语精确映射 (`enrich_global_club_from_local_pools`)**：
   利用同库已有的五大联赛及扩展长库（`E0, SP1, D1, I1, F1, E1, D2, N1, P1, JPN, BRA, USA`），
   通过『官方中文全称 <-> 英文标准队名 + 开球日期 (±2天容忍跨时区午夜场) + 完场比分严格一致』三重校验，
   毫秒级将数千场真实射门数、射正数、`Shot-Quality NPxG` 以及 **Pinnacle 收盘欧赔** 注入 `GLOBAL_CLUB`！
2. **Understat 公开联赛单场 xG 同步器 (`UnderstatXGClient`)**：
   支持按需从 Understat 联赛页提取单场真实 `xG` 并缓存为标准 `raw_xg/{league}_{season}_npxg.csv`
   （供 `SoccerDataXGProvider` 自动消费；网络受限或超时时毫秒级优雅降级，绝不阻塞主流程）。
"""

from __future__ import annotations

import codecs
import csv
from datetime import date, datetime
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Any
import requests

from .schema import MatchRecord, bjt_today
from .xg_provider import compute_shot_quality_npxg

logger = logging.getLogger(__name__)

# 体彩官方中文全称/常用简称 -> football-data.co.uk 标准英文队名（经历史库日期+比分双重交叉验证）
SPORTTERY_CN_TO_FD_EN: dict[str, str] = {
    # 英超 / 英冠
    "阿森纳": "Arsenal",
    "阿斯顿维拉": "Aston Villa",
    "维拉": "Aston Villa",
    "伯恩茅斯": "Bournemouth",
    "布伦特福德": "Brentford",
    "布赖顿": "Brighton",
    "布莱顿": "Brighton",
    "伯恩利": "Burnley",
    "切尔西": "Chelsea",
    "考文垂": "Coventry",
    "水晶宫": "Crystal Palace",
    "埃弗顿": " Everton".strip(),
    "富勒姆": "Fulham",
    "赫尔城": "Hull",
    "伊普斯维奇": "Ipswich",
    "利兹联": "Leeds",
    "莱切斯特城": "Leicester",
    "莱斯特城": "Leicester",
    "利物浦": "Liverpool",
    "卢顿": "Luton",
    "曼彻斯特城": "Manchester City",
    "曼城": "Manchester City",
    "曼彻斯特联": "Manchester United",
    "曼联": "Manchester United",
    "米德尔斯堡": "Middlesbrough",
    "纽卡斯尔联": "Newcastle",
    "纽卡斯尔": "Newcastle",
    "诺丁汉森林": "Nottingham Forest",
    "谢菲尔德联": "Sheffield Utd",
    "南安普敦": "Southampton",
    "桑德兰": "Sunderland",
    "托特纳姆热刺": "Tottenham",
    "热刺": "Tottenham",
    "西汉姆联": "West Ham",
    "伍尔弗汉普顿": "Wolverhampton Wanderers",
    "狼队": "Wolverhampton Wanderers",
    # 西甲
    "阿拉维斯": "Alaves",
    "阿尔梅里亚": "Almeria",
    "毕尔巴鄂竞技": "Ath Bilbao",
    "毕尔巴鄂": "Ath Bilbao",
    "马德里竞技": "Ath Madrid",
    "马竞": "Ath Madrid",
    "巴塞罗那": "Barcelona",
    "巴萨": "Barcelona",
    "皇家贝蒂斯": "Betis",
    "贝蒂斯": "Betis",
    "加的斯": "Cadiz",
    "维戈塞尔塔": "Celta",
    "埃尔切": "Elche",
    "西班牙人": "Espanol",
    "赫塔费": "Getafe",
    "赫罗纳": "Girona",
    "格拉纳达CF": "Granada",
    "拉科鲁尼亚": "La Coruna",
    "拉斯帕尔马斯": "Las Palmas",
    "莱加内斯": "Leganes",
    "莱万特": "Levante",
    "马拉加": "Malaga",
    "马洛卡": "Mallorca",
    "奥萨苏纳": "Osasuna",
    "皇家奥维耶多": "Oviedo",
    "皇家马德里": "Real Madrid",
    "皇马": "Real Madrid",
    "桑坦德竞技": "Santander",
    "塞维利亚": "Sevilla",
    "皇家社会": "Sociedad",
    "巴伦西亚": "Valencia",
    "瓦伦西亚": "Valencia",
    "巴利亚多利德": "Valladolid",
    "巴列卡诺": "Vallecano",
    "比利亚雷亚尔": "Villarreal",
    # 德甲 / 德乙
    "奥格斯堡": "Augsburg",
    "拜仁慕尼黑": "Bayern Munich",
    "拜仁": "Bayern Munich",
    "波鸿": "Bochum",
    "多特蒙德": "Dortmund",
    "法兰克福": "Ein Frankfurt",
    "埃尔沃斯堡": "Elversberg",
    "科隆": "FC Koln",
    "弗赖堡": "Freiburg",
    "汉堡": "Hamburg",
    "海登海姆": "Heidenheim",
    "霍芬海姆": "Hoffenheim",
    "基尔": "Holstein Kiel",
    "勒沃库森": "Leverkusen",
    "门兴格拉德巴赫": "M'gladbach",
    "门兴": "M'gladbach",
    "美因茨": "Mainz",
    "帕德博恩": "Paderborn",
    "莱比锡红牛": "RB Leipzig",
    "沙尔克04": "Schalke 04",
    "圣保利": "St Pauli",
    "斯图加特": "Stuttgart",
    "柏林联合": "Union Berlin",
    "云达不来梅": "Werder Bremen",
    "不来梅": "Werder Bremen",
    "沃尔夫斯堡": "Wolfsburg",
    # 意甲
    "亚特兰大": "Atalanta",
    "博洛尼亚": "Bologna",
    "卡利亚里": "Cagliari",
    "科莫": "Como",
    "克雷莫纳": "Cremonese",
    "恩波利": "Empoli",
    "佛罗伦萨": "Fiorentina",
    "弗洛西诺内": "Frosinone",
    "热那亚": "Genoa",
    "国际米兰": "Inter",
    "国米": "Inter",
    "尤文图斯": "Juventus",
    "拉齐奥": "Lazio",
    "莱切": "Lecce",
    "AC米兰": "Milan",
    "蒙扎": "Monza",
    "那不勒斯": "Napoli",
    "帕尔马": "Parma",
    "比萨": "Pisa",
    "罗马": "Roma",
    "萨勒尼塔纳": "Salernitana",
    "萨索洛": "Sassuolo",
    "都灵": "Torino",
    "乌迪内斯": "Udinese",
    "威尼斯": "Venezia",
    "维罗纳": "Verona",
    # 法甲
    "昂热": "Angers",
    "欧塞尔": "Auxerre",
    "布雷斯特": "Brest",
    "勒阿弗尔": "Le Havre",
    "勒芒": "Le Mans",
    "朗斯": "Lens",
    "里尔": "Lille",
    "洛里昂": "Lorient",
    "里昂": "Lyon",
    "马赛": "Marseille",
    "梅斯": "Metz",
    "摩纳哥": "Monaco",
    "蒙彼利埃": "Montpellier",
    "南特": "Nantes",
    "尼斯": "Nice",
    "巴黎FC": "Paris FC",
    "巴黎圣日尔曼": "Paris SG",
    "巴黎圣曼": "Paris SG",
    "兰斯": "Reims",
    "雷恩": "Rennes",
    "圣埃蒂安": "St Etienne",
    "斯特拉斯堡": "Strasbourg",
    "图卢兹": "Toulouse",
    "特鲁瓦": "Troyes",
    # 日职联 (NEW_JPN.csv 标准英文队名)
    "神户胜利船": "Vissel Kobe",
    "广岛三箭": "Sanfrecce Hiroshima",
    "町田泽维亚": "Machida Zelvia",
    "大阪钢巴": "Gamba Osaka",
    "鹿岛鹿角": "Kashima Antlers",
    "横滨水手": "Yokohama F. Marinos",
    "川崎前锋": "Kawasaki Frontale",
    "浦和红钻": "Urawa Reds",
    "东京绿茵": "Tokyo Verdy",
    "FC东京": "FC Tokyo",
    "东京FC": "FC Tokyo",
    "大阪樱花": "Cerezo Osaka",
    "名古屋鲸八": "Nagoya Grampus",
    "福冈黄蜂": "Avispa Fukuoka",
    "柏太阳神": "Kashiwa Reysol",
    "京都不死鸟": "Kyoto Sanga",
    "湘南海洋": "Shonan Bellmare",
    "新泻天鹅": "Albirex Niigata",
    "磐田喜悦": "Jubilo Iwata",
    "札幌冈萨多": "Consadole Sapporo",
    "鸟栖沙岩": "Sagan Tosu",
}

UNDERSTAT_LEAGUE_SLUGS: dict[str, str] = {
    "E0": "EPL",
    "SP1": "La_liga",
    "D1": "Bundesliga",
    "I1": "Serie_A",
    "F1": "Ligue_1",
}

UNDERSTAT_TEAM_ALIASES: dict[str, str] = {
    "Manchester United": "Manchester United",
    "Manchester City": "Manchester City",
    "Wolverhampton Wanderers": "Wolverhampton Wanderers",
    "Nottingham Forest": "Nottingham Forest",
    "Newcastle United": "Newcastle",
    "Tottenham": "Tottenham",
    "West Ham": "West Ham",
    "Sheffield United": "Sheffield Utd",
    "Athletic Club": "Ath Bilbao",
    "Atletico Madrid": "Ath Madrid",
    "Real Betis": "Betis",
    "Celta Vigo": "Celta",
    "Espanyol": "Espanol",
    "Real Sociedad": "Sociedad",
    "Rayo Vallecano": "Vallecano",
    "Real Valladolid": "Valladolid",
    "Deportivo Alaves": "Alaves",
    "Borussia Dortmund": "Dortmund",
    "Eintracht Frankfurt": "Ein Frankfurt",
    "FC Cologne": "FC Koln",
    "Bayer Leverkusen": "Leverkusen",
    "Borussia M.Gladbach": "M'gladbach",
    "Mainz 05": "Mainz",
    "RasenBallsport Leipzig": "RB Leipzig",
    "St. Pauli": "St Pauli",
    "VfB Stuttgart": "Stuttgart",
    "AC Milan": "Milan",
    "Parma Calcio 1913": "Parma",
    "Hellas Verona": "Verona",
    "Paris Saint Germain": "Paris SG",
    "Saint-Etienne": "St Etienne",
}

DETAIL_SOURCE_LEAGUES = ("E0", "SP1", "D1", "I1", "F1", "E1", "D2", "N1", "P1", "JPN", "BRA", "USA")


def enrich_global_club_from_local_pools(
    db_path: str | Path,
    records: list[MatchRecord] | None = None,
    persist_to_db: bool = True,
) -> dict[str, int]:
    """将本地长历史精算库中的真实单场射门、射正、`NPxG` 与 Pinnacle 收盘赔率跨库注入 `GLOBAL_CLUB`。

    严格三重对齐：
        1. `SPORTTERY_CN_TO_FD_EN` 主客队名双语精确命中；
        2. 开球日期相差 `<= 2` 天（兼容欧洲晚场在北京时间次日凌晨完场导致的日期偏移）；
        3. 全场主客进球数 `(home_goals, away_goals)` 100% 严格相等（杜绝同赛季双循环混淆或杯赛重赛串场）。
    """
    path = Path(db_path)
    if not path.exists():
        return {"matched_xg": 0, "matched_odds": 0, "updated_db": 0}

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" for _ in DETAIL_SOURCE_LEAGUES)
        src_rows = conn.execute(
            f"""
            SELECT kickoff_time, home_team, away_team, home_goals, away_goals,
                   home_shots, away_shots, home_sot, away_sot,
                   home_npxg, away_npxg, market_close_odds
            FROM matches
            WHERE league IN ({placeholders})
              AND home_goals IS NOT NULL AND away_goals IS NOT NULL
            """,
            DETAIL_SOURCE_LEAGUES,
        ).fetchall()

        # 建立 {(en_home, en_away): [(date, hg, ag, hs, as_, hst, ast, h_xg, a_xg, close_odds_dict), ...]}
        pool_index: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
        for r in src_rows:
            dt = datetime.fromisoformat(r["kickoff_time"]).date()
            h_xg = r["home_npxg"]
            a_xg = r["away_npxg"]
            if (h_xg is None or a_xg is None) and r["home_shots"] is not None and r["home_sot"] is not None:
                h_xg = compute_shot_quality_npxg(r["home_shots"], r["home_sot"], r["home_goals"])
                a_xg = compute_shot_quality_npxg(r["away_shots"], r["away_shots"] and r["away_sot"], r["away_goals"])
            mc = json.loads(r["market_close_odds"] or "{}")
            pool_index.setdefault((r["home_team"], r["away_team"]), []).append(
                (
                    dt,
                    int(r["home_goals"]),
                    int(r["away_goals"]),
                    r["home_shots"],
                    r["away_shots"],
                    r["home_sot"],
                    r["away_sot"],
                    h_xg,
                    a_xg,
                    mc,
                )
            )

        matched_xg = 0
        matched_odds = 0
        updated_db = 0

        # 1. 若传入了内存 MatchRecord 列表，原地增强
        if records is not None:
            for rec in records:
                if rec.league != "GLOBAL_CLUB" or not rec.is_finished:
                    continue
                eh = SPORTTERY_CN_TO_FD_EN.get(rec.home_team.strip())
                ea = SPORTTERY_CN_TO_FD_EN.get(rec.away_team.strip())
                if not eh or not ea:
                    continue
                cands = pool_index.get((eh, ea))
                if not cands:
                    continue
                r_date = rec.kickoff_time.date()
                best = next(
                    (
                        c
                        for c in cands
                        if abs((r_date - c[0]).days) <= 2
                        and c[1] == rec.home_goals
                        and c[2] == rec.away_goals
                    ),
                    None,
                )
                if best is None:
                    continue
                _, _, _, hs, as_, hst, ast, hxg, axg, src_mc = best
                if hxg is not None and axg is not None:
                    rec.home_shots = hs
                    rec.away_shots = as_
                    rec.home_sot = hst
                    rec.away_sot = ast
                    rec.home_npxg = float(hxg)
                    rec.away_npxg = float(axg)
                    matched_xg += 1
                if "pinnacle_1x2" in src_mc and "pinnacle_1x2" not in rec.market_close_odds:
                    rec.market_close_odds = {**rec.market_close_odds, "pinnacle_1x2": src_mc["pinnacle_1x2"]}
                    matched_odds += 1

        # 2. 若开启持久化，批量回写 SQLite 中尚未拥有 xG 或 Pinnacle 收盘赔率的 GLOBAL_CLUB 历史记录
        if persist_to_db:
            gc_rows = conn.execute(
                """
                SELECT match_id, kickoff_time, home_team, away_team, home_goals, away_goals,
                       home_npxg, market_close_odds
                FROM matches
                WHERE league = 'GLOBAL_CLUB'
                  AND home_goals IS NOT NULL AND away_goals IS NOT NULL
                """
            ).fetchall()

            updates: list[tuple[Any, ...]] = []
            for gr in gc_rows:
                eh = SPORTTERY_CN_TO_FD_EN.get(str(gr["home_team"]).strip())
                ea = SPORTTERY_CN_TO_FD_EN.get(str(gr["away_team"]).strip())
                if not eh or not ea:
                    continue
                cands = pool_index.get((eh, ea))
                if not cands:
                    continue
                g_date = datetime.fromisoformat(gr["kickoff_time"]).date()
                hg, ag = int(gr["home_goals"]), int(gr["away_goals"])
                best = next(
                    (c for c in cands if abs((g_date - c[0]).days) <= 2 and c[1] == hg and c[2] == ag),
                    None,
                )
                if best is None:
                    continue
                _, _, _, hs, as_, hst, ast, hxg, axg, src_mc = best
                cur_mc = json.loads(gr["market_close_odds"] or "{}")
                need_xg = gr["home_npxg"] is None and hxg is not None and axg is not None
                need_odds = "pinnacle_1x2" in src_mc and "pinnacle_1x2" not in cur_mc
                if not need_xg and not need_odds:
                    continue
                if need_odds:
                    cur_mc["pinnacle_1x2"] = src_mc["pinnacle_1x2"]
                    if "pinnacle_ah" in src_mc:
                        cur_mc["pinnacle_ah"] = src_mc["pinnacle_ah"]
                    if "pinnacle_ou25" in src_mc:
                        cur_mc["pinnacle_ou25"] = src_mc["pinnacle_ou25"]
                    matched_odds += 1
                if need_xg:
                    matched_xg += 1
                updates.append(
                    (
                        hs if need_xg else None,
                        as_ if need_xg else None,
                        hst if need_xg else None,
                        ast if need_xg else None,
                        float(hxg) if (hxg is not None) else gr["home_npxg"],
                        float(axg) if (axg is not None) else None,
                        json.dumps(cur_mc, ensure_ascii=False),
                        gr["match_id"],
                    )
                )

            if updates:
                conn.executemany(
                    """
                    UPDATE matches
                    SET home_shots = COALESCE(?, home_shots),
                        away_shots = COALESCE(?, away_shots),
                        home_sot   = COALESCE(?, home_sot),
                        away_sot   = COALESCE(?, away_sot),
                        home_npxg  = COALESCE(?, home_npxg),
                        away_npxg  = COALESCE(?, away_npxg),
                        market_close_odds = ?
                    WHERE match_id = ?
                    """,
                    updates,
                )
                conn.commit()
                updated_db = len(updates)

        return {"matched_xg": matched_xg, "matched_odds": matched_odds, "updated_db": updated_db}
    finally:
        conn.close()


class UnderstatXGClient:
    """Understat 公开联赛单场 xG 解析与本地 CSV 缓存客户端（按需调用，离线安全）。"""

    BASE_URL = "https://understat.com/league"
    DATES_DATA_RE = re.compile(r"datesData\s*=\s*JSON\.parse\('([^']+)'\)")

    def __init__(self, raw_xg_dir: str | Path, timeout_sec: int = 6):
        self.raw_xg_dir = Path(raw_xg_dir)
        self.raw_xg_dir.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = timeout_sec

    @staticmethod
    def season_code_to_start_year(season_code: str) -> int:
        """将 `'2425'` 转换为 Understat 赛季起始年份 `2024`。"""
        s = (season_code or "").strip()
        if len(s) == 4 and s.isdigit():
            return 2000 + int(s[:2])
        if len(s) >= 4 and s[:4].isdigit():
            return int(s[:4])
        return bjt_today().year

    @classmethod
    def parse_understat_html_or_json(cls, content: str) -> list[dict[str, Any]]:
        """解析 Understat 页面内嵌 `datesData` 或 JSON 接口响应，提取完场单场 xG。"""
        text = (content or "").strip()
        if not text:
            return []

        raw_items: list[dict[str, Any]] = []
        if text.startswith("{") or text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    raw_items = list(parsed.get("dates") or [])
                elif isinstance(parsed, list):
                    raw_items = parsed
            except Exception:
                raw_items = []
        else:
            m = cls.DATES_DATA_RE.search(text)
            if m:
                try:
                    decoded = codecs.decode(m.group(1), "unicode_escape")
                    raw_items = json.loads(decoded)
                except Exception:
                    raw_items = []

        out: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict) or not item.get("isResult"):
                continue
            try:
                dt_str = str(item.get("datetime") or "")[:10]
                d_val = date.fromisoformat(dt_str)
                h_title = str((item.get("h") or {}).get("title") or "").strip()
                a_title = str((item.get("a") or {}).get("title") or "").strip()
                xg_obj = item.get("xG") or {}
                h_xg = float(xg_obj.get("h"))
                a_xg = float(xg_obj.get("a"))
            except (TypeError, ValueError):
                continue
            if not h_title or not a_title:
                continue
            out.append(
                {
                    "date": d_val.isoformat(),
                    "home_team": UNDERSTAT_TEAM_ALIASES.get(h_title, h_title),
                    "away_team": UNDERSTAT_TEAM_ALIASES.get(a_title, a_title),
                    "home_npxg": round(max(0.05, h_xg), 4),
                    "away_npxg": round(max(0.05, a_xg), 4),
                }
            )
        return out

    def sync_season_to_csv(
        self,
        league: str,
        season: str,
        force_refresh: bool = False,
    ) -> int:
        """同步单个五大联赛赛季的 Understat 单场 xG 至 `raw_xg/{league}_{season}_npxg.csv`。"""
        slug = UNDERSTAT_LEAGUE_SLUGS.get(league.upper())
        if not slug:
            return 0
        out_csv = self.raw_xg_dir / f"{league.upper()}_{season}_npxg.csv"
        if out_csv.exists() and not force_refresh and out_csv.stat().st_size > 200:
            return sum(1 for _ in out_csv.open(encoding="utf-8")) - 1

        yr = self.season_code_to_start_year(season)
        url = f"{self.BASE_URL}/{slug}/{yr}"
        try:
            resp = requests.get(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                    )
                },
                timeout=self.timeout_sec,
            )
            if resp.status_code != 200:
                return 0
            rows = self.parse_understat_html_or_json(resp.text)
        except Exception as exc:
            logger.debug("Understat %s %s 跳过同步（离线或超时）: %s", league, season, exc)
            return 0

        if not rows:
            return 0

        with out_csv.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["date", "home_team", "away_team", "home_npxg", "away_npxg"])
            writer.writeheader()
            writer.writerows(rows)
        return len(rows)
