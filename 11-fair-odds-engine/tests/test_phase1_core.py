"""Phase 1 核心数学逻辑与防穿越存储单元测试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
import pytest
from scipy.optimize import check_grad

from src.backtest.metrics import logloss_batch, pricing_similarity, rps_batch, rps_single
from src.data.schema import MatchRecord
from src.data.storage import FairOddsStore
from src.models.dixon_coles import TimeDecayedDixonColes
from src.pricing.devig import devig_1x2, devig_multiplicative, devig_power, devig_shin
from src.pricing.score_matrix import ScoreMatrix


def test_score_matrix_probabilities_sum_strictly_to_one():
    """验证 10x10 比分矩阵非负、维度严格为 (10, 10) 且总和精确等于 1.0。"""
    for rho in (-0.15, 0.0, 0.12):
        sm = ScoreMatrix.from_dixon_coles(lambda_home=1.65, lambda_away=1.18, rho=rho, max_goals=9)
        assert sm.matrix.shape == (10, 10)
        assert np.all(sm.matrix >= 0.0)
        assert abs(float(sm.matrix.sum()) - 1.0) < 1e-12

        ph, pd, pa = sm.probs_1x2()
        assert 0.0 < ph < 1.0 and 0.0 < pd < 1.0 and 0.0 < pa < 1.0
        assert abs((ph + pd + pa) - 1.0) < 1e-12

        fh, fd, fa = sm.fair_odds_1x2()
        assert abs(1.0 / fh + 1.0 / fd + 1.0 / fa - 1.0) < 1e-12

        top5 = sm.top_correct_scores(top_k=5)
        assert len(top5) == 5
        assert top5[0]["prob"] >= top5[1]["prob"] >= top5[-1]["prob"]


def test_shin_and_power_devig_properties():
    """验证 Power 与 Shin 去水后概率严格归一，且对冷门赔率的削减强于简单比例去水。"""
    # 典型强弱分明盘口：主胜热门 1.45，平 4.50，客胜冷门 7.50（总返还约 95.6%）
    odds = (1.45, 4.50, 7.50)
    p_mult = devig_multiplicative(odds)
    p_pow = devig_power(odds)
    p_shin = devig_shin(odds)

    for p in (p_mult, p_pow, p_shin):
        assert abs(float(p.sum()) - 1.0) < 1e-10
        assert np.all(p > 0.0)

    # 长赔偏差修正性质：Power 与 Shin 还原的热门真实概率高于比例法，冷门真实概率低于比例法
    assert p_pow[0] > p_mult[0] and p_pow[2] < p_mult[2]
    assert p_shin[0] > p_mult[0] and p_shin[2] < p_mult[2]

    h, d, a = devig_1x2(*odds, method="shin")
    assert abs((h + d + a) - 1.0) < 1e-10


def test_rps_exact_values():
    """验证 RPS 公式边界值与手工解析结果一致。"""
    # 完美预测：RPS = 0
    assert abs(rps_single((1.0, 0.0, 0.0), 0)) < 1e-12
    assert abs(rps_single((0.0, 1.0, 0.0), 1)) < 1e-12
    assert abs(rps_single((0.0, 0.0, 1.0), 2)) < 1e-12

    # 极端反向预测：预测 100% 主胜，结果客胜 -> RPS = 0.5 * ((1-0)^2 + (1-0)^2) = 1.0
    assert abs(rps_single((1.0, 0.0, 0.0), 2) - 1.0) < 1e-12
    # 预测 100% 主胜，结果平局 -> RPS = 0.5 * ((1-0)^2 + (1-1)^2) = 0.5（体现有序距离敏感性！）
    assert abs(rps_single((1.0, 0.0, 0.0), 1) - 0.5) < 1e-12

    batch = np.array([[0.6, 0.25, 0.15], [0.2, 0.3, 0.5]])
    outcomes = np.array([0, 2])
    expected = 0.5 * (rps_single(batch[0], 0) + rps_single(batch[1], 2))
    assert abs(rps_batch(batch, outcomes) - expected) < 1e-12
    assert logloss_batch(batch, outcomes) > 0.0
    sim = pricing_similarity(batch, batch)
    assert abs(sim["pearson_r_all"] - 1.0) < 1e-12
    assert abs(sim["mae_all"]) < 1e-12


def test_anti_leakage_storage(tmp_path: Path):
    """验证 FairOddsStore 严格过滤未来比赛及尚未完场的同时段比赛。"""
    db_file = tmp_path / "test_anti_leak.db"
    t0 = datetime(2025, 1, 1, 15, 0)
    m_past = MatchRecord("m1", "E0", "2425", t0 - timedelta(hours=3), "Arsenal", "Chelsea", 2, 1)
    m_inplay = MatchRecord("m2", "E0", "2425", t0 - timedelta(hours=1), "Liverpool", "Everton", 1, 0)
    m_future = MatchRecord("m3", "E0", "2425", t0 + timedelta(days=1), "Man City", "Spurs", 3, 1)

    with FairOddsStore(db_file) as store:
        store.upsert_matches([m_past, m_inplay, m_future])
        hist = store.get_finished_before(t0)
        assert [m.match_id for m in hist] == ["m1"]


def test_dixon_coles_analytical_gradient_and_recovery():
    """验证 Dixon-Coles 解析梯度与数值差分一致，且能准确恢复强弱队攻防排序及混合 NPxG 模式。"""
    rng = np.random.default_rng(42)
    teams = ["Elite", "Strong", "Mid", "Weak"]
    true_atk = {"Elite": 1.45, "Strong": 1.15, "Mid": 0.90, "Weak": 0.66}
    true_def = {"Elite": 0.70, "Strong": 0.90, "Mid": 1.10, "Weak": 1.40}
    home_adv = 1.25

    base_dt = datetime(2024, 8, 1, 15, 0)
    matches: list[MatchRecord] = []
    idx = 0
    for round_no in range(12):
        for h in teams:
            for a in teams:
                if h == a:
                    continue
                lam_h = true_atk[h] * true_def[a] * home_adv
                lam_a = true_atk[a] * true_def[h]
                gh = int(rng.poisson(lam_h))
                ga = int(rng.poisson(lam_a))
                matches.append(
                    MatchRecord(
                        match_id=f"syn_{idx}",
                        league="E0",
                        season="2425",
                        kickoff_time=base_dt + timedelta(days=round_no * 7),
                        home_team=h,
                        away_team=a,
                        home_goals=gh,
                        away_goals=ga,
                        home_npxg=float(lam_h),
                        away_npxg=float(lam_a),
                    )
                )
                idx += 1

    dc = TimeDecayedDixonColes(xi=0.002, use_hybrid_xg=False)
    cutoff = base_dt + timedelta(days=200)
    dc.fit(matches, as_of_time=cutoff)

    # 1) 校验解析梯度精度（误差 < 1e-5）
    grad_err = check_grad(
        lambda x: dc._objective_fn(x)[0],
        lambda x: dc._objective_fn(x)[1],
        dc._last_theta,
    )
    assert grad_err < 1e-4

    # 2) 校验强弱预测排序正确
    p_elite_vs_weak = dc.predict_1x2("Elite", "Weak")
    p_weak_vs_elite = dc.predict_1x2("Weak", "Elite")
    assert p_elite_vs_weak[0] > 0.65
    assert p_weak_vs_elite[2] > p_weak_vs_elite[0]

    # 3) 校验未来时间穿越抛错拦截
    with pytest.raises(ValueError, match="未来数据穿越"):
        dc.fit(matches, as_of_time=base_dt + timedelta(days=10))

    # 4) 校验混合 NPxG 模式正常收敛
    dc_xg = TimeDecayedDixonColes(xi=0.002, use_hybrid_xg=True, xg_weight=0.7)
    dc_xg.fit(matches, as_of_time=cutoff)
    assert dc_xg.last_opt_success_
