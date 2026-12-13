"""海外免 Key 公共完场比分兜底采集器（OpenLigaDB + ESPN Public Scoreboard + The Odds API Scores）。

设计背景：
- 中国体彩官方网关（`webapi.sporttery.cn`）在 Streamlit Cloud 等海外 AWS 节点访问时经常超时或返回空列表；
- 为确保云端用户半夜/次日点击「立即拉取完场比分自动批改红黑」仍能全自动拉到真实完场（及半场）比分：
  1. 优先对接零鉴权 **OpenLigaDB**（德甲 `bl1` / 德乙 `bl2` / 德丙 `bl3`，国内外直连稳如磐石且含半场比分）；
  2. 对接海外零鉴权 **ESPN Public Soccer Scoreboard API**（覆盖五大联赛、英冠、德乙、荷甲、葡超、日职、韩职、澳超、美职、欧冠、欧联、欧协联、亚冠等）；
  3. 若用户配置了 The Odds API Key 且仍有未匹配的过期待开奖注单，按注单对应 `sport_key` 按需补查 `/scores/?daysFrom=3`。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import logging
import re
from typing import Any

import requests

from .odds_autofill import SPORT_KEY_MAP, _team_matches_api_name
from .schema import MatchRecord, bjt_now_naive, to_bjt_aware
from .sporttery_realtime import pool_for_competition
from .understat_xg import SPORTTERY_CN_TO_FD_EN

logger = logging.getLogger(__name__)

_FD_EN_TO_CN_LOCAL: dict[str, str] = {en.lower(): cn for cn, en in reversed(list(SPORTTERY_CN_TO_FD_EN.items()))}
_EN_ABBREV_SYNONYMS: dict[str, list[str]] = {
    "man united": ["manchester united", "man utd"],
    "man utd": ["manchester united"],
    "man city": ["manchester city"],
    "nott'm forest": ["nottingham forest"],
    "wolves": ["wolverhampton wanderers", "wolverhampton"],
    "spurs": ["tottenham hotspur", "tottenham"],
    "sheffield utd": ["sheffield united"],
    "ath madrid": ["atletico madrid"],
    "ath bilbao": ["athletic club", "athletic bilbao"],
    "ein frankfurt": ["eintracht frankfurt"],
    "fc koln": ["koln", "cologne"],
    "m'gladbach": ["borussia monchengladbach", "monchengladbach"],
    "paris sg": ["paris saint germain", "psg"],
}

OPENLIGA_COMP_MAP: dict[str, list[str]] = {
    "德甲": ["bl1"],
    "德乙": ["bl2"],
}

ESPN_COMP_SLUG_MAP: dict[str, list[str]] = {
    "英超": ["eng.1"],
    "英冠": ["eng.2"],
    "英足总杯": ["eng.fa"],
    "英联赛杯": ["eng.league_cup"],
    "西甲": ["esp.1"],
    "西乙": ["esp.2"],
    "西国王杯": ["esp.copa_del_rey"],
    "德甲": ["ger.1"],
    "德乙": ["ger.2"],
    "德国杯": ["ger.dfb_pokal"],
    "意甲": ["ita.1"],
    "意大利杯": ["ita.coppa_italia"],
    "法甲": ["fra.1"],
    "法乙": ["fra.2"],
    "法国杯": ["fra.coupe_de_france"],
    "荷甲": ["ned.1"],
    "荷乙": ["ned.2"],
    "葡超": ["por.1"],
    "日职": ["jpn.1"],
    "日乙": ["jpn.2"],
    "韩职": ["kor.1"],
    "澳超": ["aus.1"],
    "美职": ["usa.1"],
    "沙职": ["ksa.1"],
    "巴甲": ["bra.1"],
    "巴乙": ["bra.2"],
    "巴西杯": ["bra.copa_do_brasil"],
    "阿甲": ["arg.1"],
    "挪超": ["nor.1"],
    "瑞超": ["swe.1"],
    "苏超": ["sco.1"],
    "土超": ["tur.1"],
    "欧冠": ["uefa.champions"],
    "欧罗巴": ["uefa.europa"],
    "欧协联": ["uefa.europa.conf"],
    "欧国联": ["uefa.nations"],
    "亚冠精英": ["afc.champions"],
    "亚冠乙": ["afc.cup"],
    "解放者杯": ["conmebol.libertadores"],
    "世界杯": ["fifa.world"],
}

ESPN_FALLBACK_SLUGS: list[str] = [
    "eng.1",
    "eng.2",
    "esp.1",
    "ger.1",
    "ger.2",
    "ita.1",
    "fra.1",
    "ned.1",
    "por.1",
    "jpn.1",
    "aus.1",
    "uefa.champions",
    "uefa.europa",
    "uefa.europa.conf",
]


def _team_matches_any(local_name: str, remote_name: str) -> bool:
    clean = local_name.strip()
    if _team_matches_api_name(clean, remote_name):
        return True
    fd_en = SPORTTERY_CN_TO_FD_EN.get(clean)
    if fd_en and _team_matches_api_name(fd_en, remote_name):
        return True
    # 若本地队名来自五大联赛英文缩写库（如 "Ein Frankfurt", "Man United", "Ath Madrid"）
    mapped_cn = _FD_EN_TO_CN_LOCAL.get(clean.lower())
    if mapped_cn and _team_matches_api_name(mapped_cn, remote_name):
        return True
    for syn in _EN_ABBREV_SYNONYMS.get(clean.lower(), []):
        if _team_matches_api_name(syn, remote_name):
            return True
    return False


def parse_openligadb_matches(
    raw_items: list[dict[str, Any]],
    comp_name: str,
) -> list[tuple[str, str, datetime, int, int, int | None, int | None, str]]:
    """解析 OpenLigaDB `/getmatchdata/{shortcut}` 完场赛果。"""
    out: list[tuple[str, str, datetime, int, int, int | None, int | None, str]] = []
    for item in raw_items:
        if not item.get("matchIsFinished"):
            continue
        t1 = str((item.get("team1") or {}).get("teamName") or "").strip()
        t2 = str((item.get("team2") or {}).get("teamName") or "").strip()
        utc_str = str(item.get("matchDateTimeUTC") or "").strip()
        if not (t1 and t2 and utc_str):
            continue
        try:
            dt_bjt = to_bjt_aware(datetime.fromisoformat(utc_str.replace("Z", "+00:00"))).replace(tzinfo=None)
        except Exception:
            continue

        hg: int | None = None
        ag: int | None = None
        ht_h: int | None = None
        ht_a: int | None = None
        for res in (item.get("matchResults") or []):
            r_kind = str(res.get("resultTypeKind") or "")
            r_name = str(res.get("resultName") or "")
            if r_kind == "HalfTime" or "Halbzeit" in r_name:
                ht_h = int(res.get("pointsTeam1", 0))
                ht_a = int(res.get("pointsTeam2", 0))
            elif r_kind == "After90Minutes" or "Endergebnis" in r_name:
                hg = int(res.get("pointsTeam1", 0))
                ag = int(res.get("pointsTeam2", 0))
        if hg is None or ag is None:
            continue
        mid = str(item.get("matchID") or f"{dt_bjt:%Y%m%d}_{t1}_{t2}")
        out.append((t1, t2, dt_bjt, hg, ag, ht_h, ht_a, f"OS_OLDB_{comp_name}_{mid}"))
    return out


def _extract_espn_halftime_scores(comp: dict[str, Any], home_c: dict[str, Any], away_c: dict[str, Any], hg: int, ag: int) -> tuple[int | None, int | None]:
    """从 ESPN Scoreboard competition 节点提取上半场比分（优先 linescores，其次 0:0 铁律与进球事件分钟数）。"""
    if hg == 0 and ag == 0:
        return 0, 0

    def _p1_from_linescores(c_obj: dict[str, Any]) -> int | None:
        ls = c_obj.get("linescores")
        if not isinstance(ls, list) or not ls:
            return None
        for item in ls:
            if isinstance(item, dict) and item.get("period") in (1, "1"):
                try:
                    return int(float(item.get("value", 0)))
                except (TypeError, ValueError):
                    return None
        if isinstance(ls[0], dict) and "value" in ls[0]:
            try:
                return int(float(ls[0]["value"]))
            except (TypeError, ValueError):
                return None
        return None

    ht_h = _p1_from_linescores(home_c)
    ht_a = _p1_from_linescores(away_c)
    if ht_h is not None and ht_a is not None and ht_h <= hg and ht_a <= ag:
        return ht_h, ht_a

    # 备选：从进球事件明细 details 统计上半场（<=45' 含 45'+补时）进球数
    details = comp.get("details")
    h_id = str((home_c.get("team") or {}).get("id") or "")
    a_id = str((away_c.get("team") or {}).get("id") or "")
    if isinstance(details, list) and details and h_id and a_id:
        g_h_1h = 0
        g_a_1h = 0
        g_tot = 0
        for d in details:
            if not isinstance(d, dict):
                continue
            if not (d.get("scoringPlay") or d.get("isGoal")):
                continue
            if d.get("shootout"):
                continue
            tid = str((d.get("team") or {}).get("id") or "")
            if tid not in (h_id, a_id):
                continue
            g_tot += 1
            clk = str((d.get("clock") or {}).get("displayValue") or "").strip()
            # 识别上半场时间标签：如 "12'", "45'", "45'+2'"（排除 "46'"~"120'"）
            m_min = re.match(r"^(\d+)", clk)
            is_p1 = False
            if (d.get("period") or {}).get("number") == 1:
                is_p1 = True
            elif m_min and int(m_min.group(1)) <= 45:
                is_p1 = True
            if is_p1:
                if tid == h_id:
                    g_h_1h += 1
                else:
                    g_a_1h += 1
        if g_tot == hg + ag and g_h_1h <= hg and g_a_1h <= ag:
            return g_h_1h, g_a_1h

    return None, None


def parse_espn_scoreboard_events(
    payload: dict[str, Any],
    slug: str,
) -> list[tuple[str, str, datetime, int, int, int | None, int | None, str]]:
    """解析 ESPN Public Scoreboard JSON 中的已完场（completed=True）赛果（含上半场比分提取）。"""
    out: list[tuple[str, str, datetime, int, int, int | None, int | None, str]] = []
    for ev in (payload.get("events") or []):
        status_type = ((ev.get("status") or {}).get("type") or {})
        if not status_type.get("completed"):
            continue
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp0 = comps[0]
        competitors = comp0.get("competitors") or []
        home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not (home_c and away_c):
            continue
        h_name = str(((home_c.get("team") or {}).get("displayName")) or ((home_c.get("team") or {}).get("shortDisplayName")) or "").strip()
        a_name = str(((away_c.get("team") or {}).get("displayName")) or ((away_c.get("team") or {}).get("shortDisplayName")) or "").strip()
        try:
            hg = int(float(home_c.get("score")))
            ag = int(float(away_c.get("score")))
        except (TypeError, ValueError):
            continue
        ht_h, ht_a = _extract_espn_halftime_scores(comp0, home_c, away_c, hg, ag)
        dt_str = str(ev.get("date") or "").strip()
        try:
            dt_bjt = to_bjt_aware(datetime.fromisoformat(dt_str.replace("Z", "+00:00"))).replace(tzinfo=None)
        except Exception:
            dt_bjt = bjt_now_naive()
        ev_id = str(ev.get("id") or f"{dt_bjt:%Y%m%d}_{h_name}_{a_name}")
        out.append((h_name, a_name, dt_bjt, hg, ag, ht_h, ht_a, f"OS_ESPN_{slug}_{ev_id}"))
    return out


def fetch_overseas_finished_scores_for_bets(
    pending_bets: list[dict[str, Any]],
    odds_api_key: str = "",
    timeout_sec: int = 6,
    allow_paid_odds_api_scores: bool = False,
) -> list[MatchRecord]:
    """针对体彩网关不可达的海外节点，按待结算注单精准补拉 OpenLigaDB / ESPN 完场比分（默认严禁自动调用付费 Odds API /scores）。"""
    if not pending_bets:
        return []

    now_bjt = bjt_now_naive()
    # 仅针对开球至少已过 105 分钟（预计已完场）的待开奖注单发起兜底查询
    eligible: list[dict[str, Any]] = []
    for b in pending_bets:
        try:
            ko = to_bjt_aware(datetime.fromisoformat(str(b["kickoff_time"]))).replace(tzinfo=None)
        except Exception:
            continue
        if ko <= now_bjt - timedelta(minutes=105):
            eligible.append({**b, "_ko_dt": ko})
    if not eligible:
        return []

    min_d = min(b["_ko_dt"].date() for b in eligible) - timedelta(days=1)
    max_d = max(b["_ko_dt"].date() for b in eligible) + timedelta(days=1)
    date_range_str = f"{min_d:%Y%m%d}-{max_d:%Y%m%d}"

    needed_comps = {str(b.get("competition") or "").strip() for b in eligible}
    oldb_targets: list[tuple[str, str]] = []
    espn_slugs: list[str] = []
    for comp in needed_comps:
        for sc in OPENLIGA_COMP_MAP.get(comp, []):
            oldb_targets.append((comp, sc))
        for sl in ESPN_COMP_SLUG_MAP.get(comp, []):
            if sl not in espn_slugs:
                espn_slugs.append(sl)
    if not espn_slugs:
        espn_slugs = list(ESPN_FALLBACK_SLUGS)

    raw_pool: list[tuple[str, str, datetime, int, int, int | None, int | None, str, str]] = []

    def _fetch_oldb(task: tuple[str, str]) -> list[tuple[str, str, datetime, int, int, int | None, int | None, str, str]]:
        comp_lbl, sc = task
        rows_out: list[tuple[str, str, datetime, int, int, int | None, int | None, str, str]] = []
        try:
            resp = requests.get(f"https://api.openligadb.de/getmatchdata/{sc}", timeout=timeout_sec)
            if resp.ok:
                for row in parse_openligadb_matches(resp.json(), comp_lbl):
                    rows_out.append((*row, "openligadb"))
        except Exception as exc:
            logger.debug("OpenLigaDB 拉取 %s 失败: %s", sc, exc)
        return rows_out

    def _fetch_espn(sl: str) -> list[tuple[str, str, datetime, int, int, int | None, int | None, str, str]]:
        rows_out: list[tuple[str, str, datetime, int, int, int | None, int | None, str, str]] = []
        try:
            url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{sl}/scoreboard?dates={date_range_str}"
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout_sec)
            if resp.ok:
                for row in parse_espn_scoreboard_events(resp.json(), sl):
                    rows_out.append((*row, "espn"))
        except Exception as exc:
            logger.debug("ESPN Scoreboard 拉取 %s 失败: %s", sl, exc)
        return rows_out

    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch in pool.map(_fetch_oldb, oldb_targets):
            raw_pool.extend(batch)
        for batch in pool.map(_fetch_espn, espn_slugs):
            raw_pool.extend(batch)

    matched_records: dict[str, MatchRecord] = {}
    matched_bet_ids: set[int] = set()

    for b in eligible:
        b_id = int(b.get("bet_id", 0))
        b_h = str(b["home_team"]).strip()
        b_a = str(b["away_team"]).strip()
        b_ko: datetime = b["_ko_dt"]
        b_comp = str(b.get("competition") or "").strip()

        for r_h, r_a, r_ko, hg, ag, ht_h, ht_a, raw_mid, src_name in raw_pool:
            if abs((r_ko - b_ko).total_seconds()) > 48 * 3600:
                continue
            if _team_matches_any(b_h, r_h) and _team_matches_any(b_a, r_a):
                matched_records[raw_mid] = MatchRecord(
                    match_id=raw_mid,
                    league=pool_for_competition(b_comp),
                    season=str(b_ko.year),
                    kickoff_time=b_ko,
                    home_team=b_h,
                    away_team=b_a,
                    home_goals=hg,
                    away_goals=ag,
                    ht_home_goals=ht_h,
                    ht_away_goals=ht_a,
                    market_open_odds={"competition": b_comp, "source": src_name},
                    market_close_odds={"competition": b_comp, "source": src_name},
                )
                matched_bet_ids.add(b_id)
                break

    # 3. 仅在显式开启 allow_paid_odds_api_scores=True 时才调用收费 /scores/?daysFrom=3（每次耗 2 额度/联赛），默认关闭杜绝后台偷跑额度
    rem_bets = [b for b in eligible if int(b.get("bet_id", 0)) not in matched_bet_ids]
    if allow_paid_odds_api_scores and rem_bets and odds_api_key.strip():
        sport_keys: list[str] = []
        for b in rem_bets:
            for sk in SPORT_KEY_MAP.get(str(b.get("competition") or "").strip(), []):
                if sk not in sport_keys:
                    sport_keys.append(sk)
        for sk in sport_keys[:4]:
            try:
                url = f"https://api.the-odds-api.com/v4/sports/{sk}/scores/?daysFrom=3&apiKey={odds_api_key.strip()}"
                resp = requests.get(url, timeout=timeout_sec)
                if not resp.ok:
                    continue
                for ev in resp.json():
                    if not ev.get("completed"):
                        continue
                    scores_list = ev.get("scores") or []
                    h_en = str(ev.get("home_team") or "").strip()
                    a_en = str(ev.get("away_team") or "").strip()
                    h_sc = next((s.get("score") for s in scores_list if s.get("name") == h_en), None)
                    a_sc = next((s.get("score") for s in scores_list if s.get("name") == a_en), None)
                    if h_sc is None or a_sc is None:
                        continue
                    try:
                        hg_o, ag_o = int(float(h_sc)), int(float(a_sc))
                        ko_o = to_bjt_aware(datetime.fromisoformat(str(ev.get("commence_time", "")).replace("Z", "+00:00"))).replace(tzinfo=None)
                    except Exception:
                        continue
                    for b in rem_bets:
                        if abs((ko_o - b["_ko_dt"]).total_seconds()) > 48 * 3600:
                            continue
                        if _team_matches_any(str(b["home_team"]), h_en) and _team_matches_any(str(b["away_team"]), a_en):
                            mid_o = f"OS_ODDSAPI_{ev.get('id', f'{ko_o:%Y%m%d}_{h_en}_{a_en}')}"
                            b_comp = str(b.get("competition") or "").strip()
                            matched_records[mid_o] = MatchRecord(
                                match_id=mid_o,
                                league=pool_for_competition(b_comp),
                                season=str(b["_ko_dt"].year),
                                kickoff_time=b["_ko_dt"],
                                home_team=str(b["home_team"]).strip(),
                                away_team=str(b["away_team"]).strip(),
                                home_goals=hg_o,
                                away_goals=ag_o,
                                market_open_odds={"competition": b_comp, "source": "the_odds_api_scores"},
                                market_close_odds={"competition": b_comp, "source": "the_odds_api_scores"},
                            )
                            break
            except Exception as exc:
                logger.debug("Odds API scores 拉取 %s 失败: %s", sk, exc)

    return list(matched_records.values())
