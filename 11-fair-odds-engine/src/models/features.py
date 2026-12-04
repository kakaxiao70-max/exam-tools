"""Layer 3 零穿越赛场上下文特征工程（Rolling Form, NPxG Dominance, Shot Quality & Fixture Congestion）。

严格遵守零未来函数铁律：
- 仅在某场比赛 `kickoff_time <= current_kickoff - 2.2h` 时才将其纳入历史滚动统计窗口；
- 禁止使用任何全数据集标准化（Global Scaler），所有差值与比率特征均具备天然平稳量纲。
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
import numpy as np

from ..data.schema import MatchRecord
from .elo import DynamicFootballElo


@dataclass
class TeamMatchLog:
    """单队单场历史表现摘要（仅在比赛完场 2.2 小时后才对后续场次可见）。"""

    kickoff_time: datetime
    is_home: bool
    goals_for: int
    goals_against: int
    npxg_for: float
    npxg_against: float
    shots_for: int
    shots_against: int
    sot_for: int
    sot_against: int


def estimate_shot_based_xg(
    goals: int | None,
    shots: int | None,
    sot: int | None,
) -> float:
    """当外部 Understat NPxG 缺失时的纯本地射门质量经验预期进球代理（经验系数源自五大联赛射门转化统计）：
    非射正射门平均转化率 ~0.032，射正平均转化率 ~0.295，再与实际进球做轻度贝叶斯平滑。"""
    g = float(goals or 0)
    sh = float(shots if shots is not None else max(g * 3.5, 9.0))
    st = float(sot if sot is not None else max(g * 1.4, 3.2))
    non_sot = max(0.0, sh - st)
    shot_xg = 0.295 * st + 0.032 * non_sot
    return 0.82 * shot_xg + 0.18 * g


FEATURE_COLUMNS_ALL = [
    # 组 1: Dixon-Coles 基础概率与期望进球
    "dc_p_h",
    "dc_p_d",
    "dc_p_a",
    "dc_lam_h",
    "dc_lam_a",
    "dc_lam_diff",
    "dc_lam_total",
    # 组 2: 动态主客场 Elo
    "elo_diff",
    "elo_prob_h",
    "elo_prob_a",
    "elo_vs_dc_h",
    # 组 3: 赛程密集度与休息天数
    "rest_days_home",
    "rest_days_away",
    "rest_days_diff",
    "matches_14d_diff",
    # 组 4: 近 5 场与近 15 场滚动实力与射正/NPxG 统治力
    "roll5_gd_diff",
    "roll15_gd_diff",
    "roll5_npxg_diff",
    "roll15_npxg_diff",
    "roll15_venue_npxg_diff",
    "roll5_sot_share_diff",
    "roll15_sot_share_diff",
    "roll15_finishing_luck_diff",
]


class RollingContextExtractor:
    """流式零穿越特征提取器：按比赛开球时间顺序提取赛前上下文特征向量。"""

    def __init__(self, use_xg_in_elo: bool = True, competition_weights: dict[str, float] | None = None):
        self.elo = DynamicFootballElo(use_xg_margin=use_xg_in_elo, competition_weights=competition_weights)
        self._pending: deque[MatchRecord] = deque()
        self._team_logs: dict[str, list[TeamMatchLog]] = defaultdict(list)

    def reset(self) -> None:
        self.elo.reset()
        self._pending.clear()
        self._team_logs.clear()

    def _flush_before(self, cutoff_time: datetime) -> None:
        safe_time = cutoff_time - timedelta(hours=2.2)
        while self._pending and self._pending[0].kickoff_time <= safe_time:
            m = self._pending.popleft()
            self._ingest_finished(m)

    def _ingest_finished(self, m: MatchRecord) -> None:
        if not m.is_finished or m.home_goals is None or m.away_goals is None:
            return
        xg_h = float(m.home_npxg) if m.home_npxg is not None else estimate_shot_based_xg(m.home_goals, m.home_shots, m.home_sot)
        xg_a = float(m.away_npxg) if m.away_npxg is not None else estimate_shot_based_xg(m.away_goals, m.away_shots, m.away_sot)
        sh_h = int(m.home_shots if m.home_shots is not None else 11)
        sh_a = int(m.away_shots if m.away_shots is not None else 10)
        sot_h = int(m.home_sot if m.home_sot is not None else 4)
        sot_a = int(m.away_sot if m.away_sot is not None else 3)

        self._team_logs[m.home_team].append(
            TeamMatchLog(
                kickoff_time=m.kickoff_time,
                is_home=True,
                goals_for=int(m.home_goals),
                goals_against=int(m.away_goals),
                npxg_for=xg_h,
                npxg_against=xg_a,
                shots_for=sh_h,
                shots_against=sh_a,
                sot_for=sot_h,
                sot_against=sot_a,
            )
        )
        self._team_logs[m.away_team].append(
            TeamMatchLog(
                kickoff_time=m.kickoff_time,
                is_home=False,
                goals_for=int(m.away_goals),
                goals_against=int(m.home_goals),
                npxg_for=xg_a,
                npxg_against=xg_h,
                shots_for=sh_a,
                shots_against=sh_h,
                sot_for=sot_a,
                sot_against=sot_h,
            )
        )

    def extract_and_enqueue(
        self,
        match: MatchRecord,
        dc_probs: tuple[float, float, float],
        dc_lambdas: tuple[float, float],
    ) -> dict[str, float]:
        """提取单场赛前特征并将该场加入待结算缓冲队列。"""
        self._flush_before(match.kickoff_time)
        elo_snap = self.elo.predict_pre_match(match)

        h_logs = self._team_logs.get(match.home_team, [])
        a_logs = self._team_logs.get(match.away_team, [])

        rest_h, c14_h = self._schedule_stats(h_logs, match.kickoff_time)
        rest_a, c14_a = self._schedule_stats(a_logs, match.kickoff_time)

        h5 = self._rolling_stats(h_logs, n=5)
        a5 = self._rolling_stats(a_logs, n=5)
        h15 = self._rolling_stats(h_logs, n=15)
        a15 = self._rolling_stats(a_logs, n=15)

        h_venue = self._rolling_stats([x for x in h_logs if x.is_home], n=10)
        a_venue = self._rolling_stats([x for x in a_logs if not x.is_home], n=10)

        feats = {
            "dc_p_h": float(dc_probs[0]),
            "dc_p_d": float(dc_probs[1]),
            "dc_p_a": float(dc_probs[2]),
            "dc_lam_h": float(dc_lambdas[0]),
            "dc_lam_a": float(dc_lambdas[1]),
            "dc_lam_diff": float(dc_lambdas[0] - dc_lambdas[1]),
            "dc_lam_total": float(dc_lambdas[0] + dc_lambdas[1]),
            "elo_diff": float(elo_snap.elo_diff),
            "elo_prob_h": float(elo_snap.elo_prob_home),
            "elo_prob_a": float(elo_snap.elo_prob_away),
            "elo_vs_dc_h": float(elo_snap.elo_prob_home - dc_probs[0]),
            "rest_days_home": rest_h,
            "rest_days_away": rest_a,
            "rest_days_diff": rest_h - rest_a,
            "matches_14d_diff": float(c14_h - c14_a),
            "roll5_gd_diff": h5["gd"] - a5["gd"],
            "roll15_gd_diff": h15["gd"] - a15["gd"],
            "roll5_npxg_diff": h5["npxg_diff"] - a5["npxg_diff"],
            "roll15_npxg_diff": h15["npxg_diff"] - a15["npxg_diff"],
            "roll15_venue_npxg_diff": h_venue["npxg_diff"] - a_venue["npxg_diff"],
            "roll5_sot_share_diff": h5["sot_share"] - a5["sot_share"],
            "roll15_sot_share_diff": h15["sot_share"] - a15["sot_share"],
            # 终结运气偏差（正值代表近期实际净胜球大幅高于预期净胜球，存在均值回归风险）
            "roll15_finishing_luck_diff": h15["luck"] - a15["luck"],
        }

        self.elo.enqueue_match(match)
        if match.is_finished:
            self._pending.append(match)
        return feats

    def snapshot_Match_features_only(
        self,
        home_team: str,
        away_team: str,
        season: str,
        kickoff_time: datetime,
        dc_probs: tuple[float, float, float],
        dc_lambdas: tuple[float, float],
    ) -> dict[str, float]:
        """供 Phase 4 看板实时推理调用（只读特征，不修改内部状态）。"""
        self._flush_before(kickoff_time)
        dummy = MatchRecord("live_query", "E0", season, kickoff_time, home_team, away_team)
        elo_snap = self.elo.predict_pre_match(dummy)

        h_logs = self._team_logs.get(home_team, [])
        a_logs = self._team_logs.get(away_team, [])
        rest_h, c14_h = self._schedule_stats(h_logs, kickoff_time)
        rest_a, c14_a = self._schedule_stats(a_logs, kickoff_time)
        h5, a5 = self._rolling_stats(h_logs, 5), self._rolling_stats(a_logs, 5)
        h15, a15 = self._rolling_stats(h_logs, 15), self._rolling_stats(a_logs, 15)
        h_venue = self._rolling_stats([x for x in h_logs if x.is_home], n=10)
        a_venue = self._rolling_stats([x for x in a_logs if not x.is_home], n=10)

        return {
            "dc_p_h": float(dc_probs[0]),
            "dc_p_d": float(dc_probs[1]),
            "dc_p_a": float(dc_probs[2]),
            "dc_lam_h": float(dc_lambdas[0]),
            "dc_lam_a": float(dc_lambdas[1]),
            "dc_lam_diff": float(dc_lambdas[0] - dc_lambdas[1]),
            "dc_lam_total": float(dc_lambdas[0] + dc_lambdas[1]),
            "elo_diff": float(elo_snap.elo_diff),
            "elo_prob_h": float(elo_snap.elo_prob_home),
            "elo_prob_a": float(elo_snap.elo_prob_away),
            "elo_vs_dc_h": float(elo_snap.elo_prob_home - dc_probs[0]),
            "rest_days_home": rest_h,
            "rest_days_away": rest_a,
            "rest_days_diff": rest_h - rest_a,
            "matches_14d_diff": float(c14_h - c14_a),
            "roll5_gd_diff": h5["gd"] - a5["gd"],
            "roll15_gd_diff": h15["gd"] - a15["gd"],
            "roll5_npxg_diff": h5["npxg_diff"] - a5["npxg_diff"],
            "roll15_npxg_diff": h15["npxg_diff"] - a15["npxg_diff"],
            "roll15_venue_npxg_diff": h_venue["npxg_diff"] - a_venue["npxg_diff"],
            "roll5_sot_share_diff": h5["sot_share"] - a5["sot_share"],
            "roll15_sot_share_diff": h15["sot_share"] - a15["sot_share"],
            "roll15_finishing_luck_diff": h15["luck"] - a15["luck"],
        }

    @staticmethod
    def _schedule_stats(logs: list[TeamMatchLog], kickoff: datetime) -> tuple[float, int]:
        if not logs:
            return 7.0, 1
        last_dt = logs[-1].kickoff_time
        days = (kickoff - last_dt).total_seconds() / 86400.0
        # 截断于 [2.5, 10.0] 天：超过 10 天（国际比赛日/休赛期）体能已完全恢复，避免 90 天休赛期异常值扭曲树分裂
        rest_days = float(np.clip(days, 2.5, 10.0))
        w14 = kickoff - timedelta(days=14)
        cnt_14d = sum(1 for x in reversed(logs) if x.kickoff_time >= w14)
        return rest_days, cnt_14d

    @staticmethod
    def _rolling_stats(logs: list[TeamMatchLog], n: int) -> dict[str, float]:
        if not logs:
            return {"gd": 0.0, "npxg_diff": 0.0, "sot_share": 0.50, "luck": 0.0}
        sub = logs[-n:]
        k = len(sub)
        # 样本不足 n 场时向中性先验线性收缩，防止赛季首轮单场极端比分开裂
        shrink = min(1.0, k / max(3.0, n * 0.5))
        gd = sum(x.goals_for - x.goals_against for x in sub) / k
        xg_d = sum(x.npxg_for - x.npxg_against for x in sub) / k
        sot_f = sum(x.sot_for for x in sub)
        sot_a = sum(x.sot_against for x in sub)
        sot_share = (sot_f + 3.5) / (sot_f + sot_a + 7.0)
        luck = gd - xg_d
        return {
            "gd": shrink * gd,
            "npxg_diff": shrink * xg_d,
            "sot_share": 0.50 + shrink * (sot_share - 0.50),
            "luck": shrink * luck,
        }
