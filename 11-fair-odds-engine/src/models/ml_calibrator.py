"""Layer 3：基于 LightGBM 残差学习（Base Margin = ln P_DC）与 Dirichlet / Isotonic 概率校准器。

核心精算设计：
1. 以 Dixon-Coles 输出的对数概率 `ln(P_DC)` 作为 LightGBM 多分类 `init_score`（基准偏置），
   迫使 GBDT 仅学习纯泊松模型遗漏的赛场上下文残差（Elo、NPxG 统治力、终结运气回归、赛程疲劳）；
2. 浅层强正则树结构（`max_depth=2`, `num_leaves=4`, 高 L2 正则与最小叶节点样本数），严防小样本过拟合；
3. 支持 **Dirichlet Calibration（Kull et al., NeurIPS 2019，带 ODIR 非对角正则）** 与
   **时序交叉验证 Isotonic Calibration（保序回归）**，并可将校准后的 1X2 概率精确映射回 10x10 比分矩阵。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Literal
import numpy as np
from scipy.optimize import minimize
from scipy.special import log_softmax, softmax
from sklearn.isotonic import IsotonicRegression

from ..pricing.score_matrix import ScoreMatrix


class DirichletCalibrator:
    """三分类正则化 Dirichlet 概率校准器：hat_p = softmax(W @ ln(p) + b)。

    初始化为恒等变换（W = I_3, b = 0），对非对角元素施加 ODIR 惩罚、对对角元素施加向 1 收缩惩罚，
    保证在数百场足球样本上严格平滑保序，绝不产生阶梯突变或 0/1 截断。
    """

    def __init__(self, l2_odir: float = 15.0, l2_diag: float = 8.0, l2_bias: float = 6.0):
        self.l2_odir = float(l2_odir)
        self.l2_diag = float(l2_diag)
        self.l2_bias = float(l2_bias)
        self.W_: np.ndarray = np.eye(3, dtype=float)
        self.b_: np.ndarray = np.zeros(3, dtype=float)
        self.is_fitted_: bool = False

    def fit(self, probs: np.ndarray, y: np.ndarray) -> "DirichletCalibrator":
        p = np.clip(np.asarray(probs, dtype=float), 1e-9, 1.0 - 1e-9)
        p = p / p.sum(axis=1, keepdims=True)
        ln_p = np.log(p)
        y_int = np.asarray(y, dtype=int)
        n = len(y_int)
        if n < 120:
            self.W_ = np.eye(3, dtype=float)
            self.b_ = np.zeros(3, dtype=float)
            self.is_fitted_ = True
            return self

        theta0 = np.concatenate([np.eye(3, dtype=float).ravel(), np.zeros(3, dtype=float)])
        eye_mask = np.eye(3, dtype=bool)
        off_mask = ~eye_mask

        def loss(theta: np.ndarray) -> float:
            W = theta[:9].reshape(3, 3)
            b = theta[9:]
            logits = ln_p @ W.T + b
            log_q = log_softmax(logits, axis=1)
            nll = -float(np.mean(log_q[np.arange(n), y_int]))
            reg = (
                self.l2_odir * float(np.sum(W[off_mask] ** 2))
                + self.l2_diag * float(np.sum(( np.diag(W) - 1.0 ) ** 2))
                + self.l2_bias * float(np.sum(b ** 2))
            ) / max(n, 1) * 50.0
            return nll + reg

        res = minimize(loss, theta0, method="L-BFGS-B", options={"maxiter": 200})
        self.W_ = res.x[:9].reshape(3, 3)
        self.b_ = res.x[9:]
        self.is_fitted_ = True
        return self

    def predict_proba(self, probs: np.ndarray) -> np.ndarray:
        p = np.clip(np.asarray(probs, dtype=float), 1e-9, 1.0 - 1e-9)
        p = p / p.sum(axis=1, keepdims=True)
        if not self.is_fitted_:
            return p
        logits = np.log(p) @ self.W_.T + self.b_
        return softmax(logits, axis=1)


class IsotonicMulticlassCalibrator:
    """基于 One-vs-Rest 保序回归 + Simplex 归一化的三分类校准器（带原始概率平滑锚定防零概率断崖）。"""

    def __init__(self, blend_alpha: float = 0.80):
        self.blend_alpha = float(blend_alpha)
        self.iso_models_: list[IsotonicRegression] = []
        self.is_fitted_: bool = False

    def fit(self, probs: np.ndarray, y: np.ndarray) -> "IsotonicMulticlassCalibrator":
        p = np.clip(np.asarray(probs, dtype=float), 1e-6, 1.0 - 1e-6)
        y_int = np.asarray(y, dtype=int)
        if len(y_int) < 60:
            self.is_fitted_ = False
            return self
        self.iso_models_ = []
        for k in range(3):
            iso = IsotonicRegression(y_min=0.02, y_max=0.96, out_of_bounds="clip")
            iso.fit(p[:, k], (y_int == k).astype(float))
            self.iso_models_.append(iso)
        self.is_fitted_ = True
        return self

    def predict_proba(self, probs: np.ndarray) -> np.ndarray:
        p = np.clip(np.asarray(probs, dtype=float), 1e-6, 1.0 - 1e-6)
        p = p / p.sum(axis=1, keepdims=True)
        if not self.is_fitted_ or len(self.iso_models_) != 3:
            return p
        cal = np.column_stack([self.iso_models_[k].predict(p[:, k]) for k in range(3)])
        cal = cal / np.maximum(cal.sum(axis=1, keepdims=True), 1e-9)
        mixed = self.blend_alpha * cal + (1.0 - self.blend_alpha) * p
        return mixed / mixed.sum(axis=1, keepdims=True)


@dataclass
class ResidualModelConfig:
    feature_names: list[str]
    learning_rate: float = 0.012
    n_estimators: int = 35
    num_leaves: int = 4
    max_depth: int = 2
    min_child_samples: int = 75
    reg_alpha: float = 3.0
    reg_lambda: float = 45.0
    subsample: float = 0.80
    colsample_bytree: float = 0.80
    calibration: Literal["dirichlet", "isotonic", "none"] = "dirichlet"


class MLResidualCalibrator:
    """Dixon-Coles 对数偏置 + LightGBM 残差树 + 概率校准一体化模型。"""

    def __init__(self, config: ResidualModelConfig):
        self.config = config
        self.booster_: object | None = None
        self.calibrator_: DirichletCalibrator | IsotonicMulticlassCalibrator | None = None
        self.feature_importances_: dict[str, float] = {}
        self.is_fitted_: bool = False

    def fit(
        self,
        X_df_or_arr: np.ndarray,
        dc_probs: np.ndarray,
        y: np.ndarray,
    ) -> "MLResidualCalibrator":
        """在严格早于当前时点的历史样本上拟合残差 LightGBM 与时序验证集校准器。"""
        import lightgbm as lgb

        X = np.asarray(X_df_or_arr, dtype=float)
        base_p = np.clip(np.asarray(dc_probs, dtype=float), 1e-6, 1.0 - 1e-6)
        base_p = base_p / base_p.sum(axis=1, keepdims=True)
        y_int = np.asarray(y, dtype=int)
        n = len(y_int)

        if n < 180 or X.shape[1] == 0:
            self.booster_ = None
            self.calibrator_ = None
            self.is_fitted_ = False
            return self

        # 使用后 25% 时间窗口做时序早停与样本外校准器拟合（严格时间先后，防过拟合校准）
        cal_split = max(140, int(n * 0.75))
        if n - cal_split >= 80 and self.config.calibration != "none":
            X_tr, X_val = X[:cal_split], X[cal_split:]
            p_tr, p_val = base_p[:cal_split], base_p[cal_split:]
            y_tr, y_val = y_int[:cal_split], y_int[cal_split:]

            sub_clf = self._build_lgbm()
            eval_kwargs = (
                {"eval_X": (X_val,), "eval_y": (y_val,)}
                if "eval_X" in inspect.signature(sub_clf.fit).parameters
                else {"eval_set": [(X_val, y_val)]}
            )
            sub_clf.fit(
                X_tr,
                y_tr,
                init_score=np.log(p_tr),
                eval_init_score=[np.log(p_val)],
                callbacks=[lgb.early_stopping(stopping_rounds=15, verbose=False)],
                **eval_kwargs,
            )
            best_iter = max(5, int(sub_clf.best_iteration_ or self.config.n_estimators))
            val_raw = np.log(p_val) + np.asarray(sub_clf.predict(X_val, raw_score=True), dtype=float)
            val_probs = softmax(val_raw, axis=1)

            if self.config.calibration == "dirichlet":
                self.calibrator_ = DirichletCalibrator().fit(val_probs, y_val)
            elif self.config.calibration == "isotonic":
                self.calibrator_ = IsotonicMulticlassCalibrator().fit(val_probs, y_val)
            else:
                self.calibrator_ = None
        else:
            best_iter = self.config.n_estimators
            self.calibrator_ = None

        # 用最优迭代轮数在全部历史可用样本上重训主模型
        full_clf = self._build_lgbm(n_estimators=best_iter)
        full_clf.fit(X, y_int, init_score=np.log(base_p))
        self.booster_ = full_clf
        imps = full_clf.booster_.feature_importance(importance_type="gain")
        total_imp = float(np.sum(imps)) or 1.0
        self.feature_importances_ = {
            name: round(float(val / total_imp), 4)
            for name, val in zip(self.config.feature_names, imps)
        }
        self.is_fitted_ = True
        return self

    def predict_proba(self, X_arr: np.ndarray, dc_probs: np.ndarray) -> np.ndarray:
        """输入上下文特征与 Dixon-Coles 基准概率，输出校准后的最终 1X2 概率矩阵 (N, 3)。"""
        base_p = np.clip(np.asarray(dc_probs, dtype=float), 1e-6, 1.0 - 1e-6)
        base_p = base_p / base_p.sum(axis=1, keepdims=True)
        if not self.is_fitted_ or self.booster_ is None:
            return base_p

        X = np.asarray(X_arr, dtype=float)
        raw_margin = np.asarray(self.booster_.predict(X, raw_score=True), dtype=float)
        logits = np.log(base_p) + raw_margin
        uncal_probs = softmax(logits, axis=1)
        if self.calibrator_ is not None:
            return self.calibrator_.predict_proba(uncal_probs)
        return uncal_probs

    def _build_lgbm(self, n_estimators: int | None = None):
        import lightgbm as lgb

        cfg = self.config
        return lgb.LGBMClassifier(
            objective="multiclass",
            num_class=3,
            learning_rate=cfg.learning_rate,
            n_estimators=n_estimators or cfg.n_estimators,
            num_leaves=cfg.num_leaves,
            max_depth=cfg.max_depth,
            min_child_samples=cfg.min_child_samples,
            reg_alpha=cfg.reg_alpha,
            reg_lambda=cfg.reg_lambda,
            subsample=cfg.subsample,
            subsample_freq=1,
            colsample_bytree=cfg.colsample_bytree,
            random_state=42,
            n_jobs=1,
            verbose=-1,
        )


def calibrate_score_matrix(
    base_sm: ScoreMatrix,
    calibrated_1x2: tuple[float, float, float],
) -> ScoreMatrix:
    """将校准后的 1X2 概率精确投射回 10x10 比分矩阵（保持各胜负分区内部泊松相对结构，且 1X2 边际严格一致）。"""
    ph_new, pd_new, pa_new = calibrated_1x2
    s_new = ph_new + pd_new + pa_new
    ph_new, pd_new, pa_new = ph_new / s_new, pd_new / s_new, pa_new / s_new

    ph_old, pd_old, pa_old = base_sm.probs_1x2()
    mat = base_sm.matrix.copy()
    n_rows, n_cols = mat.shape
    i_grid, j_grid = np.meshgrid(np.arange(n_rows), np.arange(n_cols), indexing="ij")

    home_mask = i_grid > j_grid
    draw_mask = i_grid == j_grid
    away_mask = i_grid < j_grid

    if ph_old > 1e-9:
        mat[home_mask] *= ph_new / ph_old
    if pd_old > 1e-9:
        mat[draw_mask] *= pd_new / pd_old
    if pa_old > 1e-9:
        mat[away_mask] *= pa_new / pa_old

    mat = np.clip(mat, 0.0, None)
    mat = mat / mat.sum()

    # 反算校准后矩阵的新隐含期望进球
    lam_h_cal = float(np.sum(i_grid * mat))
    lam_a_cal = float(np.sum(j_grid * mat))
    return ScoreMatrix(
        matrix=mat,
        lambda_home=lam_h_cal,
        lambda_away=lam_a_cal,
        rho=base_sm.rho,
    )
