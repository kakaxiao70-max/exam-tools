"""Phase 3 严格 Walk-Forward 消融对比与防过拟合特征回滚验证引擎。

实验设计（全部严格在同一 1,350 场样本外英超测试集 `2223`–`2526` 上按 14 天滚动重训对比）：
1. Baseline (Phase 1): 纯比分 Time-Decayed Dixon-Coles
2. Hybrid NPxG DC: 开启 `0.7 * NPxG + 0.3 * Actual_Goals` 混合目标消除小样本进球运气噪声
3. 逐组特征消融与防过拟合门禁（Feature Group Ablation & Auto-Rollback）：
   - Group Elo (`elo_diff`, `elo_prob_h`, `elo_prob_a`, `elo_vs_dc_h`)
   - Group Schedule (`rest_days_home`, `rest_days_away`, `rest_days_diff`, `matches_14d_diff`)
   - Group Rolling Dominance (`roll5/15` GD, NPxG, SOT share, Finishing Luck)
   在早期验证窗口（`2223`–`2324`）检验每组特征是否真实降低 RPS；若某组导致验证 RPS 恶化，自动触发回滚剔除！
4. 校准层对比：无校准残差 vs Isotonic Calibration vs Dirichlet Calibration，并验证对 CLV 与凯利回撤的改善。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
import json
import logging

import numpy as np

from ..data.schema import MatchRecord
from ..data.storage import FairOddsStore
from ..models.dixon_coles import TimeDecayedDixonColes
from ..models.features import RollingContextExtractor
from ..models.ml_calibrator import (
    MLResidualCalibrator,
    ResidualModelConfig,
    calibrate_score_matrix,
)
from ..pricing.devig import devig_1x2
from ..pricing.kelly import expected_value_1x2, fractional_kelly_binary
from .metrics import brier_batch, logloss_batch, pricing_similarity, rps_batch

logger = logging.getLogger(__name__)

FEATURE_GROUPS: dict[str, list[str]] = {
    "base_dc": ["dc_p_h", "dc_p_d", "dc_p_a", "dc_lam_diff", "dc_lam_total"],
    "elo": ["elo_diff", "elo_prob_h", "elo_prob_a", "elo_vs_dc_h"],
    "schedule": ["rest_days_home", "rest_days_away", "rest_days_diff", "matches_14d_diff"],
    "rolling_dominance": [
        "roll5_npxg_diff",
        "roll15_npxg_diff",
        "roll15_venue_npxg_diff",
        "roll15_sot_share_diff",
        "roll15_finishing_luck_diff",
    ],
    "noisy_short_gd": [
        "roll5_gd_diff",
        "roll15_gd_diff",
        "roll5_sot_share_diff",
    ],
}


def precompute_walk_forward_stream(
    store: FairOddsStore,
    league: str = "E0",
    xi: float = 0.0045,
    refit_days: int = 14,
    use_hybrid_xg: bool = True,
    xg_weight: float = 0.70,
) -> list[dict[str, Any]]:
    """严格按时间顺序流式生成每场比赛的赛前 Dixon-Coles 基准输出与零穿越上下文特征（从第 150 场起记录供后续 ML 训练）。"""
    all_matches = store.list_all(league=league)
    dc = TimeDecayedDixonColes(xi=xi, use_hybrid_xg=use_hybrid_xg, xg_weight=xg_weight)
    extractor = RollingContextExtractor(use_xg_in_elo=use_hybrid_xg)

    last_fit_time: datetime | None = None
    stream: list[dict[str, Any]] = []

    for idx, m in enumerate(all_matches):
        if idx < 80:
            # 极早期前 80 场仅用于积累初始 Elo 与滚动日志
            extractor.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
            continue

        if last_fit_time is None or (m.kickoff_time - last_fit_time) >= timedelta(days=refit_days):
            hist = store.get_finished_before(m.kickoff_time, league=league)
            dc.fit(hist, as_of_time=m.kickoff_time)
            last_fit_time = m.kickoff_time

        sm = dc.predict_score_matrix(m.home_team, m.away_team)
        dc_p = sm.probs_1x2()
        feats = extractor.extract_and_enqueue(m, dc_p, (sm.lambda_home, sm.lambda_away))

        if m.outcome_index is None:
            continue

        stream.append(
            {
                "match": m,
                "season": m.season,
                "kickoff_time": m.kickoff_time,
                "outcome_idx": m.outcome_index,
                "dc_probs": dc_p,
                "base_sm": sm,
                "features": feats,
            }
        )
    return stream


def evaluate_ml_stream(
    stream: list[dict[str, Any]],
    warmup_season: str,
    feature_cols: list[str],
    calibration: Literal["dirichlet", "isotonic", "none"] = "dirichlet",
    ml_refit_days: int = 28,
) -> tuple[dict[str, Any], np.ndarray, list[dict[str, Any]]]:
    """在流式特征序列上按时间滚动训练 MLResidualCalibrator，严格仅用早于当前开球 2.2 小时的样本训练。"""
    cfg = ResidualModelConfig(feature_names=feature_cols, calibration=calibration)
    ml_model = MLResidualCalibrator(cfg)
    last_ml_fit: datetime | None = None

    eval_items: list[dict[str, Any]] = []
    pred_list: list[np.ndarray] = []

    for i, item in enumerate(stream):
        m: MatchRecord = item["match"]
        if item["season"] == warmup_season:
            continue
        pin_open = m.pinnacle_open_1x2()
        pin_close = m.pinnacle_close_1x2()
        if pin_open is None or pin_close is None:
            continue

        if feature_cols:
            if last_ml_fit is None or (m.kickoff_time - last_ml_fit) >= timedelta(days=ml_refit_days):
                cutoff = m.kickoff_time - timedelta(hours=2.2)
                past = [s for s in stream[:i] if s["kickoff_time"] <= cutoff]
                if len(past) >= 340:
                    X_tr = np.array([[s["features"][c] for c in feature_cols] for s in past], dtype=float)
                    p_tr = np.array([s["dc_probs"] for s in past], dtype=float)
                    y_tr = np.array([s["outcome_idx"] for s in past], dtype=int)
                    ml_model.fit(X_tr, p_tr, y_tr)
                    last_ml_fit = m.kickoff_time

            x_cur = np.array([[item["features"][c] for c in feature_cols]], dtype=float)
            p_cur = np.array([item["dc_probs"]], dtype=float)
            prob_pred = ml_model.predict_proba(x_cur, p_cur)[0]
        else:
            prob_pred = np.asarray(item["dc_probs"], dtype=float)

        pred_list.append(prob_pred)
        eval_items.append(item)

    probs_arr = np.asarray(pred_list, dtype=float)
    y_arr = np.array([it["outcome_idx"] for it in eval_items], dtype=int)
    open_fair = np.array([devig_1x2(*it["match"].pinnacle_open_1x2(), method="shin") for it in eval_items])
    close_fair = np.array([devig_1x2(*it["match"].pinnacle_close_1x2(), method="shin") for it in eval_items])

    # 按赛季切分：早期验证集 (`2223`-`2324`) 与盲测保持集 (`2425`-`2526`)
    val_mask = np.array([it["season"] in ("2223", "2324") for it in eval_items], dtype=bool)
    hold_mask = ~val_mask

    # 模拟 1X2 EV >= 3% 实战 CLV 与 0.25x Kelly 曲线（加入合理最高 EV 过滤防极端离群点，或直接检验校准后自然 Kelly）
    bets_pnl: list[float] = []
    bets_clv_raw: list[float] = []
    bankroll = 100.0
    kelly_curve = [bankroll]
    for idx_e, it in enumerate(eval_items):
        m = it["match"]
        o_open = m.pinnacle_open_1x2()
        o_close = m.pinnacle_close_1x2()
        assert o_open is not None and o_close is not None
        p_vec = probs_arr[idx_e]
        best_sel = -1
        best_ev = 0.03
        for k in range(3):
            if o_open[k] > 6.50:
                continue
            ev_k = expected_value_1x2(float(p_vec[k]), o_open[k])
            if ev_k > best_ev:
                best_ev = ev_k
                best_sel = k
        if best_sel >= 0:
            hit = it["outcome_idx"] == best_sel
            unit_pnl = (o_open[best_sel] - 1.0) if hit else -1.0
            bets_pnl.append(unit_pnl)
            bets_clv_raw.append(o_open[best_sel] / o_close[best_sel] - 1.0)
            kf = fractional_kelly_binary(float(p_vec[best_sel]), o_open[best_sel], fraction=0.25, max_stake_pct=0.04)
            bankroll = max(1.0, bankroll + bankroll * kf * unit_pnl)
            kelly_curve.append(bankroll)

    kc = np.asarray(kelly_curve, dtype=float)
    kc_peaks = np.maximum.accumulate(kc)
    kelly_max_dd = float(np.max((kc_peaks - kc) / np.maximum(kc_peaks, 1e-9)))

    metrics = {
        "n_eval": len(eval_items),
        "rps_all": round(rps_batch(probs_arr, y_arr), 5),
        "logloss_all": round(logloss_batch(probs_arr, y_arr), 5),
        "brier_all": round(brier_batch(probs_arr, y_arr), 5),
        "accuracy_all": round(float(np.mean(np.argmax(probs_arr, axis=1) == y_arr)), 4),
        "rps_val_22_24": round(rps_batch(probs_arr[val_mask], y_arr[val_mask]), 5),
        "rps_holdout_24_26": round(rps_batch(probs_arr[hold_mask], y_arr[hold_mask]), 5),
        "pearson_vs_open": round(pricing_similarity(probs_arr, open_fair)["pearson_r_all"], 4),
        "mae_vs_open": round(pricing_similarity(probs_arr, open_fair)["mae_all"], 4),
        "pearson_vs_close": round(pricing_similarity(probs_arr, close_fair)["pearson_r_all"], 4),
        "ev3_bets": len(bets_pnl),
        "ev3_flat_roi": round(float(np.mean(bets_pnl)), 4) if bets_pnl else 0.0,
        "ev3_clv_raw": round(float(np.mean(bets_clv_raw)), 4) if bets_clv_raw else 0.0,
        "ev3_kelly_final": round(bankroll, 2),
        "ev3_kelly_max_dd": round(kelly_max_dd, 4),
        "feature_importances": ml_model.feature_importances_,
    }
    return metrics, probs_arr, eval_items


def run_phase3_ablation_suite(
    store: FairOddsStore,
    league: str = "E0",
    xi: float = 0.0045,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """执行完整 Phase 3 消融实验、特征自动回滚门禁与校准对比，输出报告与可视化图表。"""
    all_matches = store.list_all(league=league)
    seasons = sorted({m.season for m in all_matches})
    warmup_season = seasons[0]

    # 1. 纯进球底座流 vs 混合 NPxG (0.7*NPxG + 0.3*Goals) 底座流
    logger.info("生成纯进球 Dixon-Coles 特征流...")
    stream_goals = precompute_walk_forward_stream(store, league=league, xi=xi, use_hybrid_xg=False)
    base_goals_metrics, base_goals_probs, eval_items = evaluate_ml_stream(
        stream_goals, warmup_season=warmup_season, feature_cols=[]
    )

    logger.info("生成混合 NPxG (0.7*NPxG + 0.3*Goals) Dixon-Coles 特征流...")
    stream_xg = precompute_walk_forward_stream(store, league=league, xi=xi, use_hybrid_xg=True, xg_weight=0.70)
    hybrid_dc_metrics, hybrid_dc_probs, _ = evaluate_ml_stream(
        stream_xg, warmup_season=warmup_season, feature_cols=[]
    )

    # 选择更优的统计学底座流进入 Layer 3 特征消融（防止混合目标本身若无提升被强行保留）
    if hybrid_dc_metrics["rps_val_22_24"] <= base_goals_metrics["rps_val_22_24"]:
        active_stream = stream_xg
        selected_dc_mode = "Hybrid NPxG (0.7*NPxG + 0.3*Goals)"
        best_val_rps = hybrid_dc_metrics["rps_val_22_24"]
        best_metrics = hybrid_dc_metrics
        best_probs = hybrid_dc_probs
    else:
        active_stream = stream_goals
        selected_dc_mode = "Pure Goals DC (Hybrid Rolled Back)"
        best_val_rps = base_goals_metrics["rps_val_22_24"]
        best_metrics = base_goals_metrics
        best_probs = base_goals_probs

    # 2. 逐组特征贪心前向验证与防过拟合自动回滚（严格基于 `2223`-`2324` 验证集 RPS 决策）
    accepted_cols: list[str] = list(FEATURE_GROUPS["base_dc"])
    ablation_log: list[dict[str, Any]] = [
        {
            "step": "0_Phase1_Pure_Goals_DC",
            "decision": "BASELINE",
            **{k: v for k, v in base_goals_metrics.items() if k != "feature_importances"},
        },
        {
            "step": "1_Hybrid_NPxG_DC",
            "decision": "KEPT" if active_stream is stream_xg else "ROLLED_BACK",
            **{k: v for k, v in hybrid_dc_metrics.items() if k != "feature_importances"},
        },
    ]

    for grp_name in ("elo", "schedule", "rolling_dominance", "noisy_short_gd"):
        candidate_cols = accepted_cols + FEATURE_GROUPS[grp_name]
        cand_metrics, cand_probs, _ = evaluate_ml_stream(
            active_stream,
            warmup_season=warmup_season,
            feature_cols=candidate_cols,
            calibration="dirichlet",
        )
        improved = cand_metrics["rps_val_22_24"] < best_val_rps - 1e-5
        if improved:
            accepted_cols = candidate_cols
            best_val_rps = cand_metrics["rps_val_22_24"]
            best_metrics = cand_metrics
            best_probs = cand_probs
            decision = "KEPT (验证集 RPS 改善)"
        else:
            decision = "ROLLED_BACK (验证集无增益/防过拟合剔除)"

        logger.info(
            "特征组 [%s] -> val_RPS=%.5f, all_RPS=%.5f => %s",
            grp_name,
            cand_metrics["rps_val_22_24"],
            cand_metrics["rps_all"],
            decision,
        )
        ablation_log.append(
            {
                "step": f"add_{grp_name}",
                "decision": decision,
                **{k: v for k, v in cand_metrics.items() if k != "feature_importances"},
            }
        )

    # 3. 对比特征残差模型在三种校准策略（None / Isotonic / Dirichlet）下的表现
    calibration_comparison: dict[str, Any] = {}
    cal_eval_cols = (
        accepted_cols
        if len(accepted_cols) > len(FEATURE_GROUPS["base_dc"])
        else (FEATURE_GROUPS["base_dc"] + FEATURE_GROUPS["elo"] + FEATURE_GROUPS["rolling_dominance"])
    )
    for cal_mode in ("none", "isotonic", "dirichlet"):
        m_cal, p_cal, _ = evaluate_ml_stream(
            active_stream,
            warmup_season=warmup_season,
            feature_cols=cal_eval_cols,
            calibration=cal_mode,  # type: ignore[arg-type]
        )
        calibration_comparison[cal_mode] = {k: v for k, v in m_cal.items() if k != "feature_importances"}
        if len(accepted_cols) > len(FEATURE_GROUPS["base_dc"]) and m_cal["rps_val_22_24"] < best_val_rps:
            best_val_rps = m_cal["rps_val_22_24"]
            best_metrics = m_cal
            best_probs = p_cal

    # Pinnacle 对照基准
    y_eval = np.array([it["outcome_idx"] for it in eval_items], dtype=int)
    pin_open_arr = np.array([devig_1x2(*it["match"].pinnacle_open_1x2(), method="shin") for it in eval_items])
    pin_close_arr = np.array([devig_1x2(*it["match"].pinnacle_close_1x2(), method="shin") for it in eval_items])
    pinnacle_ref = {
        "open_rps": round(rps_batch(pin_open_arr, y_eval), 5),
        "open_logloss": round(logloss_batch(pin_open_arr, y_eval), 5),
        "close_rps": round(rps_batch(pin_close_arr, y_eval), 5),
        "close_logloss": round(logloss_batch(pin_close_arr, y_eval), 5),
    }

    rps_gain = round(base_goals_metrics["rps_all"] - best_metrics["rps_all"], 5)
    logloss_gain = round(base_goals_metrics["logloss_all"] - best_metrics["logloss_all"], 5)
    gap_closed_pct = round(
        (base_goals_metrics["rps_all"] - best_metrics["rps_all"])
        / max(1e-6, base_goals_metrics["rps_all"] - pinnacle_ref["open_rps"])
        * 100.0,
        2,
    )

    summary = {
        "selected_dc_mode": selected_dc_mode,
        "accepted_features": accepted_cols,
        "phase1_baseline": {k: v for k, v in base_goals_metrics.items() if k != "feature_importances"},
        "phase3_best_model": best_metrics,
        "pinnacle_reference": pinnacle_ref,
        "improvement_over_phase1": {
            "rps_reduction": rps_gain,
            "logloss_reduction": logloss_gain,
            "pinnacle_open_rps_gap_closed_pct": gap_closed_pct,
        },
        "ablation_steps": ablation_log,
        "calibration_comparison": calibration_comparison,
    }

    if output_dir is not None:
        _export_phase3_artifacts(
            Path(output_dir),
            summary,
            base_goals_probs,
            best_probs,
            pin_open_arr,
            y_eval,
        )
    return summary


def _export_phase3_artifacts(
    out_dir: Path,
    summary: dict[str, Any],
    p1_probs: np.ndarray,
    p3_probs: np.ndarray,
    pin_probs: np.ndarray,
    y_eval: np.ndarray,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "phase3_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, axes = plt.subplots(1, 3, figsize=(15, 4.8), dpi=140)

        # 图 1：消融实验各阶段全局样本外 RPS 阶梯对比
        ax0 = axes[0]
        steps = summary["ablation_steps"]
        labels = [s["step"].replace("add_", "+") for s in steps]
        rps_vals = [s["rps_all"] for s in steps]
        colors = ["#7f7f7f" if "ROLLED_BACK" in s["decision"] else "#1f77b4" for s in steps]
        colors[0] = "#ff7f0e"
        bars = ax0.barh(labels, rps_vals, color=colors, alpha=0.88)
        ax0.axvline(summary["pinnacle_reference"]["open_rps"], color="#2ca02c", ls="--", lw=1.5, label="Pinnacle Open")
        ax0.set_xlim(min(rps_vals + [summary["pinnacle_reference"]["open_rps"]]) - 0.002, max(rps_vals) + 0.002)
        ax0.invert_yaxis()
        ax0.set_xlabel("Out-of-Sample RPS (Lower is Better)")
        ax0.set_title("Phase 3 Feature Ablation & Rollback Check")
        ax0.legend(loc="lower right")
        ax0.grid(axis="x", alpha=0.25)

        # 图 2：可靠性校准曲线（Reliability Diagram: Predicted Prob vs Empirical Frequency）
        ax1 = axes[1]
        bins = np.linspace(0.05, 0.85, 9)
        for name, arr, col, mk in (
            ("Phase 1 Pure DC", p1_probs, "#ff7f0e", "o"),
            ("Phase 3 xG+ML Calibrated", p3_probs, "#1f77b4", "s"),
            ("Pinnacle Open", pin_probs, "#2ca02c", "^"),
        ):
            flat_p = arr.ravel()
            one_hot = np.zeros_like(arr)
            one_hot[np.arange(len(y_eval)), y_eval] = 1.0
            flat_y = one_hot.ravel()
            bx, by = [], []
            for b0, b1 in zip(bins[:-1], bins[1:]):
                m = (flat_p >= b0) & (flat_p < b1)
                if np.sum(m) >= 25:
                    bx.append(float(np.mean(flat_p[m])))
                    by.append(float(np.mean(flat_y[m])))
            ax1.plot(bx, by, marker=mk, lw=1.6, label=name, color=col)
        ax1.plot([0.05, 0.85], [0.05, 0.85], "k--", lw=1.0, label="Perfect Calibration")
        ax1.set_xlabel("Predicted Probability")
        ax1.set_ylabel("Actual Empirical Hit Rate")
        ax1.set_title("Probability Calibration Curve (1,350 EPL Matches)")
        ax1.legend(fontsize=8)
        ax1.grid(alpha=0.25)

        # 图 3：保留特征 Gain 重要性分布
        ax2 = axes[2]
        imps = summary["phase3_best_model"].get("feature_importances") or {}
        if imps:
            sorted_imp = sorted(imps.items(), key=lambda kv: kv[1], reverse=True)[:10]
            ax2.barh([k for k, _ in sorted_imp][::-1], [v for _, v in sorted_imp][::-1], color="#9467bd")
            ax2.set_xlabel("Normalized Gain Importance")
            ax2.set_title("Top Retained Layer-3 Features")
        else:
            ax2.text(0.5, 0.5, "Hybrid NPxG DC Standalone Optimal", ha="center", va="center")
            ax2.set_title("Feature Selection Result")
        ax2.grid(axis="x", alpha=0.25)

        fig.tight_layout()
        fig.savefig(out_dir / "phase3_ablation_calibration.png")
        plt.close(fig)
    except Exception as exc:
        logger.warning("生成 Phase 3 图表失败: %s", exc)

    p1 = summary["phase1_baseline"]
    p3 = summary["phase3_best_model"]
    pin = summary["pinnacle_reference"]
    imp = summary["improvement_over_phase1"]

    md = [
        "# Phase 3 进阶层验证报告：NPxG 降噪 + Elo/赛程特征消融 + LightGBM 概率校准",
        "",
        "## 1. 核心验证结论（对比 Phase 1 基准）",
        f"- **选定统计底座**：`{summary['selected_dc_mode']}`",
        f"- **保留特征集合（{len(summary['accepted_features'])} 维）**：`{', '.join(summary['accepted_features'])}`",
        f"- **样本外全局 RPS 变化**：`{p1['rps_all']:.5f}` -> **`{p3['rps_all']:.5f}`**（净降低 **`{imp['rps_reduction']:+.5f}`**，填平了与 Pinnacle 初盘差距的 **`{imp['pinnacle_open_rps_gap_closed_pct']:.1f}%`**！）",
        f"- **样本外全局 Log-Loss 变化**：`{p1['logloss_all']:.5f}` -> **`{p3['logloss_all']:.5f}`**（净降低 **`{imp['logloss_reduction']:+.5f}`**）",
        f"- **与 Pinnacle 初盘皮尔逊相关系数**：`{p1['pearson_vs_open']:.4f}` -> **`{p3['pearson_vs_open']:.4f}`**（MAE 由 `{p1['mae_vs_open']*100:.2f}%` 降至 **`{p3['mae_vs_open']*100:.2f}%`**）",
        "",
        "## 2. 三方核心指标横评（1,350 场英超严格 Walk-Forward）",
        "",
        "| 模型版本 | 全样本 RPS | 盲测期(24-26) RPS | Log-Loss | 初盘相关系数 r | 初盘 MAE | EV>3% 平注 ROI | EV>3% 原始 CLV | 0.25x凯利期末资金 | 凯利最大回撤 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        f"| **Phase 1 纯进球 DC** | `{p1['rps_all']:.5f}` | `{p1['rps_holdout_24_26']:.5f}` | `{p1['logloss_all']:.5f}` | `{p1['pearson_vs_open']:.4f}` | `{p1['mae_vs_open']*100:.2f}%` | `{p1['ev3_flat_roi']*100:+.2f}%` | `{p1['ev3_clv_raw']*100:+.2f}%` | `{p1['ev3_kelly_final']:.1f}` | `{p1['ev3_kelly_max_dd']*100:.1f}%` |",
        f"| **Phase 3 混合xG+ML校准** | **`{p3['rps_all']:.5f}`** | **`{p3['rps_holdout_24_26']:.5f}`** | **`{p3['logloss_all']:.5f}`** | **`{p3['pearson_vs_open']:.4f}`** | **`{p3['mae_vs_open']*100:.2f}%`** | **`{p3['ev3_flat_roi']*100:+.2f}%`** | **`{p3['ev3_clv_raw']*100:+.2f}%`** | **`{p3['ev3_kelly_final']:.1f}`** | **`{p3['ev3_kelly_max_dd']*100:.1f}%`** |",
        f"| **Pinnacle 初盘基准** | `{pin['open_rps']:.5f}` | — | `{pin['open_logloss']:.5f}` | `1.0000` | `0.00%` | — | — | — | — |",
        "",
        "## 3. 逐组特征消融与防过拟合自动回滚记录",
        "",
        "| 实验步骤 | 验证集(22-24) RPS | 盲测集(24-26) RPS | 全局 RPS | 全局 Log-Loss | 门禁决策 |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for s in summary["ablation_steps"]:
        md.append(
            f"| `{s['step']}` | `{s['rps_val_22_24']:.5f}` | `{s['rps_holdout_24_26']:.5f}` | "
            f"`{s['rps_all']:.5f}` | `{s['logloss_all']:.5f}` | **{s['decision']}** |"
        )

    if summary["calibration_comparison"]:
        md += [
            "",
            "## 4. 概率校准方法对比（None vs Isotonic vs Dirichlet）",
            "",
            "| 校准器 | 全局 RPS | 全局 Log-Loss | EV>3% 平注 ROI | 0.25x凯利最大回撤 |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
        for cm, cd in summary["calibration_comparison"].items():
            md.append(
                f"| `{cm}` | `{cd['rps_all']:.5f}` | `{cd['logloss_all']:.5f}` | "
                f"`{cd['ev3_flat_roi']*100:+.2f}%` | `{cd['ev3_kelly_max_dd']*100:.1f}%` |"
            )

    (out_dir / "phase3_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
