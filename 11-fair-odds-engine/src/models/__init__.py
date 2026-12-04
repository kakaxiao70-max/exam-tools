"""Layer 2 & Layer 3：统计学定价底座、动态 Elo、上下文特征工程与机器学习校准层。"""

from .dixon_coles import TimeDecayedDixonColes
from .elo import DynamicFootballElo, EloSnapshot
from .features import FEATURE_COLUMNS_ALL, RollingContextExtractor, estimate_shot_based_xg
from .ml_calibrator import (
    DirichletCalibrator,
    IsotonicMulticlassCalibrator,
    MLResidualCalibrator,
    ResidualModelConfig,
    calibrate_score_matrix,
)

__all__ = [
    "TimeDecayedDixonColes",
    "DynamicFootballElo",
    "EloSnapshot",
    "FEATURE_COLUMNS_ALL",
    "RollingContextExtractor",
    "estimate_shot_based_xg",
    "DirichletCalibrator",
    "IsotonicMulticlassCalibrator",
    "MLResidualCalibrator",
    "ResidualModelConfig",
    "calibrate_score_matrix",
]
