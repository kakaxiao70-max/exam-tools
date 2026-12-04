"""Time-Decayed Dixon-Coles 模型（基于 scipy.optimize L-BFGS-B 与解析梯度极大似然估计）。

核心数学公式（Dixon & Coles, 1997）：
    lambda_k = alpha_{home_k} * beta_{away_k} * gamma
    mu_k     = alpha_{away_k} * beta_{home_k}
    P(X = x, Y = y) = Pois(x; lambda_k) * Pois(y; mu_k) * tau_{lambda_k, mu_k}(x, y; rho)

其中：
    - 可识别性约束：prod_i alpha_i = 1（即对数空间 sum_i ln(alpha_i) = 0）；
    - 时间指数衰减：w_k(t) = exp(-xi * Delta_t_days)；
    - 混合目标开关：若开启 `use_hybrid_xg=True` 且比赛含 `NPxG`，则泊松拟似然目标取
      `xg_weight * NPxG + (1 - xg_weight) * Actual_Goals`，无 xG 时自动无缝回退真实进球；
    - 轻度先验正则化（L2 Shrinkage）：防止升班马赛季初极少样本时攻防参数发散。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import numpy as np
from scipy.optimize import minimize

from ..data.schema import MatchRecord
from ..pricing.score_matrix import ScoreMatrix


@dataclass
class TeamRating:
    team: str
    attack: float
    defense: float
    matches_played: int
    effective_weight: float


class TimeDecayedDixonColes:
    """时间衰减 Dixon-Coles 极大似然定价模型（100% 纯本地确定性求解）。"""

    def __init__(
        self,
        xi: float = 0.0032,
        l2_reg: float = 0.005,
        max_goals: int = 9,
        use_hybrid_xg: bool = False,
        xg_weight: float = 0.70,
        min_team_matches: int = 3,
        team_tier_priors: dict[str, float] | None = None,
        max_history_days: float | None = None,
        competition_weights: dict[str, float] | None = None,
        offseason_reversion: float = 0.0,
    ):
        """
        参数：
            xi: 按天指数衰减率（俱乐部推荐 0.0020~0.0045；国家队推荐 0.0019 约 1 年半衰期）
            l2_reg: 对数攻防参数向联赛均值/身价先验锚收缩的正则项系数
            max_goals: 比分矩阵最大进球数（默认 9 -> 10x10 矩阵）
            use_hybrid_xg: 是否启用 NPxG 与真实进球的混合拟似然目标
            xg_weight: 启用混合目标时 NPxG 的权重（默认 0.70）
            min_team_matches: 球队最少历史场次；不足时向先验平滑收缩
            team_tier_priors: 可选跨联赛或 26 人德转身价对数先验 {team: tier_offset}
            max_history_days: 最大有效历史天数硬截断（如国家队仅取近 3.5 年全口径国际赛）
            competition_weights: 赛事含金量权重映射（正赛 1.0 / 预选 0.8 / 欧国联 0.65 / 友谊 0.30）
            offseason_reversion: 夏窗跨赛季均值回归率（如 0.20 表示每跨越一个休赛期夏窗，旧赛季样本权重额外折减 20%，向先验回归）
        """
        self.xi = float(xi)
        self.l2_reg = float(l2_reg)
        self.max_goals = int(max_goals)
        self.use_hybrid_xg = bool(use_hybrid_xg)
        self.xg_weight = float(xg_weight)
        self.min_team_matches = int(min_team_matches)
        self.team_tier_priors = dict(team_tier_priors) if team_tier_priors else None
        self.max_history_days = float(max_history_days) if max_history_days is not None else None
        self.competition_weights = dict(competition_weights) if competition_weights else None
        self.offseason_reversion = float(np.clip(offseason_reversion, 0.0, 0.5))

        self.teams_: list[str] = []
        self._team_to_idx: dict[str, int] = {}
        self.log_attack_: np.ndarray = np.array([], dtype=float)
        self.log_defense_: np.ndarray = np.array([], dtype=float)
        self.home_adv_: float = 1.22
        self.rho_: float = -0.10
        self.mean_log_defense_: float = 0.15
        self.team_counts_: np.ndarray = np.array([], dtype=int)
        self.team_weights_: np.ndarray = np.array([], dtype=float)
        self.is_fitted_: bool = False
        self.as_of_time_: datetime | None = None
        self.last_opt_success_: bool = False

    def fit(
        self,
        matches: list[MatchRecord],
        as_of_time: datetime | None = None,
    ) -> "TimeDecayedDixonColes":
        """在历史完场比赛上执行极大似然拟合。

        零未来函数保护：若传入 `as_of_time`，内部再次强校验所有训练样本 `kickoff_time < as_of_time`。
        """
        valid = [m for m in matches if m.is_finished]
        if not valid:
            raise ValueError("训练样本为空，无法拟合 Dixon-Coles 模型。")

        if as_of_time is not None:
            leaked = [m.match_id for m in valid if m.kickoff_time >= as_of_time]
            if leaked:
                raise ValueError(f"检测到未来数据穿越！共 {len(leaked)} 场，首场: {leaked[0]}")
            ref_time = as_of_time
        else:
            ref_time = max(m.kickoff_time for m in valid)

        if self.max_history_days is not None:
            filtered = [
                m for m in valid if (ref_time - m.kickoff_time).total_seconds() / 86400.0 <= self.max_history_days
            ]
            if len(filtered) >= 20:
                valid = filtered

        teams = sorted({m.home_team for m in valid} | {m.away_team for m in valid})
        n_teams = len(teams)
        if n_teams < 2:
            raise ValueError("至少需要 2 支球队才能拟合攻防模型。")

        # 统计排序后的赛季序列，用于计算跨夏窗休赛期次数
        seasons_ordered = sorted({m.season for m in valid})
        season_rank = {s: idx_s for idx_s, s in enumerate(seasons_ordered)}
        latest_season_rank = len(seasons_ordered) - 1

        team_idx = {t: i for i, t in enumerate(teams)}
        n_games = len(valid)

        h_idx = np.empty(n_games, dtype=np.int64)
        a_idx = np.empty(n_games, dtype=np.int64)
        g_h = np.empty(n_games, dtype=np.int64)
        g_a = np.empty(n_games, dtype=np.int64)
        y_h = np.empty(n_games, dtype=np.float64)
        y_a = np.empty(n_games, dtype=np.float64)
        weights = np.empty(n_games, dtype=np.float64)

        for k, m in enumerate(valid):
            h_idx[k] = team_idx[m.home_team]
            a_idx[k] = team_idx[m.away_team]
            assert m.home_goals is not None and m.away_goals is not None
            gh_k, ga_k = int(m.home_goals), int(m.away_goals)
            g_h[k] = gh_k
            g_a[k] = ga_k

            if self.use_hybrid_xg and m.home_npxg is not None and m.away_npxg is not None:
                y_h[k] = self.xg_weight * float(m.home_npxg) + (1.0 - self.xg_weight) * gh_k
                y_a[k] = self.xg_weight * float(m.away_npxg) + (1.0 - self.xg_weight) * ga_k
            else:
                y_h[k] = float(gh_k)
                y_a[k] = float(ga_k)

            delta_days = max(0.0, (ref_time - m.kickoff_time).total_seconds() / 86400.0)
            imp_w = 1.0
            if self.competition_weights:
                comp_name = str(
                    (m.market_open_odds or {}).get("competition")
                    or (m.market_close_odds or {}).get("competition")
                    or m.league
                )
                imp_w = float(self.competition_weights.get(comp_name, 1.0))

            # 休赛期夏窗均值回归折减：每跨越一个夏窗，历史样本权重额外乘以 (1 - offseason_reversion)
            offseason_mult = 1.0
            if self.offseason_reversion > 0.0:
                seasons_ago = max(0, latest_season_rank - season_rank.get(m.season, latest_season_rank))
                if seasons_ago > 0:
                    offseason_mult = (1.0 - self.offseason_reversion) ** seasons_ago

            weights[k] = imp_w * offseason_mult * np.exp(-self.xi * delta_days)

        # 低比分掩码预计算（向量化加速）
        m00 = (g_h == 0) & (g_a == 0)
        m01 = (g_h == 0) & (g_a == 1)
        m10 = (g_h == 1) & (g_a == 0)
        m11 = (g_h == 1) & (g_a == 1)

        # 初始参数：u (M-1), b (M), eta (1), rho (1) -> 共 2M + 1 维
        w_sum = max(float(weights.sum()), 1e-9)
        avg_away = max(0.4, float(np.sum(weights * y_a) / w_sum))
        avg_home = max(0.5, float(np.sum(weights * y_h) / w_sum))
        init_b = float(np.log(avg_away))
        init_eta = float(np.clip(np.log(avg_home / avg_away), -0.2, 0.8))

        theta0 = np.zeros(2 * n_teams + 1, dtype=np.float64)
        # 若上一次已拟合过部分相同球队，支持热启动（Warm Start）进一步加速
        if self.is_fitted_ and len(self._team_to_idx) > 0:
            prev_u = np.zeros(n_teams, dtype=np.float64)
            prev_b = np.full(n_teams, init_b, dtype=np.float64)
            for i, t in enumerate(teams):
                if t in self._team_to_idx:
                    old_i = self._team_to_idx[t]
                    prev_u[i] = self.log_attack_[old_i]
                    prev_b[i] = self.log_defense_[old_i]
            prev_u -= prev_u.mean()
            theta0[: n_teams - 1] = prev_u[: n_teams - 1]
            theta0[n_teams - 1 : 2 * n_teams - 1] = prev_b
            theta0[2 * n_teams - 1] = float(np.log(self.home_adv_))
            theta0[2 * n_teams] = float(np.clip(self.rho_, -0.18, 0.18))
        else:
            theta0[n_teams - 1 : 2 * n_teams - 1] = init_b
            theta0[2 * n_teams - 1] = init_eta
            theta0[2 * n_teams] = -0.10

        bounds = (
            [(-1.6, 1.6)] * (n_teams - 1)
            + [(-1.8, 1.6)] * n_teams
            + [(-0.3, 1.0)]
            + [(-0.20, 0.20)]
        )

        reg = self.l2_reg
        if self.team_tier_priors:
            raw_priors = np.array([self.team_tier_priors.get(t, 0.0) for t in teams], dtype=np.float64)
            a_prior_vec = raw_priors - float(np.mean(raw_priors))
            b_prior_offset = -0.75 * a_prior_vec
        else:
            a_prior_vec = np.zeros(n_teams, dtype=np.float64)
            b_prior_offset = np.zeros(n_teams, dtype=np.float64)

        def neg_log_lik_and_grad(theta: np.ndarray) -> tuple[float, np.ndarray]:
            u = theta[: n_teams - 1]
            a_last = -float(np.sum(u))
            a = np.empty(n_teams, dtype=np.float64)
            a[: n_teams - 1] = u
            a[n_teams - 1] = a_last

            b = theta[n_teams - 1 : 2 * n_teams - 1]
            eta = float(theta[2 * n_teams - 1])
            rho = float(theta[2 * n_teams])

            ln_lam = a[h_idx] + b[a_idx] + eta
            ln_mu = a[a_idx] + b[h_idx]
            lam = np.exp(ln_lam)
            mu = np.exp(ln_mu)

            # 计算 tau 及其对数导数
            tau = np.ones(n_games, dtype=np.float64)
            d_tau_d_lnlam = np.zeros(n_games, dtype=np.float64)
            d_tau_d_lnmu = np.zeros(n_games, dtype=np.float64)
            d_tau_d_rho = np.zeros(n_games, dtype=np.float64)

            if np.any(m00):
                lm = lam[m00] * mu[m00]
                t00 = 1.0 - lm * rho
                if np.any(t00 <= 1e-7):
                    return 1e12, np.zeros_like(theta)
                tau[m00] = t00
                d_tau_d_lnlam[m00] = (-lm * rho) / t00
                d_tau_d_lnmu[m00] = (-lm * rho) / t00
                d_tau_d_rho[m00] = -lm / t00

            if np.any(m01):
                l01 = lam[m01]
                t01 = 1.0 + l01 * rho
                if np.any(t01 <= 1e-7):
                    return 1e12, np.zeros_like(theta)
                tau[m01] = t01
                d_tau_d_lnlam[m01] = (l01 * rho) / t01
                d_tau_d_rho[m01] = l01 / t01

            if np.any(m10):
                u10 = mu[m10]
                t10 = 1.0 + u10 * rho
                if np.any(t10 <= 1e-7):
                    return 1e12, np.zeros_like(theta)
                tau[m10] = t10
                d_tau_d_lnmu[m10] = (u10 * rho) / t10
                d_tau_d_rho[m10] = u10 / t10

            if np.any(m11):
                t11 = 1.0 - rho
                if t11 <= 1e-7:
                    return 1e12, np.zeros_like(theta)
                tau[m11] = t11
                d_tau_d_rho[m11] = -1.0 / t11

            ll_vec = y_h * ln_lam - lam + y_a * ln_mu - mu + np.log(tau)
            a_diff = a - a_prior_vec
            b_diff = (b - float(np.mean(b))) - b_prior_offset
            penalty = 0.5 * reg * (float(np.sum(a_diff * a_diff)) + float(np.sum(b_diff * b_diff)) + rho * rho)
            pos_ll = float(np.sum(weights * ll_vec)) - penalty

            # 解析梯度
            d_lnlam = weights * ((y_h - lam) + d_tau_d_lnlam)
            d_lnmu = weights * ((y_a - mu) + d_tau_d_lnmu)

            grad_a = (
                np.bincount(h_idx, weights=d_lnlam, minlength=n_teams)
                + np.bincount(a_idx, weights=d_lnmu, minlength=n_teams)
                - reg * a_diff
            )
            grad_u = grad_a[: n_teams - 1] - grad_a[n_teams - 1]

            grad_b = (
                np.bincount(a_idx, weights=d_lnlam, minlength=n_teams)
                + np.bincount(h_idx, weights=d_lnmu, minlength=n_teams)
                - reg * b_diff
            )
            grad_eta = float(np.sum(d_lnlam))
            grad_rho = float(np.sum(weights * d_tau_d_rho)) - reg * rho

            grad = np.empty_like(theta)
            grad[: n_teams - 1] = grad_u
            grad[n_teams - 1 : 2 * n_teams - 1] = grad_b
            grad[2 * n_teams - 1] = grad_eta
            grad[2 * n_teams] = grad_rho
            return -pos_ll, -grad

        opt_opts = (
            {"maxiter": 180, "ftol": 1e-7, "gtol": 1e-5}
            if n_teams > 60
            else {"maxiter": 500, "ftol": 1e-10, "gtol": 1e-7}
        )
        res = minimize(
            neg_log_lik_and_grad,
            theta0,
            method="L-BFGS-B",
            jac=True,
            bounds=bounds,
            options=opt_opts,
        )

        opt_theta = res.x
        u_opt = opt_theta[: n_teams - 1]
        a_opt = np.empty(n_teams, dtype=np.float64)
        a_opt[: n_teams - 1] = u_opt
        a_opt[n_teams - 1] = -float(np.sum(u_opt))
        b_opt = opt_theta[n_teams - 1 : 2 * n_teams - 1].copy()

        self.teams_ = teams
        self._team_to_idx = team_idx
        self.log_attack_ = a_opt
        self.log_defense_ = b_opt
        self.mean_log_defense_ = float(np.mean(b_opt))
        self.home_adv_ = float(np.exp(opt_theta[2 * n_teams - 1]))
        self.rho_ = float(opt_theta[2 * n_teams])
        self.team_counts_ = np.bincount(h_idx, minlength=n_teams) + np.bincount(a_idx, minlength=n_teams)
        self.team_weights_ = np.bincount(h_idx, weights=weights, minlength=n_teams) + np.bincount(
            a_idx, weights=weights, minlength=n_teams
        )
        self.is_fitted_ = True
        self.as_of_time_ = ref_time
        self.last_opt_success_ = bool(res.success)
        self._objective_fn = neg_log_lik_and_grad  # 仅供单元测试校验解析梯度
        self._last_theta = opt_theta
        return self

    def _team_log_params(self, team: str) -> tuple[float, float]:
        """获取球队对数攻防参数；新队伍或样本极少时平滑收缩向对应联赛层级先验。"""
        tier_off = self.team_tier_priors.get(team, -0.12) if self.team_tier_priors else -0.12
        prior_atk = float(tier_off)
        prior_def = self.mean_log_defense_ - 0.75 * float(tier_off)
        if team not in self._team_to_idx:
            return prior_atk, prior_def

        idx = self._team_to_idx[team]
        n = int(self.team_counts_[idx])
        if n >= self.min_team_matches:
            return float(self.log_attack_[idx]), float(self.log_defense_[idx])

        blend = n / max(1, self.min_team_matches)
        la = blend * float(self.log_attack_[idx]) + (1.0 - blend) * prior_atk
        ld = blend * float(self.log_defense_[idx]) + (1.0 - blend) * prior_def
        return la, ld

    def predict_expected_goals(
        self,
        home_team: str,
        away_team: str,
        neutral_venue: bool = False,
    ) -> tuple[float, float]:
        """预测单场主客期望进球 (lambda_home, lambda_away)，支持中立场地模式（主场优势 = 1.0）。"""
        if not self.is_fitted_:
            raise RuntimeError("模型尚未调用 fit() 拟合。")
        atk_h, def_h = self._team_log_params(home_team)
        atk_a, def_a = self._team_log_params(away_team)
        h_adv = 1.0 if neutral_venue else self.home_adv_
        lam_h = float(np.exp(atk_h + def_a) * h_adv)
        lam_a = float(np.exp(atk_a + def_h))
        return lam_h, lam_a

    def predict_score_matrix(
        self,
        home_team: str,
        away_team: str,
        neutral_venue: bool = False,
    ) -> ScoreMatrix:
        """生成 10x10（0--9 球）精确比分概率矩阵。"""
        lam_h, lam_a = self.predict_expected_goals(home_team, away_team, neutral_venue=neutral_venue)
        return ScoreMatrix.from_dixon_coles(
            lambda_home=lam_h,
            lambda_away=lam_a,
            rho=self.rho_,
            max_goals=self.max_goals,
        )

    def predict_1x2(
        self,
        home_team: str,
        away_team: str,
        neutral_venue: bool = False,
    ) -> tuple[float, float, float]:
        """由 10x10 比分矩阵数学推导出 1X2 公平概率。"""
        return self.predict_score_matrix(home_team, away_team, neutral_venue=neutral_venue).probs_1x2()

    def get_team_ratings(self) -> list[TeamRating]:
        """导出当前所有球队的攻击力 alpha、防守弱点 beta 排名表（按净实力降序）。"""
        if not self.is_fitted_:
            return []
        ratings = [
            TeamRating(
                team=t,
                attack=float(np.exp(self.log_attack_[i])),
                defense=float(np.exp(self.log_defense_[i] - self.mean_log_defense_)),
                matches_played=int(self.team_counts_[i]),
                effective_weight=float(self.team_weights_[i]),
            )
            for i, t in enumerate(self.teams_)
        ]
        ratings.sort(key=lambda r: r.attack / max(r.defense, 1e-6), reverse=True)
        return ratings
