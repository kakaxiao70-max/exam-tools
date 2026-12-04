"""精算回测评估指标库（RPS、Log-Loss、Brier、Pinnacle 相似度相关性与 MAE）。"""

from __future__ import annotations

import numpy as np


def rps_single(probs: tuple[float, float, float] | np.ndarray, outcome_idx: int) -> float:
    """计算单场 1X2 有序分类的 Ranked Probability Score（RPS，越低越好，范围 [0, 1]）。

    Constantinou & Fenton (2012) 标准定义（有序结果 0=主胜, 1=平局, 2=客胜）：
        RPS = 1/(K-1) * sum_{m=1}^{K-1} (sum_{j=1}^m p_j - sum_{j=1}^m e_j)^2
    对于 K=3：
        RPS = 0.5 * [ (p_H - e_H)^2 + ((p_H + p_D) - (e_H + e_D))^2 ]
    """
    p = np.asarray(probs, dtype=float)
    if p.shape != (3,):
        raise ValueError(f"1X2 概率必须为长度 3，收到: {p.shape}")
    if outcome_idx not in (0, 1, 2):
        raise ValueError(f"outcome_idx 必须为 0(H)/1(D)/2(A)，收到: {outcome_idx}")

    e = np.zeros(3, dtype=float)
    e[outcome_idx] = 1.0

    cum_p = np.cumsum(p)
    cum_e = np.cumsum(e)
    return float(0.5 * np.sum((cum_p[:2] - cum_e[:2]) ** 2))


def rps_batch(probs_matrix: np.ndarray, outcomes: np.ndarray) -> float:
    """批量计算平均 RPS。probs_matrix shape=(N, 3)，outcomes shape=(N,) 取值 {0, 1, 2}。"""
    p = np.asarray(probs_matrix, dtype=float)
    y = np.asarray(outcomes, dtype=int)
    if p.ndim != 2 or p.shape[1] != 3 or y.shape != (p.shape[0],):
        raise ValueError("批量 RPS 输入维度不匹配。")
    one_hot = np.zeros_like(p)
    one_hot[np.arange(len(y)), y] = 1.0
    cum_p = np.cumsum(p, axis=1)[:, :2]
    cum_e = np.cumsum(one_hot, axis=1)[:, :2]
    return float(np.mean(0.5 * np.sum((cum_p - cum_e) ** 2, axis=1)))


def logloss_batch(probs_matrix: np.ndarray, outcomes: np.ndarray, eps: float = 1e-12) -> float:
    """多分类对数损失（Multi-class Log-Loss）。"""
    p = np.clip(np.asarray(probs_matrix, dtype=float), eps, 1.0 - eps)
    p = p / p.sum(axis=1, keepdims=True)
    y = np.asarray(outcomes, dtype=int)
    chosen = p[np.arange(len(y)), y]
    return float(-np.mean(np.log(chosen)))


def brier_batch(probs_matrix: np.ndarray, outcomes: np.ndarray) -> float:
    """多分类 Brier Score：mean(sum_k (p_k - y_k)^2)。"""
    p = np.asarray(probs_matrix, dtype=float)
    y = np.asarray(outcomes, dtype=int)
    one_hot = np.zeros_like(p)
    one_hot[np.arange(len(y)), y] = 1.0
    return float(np.mean(np.sum((p - one_hot) ** 2, axis=1)))


def pricing_similarity(
    model_probs: np.ndarray,
    market_probs: np.ndarray,
) -> dict[str, float]:
    """评估模型概率与庄家去水概率的精算相似度（Pearson r、MAE、RMSE）。"""
    mp = np.asarray(model_probs, dtype=float)
    kp = np.asarray(market_probs, dtype=float)
    if mp.shape != kp.shape or mp.ndim != 2 or mp.shape[1] != 3:
        raise ValueError("model_probs 与 market_probs 维度必须同为 (N, 3)。")

    diff = mp - kp
    mae_all = float(np.mean(np.abs(diff)))
    rmse_all = float(np.sqrt(np.mean(diff**2)))
    corr_all = float(np.corrcoef(mp.ravel(), kp.ravel())[0, 1])

    out = {
        "pearson_r_all": corr_all,
        "pearson_r_home": float(np.corrcoef(mp[:, 0], kp[:, 0])[0, 1]),
        "pearson_r_draw": float(np.corrcoef(mp[:, 1], kp[:, 1])[0, 1]),
        "pearson_r_away": float(np.corrcoef(mp[:, 2], kp[:, 2])[0, 1]),
        "mae_all": mae_all,
        "mae_home": float(np.mean(np.abs(diff[:, 0]))),
        "mae_draw": float(np.mean(np.abs(diff[:, 1]))),
        "mae_away": float(np.mean(np.abs(diff[:, 2]))),
        "rmse_all": rmse_all,
    }
    return out
