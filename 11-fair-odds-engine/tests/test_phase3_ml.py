"""Phase 3 单元测试：动态 Elo 防穿越、流式特征时间因果性、LightGBM 残差与 Dirichlet/Isotonic 校准映射。"""

from __future__ import annotations

from datetime import datetime, timedelta
import numpy as np

from src.data.schema import MatchRecord
from src.models.elo import DynamicFootballElo
from src.models.features import RollingContextExtractor
from src.models.ml_calibrator import (
    DirichletCalibrator,
    IsotonicMulticlassCalibrator,
    MLResidualCalibrator,
    ResidualModelConfig,
    calibrate_score_matrix,
)
from src.pricing.score_matrix import ScoreMatrix


def test_dynamic_elo_anti_leakage_and_probabilities():
    """验证 Elo 1X2 概率严格和为 1，且同时开球未满 2.2 小时的比赛不会泄露给后续场次。"""
    elo = DynamicFootballElo()
    t0 = datetime(2024, 9, 1, 15, 0)
    m1 = MatchRecord("m1", "E0", "2425", t0, "Arsenal", "Chelsea", 4, 0, home_npxg=2.8, away_npxg=0.4)
    snap1 = elo.predict_pre_match(m1)
    assert abs((snap1.elo_prob_home + snap1.elo_prob_draw + snap1.elo_prob_away) - 1.0) < 1e-12
    elo.enqueue_match(m1)

    # 1 小时后（比赛仍在进行中，未满 2.2 小时缓冲），Arsenal 的 Elo 不得提前变化！
    m_same_day = MatchRecord("m2", "E0", "2425", t0 + timedelta(hours=1), "Arsenal", "Liverpool", 1, 1)
    snap_inplay = elo.predict_pre_match(m_same_day)
    assert abs(snap_inplay.home_elo - 1500.0) < 1e-9

    # 3 天后，m1 已完场结算，Arsenal Elo 必须显著高于 1500
    m_next = MatchRecord("m3", "E0", "2425", t0 + timedelta(days=3), "Arsenal", "Everton", 2, 0)
    snap_after = elo.predict_pre_match(m_next)
    assert snap_after.home_elo > 1510.0


def test_rolling_feature_extractor_zero_future_leakage():
    """验证篡改未来场次比分绝不影响任何历史场次提取出的特征向量（严格时间因果性测试）。"""
    base_dt = datetime(2024, 8, 10, 15, 0)
    matches_a = []
    matches_b = []
    for k in range(10):
        dt = base_dt + timedelta(days=k * 4)
        gh, ga = (2, 0) if k < 6 else (1, 1)
        gh_b, ga_b = (2, 0) if k < 6 else (9, 0)  # 篡改第 6..9 场的未来比分
        matches_a.append(MatchRecord(f"g{k}", "E0", "2425", dt, "TeamA", "TeamB", gh, ga, home_shots=14, away_shots=8, home_sot=6, away_sot=3))
        matches_b.append(MatchRecord(f"g{k}", "E0", "2425", dt, "TeamA", "TeamB", gh_b, ga_b, home_shots=30 if k >= 6 else 14, away_shots=8, home_sot=15 if k >= 6 else 6, away_sot=3))

    ext_a = RollingContextExtractor()
    ext_b = RollingContextExtractor()
    feats_a = [ext_a.extract_and_enqueue(m, (0.5, 0.25, 0.25), (1.5, 1.1)) for m in matches_a]
    feats_b = [ext_b.extract_and_enqueue(m, (0.5, 0.25, 0.25), (1.5, 1.1)) for m in matches_b]

    # 在第 6 场（索引 6）开球前，前 6 场（0..5）完全一致，因此索引 0..6 的赛前特征必须逐位相等！
    for idx in range(7):
        for key in feats_a[idx]:
            assert abs(feats_a[idx][key] - feats_b[idx][key]) < 1e-12


def test_ml_calibrators_and_score_matrix_projection():
    """验证 LightGBM 残差学习（含时序验证集早停）、Dirichlet/Isotonic 校准及 10x10 比分矩阵概率一致性投射。"""
    rng = np.random.default_rng(123)
    n = 360
    X = rng.normal(size=(n, 3))
    dc_probs = softmax_np(np.column_stack([0.3 * X[:, 0], np.zeros(n), -0.3 * X[:, 0]]))
    # 构造真实结果受第 2 维上下文特征 X[:, 1] 强影响
    true_probs = softmax_np(np.log(dc_probs) + np.column_stack([0.9 * X[:, 1], np.zeros(n), -0.9 * X[:, 1]]))
    y = np.array([rng.choice(3, p=true_probs[i]) for i in range(n)], dtype=int)

    for cal_type in ("dirichlet", "isotonic", "none"):
        cfg = ResidualModelConfig(feature_names=["f0", "f1", "f2"], calibration=cal_type)  # type: ignore[arg-type]
        model = MLResidualCalibrator(cfg).fit(X, dc_probs, y)
        out_p = model.predict_proba(X[:20], dc_probs[:20])
        assert out_p.shape == (20, 3)
        assert np.all(out_p > 0.0)
        assert np.allclose(out_p.sum(axis=1), 1.0, atol=1e-10)

    # 验证校准后概率投射回 10x10 比分矩阵边际精确吻合
    base_sm = ScoreMatrix.from_dixon_coles(1.60, 1.20, rho=-0.11, max_goals=9)
    target_1x2 = (0.54, 0.25, 0.21)
    cal_sm = calibrate_score_matrix(base_sm, target_1x2)
    assert cal_sm.matrix.shape == (10, 10)
    assert abs(float(cal_sm.matrix.sum()) - 1.0) < 1e-12
    ph, pd, pa = cal_sm.probs_1x2()
    assert abs(ph - 0.54) < 1e-9 and abs(pd - 0.25) < 1e-9 and abs(pa - 0.21) < 1e-9


def softmax_np(z: np.ndarray) -> np.ndarray:
    z_shift = z - np.max(z, axis=1, keepdims=True)
    e = np.exp(z_shift)
    return e / np.sum(e, axis=1, keepdims=True)
