"""亚盘让球（Asian Handicap）与大小球（Over/Under）精确衍生定价与结算引擎。

完整支持：
- 半球盘（如 -0.5, +0.5, 2.5）
- 整数走水盘（如 0.0, -1.0, +1.0, 2.0, 3.0 —— 平盘走水退还本金）
- 四分之一拆单盘（如 -0.25, -0.75, -1.25, +0.25, 2.25, 2.75 —— 自动按 50% 拆分为相邻两个半档盘口，精确计算赢半 / 输半概率与无水公平赔率）
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
import numpy as np

from .score_matrix import ScoreMatrix


@dataclass(frozen=True)
class OutcomeBreakdown:
    """五态概率分布与衍生无水公平赔率（适用于任意亚盘或大小球线）。"""

    market: Literal["ah", "ou"]
    side: Literal["home", "away", "over", "under"]
    line: float
    p_win: float
    p_half_win: float
    p_push: float
    p_half_loss: float
    p_loss: float
    effective_prob: float
    fair_odds: float

    @property
    def active_stake_factor(self) -> float:
        """非走水有效资金占比：w + l = (p_win + 0.5*p_half_win) + (p_loss + 0.5*p_half_loss)。"""
        w = self.p_win + 0.5 * self.p_half_win
        l = self.p_loss + 0.5 * self.p_half_loss
        return float(w + l)

    def expected_value(self, market_odds: float) -> float:
        """在给定十进制欧赔（含本金，如 1.92）下，下注 1 单位的精确数学期望净收益（EV）。

        公式：EV = (p_win + 0.5 * p_half_win) * (O - 1) - (p_loss + 0.5 * p_half_loss)
        """
        if market_odds <= 1.0:
            raise ValueError(f"十进制欧赔必须大于 1.0，收到: {market_odds}")
        w = self.p_win + 0.5 * self.p_half_win
        l = self.p_loss + 0.5 * self.p_half_loss
        return float(w * (market_odds - 1.0) - l)

    def edge_over_fair(self, market_odds: float) -> float:
        """等效胜率口径的价格优势：effective_prob * market_odds - 1 = O / O_fair - 1。"""
        if market_odds <= 1.0:
            raise ValueError(f"十进制欧赔必须大于 1.0，收到: {market_odds}")
        return float(self.effective_prob * market_odds - 1.0)


def split_quarter_line(line: float) -> tuple[float, float]:
    """将任意 0.25 步长的盘口线拆分为两个等权（各 0.5 注）基础盘口 (l1, l2)。

    例如：
        -0.25 -> (-0.5, 0.0)
        -0.75 -> (-1.0, -0.5)
        -1.00 -> (-1.0, -1.0)
        +0.25 -> (0.0, +0.5)
         2.25 -> (2.0, 2.5)
    """
    q = round(float(line) * 4.0)
    if abs(float(line) * 4.0 - q) > 1e-6:
        raise ValueError(f"盘口线必须为 0.25 的整数倍，实际输入: {line}")
    if q % 2 == 0:
        half = q / 4.0
        return half, half
    return (q - 1) / 4.0, (q + 1) / 4.0


def _classify_two_legs(d1: np.ndarray, d2: np.ndarray, mat: np.ndarray) -> tuple[float, float, float, float, float]:
    """根据两个半注的净胜球差矩阵 (d1, d2) 汇总五态概率：(win, half_win, push, half_loss, loss)。"""
    eps = 1e-9
    s1 = np.where(d1 > eps, 1, np.where(d1 < -eps, -1, 0))
    s2 = np.where(d2 > eps, 1, np.where(d2 < -eps, -1, 0))
    sum_s = s1 + s2  # 取值集合严格为 {2: 全赢, 1: 赢半, 0: 走水, -1: 输半, -2: 全输}

    p_win = float(mat[sum_s == 2].sum())
    p_half_win = float(mat[sum_s == 1].sum())
    p_push = float(mat[sum_s == 0].sum())
    p_half_loss = float(mat[sum_s == -1].sum())
    p_loss = float(mat[sum_s == -2].sum())

    total = p_win + p_half_win + p_push + p_half_loss + p_loss
    if total <= 0:
        raise RuntimeError("五态概率总和异常。")
    return p_win / total, p_half_win / total, p_push / total, p_half_loss / total, p_loss / total


def _build_breakdown(
    market: Literal["ah", "ou"],
    side: Literal["home", "away", "over", "under"],
    line: float,
    probs5: tuple[float, float, float, float, float],
) -> OutcomeBreakdown:
    pw, phw, pp, phl, pl = probs5
    w = pw + 0.5 * phw
    l = pl + 0.5 * phl
    denom = max(w + l, 1e-12)
    eff_p = w / denom
    fair_odds = 1.0 / max(eff_p, 1e-9)
    return OutcomeBreakdown(
        market=market,
        side=side,
        line=float(line),
        p_win=pw,
        p_half_win=phw,
        p_push=pp,
        p_half_loss=phl,
        p_loss=pl,
        effective_prob=eff_p,
        fair_odds=fair_odds,
    )


def price_asian_handicap(
    sm: ScoreMatrix,
    home_line: float,
) -> tuple[OutcomeBreakdown, OutcomeBreakdown]:
    """基于 10x10 比分矩阵推导指定主队亚盘线 `home_line` 的主客双向公平概率与无水欧赔。

    约定（与 Pinnacle / football-data.co.uk 一致）：
        `home_line = -0.75` 表示主队让 0.75 球（主队进球 - 0.75 vs 客队进球），对应客队受让 `+0.75` 球。
    """
    n_rows, n_cols = sm.matrix.shape
    i_grid, j_grid = np.meshgrid(np.arange(n_rows), np.arange(n_cols), indexing="ij")
    diff = (i_grid - j_grid).astype(float)

    l1, l2 = split_quarter_line(home_line)
    home_probs = _classify_two_legs(diff + l1, diff + l2, sm.matrix)
    away_probs = _classify_two_legs(-(diff + l1), -(diff + l2), sm.matrix)

    return (
        _build_breakdown("ah", "home", home_line, home_probs),
        _build_breakdown("ah", "away", -home_line, away_probs),
    )


def price_totals(
    sm: ScoreMatrix,
    total_line: float,
) -> tuple[OutcomeBreakdown, OutcomeBreakdown]:
    """基于 10x10 比分矩阵推导指定大小球盘口线 `total_line`（支持 2.25 / 2.5 / 2.75 / 3.0 等）的 Over/Under 公平赔率。"""
    if total_line <= 0:
        raise ValueError(f"大小球盘口线必须为正数: {total_line}")
    n_rows, n_cols = sm.matrix.shape
    i_grid, j_grid = np.meshgrid(np.arange(n_rows), np.arange(n_cols), indexing="ij")
    tot = (i_grid + j_grid).astype(float)

    t1, t2 = split_quarter_line(total_line)
    over_probs = _classify_two_legs(tot - t1, tot - t2, sm.matrix)
    under_probs = _classify_two_legs(t1 - tot, t2 - tot, sm.matrix)

    return (
        _build_breakdown("ou", "over", total_line, over_probs),
        _build_breakdown("ou", "under", total_line, under_probs),
    )


def settle_asian_handicap(
    home_goals: int,
    away_goals: int,
    line: float,
    side: Literal["home", "away"],
    odds: float,
    stake: float = 1.0,
) -> tuple[float, str]:
    """精确结算亚盘单注盈亏（支持整数走水、0.25/0.75 赢半输半）。

    参数：
        line: 若 side=='home'，传入主队让球线（如 -0.75）；若 side=='away'，可传主队让球线或注意调用约定——
              为避免歧义，此处统一约定 `line` 为 **主队视角盘口线 `home_line`**！
    返回：
        (net_pnl, status_label)，status_label in {'WIN', 'HALF_WIN', 'PUSH', 'HALF_LOSS', 'LOSS'}
    """
    l1, l2 = split_quarter_line(line)
    diff = float(home_goals - away_goals)
    d1 = (diff + l1) if side == "home" else -(diff + l1)
    d2 = (diff + l2) if side == "home" else -(diff + l2)
    return _settle_two_legs(d1, d2, odds, stake)


def settle_totals(
    home_goals: int,
    away_goals: int,
    total_line: float,
    side: Literal["over", "under"],
    odds: float,
    stake: float = 1.0,
) -> tuple[float, str]:
    """精确结算大小球单注盈亏（支持 2.0/3.0 走水与 2.25/2.75 赢半输半）。"""
    t1, t2 = split_quarter_line(total_line)
    tot = float(home_goals + away_goals)
    d1 = (tot - t1) if side == "over" else (t1 - tot)
    d2 = (tot - t2) if side == "over" else (t2 - tot)
    return _settle_two_legs(d1, d2, odds, stake)


def _settle_two_legs(d1: float, d2: float, odds: float, stake: float) -> tuple[float, str]:
    if odds <= 1.0 or stake < 0.0:
        raise ValueError(f"结算参数非法: odds={odds}, stake={stake}")
    eps = 1e-9

    def leg_unit_pnl(d: float) -> tuple[float, int]:
        if d > eps:
            return odds - 1.0, 1
        if d < -eps:
            return -1.0, -1
        return 0.0, 0

    r1, s1 = leg_unit_pnl(d1)
    r2, s2 = leg_unit_pnl(d2)
    unit_pnl = 0.5 * (r1 + r2)
    code = s1 + s2
    label_map = {
        2: "WIN",
        1: "HALF_WIN",
        0: "PUSH",
        -1: "HALF_LOSS",
        -2: "LOSS",
    }
    return float(stake * unit_pnl), label_map[code]


def generate_ah_ladder(
    sm: ScoreMatrix,
    lines: list[float] | None = None,
) -> list[dict[str, float]]:
    """生成常用亚盘盘口梯度表（供 Phase 4 看板与临场对比多档水位）。"""
    lines = lines or [-1.5, -1.25, -1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0]
    ladder: list[dict[str, float]] = []
    for ln in lines:
        h_bk, a_bk = price_asian_handicap(sm, ln)
        ladder.append(
            {
                "home_line": ln,
                "home_eff_prob": round(h_bk.effective_prob, 4),
                "home_fair_odds": round(h_bk.fair_odds, 3),
                "away_eff_prob": round(a_bk.effective_prob, 4),
                "away_fair_odds": round(a_bk.fair_odds, 3),
                "push_prob": round(h_bk.p_push, 4),
            }
        )
    return ladder


def generate_ou_ladder(
    sm: ScoreMatrix,
    lines: list[float] | None = None,
) -> list[dict[str, float]]:
    """生成常用大小球盘口梯度表。"""
    lines = lines or [1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5]
    ladder: list[dict[str, float]] = []
    for ln in lines:
        o_bk, u_bk = price_totals(sm, ln)
        ladder.append(
            {
                "total_line": ln,
                "over_eff_prob": round(o_bk.effective_prob, 4),
                "over_fair_odds": round(o_bk.fair_odds, 3),
                "under_eff_prob": round(u_bk.effective_prob, 4),
                "under_fair_odds": round(u_bk.fair_odds, 3),
                "push_prob": round(o_bk.p_push, 4),
            }
        )
    return ladder
