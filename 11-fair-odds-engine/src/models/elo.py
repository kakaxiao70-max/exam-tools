"""动态主客场足球 Elo 评分系统（ClubElo 风格，严格防穿越时间序列递推）。

特性：
1. 跨赛季均值回归（Inter-season Mean Reversion）：休赛期实力向 1500 回归，升班马赋予实证初始分（1415）；
2. 净胜球边际递减增益（Goal-Margin Multiplier）：大比分获胜权重高于 1 球险胜，但按对数折减防极端大比分失真；
3. 主客场专属偏置追踪（Dynamic Home/Away Elo）：除球队总 Elo 外，追踪主客场表现微调项；
4. 严格防穿越（Anti-Leakage）：仅对开球时间早于 `current_kickoff - 2.2h` 的已完场比赛出队结算更新。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
import math

from ..data.schema import MatchRecord


@dataclass(frozen=True)
class EloSnapshot:
    """赛前时刻提取的主客队 Elo 特征快照（绝不含当场赛果信息）。"""

    home_elo: float
    away_elo: float
    home_venue_adj: float
    away_venue_adj: float
    elo_diff: float
    elo_prob_home: float
    elo_prob_draw: float
    elo_prob_away: float


class DynamicFootballElo:
    """支持逐场时间序列流式更新的足球动态 Elo 引擎。"""

    def __init__(
        self,
        base_elo: float = 1500.0,
        promoted_elo: float = 1420.0,
        k_factor: float = 22.0,
        venue_k_factor: float = 4.5,
        home_advantage_elo: float = 55.0,
        season_reversion: float = 0.20,
        use_xg_margin: bool = True,
        competition_weights: dict[str, float] | None = None,
    ):
        self.base_elo = float(base_elo)
        self.promoted_elo = float(promoted_elo)
        self.k_factor = float(k_factor)
        self.venue_k_factor = float(venue_k_factor)
        self.home_advantage_elo = float(home_advantage_elo)
        self.season_reversion = float(season_reversion)
        self.use_xg_margin = bool(use_xg_margin)
        self.competition_weights = dict(competition_weights) if competition_weights else None

        self.ratings: dict[str, float] = {}
        self.home_adj: dict[str, float] = {}
        self.away_adj: dict[str, float] = {}
        self._current_season: str | None = None
        self._first_season: str | None = None
        self._pending_queue: deque[MatchRecord] = deque()

    def reset(self) -> None:
        self.ratings.clear()
        self.home_adj.clear()
        self.away_adj.clear()
        self._current_season = None
        self._first_season = None
        self._pending_queue.clear()

    def _ensure_season(self, season: str) -> None:
        if self._first_season is None:
            self._first_season = season
            self._current_season = season
            return
        if season != self._current_season:
            # 跨赛季均值回归：消除阵容更替带来的陈旧极值
            rev = self.season_reversion
            for team in list(self.ratings.keys()):
                self.ratings[team] = (1.0 - rev) * self.ratings[team] + rev * self.base_elo
                self.home_adj[team] = (1.0 - rev) * self.home_adj.get(team, 0.0)
                self.away_adj[team] = (1.0 - rev) * self.away_adj.get(team, 0.0)
            self._current_season = season

    def _get_rating(self, team: str) -> float:
        if team not in self.ratings:
            # 首赛季建库期新出现的全部球队初始化为 1500；后续赛季新出现球队视为升班马初始化为 promoted_elo
            init = self.base_elo if self._current_season == self._first_season else self.promoted_elo
            self.ratings[team] = init
            self.home_adj[team] = 0.0
            self.away_adj[team] = 0.0
        return self.ratings[team]

    def flush_finished_before(self, cutoff_time: datetime) -> None:
        """结算队列中开球时间 <= cutoff_time - 2.2h 的已完场比赛。"""
        safe_time = cutoff_time - timedelta(hours=2.2)
        while self._pending_queue and self._pending_queue[0].kickoff_time <= safe_time:
            m = self._pending_queue.popleft()
            self._apply_match_result(m)

    def predict_pre_match(self, match: MatchRecord) -> EloSnapshot:
        """先刷新严格早于本场开球的历史赛果，再提取本场赛前无偏 Elo 特征。"""
        self.flush_finished_before(match.kickoff_time)
        self._ensure_season(match.season)
        r_h = self._get_rating(match.home_team)
        r_a = self._get_rating(match.away_team)
        vh = self.home_adj.get(match.home_team, 0.0)
        va = self.away_adj.get(match.away_team, 0.0)

        eff_diff = (r_h + vh + self.home_advantage_elo) - (r_a + va)
        ph, pd, pa = self._elo_diff_to_1x2(eff_diff)
        return EloSnapshot(
            home_elo=r_h,
            away_elo=r_a,
            home_venue_adj=vh,
            away_venue_adj=va,
            elo_diff=eff_diff,
            elo_prob_home=ph,
            elo_prob_draw=pd,
            elo_prob_away=pa,
        )

    def enqueue_match(self, match: MatchRecord) -> None:
        """将当前比赛压入待完场队列（必须等开球 2.2 小时后才会被后续比赛结算读取）。"""
        if match.is_finished:
            self._pending_queue.append(match)

    def _apply_match_result(self, m: MatchRecord) -> None:
        if not m.is_finished or m.home_goals is None or m.away_goals is None:
            return
        self._ensure_season(m.season)
        r_h = self._get_rating(m.home_team)
        r_a = self._get_rating(m.away_team)
        vh = self.home_adj.get(m.home_team, 0.0)
        va = self.away_adj.get(m.away_team, 0.0)

        eff_diff = (r_h + vh + self.home_advantage_elo) - (r_a + va)
        exp_score_h = 1.0 / (1.0 + 10.0 ** (-eff_diff / 400.0))

        # 真实胜平负得分 (1.0 / 0.5 / 0.0)，若开启 xG 辅助则混合 35% 的 xG 胜负表现以降低门柱/乌龙运气噪声
        goal_diff = float(m.home_goals - m.away_goals)
        actual_s = 1.0 if goal_diff > 0 else (0.5 if goal_diff == 0 else 0.0)

        eff_margin = abs(goal_diff)
        if self.use_xg_margin and m.home_npxg is not None and m.away_npxg is not None:
            xg_diff = float(m.home_npxg - m.away_npxg)
            xg_s = 1.0 / (1.0 + math.exp(-1.5 * xg_diff))
            target_s = 0.65 * actual_s + 0.35 * xg_s
            eff_margin = 0.65 * abs(goal_diff) + 0.35 * abs(xg_diff)
        else:
            target_s = actual_s

        imp_w = 1.0
        if self.competition_weights:
            comp_name = str(
                (m.market_open_odds or {}).get("competition")
                or (m.market_close_odds or {}).get("competition")
                or m.league
            )
            imp_w = float(self.competition_weights.get(comp_name, 1.0))

        margin_mult = 1.0 + 0.45 * math.log1p(eff_margin)
        delta = (self.k_factor * imp_w) * margin_mult * (target_s - exp_score_h)
        v_delta = (self.venue_k_factor * imp_w) * (target_s - exp_score_h)

        self.ratings[m.home_team] = r_h + delta
        self.ratings[m.away_team] = r_a - delta
        self.home_adj[m.home_team] = max(-35.0, min(35.0, vh + v_delta))
        self.away_adj[m.away_team] = max(-35.0, min(35.0, va - v_delta))

    @staticmethod
    def _elo_diff_to_1x2(elo_diff: float) -> tuple[float, float, float]:
        """Davidson / ClubElo 有序三相概率映射：平局概率随实力差距拉大而自然衰减。"""
        # kappa 控制平局基准厚度（英超均势场平局率约 26%-28%）
        kappa = 0.88
        gamma_pow = 10.0 ** (elo_diff / 400.0)
        inv_pow = 1.0 / gamma_pow
        denom = gamma_pow + inv_pow + 2.0 * kappa
        p_home = gamma_pow / denom
        p_away = inv_pow / denom
        p_draw = (2.0 * kappa) / denom
        return p_home, p_draw, p_away
