"""标准化赛事与盘口数据结构（严格区分赛前赔率与赛后统计，防止未来函数）。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

BJT_TZ = timezone(timedelta(hours=8))


def bjt_now() -> datetime:
    """返回带北京时间偏移 (UTC+8) 的当前时间。"""
    return datetime.now(BJT_TZ)


def bjt_now_naive() -> datetime:
    """返回不带 tzinfo 的当前北京时间（与赛程库北京时间对齐）。"""
    return datetime.now(BJT_TZ).replace(tzinfo=None)


def bjt_today() -> date:
    """返回当前北京时间日期。"""
    return datetime.now(BJT_TZ).date()


def to_bjt_aware(dt: datetime) -> datetime:
    """将任意 datetime 规范化为北京时间 (UTC+8)；naive 时间默认视为北京时间。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BJT_TZ)
    return dt.astimezone(BJT_TZ)


@dataclass
class MatchRecord:
    """单场足球赛事标准化实体。"""

    match_id: str
    league: str
    season: str
    kickoff_time: datetime
    home_team: str
    away_team: str
    home_goals: int | None = None
    away_goals: int | None = None
    ht_home_goals: int | None = None
    ht_away_goals: int | None = None
    home_shots: int | None = None
    away_shots: int | None = None
    home_sot: int | None = None
    away_sot: int | None = None
    home_npxg: float | None = None
    away_npxg: float | None = None
    # 初盘与终盘市场赔率（结构化字典：pinnacle_1x2 / b365_1x2 / ah / ou25 等）
    market_open_odds: dict[str, Any] = field(default_factory=dict)
    market_close_odds: dict[str, Any] = field(default_factory=dict)

    @property
    def is_finished(self) -> bool:
        return self.home_goals is not None and self.away_goals is not None

    @property
    def result_1x2(self) -> str | None:
        """返回真实赛果：'H'（主胜）、'D'（平局）、'A'（客胜）。"""
        if not self.is_finished:
            return None
        assert self.home_goals is not None and self.away_goals is not None
        if self.home_goals > self.away_goals:
            return "H"
        if self.home_goals < self.away_goals:
            return "A"
        return "D"

    @property
    def outcome_index(self) -> int | None:
        """有序结果索引：0=主胜(H), 1=平局(D), 2=客胜(A)，用于 RPS 计算。"""
        r = self.result_1x2
        if r is None:
            return None
        return {"H": 0, "D": 1, "A": 2}[r]

    def pinnacle_open_1x2(self) -> tuple[float, float, float] | None:
        """提取 Pinnacle 初盘 1X2 赔率 (H, D, A)。"""
        p = self.market_open_odds.get("pinnacle_1x2")
        if not isinstance(p, dict):
            return None
        h, d, a = p.get("h"), p.get("d"), p.get("a")
        if h and d and a and h > 1.0 and d > 1.0 and a > 1.0:
            return float(h), float(d), float(a)
        return None

    def pinnacle_close_1x2(self) -> tuple[float, float, float] | None:
        """提取 Pinnacle 终盘 1X2 赔率 (H, D, A)。"""
        p = self.market_close_odds.get("pinnacle_1x2")
        if not isinstance(p, dict):
            return None
        h, d, a = p.get("h"), p.get("d"), p.get("a")
        if h and d and a and h > 1.0 and d > 1.0 and a > 1.0:
            return float(h), float(d), float(a)
        return None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["kickoff_time"] = self.kickoff_time.isoformat()
        return d
