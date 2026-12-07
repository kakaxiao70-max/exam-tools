"""防穿越本地 SQLite 存储层（Anti-Leakage Storage）。

核心铁律：所有供模型训练或特征提取的历史查询接口必须传入 `before_time`，
SQL 层面强制约束 `kickoff_time < before_time` 且比分非空，从根源杜绝未来函数。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .schema import MatchRecord

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY,
    league TEXT NOT NULL,
    season TEXT NOT NULL,
    kickoff_time TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    home_goals INTEGER,
    away_goals INTEGER,
    ht_home_goals INTEGER,
    ht_away_goals INTEGER,
    home_shots INTEGER,
    away_shots INTEGER,
    home_sot INTEGER,
    away_sot INTEGER,
    home_npxg REAL,
    away_npxg REAL,
    market_open_odds TEXT NOT NULL,
    market_close_odds TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matches_kickoff ON matches(kickoff_time);
CREATE INDEX IF NOT EXISTS idx_matches_league_kickoff ON matches(league, kickoff_time);
"""


class FairOddsStore:
    """标准化赛事 SQLite 仓储，内置严格时间截断查询。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 30000")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "FairOddsStore":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def upsert_matches(self, records: Iterable[MatchRecord]) -> int:
        rows = [
            (
                r.match_id,
                r.league,
                r.season,
                self._fmt_dt(r.kickoff_time),
                r.home_team,
                r.away_team,
                r.home_goals,
                r.away_goals,
                r.ht_home_goals,
                r.ht_away_goals,
                r.home_shots,
                r.away_shots,
                r.home_sot,
                r.away_sot,
                r.home_npxg,
                r.away_npxg,
                json.dumps(r.market_open_odds, ensure_ascii=False),
                json.dumps(r.market_close_odds, ensure_ascii=False),
            )
            for r in records
        ]
        if not rows:
            return 0
        self._conn.executemany(
            """
            INSERT INTO matches (
                match_id, league, season, kickoff_time, home_team, away_team,
                home_goals, away_goals, ht_home_goals, ht_away_goals,
                home_shots, away_shots, home_sot, away_sot,
                home_npxg, away_npxg, market_open_odds, market_close_odds
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(match_id) DO UPDATE SET
                league=excluded.league,
                season=excluded.season,
                kickoff_time=excluded.kickoff_time,
                home_team=excluded.home_team,
                away_team=excluded.away_team,
                home_goals=excluded.home_goals,
                away_goals=excluded.away_goals,
                ht_home_goals=COALESCE(excluded.ht_home_goals, matches.ht_home_goals),
                ht_away_goals=COALESCE(excluded.ht_away_goals, matches.ht_away_goals),
                home_shots=COALESCE(excluded.home_shots, matches.home_shots),
                away_shots=COALESCE(excluded.away_shots, matches.away_shots),
                home_sot=COALESCE(excluded.home_sot, matches.home_sot),
                away_sot=COALESCE(excluded.away_sot, matches.away_sot),
                home_npxg=COALESCE(excluded.home_npxg, matches.home_npxg),
                away_npxg=COALESCE(excluded.away_npxg, matches.away_npxg),
                market_open_odds=excluded.market_open_odds,
                market_close_odds=excluded.market_close_odds
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def get_finished_before(
        self,
        before_time: datetime,
        league: str | None = None,
        min_Buffer_hours: float = 2.2,
    ) -> list[MatchRecord]:
        """防穿越历史查询：仅返回开球时间严格早于 `before_time - min_Buffer_hours` 的完场比赛。

        注意：一场足球比赛约持续 2 小时。若两场比赛相隔仅 30 分钟开球，前一场在后一场开球时
        尚未完场，因此默认预留 2.2 小时完场缓冲窗口，确保零未来信息泄露！
        """
        from datetime import timedelta

        cutoff = self._fmt_dt(before_time - timedelta(hours=min_Buffer_hours))
        sql = (
            "SELECT * FROM matches "
            "WHERE kickoff_time <= ? AND home_goals IS NOT NULL AND away_goals IS NOT NULL"
        )
        params: list[object] = [cutoff]
        if league:
            sql += " AND league = ?"
            params.append(league)
        sql += " ORDER BY kickoff_time ASC, match_id ASC"
        cur = self._conn.execute(sql, params)
        return [self._row_to_record(row) for row in cur.fetchall()]

    def list_all(
        self,
        league: str | None = None,
        seasons: list[str] | None = None,
    ) -> list[MatchRecord]:
        """按时间升序读取全部比赛（仅用于回测主循环调度，不可直接喂给模型训练）。"""
        sql = "SELECT * FROM matches WHERE 1=1"
        params: list[object] = []
        if league:
            sql += " AND league = ?"
            params.append(league)
        if seasons:
            placeholders = ",".join("?" for _ in seasons)
            sql += f" AND season IN ({placeholders})"
            params.extend(seasons)
        sql += " ORDER BY kickoff_time ASC, match_id ASC"
        return [self._row_to_record(r) for r in self._conn.execute(sql, params).fetchall()]

    def count(self, league: str | None = None) -> int:
        if league:
            return int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM matches WHERE league=?", (league,)
                ).fetchone()[0]
            )
        return int(self._conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0])

    @staticmethod
    def _fmt_dt(dt: datetime) -> str:
        naive = dt.replace(tzinfo=None) if dt.tzinfo else dt
        return naive.strftime("%Y-%m-%dT%H:%M:%S")

    @staticmethod
    def _row_to_record(r: sqlite3.Row) -> MatchRecord:
        return MatchRecord(
            match_id=r["match_id"],
            league=r["league"],
            season=r["season"],
            kickoff_time=datetime.fromisoformat(r["kickoff_time"]),
            home_team=r["home_team"],
            away_team=r["away_team"],
            home_goals=r["home_goals"],
            away_goals=r["away_goals"],
            ht_home_goals=r["ht_home_goals"],
            ht_away_goals=r["ht_away_goals"],
            home_shots=r["home_shots"],
            away_shots=r["away_shots"],
            home_sot=r["home_sot"],
            away_sot=r["away_sot"],
            home_npxg=r["home_npxg"],
            away_npxg=r["away_npxg"],
            market_open_odds=json.loads(r["market_open_odds"] or "{}"),
            market_close_odds=json.loads(r["market_close_odds"] or "{}"),
        )
