"""严格防穿越滚动回测与精算指标套件。"""

from .metrics import brier_batch, logloss_batch, pricing_similarity, rps_batch, rps_single
from .phase1_benchmark import run_phase1_walk_forward, tune_decay_xi
from .walk_forward import BetRecord, run_phase2_walk_forward, summarize_bet_subset
from .phase3_ablation import run_phase3_ablation_suite

__all__ = [
    "rps_single",
    "rps_batch",
    "logloss_batch",
    "brier_batch",
    "pricing_similarity",
    "run_phase1_walk_forward",
    "tune_decay_xi",
    "BetRecord",
    "summarize_bet_subset",
    "run_phase2_walk_forward",
    "run_phase3_ablation_suite",
]
