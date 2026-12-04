"""分数凯利仓位（Fractional Kelly）与市场初终盘异动监控风控模块（Market Anomaly Monitor）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import numpy as np
from scipy.optimize import brentq

from .asian_handicap import OutcomeBreakdown


def expected_value_1x2(model_prob: float, market_odds: float) -> float:
    """标准二态胜负投注（如 1X2）预期收益率：EV = p * O - 1。"""
    if market_odds <= 1.0:
        return -1.0
    return float(model_prob * market_odds - 1.0)


def fractional_kelly_binary(
    model_prob: float,
    market_odds: float,
    fraction: float = 0.25,
    max_stake_pct: float = 0.05,
) -> float:
    """二态结果（全赢 / 全输，无赢半输半）的分数凯利仓位比例（默认 0.25x 四分之一凯利）。"""
    if market_odds <= 1.0 or model_prob <= 0.0 or model_prob >= 1.0:
        return 0.0
    b = market_odds - 1.0
    f_star = (model_prob * market_odds - 1.0) / b
    if f_star <= 0.0:
        return 0.0
    return float(min(max_stake_pct, fraction * f_star))


def fractional_kelly_breakdown(
    bk: OutcomeBreakdown,
    market_odds: float,
    fraction: float = 0.25,
    max_stake_pct: float = 0.05,
) -> float:
    """五态亚盘/大小球（含全赢、赢半、走水、输半、全输）精确对数效用最大化凯利仓位。

    最大化目标：g(f) = sum_s p_s * ln(1 + f * r_s)
    一阶导数：g'(f) = sum_s (p_s * r_s) / (1 + f * r_s) = 0
    由于 g''(f) < 0 严格凹，当 g'(0) = EV > 0 时在 (0, 1) 内有唯一最优解 f*。
    """
    ev = bk.expected_value(market_odds)
    if ev <= 1e-9 or market_odds <= 1.0:
        return 0.0

    b = market_odds - 1.0
    probs = np.array([bk.p_win, bk.p_half_win, bk.p_half_loss, bk.p_loss], dtype=float)
    rets = np.array([b, 0.5 * b, -0.5, -1.0], dtype=float)

    def d_log_utility(f: float) -> float:
        denom = 1.0 + f * rets
        if np.any(denom <= 1e-9):
            return -1e9
        return float(np.sum((probs * rets) / denom))

    if d_log_utility(0.99) >= 0.0:
        f_star = 0.99
    else:
        f_star = brentq(d_log_utility, 0.0, 0.99, xtol=1e-9)

    return float(min(max_stake_pct, fraction * f_star))


@dataclass
class MarketAnomalyReport:
    """初终盘市场异动与风控综合诊断结果。"""

    warnings: list[str] = field(default_factory=list)
    cross_tier_jump: bool = False
    high_total_under_risk: bool = False
    reverse_steam_move: bool = False
    ah_tier_shift: int = 0
    rating: str = "C (无显著价值/观望)"
    kelly_multiplier: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "warnings": self.warnings,
            "cross_tier_jump": self.cross_tier_jump,
            "high_total_under_risk": self.high_total_under_risk,
            "reverse_steam_move": self.reverse_steam_move,
            "ah_tier_shift": self.ah_tier_shift,
            "rating": self.rating,
            "kelly_multiplier": self.kelly_multiplier,
        }


def analyze_market_anomalies(
    best_ev: float,
    recommended_market: str | None = None,
    recommended_side: str | None = None,
    open_ah_line: float | None = None,
    close_ah_line: float | None = None,
    total_line: float | None = None,
    open_1x2: tuple[float, float, float] | None = None,
    close_1x2: tuple[float, float, float] | None = None,
) -> MarketAnomalyReport:
    """执行初终盘盘口异动监控与风控评级（100% 纯本地精算规则）：

    1. 跨档暴变警告：亚盘初盘至临场终盘变动 >= 2 个档位（每 0.25 球为 1 档，即 |close - open| >= 0.50，
       例如 `-1.25` 跳至 `-2.0` 为连跳 3 档），表明市场出现重大主力伤停或重注冲击，自动下调仓位或拦截逆势单；
    2. 高盘口小球风险：大小球盘口线 >= 3.0（深大球预期），若模型仅凭历史均值推荐小球（Under），易遭遇开放对攻打穿；
    3. 欧赔逆势暴跌/升水（Reverse Steam）：所选方向终盘隐含概率较初盘大幅下挫 >= 5%，提示聪明钱站在对立面。
    """
    rep = MarketAnomalyReport()

    # 规则 1：亚盘跨档暴变检测（1 档 = 0.25 球）
    if open_ah_line is not None and close_ah_line is not None:
        tier_diff = round((close_ah_line - open_ah_line) / 0.25)
        rep.ah_tier_shift = int(tier_diff)
        if abs(tier_diff) >= 2:
            rep.cross_tier_jump = True
            direction = "主队深让升盘" if tier_diff < 0 else "主队退盘/客队受捧"
            rep.warnings.append(
                f"跨档暴变警告：亚盘由 {open_ah_line:+g} 变至 {close_ah_line:+g}（变动 {abs(tier_diff)} 个档位，{direction}）"
            )
            rep.kelly_multiplier *= 0.5

    # 规则 2：高盘口小球风险检测（盘口 >= 3.0）
    if total_line is not None and total_line >= 3.0:
        if recommended_market == "ou" and recommended_side == "under":
            rep.high_total_under_risk = True
            rep.warnings.append(
                f"高盘口小球风险：当前大小球盘口高达 {total_line:g}（>= 3.0），强攻格局下搏小球极易遭遇大比分穿盘"
            )
            rep.kelly_multiplier *= 0.5
        else:
            rep.warnings.append(f"深大球盘提示：大小球盘口 {total_line:g} >= 3.0，市场预期高进球开放场面")

    # 规则 3：1X2 临场资金逆向冲击检测
    if open_1x2 is not None and close_1x2 is not None and recommended_market == "1x2" and recommended_side in ("H", "D", "A"):
        idx = {"H": 0, "D": 1, "A": 2}[recommended_side]
        p_open_raw = (1.0 / open_1x2[idx]) / sum(1.0 / x for x in open_1x2)
        p_close_raw = (1.0 / close_1x2[idx]) / sum(1.0 / x for x in close_1x2)
        prob_drop = p_open_raw - p_close_raw
        if prob_drop >= 0.05:
            rep.reverse_steam_move = True
            rep.warnings.append(
                f"临场逆势升水警告：{recommended_side} 方向市场去水概率由 {p_open_raw*100:.1f}% 降至 {p_close_raw*100:.1f}%（聪明钱逆向流动）"
            )
            rep.kelly_multiplier *= 0.5

    # 综合评级合成
    if best_ev < 0.01:
        rep.rating = "C (无显著正期望/观望)"
    elif rep.cross_tier_jump and rep.reverse_steam_move:
        rep.rating = "WARN (跨档暴变+逆势冲击/建议放弃)"
        rep.kelly_multiplier = 0.0
    elif rep.cross_tier_jump or rep.high_total_under_risk or rep.reverse_steam_move:
        rep.rating = "B (存在盘口异动风险/减半轻仓)"
    elif best_ev >= 0.05:
        rep.rating = "A+ (高价值精选)"
    elif best_ev >= 0.03:
        rep.rating = "A (标准正价值)"
    else:
        rep.rating = "B+ (边缘微弱价值/小注观察)"

    return rep
