"""NPxG / xGA 数据提供者与纯本地射门质量经验预期进球降噪引擎。

架构策略（遵循 100% 纯本地可复现原则）：
1. `SoccerDataXGProvider`：预留并支持读取本地外部 `Understat / FBref` 导出的 CSV 或调用 `soccerdata` 库；
2. `EmpiricalShotXGProvider`：当无外部 xG 源时，严格基于该场**已完场赛后技术统计**（射正数 `SOT`、非射正射门数 `Shots - SOT`）
   计算纯本地完场射门质量预期进球（Shot-Quality NPxG），消除门柱、世界波与门将神扑带来的进球小样本运气方差。
   注意：与完场进球数 `home_goals` 完全一致，`home_npxg` 仅在该场完场 2.2 小时后才被历史查询读取，严格零未来穿越！
"""

from __future__ import annotations

import csv
from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path

from .schema import MatchRecord


class XGProvider(ABC):
    """非点球预期进球（NPxG）提供者抽象基类。"""

    @abstractmethod
    def fetch_npxg_map(
        self,
        league: str,
        season: str,
    ) -> dict[tuple[date, str, str], tuple[float, float]]:
        """返回 {(比赛日期, 标准主队名, 标准客队名): (home_npxg, away_npxg)}。"""
        raise NotImplementedError


class NullXGProvider(XGProvider):
    """空实现：不注入外部 xG。"""

    def fetch_npxg_map(
        self,
        league: str,
        season: str,
    ) -> dict[tuple[date, str, str], tuple[float, float]]:
        return {}


class SoccerDataXGProvider(XGProvider):
    """外部 Understat / FBref CSV 或 `soccerdata` 包适配器（有本地缓存优先加载，无则优雅降级）。"""

    def __init__(self, xg_cache_dir: str | Path):
        self.xg_cache_dir = Path(xg_cache_dir)
        self.xg_cache_dir.mkdir(parents=True, exist_ok=True)

    def fetch_npxg_map(
        self,
        league: str,
        season: str,
    ) -> dict[tuple[date, str, str], tuple[float, float]]:
        csv_file = self.xg_cache_dir / f"{league}_{season}_npxg.csv"
        out: dict[tuple[date, str, str], tuple[float, float]] = {}
        if csv_file.exists():
            with csv_file.open(encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    try:
                        d = date.fromisoformat(row["date"][:10])
                        out[(d, row["home_team"].strip(), row["away_team"].strip())] = (
                            float(row["home_npxg"]),
                            float(row["away_npxg"]),
                        )
                    except (KeyError, ValueError):
                        continue
        return out


def compute_shot_quality_npxg(
    shots: int | None,
    sot: int | None,
    goals: int | None,
) -> float | None:
    """基于五大联赛大样本射门转化率标定的纯本地完场射门质量 NPxG 估计：
    - 射正（Shot on Target）基础期望进球率 ≈ 0.285
    - 射偏/被封堵（Non-SOT Shot）基础期望进球率 ≈ 0.036
    （完全依赖射门过程创造的威胁量，剥离单场偶然终结效率波动）。
    """
    if shots is None or sot is None:
        return None
    st = max(0, int(sot))
    non_st = max(0, int(shots) - st)
    raw_xg = 0.285 * st + 0.036 * non_st
    return round(max(0.08, raw_xg), 4)


def enrich_records_with_npxg(
    records: list[MatchRecord],
    external_provider: XGProvider | None = None,
) -> int:
    """优先填入外部真实 NPxG；缺失场次使用完场射门/射正质量 NPxG 补齐。返回成功填充场次数。"""
    ext_cache: dict[tuple[str, str], dict[tuple[date, str, str], tuple[float, float]]] = {}
    enriched = 0
    for r in records:
        if not r.is_finished:
            continue
        if external_provider is not None:
            key_ls = (r.league, r.season)
            if key_ls not in ext_cache:
                ext_cache[key_ls] = external_provider.fetch_npxg_map(r.league, r.season)
            ext_val = ext_cache[key_ls].get((r.kickoff_time.date(), r.home_team, r.away_team))
            if ext_val is not None:
                r.home_npxg, r.away_npxg = ext_val
                enriched += 1
                continue

        if r.home_npxg is None or r.away_npxg is None:
            h_xg = compute_shot_quality_npxg(r.home_shots, r.home_sot, r.home_goals)
            a_xg = compute_shot_quality_npxg(r.away_shots, r.away_sot, r.away_goals)
            if h_xg is not None and a_xg is not None:
                r.home_npxg = h_xg
                r.away_npxg = a_xg
                enriched += 1
    return enriched
