"""市场赔率去水模块（Devigging）：支持 Power Method（幂次法）与 Shin's Method（辛氏法）。

顶级庄家（如 Pinnacle）的抽水并非均匀加在每个选项上，由于长赔冷门偏差（Favorite-Longshot Bias）
与内幕交易保护，高赔率选项往往隐含更高抽水比例。Power 法与 Shin 法能更准确地还原真实概率。
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import brentq


def devig_multiplicative(odds: list[float] | tuple[float, ...]) -> np.ndarray:
    """基础比例法（仅作对照基准，实战推荐 Power 或 Shin）。"""
    arr = _validate_odds(odds)
    inv = 1.0 / arr
    return inv / inv.sum()


def devig_power(odds: list[float] | tuple[float, ...], tol: float = 1e-10) -> np.ndarray:
    """幂次去水法（Power Method）：寻找指数 k > 0 使得 sum((1 / odds_i)^k) == 1。

    数学性质：对高赔率冷门自动施加更大幅度折扣，符合真实市场冷热偏差特征。
    """
    arr = _validate_odds(odds)
    inv = 1.0 / arr
    overround = float(inv.sum())
    if abs(overround - 1.0) < 1e-12:
        return inv

    def objective(k: float) -> float:
        return float(np.sum(np.power(inv, k)) - 1.0)

    # 当 overround > 1 时 k > 1；当 overround < 1（套利盘）时 0 < k < 1
    k_star = brentq(objective, 0.05, 20.0, xtol=tol)
    probs = np.power(inv, k_star)
    return probs / probs.sum()


def devig_shin(odds: list[float] | tuple[float, ...], tol: float = 1e-10) -> np.ndarray:
    """辛氏去水法（Shin's Method, 1991/1993）：建模庄家面对知情交易者比例 z 时的最优定价反解。

    对于隐含概率 q_i = 1 / odds_i，记 S = sum(q_i)。
    在知情资金占比 z in [0, 1) 下，真实公平概率为：
        p_i(z) = (sqrt(z^2 + 4 * (1 - z) * q_i^2 / S) - z) / (2 * (1 - z))
    通过一维求根解出唯一的 z 使得 sum(p_i(z)) == 1。
    """
    arr = _validate_odds(odds)
    q = 1.0 / arr
    s = float(q.sum())
    if abs(s - 1.0) < 1e-12:
        return q
    if s < 1.0:
        # 负抽水罕见情形回退至 Power 法
        return devig_power(odds, tol=tol)

    def shin_probs(z: float) -> np.ndarray:
        term = np.sqrt(z * z + 4.0 * (1.0 - z) * (q * q) / s)
        return (term - z) / (2.0 * (1.0 - z))

    def objective(z: float) -> float:
        return float(shin_probs(z).sum() - 1.0)

    # 理论上 0 < z < (S - 1) / (n - 1) < 1
    upper = min(0.99, max(0.05, (s - 1.0) * 2.5))
    z_star = brentq(objective, 0.0, upper, xtol=tol)
    probs = shin_probs(z_star)
    return probs / probs.sum()


def devig_1x2(
    odds_h: float,
    odds_d: float,
    odds_a: float,
    method: str = "shin",
) -> tuple[float, float, float]:
    """便捷 1X2 去水封装，默认采用 Shin's Method。"""
    m = method.lower()
    if m == "shin":
        p = devig_shin((odds_h, odds_d, odds_a))
    elif m == "power":
        p = devig_power((odds_h, odds_d, odds_a))
    elif m in ("multiplicative", "prop", "basic"):
        p = devig_multiplicative((odds_h, odds_d, odds_a))
    else:
        raise ValueError(f"未知的去水方法: {method}")
    return float(p[0]), float(p[1]), float(p[2])


def _validate_odds(odds: list[float] | tuple[float, ...]) -> np.ndarray:
    arr = np.asarray(odds, dtype=float)
    if arr.ndim != 1 or arr.size < 2:
        raise ValueError("赔率序列至少需包含 2 个选项。")
    if np.any(~np.isfinite(arr)) or np.any(arr <= 1.0):
        raise ValueError(f"所有十进制欧赔必须有限且严格大于 1.0，实际输入: {odds}")
    return arr
