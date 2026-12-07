"""全球主流足球赛事（五大联赛、欧冠、欧罗巴、欧协联、世界杯、欧国联、亚冠、日职、韩K、巴甲等）赛后分钟级实时同步与今日待赛拉取引擎。

核心能力：
1. 覆盖全球 30+ 主流俱乐部联赛、跨国洲际杯赛（欧冠/欧罗巴/亚冠/解放者杯/世俱杯）与国家队大赛（世界杯/世预赛/欧国联/欧洲杯/亚洲杯/美洲杯）；
2. 赛后实时更新：联合调用 `getUniformMatchResultV1`（分段日期赛果）与 `getMatchLiveV1`（完场即时比分流），今天刚踢完点同步即可入库；
3. 今日待赛自动拉取：实时解析 `getMatchCalculatorV1` 在售对阵（含胜平负 HAD、让球 HHAD、总进球 TTG 赔率并自动折算大小球 2.5 参考赔率）；
4. 跨联赛实力层级先验（`LEAGUE_STRENGTH_PRIOR`）：为跨国杯赛（如欧冠、亚冠）中的不同联赛球队提供科学的基准攻防先验锚定。
"""


from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import sqlite3
import time
from typing import Any
import requests

from .schema import MatchRecord, bjt_now_naive, bjt_today

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
HEADERS_SPORTTERY = {
    "User-Agent": UA,
    "Referer": "https://www.sporttery.cn/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "close",
}

RESULT_API = "https://webapi.sporttery.cn/gateway/uniform/football/getUniformMatchResultV1.qry"
LIVE_API = "https://webapi.sporttery.cn/gateway/uniform/fb/getMatchLiveV1.qry"
SELLING_API = "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry"

# 国家队赛事集合（独立于俱乐部池建模，采用长半衰期与中立场地可选开关）
INTERNATIONAL_COMPETITIONS = {
    "世界杯",
    "世预赛",
    "欧国联",
    "欧洲杯",
    "欧预赛",
    "美洲杯",
    "亚洲杯",
    "亚预赛",
    "非洲杯",
    "金杯赛",
    "国际赛",
    "奥运男足",
    "东亚锦",
}

# 默认中立场地大赛（决赛圈通常在中立国举行）
DEFAULT_NEUTRAL_COMPETITIONS = {
    "世界杯",
    "欧洲杯",
    "美洲杯",
    "亚洲杯",
    "非洲杯",
    "俱世界杯",
}

# 跨联赛俱乐部实力对数先验偏移（以中等主流联赛 0.0 为基准；正值表示联赛整体攻防强度更高，用于欧冠/亚冠跨联赛锚定）
LEAGUE_STRENGTH_PRIOR: dict[str, float] = {
    # 第一梯队：欧洲五大联赛与欧冠
    "英超": 0.28,
    "西甲": 0.22,
    "德甲": 0.21,
    "意甲": 0.20,
    "法甲": 0.14,
    "欧冠": 0.24,
    # 第二梯队：欧战杯赛、欧洲强次级与巴甲/阿甲
    "欧罗巴": 0.12,
    "欧协联": 0.04,
    "葡超": 0.06,
    "荷甲": 0.06,
    "巴甲": 0.08,
    "解放者杯": 0.06,
    "阿甲": 0.03,
    "英冠": 0.04,
    "比甲": 0.02,
    "德乙": -0.02,
    "西乙": -0.03,
    "意乙": -0.04,
    "法乙": -0.05,
    "苏超": -0.04,
    # 第三梯队：美职、墨超、北欧与亚洲顶级赛事
    "美职": -0.04,
    "墨超": -0.03,
    "沙职": -0.05,
    "亚冠精英": -0.08,
    "日职": -0.08,
    "韩职": -0.10,
    "瑞超": -0.10,
    "挪超": -0.08,
    # 第四梯队：亚太次级与区域杯赛
    "澳超": -0.16,
    "日乙": -0.18,
    "亚冠乙": -0.22,
}

# 前端展示与入库过滤的主流赛事目录（过滤冷门低级别业余杯赛，确保跨联赛矩阵收敛极速且无噪声污染）
MAINSTREAM_TOURNAMENT_CATEGORIES: dict[str, list[str]] = {
    "洲际俱乐部杯赛": ["欧冠", "欧罗巴", "欧协联", "亚冠精英", "亚冠乙", "解放者杯", "俱世界杯", "欧超杯"],
    "国家队洲际与世界大赛": ["世界杯", "世预赛", "欧国联", "欧洲杯", "欧预赛", "美洲杯", "亚洲杯", "亚预赛", "非洲杯", "国际赛"],
    "欧洲主流联赛": ["英超", "西甲", "德甲", "意甲", "法甲", "英冠", "德乙", "荷甲", "葡超", "瑞超", "挪超", "苏超", "比甲"],
    "亚太与美洲主流联赛": ["日职", "韩职", "巴甲", "美职", "澳超", "沙职", "日乙", "阿甲", "墨超"],
}

ALLOWED_MAINSTREAM_COMPETITIONS: set[str] = {
    comp for group in MAINSTREAM_TOURNAMENT_CATEGORIES.values() for comp in group
} | {"英足总杯", "英联赛杯", "西国王杯", "德国杯", "意大利杯", "法国杯", "日天皇杯", "日联赛杯"}

# 赛事含金量分级权重（对标职业庄家精算配置：正赛 1.0 / 预选赛 0.80 / 欧国联 0.65 / 友谊赛 0.30）
COMPETITION_IMPORTANCE_WEIGHTS: dict[str, float] = {
    # 国家队大赛正赛（全力争胜）
    "世界杯": 1.00,
    "欧洲杯": 1.00,
    "美洲杯": 1.00,
    "亚洲杯": 1.00,
    "非洲杯": 0.95,
    # 国家队正式预选赛
    "世预赛": 0.80,
    "欧预赛": 0.80,
    "亚预赛": 0.80,
    # 欧国联（半正式锦标，部分豪门存在考察轮换，权重介于预选赛与热身赛之间）
    "欧国联": 0.65,
    "东亚锦": 0.55,
    # 国际友谊赛/热身赛（大量替补考察，压至 0.30 严防干扰正赛定价！）
    "国际赛": 0.30,
    # 俱乐部国内轮换杯赛
    "英联赛杯": 0.65,
    "日联赛杯": 0.65,
    "英足总杯": 0.75,
    "西国王杯": 0.75,
    "德国杯": 0.75,
    "意大利杯": 0.75,
    "法国杯": 0.72,
    "日天皇杯": 0.70,
}

# 国家队赛事在体彩赛果网关中的官方 leagueId（用于 2018-2024 长周期精准快速回溯，免扫数万场早期俱乐部旧比赛）
INTERNATIONAL_LEAGUE_IDS = [72, 73, 127, 27, 28, 13, 4, 5, 3, 39]


@dataclass
class UpcomingFixture:
    """今日实时在售/待开踢焦点比赛实体（支持体彩+雷速双源融合）。"""

    match_id: str
    match_num_str: str
    competition: str
    pool_code: str  # 'GLOBAL_CLUB' | 'GLOBAL_INTL'
    kickoff_time: datetime
    home_team: str
    away_team: str
    home_rank: str
    away_rank: str
    had_odds: tuple[float, float, float] | None
    hhad_line: float | None
    hhad_odds: tuple[float, float, float] | None
    ou25_implied_odds: tuple[float, float, float] | tuple[float, float] | None
    is_neutral_default: bool
    source_tag: str = "体彩"
    leisu_intel: str = ""
    hafu_odds: dict[str, float] | None = None
    ttg_odds: dict[str, float] | None = None


def pool_for_competition(comp_name: str) -> str:
    """将赛事路由至『全球俱乐部统一池』或『国际国家队统一池』。"""
    clean = (comp_name or "").strip()
    if clean in INTERNATIONAL_COMPETITIONS or any(k in clean for k in ("世预", "欧预", "亚预", "世界杯", "欧洲杯", "欧国联", "亚洲杯", "美洲杯")):
        return "GLOBAL_INTL"
    return "GLOBAL_CLUB"


_SESSION: requests.Session | None = None


def _get_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": UA,
                "Referer": "https://www.sporttery.cn/",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        _SESSION = s
    return _SESSION


def _http_get_json(url: str, timeout: int = 10) -> dict[str, Any]:
    global _SESSION
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = _get_session().get(url, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_exc = exc
            _SESSION = None
            if attempt == 0:
                time.sleep(0.15)
    assert last_exc is not None
    raise last_exc


def _parse_score_colon(s: str | None) -> tuple[int | None, int | None]:
    if not s or ":" not in str(s):
        return None, None
    p1, p2 = str(s).split(":", 1)
    try:
        return int(p1), int(p2)
    except ValueError:
        return None, None


def _safe_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return f if f > 1.0 else None
    except (TypeError, ValueError):
        return None


class SportteryRealtimeCollector:
    """体彩全球赛事实时赛果与今日待赛盘口采集器（带本地快照缓存，离线/弱网零阻塞）。"""

    def __init__(self, timeout_sec: int = 6, cache_dir: str | Path | None = None):
        self.timeout_sec = timeout_sec
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def fetch_finished_matches(
        self,
        days_back: int = 14,
        include_live_finished: bool = True,
    ) -> list[MatchRecord]:
        """按最大 50 天分片拉取全球完场赛果，并合并即时比分流中刚刚结束的场次（分钟级时效）。"""
        end_dt = bjt_today()
        start_dt = end_dt - timedelta(days=max(1, days_back))
        by_id: dict[str, MatchRecord] = {}

        # 分片拉取（体彩单次查询跨度上限约 60 天）
        cur_start = start_dt
        while cur_start <= end_dt:
            cur_end = min(end_dt, cur_start + timedelta(days=49))
            chunk_rows = self._fetch_result_chunk(cur_start, cur_end)
            for row in chunk_rows:
                rec = self._result_row_to_record(row)
                if rec is not None:
                    by_id[rec.match_id] = rec
            cur_start = cur_end + timedelta(days=1)

        if include_live_finished:
            for row in self._fetch_live_feed():
                rec = self._live_row_to_record(row)
                if rec is not None and rec.is_finished:
                    by_id[rec.match_id] = rec

        out = sorted(by_id.values(), key=lambda r: (r.kickoff_time, r.match_id))
        logger.info("全球实时赛果同步完成 (%d 天窗口): 共获取 %d 场完场比赛", days_back, len(out))
        return out

    def fetch_today_upcoming(self, use_cache_first: bool = False, cache_ttl_sec: int = 600) -> list[UpcomingFixture]:
        """单次合并请求拉取今日在售/待开踢的全部全球焦点赛事及 HAD/HHAD/TTG 赔率（本地缓存 10 分钟自动过期换新）。"""
        cache_file = (self.cache_dir / "today_upcoming_cache.json") if self.cache_dir else None
        data: dict[str, Any] | None = None

        if use_cache_first and cache_file and cache_file.exists():
            age_sec = time.time() - cache_file.stat().st_mtime
            if age_sec < cache_ttl_sec:
                try:
                    data = json.loads(cache_file.read_text(encoding="utf-8"))
                except Exception:
                    data = None

        if data is None:
            url = f"{SELLING_API}?poolCode=had,hhad,ttg,hafu&channel=c"
            try:
                data = _http_get_json(url, timeout=self.timeout_sec)
                if cache_file and data.get("value"):
                    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception as exc:
                logger.warning("拉取今日在售盘口失败，回退本地缓存: %s", exc)
                if cache_file and cache_file.exists():
                    try:
                        data = json.loads(cache_file.read_text(encoding="utf-8"))
                    except Exception:
                        data = {}
                else:
                    data = {}

        by_mid: dict[str, dict[str, Any]] = {}
        for day_block in (data.get("value") or {}).get("matchInfoList") or []:
            for row in day_block.get("subMatchList") or []:
                mid = str(row.get("matchId") or "")
                if not mid:
                    continue
                by_mid[mid] = {
                    "base": row,
                    "had": row.get("had") or {},
                    "hhad": row.get("hhad") or {},
                    "ttg": row.get("ttg") or row.get("oddsList") or {},
                    "hafu": row.get("hafu") or {},
                }

        fixtures: list[UpcomingFixture] = []
        for mid, pack in by_mid.items():
            row = pack["base"]
            # 统一使用官方全称（若无则用简称），与赛果接口 `allHomeTeam` 100% 严格对齐！
            home = (row.get("homeTeamAllName") or row.get("homeTeamAbbName") or "").strip()
            away = (row.get("awayTeamAllName") or row.get("awayTeamAbbName") or "").strip()
            comp = (row.get("leagueAbbName") or row.get("leagueAllName") or "国际赛事").strip()
            if not home or not away:
                continue

            d_str = row.get("matchDate") or bjt_today().isoformat()
            t_str = (row.get("matchTime") or "20:00:00")[:8]
            try:
                kickoff = datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M:%S")
            except ValueError:
                kickoff = bjt_now_naive().replace(microsecond=0) + timedelta(hours=2)

            had = pack.get("had") or {}
            oh, od, oa = _safe_float(had.get("h")), _safe_float(had.get("d")), _safe_float(had.get("a"))
            had_tuple = (oh, od, oa) if (oh and od and oa) else None

            hhad = pack.get("hhad") or {}
            gl_raw = hhad.get("goalLine") or hhad.get("goalLineValue")
            hhad_line: float | None = None
            if gl_raw not in (None, ""):
                try:
                    hhad_line = float(str(gl_raw).replace("+", ""))
                except ValueError:
                    hhad_line = None
            hh, hd, ha = _safe_float(hhad.get("h")), _safe_float(hhad.get("d")), _safe_float(hhad.get("a"))
            hhad_tuple = (hh, hd, ha) if (hh and hd and ha) else None

            ou25_tuple = _derive_ou25_from_ttg(pack.get("ttg"))
            ttg_dict = _parse_ttg_odds_dict(pack.get("ttg"))

            hafu_raw = pack.get("hafu") or {}
            hafu_dict: dict[str, float] = {}
            for hk in ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa"):
                hv = _safe_float(hafu_raw.get(hk))
                if hv and hv > 1.0:
                    hafu_dict[hk] = hv

            fixtures.append(
                UpcomingFixture(
                    match_id=f"JC_{mid}",
                    match_num_str=str(row.get("matchNumStr") or mid),
                    competition=comp,
                    pool_code=pool_for_competition(comp),
                    kickoff_time=kickoff,
                    home_team=home,
                    away_team=away,
                    home_rank=str(row.get("homeRank") or ""),
                    away_rank=str(row.get("awayRank") or ""),
                    had_odds=had_tuple,
                    hhad_line=hhad_line,
                    hhad_odds=hhad_tuple,
                    ou25_implied_odds=ou25_tuple,
                    is_neutral_default=(comp in DEFAULT_NEUTRAL_COMPETITIONS),
                    hafu_odds=hafu_dict if len(hafu_dict) == 9 else None,
                    ttg_odds=ttg_dict,
                )
            )

        fixtures.sort(key=lambda f: (f.kickoff_time, f.match_num_str))
        return fixtures

    def _fetch_result_chunk(
        self,
        begin: date,
        end: date,
        league_id: int | str = "",
        page_size: int = 100,
        max_pages: int = 12,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            url = (
                f"{RESULT_API}?matchBeginDate={begin.isoformat()}&matchEndDate={end.isoformat()}"
                f"&leagueId={league_id}&pageSize={page_size}&pageNo={page}&isFix=0&matchPage=1&pcOrWap=1"
            )
            try:
                data = _http_get_json(url, timeout=self.timeout_sec)
            except Exception as exc:
                logger.warning("拉取赛果分片 %s..%s (lid=%s) 第 %d 页失败: %s", begin, end, league_id, page, exc)
                break
            if not data.get("success") and str(data.get("errorCode")) != "0":
                break
            val = data.get("value") or {}
            batch = val.get("matchResult") or []
            rows.extend(batch)
            total = int(val.get("total") or 0)
            if page * page_size >= total or not batch:
                break
            time.sleep(0.05)
        return rows

    def fetch_golden_horizon_backfill(
        self,
        club_start: date = date(2024, 5, 1),
        intl_start: date = date(2018, 6, 1),
    ) -> list[MatchRecord]:
        """一次性回溯补齐庄家级黄金时间窗：
        1. `club_start` 至今（默认近 2.5 年）：全量主流俱乐部赛事 + 同期国家队赛事；
        2. `intl_start` 至 `club_start`（默认 2018-06 至 2024-04，完整覆盖两届世界杯+洲际杯+欧国联+世预赛）：
           按国家队专属 `leagueId` 精准拉取，不引入陈旧俱乐部噪声。
        """
        today = bjt_today()
        by_id: dict[str, MatchRecord] = {}

        # 第一部分：2018-06 .. club_start 的两届世界杯周期国家队历史
        logger.info("开始回溯国家队两届世界杯周期历史 (%s -> %s)...", intl_start, club_start - timedelta(days=1))
        intl_end = club_start - timedelta(days=1)
        for lid in INTERNATIONAL_LEAGUE_IDS:
            cur = intl_start
            while cur <= intl_end:
                c_end = min(intl_end, cur + timedelta(days=54))
                for row in self._fetch_result_chunk(cur, c_end, league_id=lid, max_pages=10):
                    rec = self._result_row_to_record(row)
                    if rec is not None:
                        by_id[rec.match_id] = rec
                cur = c_end + timedelta(days=1)

        # 第二部分：club_start .. today 的近 2.5 年全球俱乐部主流赛事 + 同期国家队赛事
        logger.info("开始回溯全球主流俱乐部与国家队近 2.5 年黄金期 (%s -> %s)...", club_start, today)
        cur = club_start
        while cur <= today:
            c_end = min(today, cur + timedelta(days=49))
            for row in self._fetch_result_chunk(cur, c_end, league_id="", max_pages=16):
                rec = self._result_row_to_record(row)
                if rec is not None:
                    by_id[rec.match_id] = rec
            cur = c_end + timedelta(days=1)

        # 合并刚刚结束的实时流
        for row in self._fetch_live_feed():
            rec = self._live_row_to_record(row)
            if rec is not None and rec.is_finished:
                by_id[rec.match_id] = rec

        out = sorted(by_id.values(), key=lambda r: (r.kickoff_time, r.match_id))
        logger.info("黄金时间窗全量回溯完成：共获得 %d 场高价值完场记录", len(out))
        return out

    def _fetch_live_feed(self) -> list[dict[str, Any]]:
        url = f"{LIVE_API}?matchIds=&eventTc=goals,penalty_shootout&method=live"
        try:
            data = _http_get_json(url, timeout=self.timeout_sec)
            val = data.get("value")
            return val if isinstance(val, list) else []
        except Exception:
            return []

    @staticmethod
    def _result_row_to_record(row: dict[str, Any]) -> MatchRecord | None:
        mid = row.get("matchId")
        if not mid:
            return None
        home = (row.get("allHomeTeam") or row.get("homeTeam") or "").strip()
        away = (row.get("allAwayTeam") or row.get("awayTeam") or "").strip()
        if not home or not away:
            return None
        ft_h, ft_a = _parse_score_colon(row.get("sectionsNo999"))
        if ft_h is None or ft_a is None:
            return None
        ht_h, ht_a = _parse_score_colon(row.get("sectionsNo1"))
        comp = (row.get("leagueNameAbbr") or row.get("leagueName") or "其他赛事").strip()
        if comp not in ALLOWED_MAINSTREAM_COMPETITIONS:
            return None
        pool = pool_for_competition(comp)

        d_str = (row.get("matchDate") or bjt_today().isoformat())[:10]
        try:
            # 完场接口仅精确到日，默认标记为当日 12:00，配合 2.2 小时防穿越窗口对次日及之后比赛生效
            kickoff = datetime.strptime(f"{d_str} 12:00:00", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

        oh, od, oa = _safe_float(row.get("h")), _safe_float(row.get("d")), _safe_float(row.get("a"))
        gl = row.get("goalLine")
        close_odds: dict[str, Any] = {"competition": comp}
        if oh and od and oa and (gl is None or str(gl).strip() in ("", "0", "0.0", "+0")):
            close_odds["sporttery_1x2"] = {"h": oh, "d": od, "a": oa}

        return MatchRecord(
            match_id=f"JC_{mid}",
            league=pool,
            season=str(kickoff.year),
            kickoff_time=kickoff,
            home_team=home,
            away_team=away,
            home_goals=ft_h,
            away_goals=ft_a,
            ht_home_goals=ht_h,
            ht_away_goals=ht_a,
            market_open_odds={"competition": comp},
            market_close_odds=close_odds,
        )

    @staticmethod
    def _live_row_to_record(row: dict[str, Any]) -> MatchRecord | None:
        mid = row.get("matchId")
        if not mid:
            return None
        mst = str(row.get("matchStatus") or "")
        mname = str(row.get("matchStatusName") or "")
        if "完" not in mname and mst not in {"9", "11", "End", "Finished"}:
            return None
        ft_h, ft_a = _parse_score_colon(row.get("sectionsNo999"))
        if ft_h is None or ft_a is None:
            return None
        ht_h, ht_a = _parse_score_colon(row.get("sectionsNo1"))
        home = (row.get("homeTeamAllName") or row.get("homeTeamAbbName") or "").strip()
        away = (row.get("awayTeamAllName") or row.get("awayTeamAbbName") or "").strip()
        comp = (row.get("leagueAbbName") or "国际赛事").strip()
        if not home or not away:
            return None
        d_str = (row.get("matchDate") or bjt_today().isoformat())[:10]
        t_str = (row.get("matchTime") or "12:00:00")[:8]
        if len(t_str) == 5:
            t_str += ":00"
        try:
            kickoff = datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            kickoff = bjt_now_naive().replace(microsecond=0) - timedelta(hours=3)
        return MatchRecord(
            match_id=f"JC_{mid}",
            league=pool_for_competition(comp),
            season=str(kickoff.year),
            kickoff_time=kickoff,
            home_team=home,
            away_team=away,
            home_goals=ft_h,
            away_goals=ft_a,
            ht_home_goals=ht_h,
            ht_away_goals=ht_a,
            market_open_odds={"competition": comp},
            market_close_odds={"competition": comp},
        )


def import_legacy_sporttery_history(legacy_db_path: str | Path) -> list[MatchRecord]:
    """只读导入旧库 `data/football.db` 中已积累的真实 `sporttery_result` 完场历史（严格过滤掉 mock 数据）。"""
    path = Path(legacy_db_path)
    if not path.exists():
        return []
    out: list[MatchRecord] = []
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT match_id, league, kickoff, home, away, score_home, score_away, ht_home, ht_away "
            "FROM matches WHERE source = 'sporttery_result' AND status = 'finished' "
            "AND score_home IS NOT NULL AND score_away IS NOT NULL"
        ).fetchall()
        for r in rows:
            comp = str(r["league"] or "").strip()
            if comp not in ALLOWED_MAINSTREAM_COMPETITIONS:
                continue
            dt = datetime.fromisoformat(str(r["kickoff"])).replace(tzinfo=None)
            mid = str(r["match_id"]).replace("JC-", "JC_")
            out.append(
                MatchRecord(
                    match_id=mid,
                    league=pool_for_competition(comp),
                    season=str(dt.year),
                    kickoff_time=dt,
                    home_team=str(r["home"]).strip(),
                    away_team=str(r["away"]).strip(),
                    home_goals=int(r["score_home"]),
                    away_goals=int(r["score_away"]),
                    ht_home_goals=int(r["ht_home"]) if r["ht_home"] is not None else None,
                    ht_away_goals=int(r["ht_away"]) if r["ht_away"] is not None else None,
                    market_open_odds={"competition": comp},
                    market_close_odds={"competition": comp},
                )
            )
    finally:
        conn.close()
    return out


# 非主流国内联赛但在欧冠/欧罗巴/欧协联/亚冠常客俱乐部的专属精细先验（防止无国内联赛记录的球队误继承『欧冠 +0.24』顶级先验！）
CONTINENTAL_ONLY_CLUB_PRIORS: dict[str, float] = {
    # 欧洲非五大联赛传统欧战豪强
    "加拉塔萨雷": 0.04,
    "费内巴切": 0.03,
    "贝西克塔斯": -0.04,
    "凯尔特人": 0.02,
    "格拉斯哥流浪": -0.02,
    "流浪者": -0.02,
    "奥林匹亚科斯": 0.02,
    "塞萨洛尼基": -0.04,
    "帕纳辛纳科斯": -0.05,
    "雅典AEK": -0.05,
    "布鲁日": 0.05,
    "圣吉罗斯": 0.03,
    "安德莱赫特": -0.04,
    "萨尔茨堡": -0.02,
    "萨尔茨堡红牛": -0.02,
    "格拉茨风暴": -0.14,
    "布拉格斯拉维亚": -0.03,
    "布拉格斯巴达": -0.04,
    "比尔森": -0.06,
    "比尔森胜利": -0.06,
    "顿涅茨克矿工": -0.04,
    "基辅迪纳摩": -0.10,
    "萨格勒布迪纳摩": -0.12,
    "贝尔格莱德红星": -0.10,
    "哥本哈根": -0.04,
    "中日德兰": -0.06,
    "博德闪耀": -0.03,
    "年轻人": -0.12,
    "巴塞尔": -0.10,
    "卢加诺": -0.16,
    "费伦茨瓦罗斯": -0.15,
    "卡拉巴赫": -0.16,
    "卢多戈雷茨": -0.18,
    "华沙莱吉亚": -0.16,
    "波兹南莱赫": -0.16,
    "比亚韦斯托克": -0.18,
    "雅盖隆": -0.18,
    "布拉迪斯拉发": -0.24,
    "奥莫尼亚": -0.26,
    "帕福斯FC": -0.22,
    "采列": -0.28,
    "库奥皮奥": -0.36,
    # 亚冠非中日韩沙外协常客
    "柔佛新山": -0.14,
    "武里南联": -0.20,
    "曼谷联": -0.24,
    "狮城水手": -0.34,
    "柴桢": -0.40,
}

CONTINENTAL_CUP_COMPETITIONS = {"欧冠", "欧罗巴", "欧协联", "亚冠精英", "亚冠乙", "解放者杯", "俱世界杯", "欧超杯"}

CUP_ONLY_FALLBACK_PRIOR: dict[str, float] = {
    "欧冠": -0.10,
    "欧罗巴": -0.16,
    "欧协联": -0.28,
    "解放者杯": -0.04,
    "俱世界杯": -0.06,
    "亚冠精英": -0.24,
    "亚冠乙": -0.42,
}


def compute_team_tier_priors(matches: list[MatchRecord]) -> dict[str, float]:
    """统计每支俱乐部最常参加的国内联赛，赋予对应的跨联赛基准层级先验。

    关键修正：仅在洲际杯赛出现（无五大联赛/主流国内联赛样本）的外协球队，
    严禁直接套用『欧冠 +0.24』豪门先验，而是优先查 `CONTINENTAL_ONLY_CLUB_PRIORS` 或外协杯赛保守基线！
    """
    from collections import Counter, defaultdict

    domestic_comps: dict[str, Counter[str]] = defaultdict(Counter)
    cup_comps: dict[str, Counter[str]] = defaultdict(Counter)
    for m in matches:
        comp = str((m.market_open_odds or {}).get("competition") or (m.market_close_odds or {}).get("competition") or "")
        if not comp:
            continue
        if comp in CONTINENTAL_CUP_COMPETITIONS:
            cup_comps[m.home_team][comp] += 1
            cup_comps[m.away_team][comp] += 1
        else:
            domestic_comps[m.home_team][comp] += 1
            domestic_comps[m.away_team][comp] += 1

    priors: dict[str, float] = {}
    all_teams = set(domestic_comps.keys()) | set(cup_comps.keys())
    for team in all_teams:
        if domestic_comps[team]:
            primary_dom = domestic_comps[team].most_common(1)[0][0]
            priors[team] = LEAGUE_STRENGTH_PRIOR.get(primary_dom, -0.06)
        elif team in CONTINENTAL_ONLY_CLUB_PRIORS:
            priors[team] = CONTINENTAL_ONLY_CLUB_PRIORS[team]
        else:
            primary_cup = cup_comps[team].most_common(1)[0][0]
            priors[team] = CUP_ONLY_FALLBACK_PRIOR.get(primary_cup, -0.18)
    return priors


def _derive_ou25_from_ttg(ttg_raw: Any) -> tuple[float, float] | None:
    """由竞彩总进球数（TTG `s0..s7`）各档赔率精确合成等效大小球 2.5（Over 2.5 / Under 2.5）市场赔率。"""
    if not ttg_raw:
        return None
    item = ttg_raw[0] if isinstance(ttg_raw, list) and ttg_raw else (ttg_raw if isinstance(ttg_raw, dict) else None)
    if not isinstance(item, dict):
        return None
    inv_under = 0.0
    inv_over = 0.0
    found_u = found_o = 0
    for k in range(8):
        val = _safe_float(item.get(f"s{k}") or item.get(str(k)))
        if not val:
            continue
        if k <= 2:
            inv_under += 1.0 / val
            found_u += 1
        else:
            inv_over += 1.0 / val
            found_o += 1
    if found_u == 3 and found_o >= 4 and inv_under > 0.05 and inv_over > 0.05:
        return round(1.0 / inv_over, 3), round(1.0 / inv_under, 3)
    return None


def _parse_ttg_odds_dict(ttg_raw: Any) -> dict[str, float] | None:
    """提取竞彩总进球 8 项原始赔率（`0..6` 及 `7+`），供总进球去水先验融合与抽水率动态 EV 门控使用。"""
    if not ttg_raw:
        return None
    item = ttg_raw[0] if isinstance(ttg_raw, list) and ttg_raw else (ttg_raw if isinstance(ttg_raw, dict) else None)
    if not isinstance(item, dict):
        return None
    out: dict[str, float] = {}
    for k in range(8):
        key_std = "7+" if k == 7 else str(k)
        val = _safe_float(item.get(f"s{k}") or item.get(key_std) or item.get(str(k)))
        if val and val > 1.0:
            out[key_std] = round(float(val), 2)
    return out if len(out) == 8 else None
