"""Phase 2 核心单元测试：四分之一盘结算、亚盘/大小球对称性、五态凯利与异动监控规则验证。"""

from __future__ import annotations

import pytest

from src.pricing.asian_handicap import (
    generate_ah_ladder,
    generate_ou_ladder,
    price_asian_handicap,
    price_totals,
    settle_asian_handicap,
    settle_totals,
)
from src.pricing.kelly import (
    analyze_market_anomalies,
    fractional_kelly_binary,
    fractional_kelly_breakdown,
)
from src.pricing.score_matrix import ScoreMatrix


def test_asian_handicap_quarter_and_integer_symmetry():
    """验证任意半盘、整数盘、四分之一盘（-0.25/-0.75/-1.25）五态概率之和为 1，且主客有效概率严格互补。"""
    sm = ScoreMatrix.from_dixon_coles(lambda_home=1.72, lambda_away=1.14, rho=-0.12, max_goals=9)

    for line in (-1.5, -1.25, -1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.75):
        h_bk, a_bk = price_asian_handicap(sm, line)
        sum_h = h_bk.p_win + h_bk.p_half_win + h_bk.p_push + h_bk.p_half_loss + h_bk.p_loss
        sum_a = a_bk.p_win + a_bk.p_half_win + a_bk.p_push + a_bk.p_half_loss + a_bk.p_loss
        assert abs(sum_h - 1.0) < 1e-12
        assert abs(sum_a - 1.0) < 1e-12

        # 主客双向有效胜率之和必须严格等于 1.0（即无水返还率 100%）
        assert abs((h_bk.effective_prob + a_bk.effective_prob) - 1.0) < 1e-12
        assert abs((1.0 / h_bk.fair_odds + 1.0 / a_bk.fair_odds) - 1.0) < 1e-12

        # 在公平无水赔率下，精确数学期望净收益必须严格为 0
        assert abs(h_bk.expected_value(h_bk.fair_odds)) < 1e-12
        assert abs(a_bk.expected_value(a_bk.fair_odds)) < 1e-12


def test_quarter_line_settlement_exact_formulas():
    """逐项核验 -0.25、-0.75、-1.0 及大小球 2.25、2.75、3.0 的赢半/输半/走水精确结算公式。"""
    odds = 2.00
    stake = 100.0

    # 1) 主让平半 (-0.25)：平局主输半 (-50)，客受让 +0.25 平局赢半 (+50)
    pnl_h, st_h = settle_asian_handicap(1, 1, -0.25, "home", odds, stake)
    pnl_a, st_a = settle_asian_handicap(1, 1, -0.25, "away", odds, stake)
    assert st_h == "HALF_LOSS" and abs(pnl_h - (-50.0)) < 1e-9
    assert st_a == "HALF_WIN" and abs(pnl_a - 50.0) < 1e-9

    # 2) 主让半球/一球 (-0.75)：主净胜 1 球（2-1）主赢半 (+0.5*(O-1)*stake)，净胜 2 球全赢，打平全输
    pnl_hw, st_hw = settle_asian_handicap(2, 1, -0.75, "home", 1.90, stake)
    assert st_hw == "HALF_WIN" and abs(pnl_hw - 45.0) < 1e-9

    pnl_fw, st_fw = settle_asian_handicap(3, 1, -0.75, "home", 1.90, stake)
    assert st_fw == "WIN" and abs(pnl_fw - 90.0) < 1e-9

    pnl_fl, st_fl = settle_asian_handicap(1, 1, -0.75, "home", 1.90, stake)
    assert st_fl == "LOSS" and abs(pnl_fl - (-100.0)) < 1e-9

    # 3) 整数盘 (-1.0)：主净胜 1 球走水退本 (pnl = 0)
    pnl_p, st_p = settle_asian_handicap(1, 0, -1.0, "home", 2.05, stake)
    assert st_p == "PUSH" and abs(pnl_p) < 1e-9

    # 4) 大小球 2.25 与 2.75 与 3.0
    # 总进球 2 球时：Over 2.25 输半 (-50)，Under 2.25 赢半 (+40 at 1.80)
    pnl_o225, st_o225 = settle_totals(1, 1, 2.25, "over", 2.00, stake)
    pnl_u225, st_u225 = settle_totals(1, 1, 2.25, "under", 1.80, stake)
    assert st_o225 == "HALF_LOSS" and abs(pnl_o225 - (-50.0)) < 1e-9
    assert st_u225 == "HALF_WIN" and abs(pnl_u225 - 40.0) < 1e-9

    # 总进球 3 球时：Over 2.75 赢半，Over 3.0 走水
    pnl_o275, st_o275 = settle_totals(2, 1, 2.75, "over", 2.00, stake)
    pnl_o300, st_o300 = settle_totals(2, 1, 3.00, "over", 2.00, stake)
    assert st_o275 == "HALF_WIN" and abs(pnl_o275 - 50.0) < 1e-9
    assert st_o300 == "PUSH" and abs(pnl_o300) < 1e-9


def test_totals_symmetry_and_ladders():
    """验证大小球任意四分之一盘 Over/Under 公平概率严格相加为 1，且盘口表递增有序。"""
    sm = ScoreMatrix.from_dixon_coles(lambda_home=1.50, lambda_away=1.35, rho=-0.10, max_goals=9)
    for t_line in (2.0, 2.25, 2.5, 2.75, 3.0, 3.25):
        o_bk, u_bk = price_totals(sm, t_line)
        assert abs((o_bk.effective_prob + u_bk.effective_prob) - 1.0) < 1e-12

    ah_ladder = generate_ah_ladder(sm)
    ou_ladder = generate_ou_ladder(sm)
    assert len(ah_ladder) == 11
    assert len(ou_ladder) == 8
    # 大小球线越高，Over 有效概率严格单调递减
    over_probs = [r["over_eff_prob"] for r in ou_ladder]
    assert all(over_probs[i] > over_probs[i + 1] for i in range(len(over_probs) - 1))


def test_fractional_kelly_and_anomaly_monitor():
    """验证分数凯利在负 EV 时严格为 0、正 EV 时受上限约束，以及跨档暴变与高盘口小球预警触发。"""
    sm = ScoreMatrix.from_dixon_coles(lambda_home=1.60, lambda_away=1.10, rho=-0.12, max_goals=9)
    h_bk, _ = price_asian_handicap(sm, -0.75)

    # 低于公平赔率 -> 负 EV -> Kelly 严格为 0
    assert fractional_kelly_breakdown(h_bk, h_bk.fair_odds * 0.95, fraction=0.25) == 0.0
    # 高于公平赔率 -> 正 EV -> Kelly > 0 且 <= max_stake_pct
    kf = fractional_kelly_breakdown(h_bk, h_bk.fair_odds * 1.08, fraction=0.25, max_stake_pct=0.05)
    assert 0.0 < kf <= 0.05
    assert fractional_kelly_binary(0.55, 2.00, fraction=0.25) == pytest.approx(0.25 * 0.10)

    # 测试跨档暴变警告：-1.25 跳至 -2.0（变动 3 档 >= 2 档）+ 高盘口小球（>= 3.0）
    anom_jump = analyze_market_anomalies(
        best_ev=0.04,
        recommended_market="ah",
        recommended_side="home",
        open_ah_line=-1.25,
        close_ah_line=-2.00,
    )
    assert anom_jump.cross_tier_jump is True
    assert abs(anom_jump.ah_tier_shift) == 3

    anom_under = analyze_market_anomalies(
        best_ev=0.04,
        recommended_market="ou",
        recommended_side="under",
        total_line=3.25,
    )
    assert anom_under.high_total_under_risk is True
    assert anom_under.kelly_multiplier == 0.5
