"""`football-data.co.uk` 历史 CSV 下载、缓存与标准化清洗器。

支持五大联赛代码：
- E0: 英超 (Premier League)
- SP1: 西甲 (La Liga)
- D1: 德甲 (Bundesliga)
- I1: 意甲 (Serie A)
- F1: 法甲 (Ligue 1)

自动解析主客比分、半场比分、射门/射正统计，以及 Pinnacle / Bet365 初终盘 1X2、亚盘、大小球赔率。
"""

from __future__ import annotations

import csv
import io
import logging
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .schema import MatchRecord
from .xg_provider import NullXGProvider, XGProvider

logger = logging.getLogger(__name__)

# 近 5 个完整英超赛季（每赛季 380 场，共 1,900 场，均含完整 Pinnacle 初终盘）
EPL_DEFAULT_SEASONS = ["2122", "2223", "2324", "2425", "2526"]

LEAGUE_CODE_MAP = {
    "EPL": "E0",
    "E0": "E0",
    "E1": "E1",
    "SP1": "SP1",
    "LALIGA": "SP1",
    "D1": "D1",
    "BUNDESLIGA": "D1",
    "D2": "D2",
    "I1": "I1",
    "SERIEA": "I1",
    "F1": "F1",
    "LIGUE1": "F1",
    "N1": "N1",
    "P1": "P1",
    "JPN": "JPN",
    "BRA": "BRA",
    "USA": "USA",
    "ARG": "ARG",
    "SWE": "SWE",
    "NOR": "NOR",
}

# `football-data.co.uk/new/{code}.csv` 单文件多赛季全球联赛（日职联、巴甲、美职、阿甲、瑞超、挪超）
EXTRA_NEW_LEAGUES = {"JPN", "BRA", "USA", "ARG", "SWE", "NOR"}

# 球队名称标准化映射（消除不同数据源常见简写差异，方便后续 Phase 3 对齐 Understat/FBref xG）
TEAM_ALIAS_MAP = {
    "Man United": "Manchester United",
    "Man City": "Manchester City",
    "Nott'm Forest": "Nottingham Forest",
    "Sheffield United": "Sheffield Utd",
    "Wolves": "Wolverhampton Wanderers",
    "Spurs": "Tottenham",
}


def canonical_team_name(raw_name: str) -> str:
    name = (raw_name or "").strip()
    return TEAM_ALIAS_MAP.get(name, name)


class FootballDataUKLoader:
    """`football-data.co.uk` 数据拉取与清洗器（自带本地 CSV 原始缓存，离线可重跑）。"""

    BASE_URL = "https://www.football-data.co.uk/mmz4281"
    EXTRA_URL = "https://www.football-data.co.uk/new"

    def __init__(
        self,
        raw_cache_dir: str | Path,
        xg_provider: XGProvider | None = None,
        timeout_sec: int = 25,
    ):
        self.raw_cache_dir = Path(raw_cache_dir)
        self.raw_cache_dir.mkdir(parents=True, exist_ok=True)
        self.xg_provider = xg_provider or NullXGProvider()
        self.timeout_sec = timeout_sec

    def fetch_and_parse(
        self,
        league: str = "E0",
        seasons: list[str] | None = None,
        force_refresh: bool = False,
    ) -> list[MatchRecord]:
        div = LEAGUE_CODE_MAP.get(league.upper(), league.upper())
        if div in EXTRA_NEW_LEAGUES:
            csv_text = self._load_extra_league_csv(div, force_refresh=force_refresh)
            all_records = self._parse_extra_csv(csv_text, div, min_year=2021)
            logger.info("已解析全球扩展联赛 %s: %d 场有效比赛", div, len(all_records))
            all_records.sort(key=lambda r: (r.kickoff_time, r.match_id))
            return all_records

        seasons = seasons or EPL_DEFAULT_SEASONS
        all_records = []
        for season in seasons:
            csv_text = self._load_season_csv(div, season, force_refresh=force_refresh)
            xg_map = self.xg_provider.fetch_npxg_map(div, season)
            season_records = self._parse_csv(csv_text, div, season, xg_map)
            logger.info("已解析 %s 赛季 %s: %d 场有效比赛", div, season, len(season_records))
            all_records.extend(season_records)
        all_records.sort(key=lambda r: (r.kickoff_time, r.match_id))
        return all_records

    def _load_extra_league_csv(self, code: str, force_refresh: bool = False) -> str:
        cache_file = self.raw_cache_dir / f"NEW_{code}.csv"
        if cache_file.exists() and not force_refresh and cache_file.stat().st_size > 500:
            return cache_file.read_text(encoding="utf-8-sig", errors="replace")
        url = f"{self.EXTRA_URL}/{code}.csv"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            content = resp.read().decode("utf-8-sig", errors="replace")
        cache_file.write_text(content, encoding="utf-8")
        return content

    def _parse_extra_csv(self, csv_text: str, code: str, min_year: int = 2021) -> list[MatchRecord]:
        reader = csv.DictReader(io.StringIO(csv_text))
        records: list[MatchRecord] = []
        for row in reader:
            home_raw = (row.get("Home") or "").strip()
            away_raw = (row.get("Away") or "").strip()
            date_raw = (row.get("Date") or "").strip()
            if not home_raw or not away_raw or not date_raw:
                continue
            try:
                kickoff = _parse_kickoff(date_raw, (row.get("Time") or "").strip())
            except ValueError:
                continue
            if kickoff.year < min_year:
                continue
            hg = _to_int(row.get("HG"))
            ag = _to_int(row.get("AG"))
            if hg is None or ag is None:
                continue
            season_raw = str(row.get("Season") or kickoff.year).strip()
            home = canonical_team_name(home_raw)
            away = canonical_team_name(away_raw)
            match_id = f"{code}_{season_raw}_{kickoff.strftime('%Y%m%d')}_{home}_{away}".replace(" ", "_")

            close_pin = _valid_triple(
                _to_float(row.get("PSCH")), _to_float(row.get("PSCD")), _to_float(row.get("PSCA"))
            )
            avg_close = _valid_triple(
                _to_float(row.get("AvgCH")), _to_float(row.get("AvgCD")), _to_float(row.get("AvgCA"))
            )
            close_odds: dict[str, Any] = {}
            open_odds: dict[str, Any] = {}
            if close_pin:
                close_odds["pinnacle_1x2"] = close_pin
                open_odds["pinnacle_1x2"] = close_pin
            if avg_close:
                close_odds["avg_1x2"] = avg_close

            records.append(
                MatchRecord(
                    match_id=match_id,
                    league=code,
                    season=season_raw,
                    kickoff_time=kickoff,
                    home_team=home,
                    away_team=away,
                    home_goals=hg,
                    away_goals=ag,
                    market_open_odds=open_odds,
                    market_close_odds=close_odds,
                )
            )
        return records

    def _load_season_csv(self, div: str, season: str, force_refresh: bool = False) -> str:
        cache_file = self.raw_cache_dir / f"{div}_{season}.csv"
        if cache_file.exists() and not force_refresh and cache_file.stat().st_size > 500:
            return cache_file.read_text(encoding="utf-8-sig", errors="replace")

        url = f"{self.BASE_URL}/{season}/{div}.csv"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            content = resp.read().decode("utf-8-sig", errors="replace")
        cache_file.write_text(content, encoding="utf-8")
        return content

    def _parse_csv(
        self,
        csv_text: str,
        div: str,
        season: str,
        xg_map: dict[Any, tuple[float, float]],
    ) -> list[MatchRecord]:
        reader = csv.DictReader(io.StringIO(csv_text))
        records: list[MatchRecord] = []
        for idx, row in enumerate(reader):
            home_raw = (row.get("HomeTeam") or "").strip()
            away_raw = (row.get("AwayTeam") or "").strip()
            date_raw = (row.get("Date") or "").strip()
            if not home_raw or not away_raw or not date_raw:
                continue

            kickoff = _parse_kickoff(date_raw, (row.get("Time") or "").strip())
            home = canonical_team_name(home_raw)
            away = canonical_team_name(away_raw)
            fthg = _to_int(row.get("FTHG"))
            ftag = _to_int(row.get("FTAG"))
            if fthg is None or ftag is None:
                continue

            match_id = f"{div}_{season}_{kickoff.strftime('%Y%m%d')}_{home}_{away}".replace(" ", "_")
            npxg_pair = xg_map.get((kickoff.date(), home, away))

            open_odds = _extract_open_odds(row)
            close_odds = _extract_close_odds(row)

            records.append(
                MatchRecord(
                    match_id=match_id,
                    league=div,
                    season=season,
                    kickoff_time=kickoff,
                    home_team=home,
                    away_team=away,
                    home_goals=fthg,
                    away_goals=ftag,
                    ht_home_goals=_to_int(row.get("HTHG")),
                    ht_away_goals=_to_int(row.get("HTAG")),
                    home_shots=_to_int(row.get("HS")),
                    away_shots=_to_int(row.get("AS")),
                    home_sot=_to_int(row.get("HST")),
                    away_sot=_to_int(row.get("AST")),
                    home_npxg=npxg_pair[0] if npxg_pair else None,
                    away_npxg=npxg_pair[1] if npxg_pair else None,
                    market_open_odds=open_odds,
                    market_close_odds=close_odds,
                )
            )
        return records


def _parse_kickoff(date_str: str, time_str: str) -> datetime:
    t_str = time_str if time_str and ":" in time_str else "15:00"
    for d_fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(f"{date_str} {t_str}", f"{d_fmt} %H:%M")
        except ValueError:
            continue
    raise ValueError(f"无法解析比赛日期时间: date={date_str!r}, time={time_str!r}")


def _to_int(val: str | None) -> int | None:
    if val is None or val.strip() == "":
        return None
    try:
        return int(float(val.strip()))
    except ValueError:
        return None


def _to_float(val: str | None) -> float | None:
    if val is None or val.strip() == "":
        return None
    try:
        x = float(val.strip())
        return x if x == x else None
    except ValueError:
        return None


def _valid_triple(h: float | None, d: float | None, a: float | None) -> dict[str, float] | None:
    if h and d and a and h > 1.0 and d > 1.0 and a > 1.0:
        return {"h": h, "d": d, "a": a}
    return None


def _valid_pair(o1: float | None, o2: float | None, k1: str, k2: str) -> dict[str, float] | None:
    if o1 and o2 and o1 > 1.0 and o2 > 1.0:
        return {k1: o1, k2: o2}
    return None


def _extract_open_odds(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    pin_1x2 = _valid_triple(_to_float(row.get("PSH")), _to_float(row.get("PSD")), _to_float(row.get("PSA")))
    if pin_1x2:
        out["pinnacle_1x2"] = pin_1x2

    b365_1x2 = _valid_triple(_to_float(row.get("B365H")), _to_float(row.get("B365D")), _to_float(row.get("B365A")))
    if b365_1x2:
        out["b365_1x2"] = b365_1x2

    avg_1x2 = _valid_triple(_to_float(row.get("AvgH")), _to_float(row.get("AvgD")), _to_float(row.get("AvgA")))
    if avg_1x2:
        out["avg_1x2"] = avg_1x2

    ah_line = _to_float(row.get("AHh"))
    pin_ah = _valid_pair(_to_float(row.get("PAHH")), _to_float(row.get("PAHA")), "home", "away")
    if ah_line is not None and pin_ah:
        out["pinnacle_ah"] = {"line": ah_line, **pin_ah}

    pin_ou = _valid_pair(_to_float(row.get("P>2.5")), _to_float(row.get("P<2.5")), "over", "under")
    if pin_ou:
        out["pinnacle_ou25"] = {"line": 2.5, **pin_ou}

    return out


def _extract_close_odds(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    pin_1x2 = _valid_triple(_to_float(row.get("PSCH")), _to_float(row.get("PSCD")), _to_float(row.get("PSCA")))
    if pin_1x2:
        out["pinnacle_1x2"] = pin_1x2

    b365_1x2 = _valid_triple(_to_float(row.get("B365CH")), _to_float(row.get("B365CD")), _to_float(row.get("B365CA")))
    if b365_1x2:
        out["b365_1x2"] = b365_1x2

    avg_1x2 = _valid_triple(_to_float(row.get("AvgCH")), _to_float(row.get("AvgCD")), _to_float(row.get("AvgCA")))
    if avg_1x2:
        out["avg_1x2"] = avg_1x2

    ah_line = _to_float(row.get("AHCh"))
    pin_ah = _valid_pair(_to_float(row.get("PCAHH")), _to_float(row.get("PCAHA")), "home", "away")
    if ah_line is not None and pin_ah:
        out["pinnacle_ah"] = {"line": ah_line, **pin_ah}

    pin_ou = _valid_pair(_to_float(row.get("PC>2.5")), _to_float(row.get("PC<2.5")), "over", "under")
    if pin_ou:
        out["pinnacle_ou25"] = {"line": 2.5, **pin_ou}

    return out
