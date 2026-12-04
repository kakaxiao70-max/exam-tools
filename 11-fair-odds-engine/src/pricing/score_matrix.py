"""10x10 精确比分概率矩阵（0--9 球）及基础公平赔率推导。"""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np
from scipy.stats import poisson


@dataclass(frozen=True)
class ScoreMatrix:
    """0--9 球（10x10）精确比分概率矩阵封装。

    属性：
        matrix: shape=(10, 10) 的二维浮点数组，matrix[i, j] = P(主队进 i 球, 客队进 j 球)
        lambda_home: 主队期望进球参数
        lambda_away: 客队期望进球参数
        rho: Dixon-Coles 低比分相关系数
    """

    matrix: np.ndarray
    lambda_home: float
    lambda_away: float
    rho: float = 0.0

    @classmethod
    def from_dixon_coles(
        cls,
        lambda_home: float,
        lambda_away: float,
        rho: float = 0.0,
        max_goals: int = 9,
    ) -> "ScoreMatrix":
        """根据主客期望进球与 Dixon-Coles rho 参数生成严格归一化的 (max_goals+1)^2 比分矩阵。"""
        if lambda_home <= 0 or lambda_away <= 0:
            raise ValueError(f"期望进球必须为正数: lambda_home={lambda_home}, lambda_away={lambda_away}")

        goals = np.arange(0, max_goals + 1)
        p_home = poisson.pmf(goals, lambda_home)
        p_away = poisson.pmf(goals, lambda_away)
        mat = np.outer(p_home, p_away)

        # Dixon-Coles (1997) 低比分相关性修正 tau(x, y)
        if abs(rho) > 1e-12 and max_goals >= 1:
            mat[0, 0] *= max(0.0, 1.0 - lambda_home * lambda_away * rho)
            mat[0, 1] *= max(0.0, 1.0 + lambda_home * rho)
            mat[1, 0] *= max(0.0, 1.0 + lambda_away * rho)
            mat[1, 1] *= max(0.0, 1.0 - rho)

        mat = np.clip(mat, 0.0, None)
        total = float(mat.sum())
        if total <= 0.0 or not np.isfinite(total):
            raise RuntimeError("比分矩阵概率总和异常，无法归一化。")
        mat = mat / total
        return cls(matrix=mat, lambda_home=float(lambda_home), lambda_away=float(lambda_away), rho=float(rho))

    def probs_1x2(self) -> tuple[float, float, float]:
        """从 10x10 比分矩阵精确推导 1X2 胜平负概率 (P_H, P_D, P_A)。"""
        # 下三角（不含对角线）：i > j 主胜；对角线：i == j 平局；上三角：i < j 客胜
        p_home = float(np.tril(self.matrix, k=-1).sum())
        p_draw = float(np.trace(self.matrix))
        p_away = float(np.triu(self.matrix, k=1).sum())
        s = p_home + p_draw + p_away
        return p_home / s, p_draw / s, p_away / s

    def fair_odds_1x2(self) -> tuple[float, float, float]:
        """返回无水公平欧赔 (Fair_H, Fair_D, Fair_A)。"""
        ph, pd, pa = self.probs_1x2()
        return (
            1.0 / max(ph, 1e-9),
            1.0 / max(pd, 1e-9),
            1.0 / max(pa, 1e-9),
        )

    def top_correct_scores(self, top_k: int = 5) -> list[dict[str, float | str]]:
        """返回概率最高的 Top-K 波胆及其公平无水赔率。"""
        n_rows, n_cols = self.matrix.shape
        flat_indices = np.argsort(self.matrix, axis=None)[::-1][:top_k]
        results: list[dict[str, float | str]] = []
        for idx in flat_indices:
            i, j = divmod(int(idx), n_cols)
            prob = float(self.matrix[i, j])
            results.append(
                {
                    "score": f"{i}-{j}",
                    "prob": prob,
                    "fair_odds": 1.0 / max(prob, 1e-9),
                }
            )
        return results
