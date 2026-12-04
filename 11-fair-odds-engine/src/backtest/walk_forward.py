"""Phase 2 完整 Walk-Forward 滚动实战回测引擎（覆盖 1X2、亚盘 AH 四分之一盘、大小球 OU 2.5）。

支持：
- 严格防穿越时间序列滚动重训（Expanding Window，默认每 14 天重训，2.2 小时完场隔离）；
- 在不同 EV 阈值（EV > 1% / 3% / 5%）及不同盘口类型（1X2 / AH / OU 2.5）下模拟初盘价值博弈；
- 同时统计固定单注（1 Unit Flat Stake）与四分之一凯利（0.25x Fractional Kelly）资金曲线；
- 核心精算指标全覆盖：总注数、去走水胜率、ROI、夏普比率（Sharpe）、最大回撤（Max Drawdown）、
  以及衡量长期真实定价能力的黄金指标 **CLV（Closing Line Value，相对 Pinnacle 终盘价值与击败终盘率）**。
"""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import least_squares

from ..data.schema import MatchRecord
from ..data.storage import FairOddsStore
from ..models.dixon_coles import TimeDecayedDixonColes
from ..pricing.asian_handicap import (
    price_asian_handicap,
    price_totals,
    settle_asian_handicap,
    settle_totals,
)
from ..pricing.devig import devig_1x2, devig_shin
from ..pricing.kelly import (
    analyze_market_anomalies,
    expected_value_1x2,
    fractional_kelly_binary,
    fractional_kelly_breakdown,
)
from ..pricing.score_matrix import ScoreMatrix

logger = logging.getLogger(__name__)


@dataclass
class BetRecord:
    """单笔模拟价值投注记录（初盘入场，终盘校验 CLV，赛后精确结算）。"""

    match_id: str
    season: str
    kickoff_time: str
    home_team: str
    away_team: str
    market: str  # '1x2' | 'ah' | 'ou25'
    selection: str  # 'H'/'D'/'A' | 'AH_HOME'/'AH_AWAY' | 'OVER'/'UNDER'
    line: float | None
    model_eff_prob: float
    fair_odds: float
    bet_open_odds: float
    close_raw_odds: float | None
    close_fair_prob: float | None
    ev: float
    kelly_fraction: float
    clv_vs_close_fair: float | None
    clv_raw_odds_pct: float | None
    beat_closing_line: bool | None
    unit_pnl: float
    settle_status: str
    anomaly_rating: str


def _invert_closing_lambdas(
    close_1x2_fair: tuple[float, float, float],
    close_ou25_fair: tuple[float, float] | None,
    rho: float,
) -> tuple[float, float]:
    """当亚盘初终盘变盘（AHCh != AHh）时，由 Pinnacle 终盘去水 1X2 (+ OU2.5) 反解终盘隐含 (lambda_h, lambda_a)，
    从而对初盘所买的固定 `AHh` 线给出无偏的 Pinnacle 终盘公平概率用于计算 CLV。"""
    target_h, target_d, target_a = close_1x2_fair

    def residuals(x: np.ndarray) -> list[float]:
        sm = ScoreMatrix.from_dixon_coles(float(x[0]), float(x[1]), rho=rho, max_goals=9)
        ph, pd, pa = sm.probs_1x2()
        res = [ph - target_h, pd - target_d, pa - target_a]
        if close_ou25_fair is not None:
            o_bk, _ = price_totals(sm, 2.5)
            res.append((o_bk.effective_prob - close_ou25_fair[0]) * 0.8)
        return res

    sol = least_squares(residuals, x0=[1.45, 1.15], bounds=([0.15, 0.15], [5.5, 5.5]), xtol=1e-5, ftol=1e-5)
    return float(sol.x[0]), float(sol.x[1])


def summarize_bet_subset(
    bets: list[BetRecord],
    initial_bankroll: float = 100.0,
) -> dict[str, Any]:
    """汇总任意注单子集的 ROI、夏普比率、最大回撤与 CLV 指标，并返回权益曲线序列。"""
    n = len(bets)
    if n == 0:
        return {
            "n_bets": 0,
            "win_rate": 0.0,
            "flat_profit_units": 0.0,
            "flat_roi": 0.0,
            "sharpe_per_bet": 0.0,
            "sharpe_annualized": 0.0,
            "flat_max_drawdown_units": 0.0,
            "kelly_final_bankroll": initial_bankroll,
            "kelly_return_pct": 0.0,
            "kelly_max_drawdown_pct": 0.0,
            "avg_ev": 0.0,
            "avg_clv_fair": None,
            "avg_clv_raw": None,
            "beat_closing_rate": None,
            "flat_equity_curve": [0.0],
            "kelly_equity_curve": [initial_bankroll],
        }

    pnls = np.array([b.unit_pnl for b in bets], dtype=float)
    non_push = [b for b in bets if b.settle_status != "PUSH"]
    wins = sum(1.0 if b.settle_status == "WIN" else (0.5 if b.settle_status == "HALF_WIN" else 0.0) for b in non_push)
    win_rate = wins / max(1, len(non_push))

    flat_cum = np.concatenate([[0.0], np.cumsum(pnls)])
    flat_peaks = np.maximum.accumulate(flat_cum)
    flat_max_dd = float(np.max(flat_peaks - flat_cum))

    mean_pnl = float(np.mean(pnls))
    std_pnl = float(np.std(pnls, ddof=1)) if n > 1 else 0.0
    sharpe_bet = (mean_pnl / std_pnl) if std_pnl > 1e-9 else 0.0
    # 按每赛季约 250 笔注单折算年化夏普参考值
    sharpe_ann = sharpe_bet * float(np.sqrt(min(n, 250)))

    # 模拟 0.25x Kelly 复利资金曲线
    bankroll = float(initial_bankroll)
    kelly_curve = [bankroll]
    for b in bets:
        stake = bankroll * b.kelly_fraction
        # b.unit_pnl 是 1 单位本金对应的净盈亏倍数
        bankroll = max(1.0, bankroll + stake * b.unit_pnl)
        kelly_curve.append(bankroll)

    kc_arr = np.asarray(kelly_curve, dtype=float)
    kc_peaks = np.maximum.accumulate(kc_arr)
    kelly_dd_pct = float(np.max((kc_peaks - kc_arr) / np.maximum(kc_peaks, 1e-9)))

    clv_fairs = [b.clv_vs_close_fair for b in bets if b.clv_vs_close_fair is not None]
    clv_raws = [b.clv_raw_odds_pct for b in bets if b.clv_raw_odds_pct is not None]
    beats = [1.0 if b.beat_closing_line else 0.0 for b in bets if b.beat_closing_line is not None]

    return {
        "n_bets": n,
        "win_rate": round(float(win_rate), 4),
        "flat_profit_units": round(float(pnls.sum()), 3),
        "flat_roi": round(float(pnls.sum() / n), 4),
        "sharpe_per_bet": round(sharpe_bet, 4),
        "sharpe_annualized": round(sharpe_ann, 3),
        "flat_max_drawdown_units": round(flat_max_dd, 3),
        "kelly_final_bankroll": round(bankroll, 2),
        "kelly_return_pct": round((bankroll / initial_bankroll) - 1.0, 4),
        "kelly_max_drawdown_pct": round(kelly_dd_pct, 4),
        "avg_ev": round(float(np.mean([b.ev for b in bets])), 4),
        "avg_clv_fair": round(float(np.mean(clv_fairs)), 4) if clv_fairs else None,
        "avg_clv_raw": round(float(np.mean(clv_raws)), 4) if clv_raws else None,
        "beat_closing_rate": round(float(np.mean(beats)), 4) if beats else None,
        "flat_equity_curve": [round(float(x), 3) for x in flat_cum],
        "kelly_equity_curve": [round(float(x), 3) for x in kelly_curve],
    }


def run_phase2_walk_forward(
    store: FairOddsStore,
    league: str = "E0",
    warmup_seasons: int = 1,
    refit_days: int = 14,
    xi: float = 0.0045,
    kelly_fraction: float = 0.25,
    max_odds_cap: float = 6.50,
    ev_thresholds: tuple[float, ...] = (0.01, 0.03, 0.05),
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """执行全盘口（1X2 + 亚盘 AH + 大小球 OU2.5）Walk-Forward 回测并统计不同 EV 阈值表现与 CLV。"""
    all_matches = store.list_all(league=league)
    seasons_sorted = sorted({m.season for m in all_matches})
    warmup_set = set(seasons_sorted[:warmup_seasons])
    test_matches = [m for m in all_matches if m.season not in warmup_set]

    model = TimeDecayedDixonColes(xi=xi)
    last_fit_time: datetime | None = None

    # 收集所有 EV > 0.5% 的候选注单（同一场同一玩法只取最高正 EV 方向，防止同盘对冲）
    all_candidate_bets: list[BetRecord] = []
    anomaly_stats = {
        "total_matches": 0,
        "cross_tier_jumps": 0,
        "high_total_under_flags": 0,
        "reverse_steam_flags": 0,
    }

    for m in test_matches:
        if not m.is_finished or m.home_goals is None or m.away_goals is None:
            continue

        if last_fit_time is None or (m.kickoff_time - last_fit_time) >= timedelta(days=refit_days):
            hist = store.get_finished_before(m.kickoff_time, league=league)
            model.fit(hist, as_of_time=m.kickoff_time)
            last_fit_time = m.kickoff_time

        sm = model.predict_score_matrix(m.home_team, m.away_team)
        anomaly_stats["total_matches"] += 1

        open_1x2 = m.pinnacle_open_1x2()
        close_1x2 = m.pinnacle_close_1x2()
        close_1x2_fair = devig_1x2(*close_1x2, method="shin") if close_1x2 else None

        open_ou = m.market_open_odds.get("pinnacle_ou25")
        close_ou = m.market_close_odds.get("pinnacle_ou25")
        close_ou_fair: tuple[float, float] | None = None
        if isinstance(close_ou, dict) and close_ou.get("over") and close_ou.get("under"):
            p_ou = devig_shin((float(close_ou["over"]), float(close_ou["under"])))
            close_ou_fair = (float(p_ou[0]), float(p_ou[1]))

        open_ah = m.market_open_odds.get("pinnacle_ah")
        close_ah = m.market_close_odds.get("pinnacle_ah")
        open_ah_line = float(open_ah["line"]) if isinstance(open_ah, dict) and open_ah.get("line") is not None else None
        close_ah_line = float(close_ah["line"]) if isinstance(close_ah, dict) and close_ah.get("line") is not None else None

        # 1) 1X2 市场评估
        if open_1x2 is not None:
            mp_1x2 = sm.probs_1x2()
            fair_1x2 = sm.fair_odds_1x2()
            best_1x2: BetRecord | None = None
            for idx, sel in enumerate(("H", "D", "A")):
                o_open = open_1x2[idx]
                if o_open > max_odds_cap:
                    continue
                ev = expected_value_1x2(mp_1x2[idx], o_open)
                if ev <= 0.005:
                    continue
                kf = fractional_kelly_binary(mp_1x2[idx], o_open, fraction=kelly_fraction)
                anom = analyze_market_anomalies(
                    best_ev=ev,
                    recommended_market="1x2",
                    recommended_side=sel,
                    open_ah_line=open_ah_line,
                    close_ah_line=close_ah_line,
                    open_1x2=open_1x2,
                    close_1x2=close_1x2,
                )
                hit = m.result_1x2 == sel
                pnl = (o_open - 1.0) if hit else -1.0
                c_raw = close_1x2[idx] if close_1x2 else None
                c_fair = close_1x2_fair[idx] if close_1x2_fair else None
                clv_fair = (c_fair * o_open - 1.0) if c_fair else None
                clv_raw = (o_open / c_raw - 1.0) if c_raw else None
                beat_cl = (o_open > c_raw) if c_raw else None

                cand = BetRecord(
                    match_id=m.match_id,
                    season=m.season,
                    kickoff_time=m.kickoff_time.isoformat(),
                    home_team=m.home_team,
                    away_team=m.away_team,
                    market="1x2",
                    selection=sel,
                    line=None,
                    model_eff_prob=round(mp_1x2[idx], 5),
                    fair_odds=round(fair_1x2[idx], 4),
                    bet_open_odds=o_open,
                    close_raw_odds=c_raw,
                    close_fair_prob=round(c_fair, 5) if c_fair else None,
                    ev=round(ev, 5),
                    kelly_fraction=round(kf, 5),
                    clv_vs_close_fair=round(clv_fair, 5) if clv_fair is not None else None,
                    clv_raw_odds_pct=round(clv_raw, 5) if clv_raw is not None else None,
                    beat_closing_line=beat_cl,
                    unit_pnl=round(pnl, 4),
                    settle_status="WIN" if hit else "LOSS",
                    anomaly_rating=anom.rating,
                )
                if best_1x2 is None or cand.ev > best_1x2.ev:
                    best_1x2 = cand
            if best_1x2 is not None:
                all_candidate_bets.append(best_1x2)

        # 2) Asian Handicap 亚盘评估（含 -0.25 / -0.75 四分之一盘）
        if isinstance(open_ah, dict) and open_ah_line is not None:
            h_bk, a_bk = price_asian_handicap(sm, open_ah_line)
            # 计算终盘同线去水概率（若变盘则由终盘 Pinnacle 1X2+OU 反解终盘比分矩阵定价初盘线）
            ah_close_fairs: dict[str, tuple[float | None, float | None]] = {"home": (None, None), "away": (None, None)}
            if isinstance(close_ah, dict) and close_ah_line is not None:
                if abs(close_ah_line - open_ah_line) < 1e-6:
                    ch_o, ca_o = float(close_ah["home"]), float(close_ah["away"])
                    p_ah_c = devig_shin((ch_o, ca_o))
                    ah_close_fairs["home"] = (ch_o, float(p_ah_c[0]))
                    ah_close_fairs["away"] = (ca_o, float(p_ah_c[1]))
                elif close_1x2_fair is not None:
                    lh_c, la_c = _invert_closing_lambdas(close_1x2_fair, close_ou_fair, model.rho_)
                    sm_c = ScoreMatrix.from_dixon_coles(lh_c, la_c, rho=model.rho_, max_goals=9)
                    hc_bk, ac_bk = price_asian_handicap(sm_c, open_ah_line)
                    ah_close_fairs["home"] = (None, hc_bk.effective_prob)
                    ah_close_fairs["away"] = (None, ac_bk.effective_prob)

            best_ah: BetRecord | None = None
            for side_key, bk, sel_label in (("home", h_bk, "AH_HOME"), ("away", a_bk, "AH_AWAY")):
                o_open = float(open_ah[side_key])
                if o_open > max_odds_cap:
                    continue
                ev = bk.expected_value(o_open)
                if ev <= 0.005:
                    continue
                kf = fractional_kelly_breakdown(bk, o_open, fraction=kelly_fraction)
                anom = analyze_market_anomalies(
                    best_ev=ev,
                    recommended_market="ah",
                    recommended_side=side_key,
                    open_ah_line=open_ah_line,
                    close_ah_line=close_ah_line,
                )
                pnl, st_label = settle_asian_handicap(
                    m.home_goals, m.away_goals, open_ah_line, side_key, o_open, stake=1.0
                )
                c_raw, c_fair = ah_close_fairs[side_key]
                clv_fair = (c_fair * o_open - 1.0) if c_fair is not None else None
                clv_raw = (o_open / c_raw - 1.0) if c_raw is not None else None
                beat_cl = (o_open > c_raw) if c_raw is not None else ((c_fair * o_open > 1.0) if c_fair is not None else None)

                cand = BetRecord(
                    match_id=m.match_id,
                    season=m.season,
                    kickoff_time=m.kickoff_time.isoformat(),
                    home_team=m.home_team,
                    away_team=m.away_team,
                    market="ah",
                    selection=sel_label,
                    line=open_ah_line if side_key == "home" else -open_ah_line,
                    model_eff_prob=round(bk.effective_prob, 5),
                    fair_odds=round(bk.fair_odds, 4),
                    bet_open_odds=o_open,
                    close_raw_odds=c_raw,
                    close_fair_prob=round(c_fair, 5) if c_fair is not None else None,
                    ev=round(ev, 5),
                    kelly_fraction=round(kf, 5),
                    clv_vs_close_fair=round(clv_fair, 5) if clv_fair is not None else None,
                    clv_raw_odds_pct=round(clv_raw, 5) if clv_raw is not None else None,
                    beat_closing_line=beat_cl,
                    unit_pnl=round(pnl, 4),
                    settle_status=st_label,
                    anomaly_rating=anom.rating,
                )
                if best_ah is None or cand.ev > best_ah.ev:
                    best_ah = cand
            if best_ah is not None:
                all_candidate_bets.append(best_ah)

        # 3) Over/Under 2.5 大小球评估
        if isinstance(open_ou, dict) and open_ou.get("over") and open_ou.get("under"):
            o_bk, u_bk = price_totals(sm, 2.5)
            best_ou: BetRecord | None = None
            for idx_ou, (side_key, bk, sel_label) in enumerate((("over", o_bk, "OVER_2.5"), ("under", u_bk, "UNDER_2.5"))):
                o_open = float(open_ou[side_key])
                if o_open > max_odds_cap:
                    continue
                ev = bk.expected_value(o_open)
                if ev <= 0.005:
                    continue
                kf = fractional_kelly_breakdown(bk, o_open, fraction=kelly_fraction)
                anom = analyze_market_anomalies(
                    best_ev=ev,
                    recommended_market="ou",
                    recommended_side=side_key,
                    total_line=2.5,
                )
                pnl, st_label = settle_totals(m.home_goals, m.away_goals, 2.5, side_key, o_open, stake=1.0)
                c_raw = float(close_ou[side_key]) if isinstance(close_ou, dict) and close_ou.get(side_key) else None
                c_fair = close_ou_fair[idx_ou] if close_ou_fair else None
                clv_fair = (c_fair * o_open - 1.0) if c_fair is not None else None
                clv_raw = (o_open / c_raw - 1.0) if c_raw is not None else None
                beat_cl = (o_open > c_raw) if c_raw is not None else None

                cand = BetRecord(
                    match_id=m.match_id,
                    season=m.season,
                    kickoff_time=m.kickoff_time.isoformat(),
                    home_team=m.home_team,
                    away_team=m.away_team,
                    market="ou25",
                    selection=sel_label,
                    line=2.5,
                    model_eff_prob=round(bk.effective_prob, 5),
                    fair_odds=round(bk.fair_odds, 4),
                    bet_open_odds=o_open,
                    close_raw_odds=c_raw,
                    close_fair_prob=round(c_fair, 5) if c_fair is not None else None,
                    ev=round(ev, 5),
                    kelly_fraction=round(kf, 5),
                    clv_vs_close_fair=round(clv_fair, 5) if clv_fair is not None else None,
                    clv_raw_odds_pct=round(clv_raw, 5) if clv_raw is not None else None,
                    beat_closing_line=beat_cl,
                    unit_pnl=round(pnl, 4),
                    settle_status=st_label,
                    anomaly_rating=anom.rating,
                )
                if best_ou is None or cand.ev > best_ou.ev:
                    best_ou = cand
            if best_ou is not None:
                all_candidate_bets.append(best_ou)

        # 全场次盘口异动扫描统计
        if open_ah_line is not None and close_ah_line is not None:
            if abs(round((close_ah_line - open_ah_line) / 0.25)) >= 2:
                anomaly_stats["cross_tier_jumps"] += 1

    # 按时间排序所有候选注单
    all_candidate_bets.sort(key=lambda b: (b.kickoff_time, b.match_id, b.market))

    by_ev_threshold: dict[str, Any] = {}
    curves_for_plot: dict[str, list[float]] = {}
    kelly_curves_for_plot: dict[str, list[float]] = {}

    for thr in ev_thresholds:
        label = f"EV>{thr*100:.0f}%"
        sub = [b for b in all_candidate_bets if b.ev >= thr]
        summary = summarize_bet_subset(sub)
        curves_for_plot[label] = summary.pop("flat_equity_curve")
        kelly_curves_for_plot[label] = summary.pop("kelly_equity_curve")
        by_ev_threshold[label] = summary

    by_market_ev3: dict[str, Any] = {}
    market_curves_ev3: dict[str, list[float]] = {}
    for mkt in ("1x2", "ah", "ou25"):
        sub = [b for b in all_candidate_bets if b.market == mkt and b.ev >= 0.03]
        summary = summarize_bet_subset(sub)
        market_curves_ev3[mkt] = summary.pop("flat_equity_curve")
        summary.pop("kelly_equity_curve")
        by_market_ev3[mkt] = summary

    report = {
        "evaluated_seasons": [s for s in seasons_sorted if s not in warmup_set],
        "xi": xi,
        "kelly_fraction": kelly_fraction,
        "max_odds_cap": max_odds_cap,
        "anomaly_scan": anomaly_stats,
        "by_ev_threshold": by_ev_threshold,
        "by_market_at_ev_3pct": by_market_ev3,
    }

    if output_dir is not None:
        _export_phase2_artifacts(
            Path(output_dir),
            report,
            [b for b in all_candidate_bets if b.ev >= 0.03],
            curves_for_plot,
            kelly_curves_for_plot,
            market_curves_ev3,
        )

    return report


def _export_phase2_artifacts(
    out_dir: Path,
    report: dict[str, Any],
    bets_ev3: list[BetRecord],
    curves_flat: dict[str, list[float]],
    curves_kelly: dict[str, list[float]],
    market_curves: dict[str, list[float]],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "phase2_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if bets_ev3:
        csv_path = out_dir / "phase2_bets_ev3.csv"
        rows = [b.__dict__ for b in bets_ev3]
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, axes = plt.subplots(2, 2, figsize=(13, 9), dpi=140)

        # 图 1：不同 EV 阈值的平注（Flat 1u）累计收益曲线
        ax0 = axes[0, 0]
        for label, curve in curves_flat.items():
            ax0.plot(curve, lw=1.6, label=f"{label} (n={len(curve)-1})")
        ax0.axhline(0.0, color="black", ls="--", lw=1.0)
        ax0.set_title("Flat-Stake Cumulative Profit (Units) by EV Threshold")
        ax0.set_xlabel("Bet Number (Chronological)")
        ax0.set_ylabel("Cumulative Units")
        ax0.legend()
        ax0.grid(alpha=0.25)

        # 图 2：EV > 3% 下分盘口（1X2 / AH 四分之一盘 / OU 2.5）资金曲线
        ax1 = axes[0, 1]
        for mkt, curve in market_curves.items():
            ax1.plot(curve, lw=1.6, label=f"{mkt.upper()} (n={len(curve)-1})")
        ax1.axhline(0.0, color="black", ls="--", lw=1.0)
        ax1.set_title("Flat-Stake Profit by Market (EV >= 3%)")
        ax1.set_xlabel("Bet Number")
        ax1.set_ylabel("Cumulative Units")
        ax1.legend()
        ax1.grid(alpha=0.25)

        # 图 3：0.25x 分数凯利资金复利曲线（初始资金 100）
        ax2 = axes[1, 0]
        for label, curve in curves_kelly.items():
            ax2.plot(curve, lw=1.6, label=label)
        ax2.axhline(100.0, color="black", ls="--", lw=1.0)
        ax2.set_title("0.25x Fractional Kelly Bankroll Trajectory (Start = 100)")
        ax2.set_xlabel("Bet Number")
        ax2.set_ylabel("Bankroll")
        ax2.legend()
        ax2.grid(alpha=0.25)

        # 图 4：EV >= 3% 注单的 CLV 分布直方图（相对 Pinnacle 终盘原始赔率）
        ax3 = axes[1, 1]
        clv_vals = [b.clv_raw_odds_pct * 100.0 for b in bets_ev3 if b.clv_raw_odds_pct is not None]
        if clv_vals:
            ax3.hist(clv_vals, bins=32, color="#2ca02c", alpha=0.75, edgecolor="white")
            ax3.axvline(0.0, color="black", ls="--", lw=1.2, label="Zero CLV")
            ax3.axvline(float(np.mean(clv_vals)), color="#d62728", lw=1.8, label=f"Mean CLV={np.mean(clv_vals):+.2f}%")
            ax3.legend()
        ax3.set_title("Closing Line Value (CLV %) Distribution at EV >= 3%")
        ax3.set_xlabel("CLV vs Pinnacle Closing Odds (%)")
        ax3.set_ylabel("Frequency")
        ax3.grid(alpha=0.25)

        fig.tight_layout()
        fig.savefig(out_dir / "phase2_backtest_curves.png")
        plt.close(fig)
    except Exception as exc:
        logger.warning("生成 Phase 2 图表失败: %s", exc)

    # 生成 Markdown 报告
    md = [
        "# Phase 2 衍生定价与实战模拟回测报告（1X2 + 亚盘四分之一盘 + 大小球）",
        "",
        "## 1. 回测设定与异动扫描概览",
        f"- 评估赛季：`{', '.join(report['evaluated_seasons'])}`（共 **{report['anomaly_scan']['total_matches']}** 场英超完场）",
        f"- 定价引擎：Time-Decayed Dixon-Coles（`xi={report['xi']}`） -> $10 \\times 10$ 比分矩阵精确推导全盘口无水赔率",
        f"- 资金管理：平注 `1 Unit` 对照 **`{report['kelly_fraction']}x` 四分之一凯利**（单注上限 5%，最高赔率过滤 `{report['max_odds_cap']}`）",
        f"- 亚盘初终盘跨档暴变（变动 $\\ge 2$ 档即 $\\ge 0.50$ 球）检出场次：**{report['anomaly_scan']['cross_tier_jumps']}** 场",
        "",
        "## 2. 不同 EV 阈值下的模拟实战表现与 CLV 统计（全盘口合并）",
        "",
        "| EV 门槛 | 总注数 | 去走水胜率 | 平注净利(U) | 平注 ROI | 年化夏普 | 平注最大回撤(U) | 0.25x凯利期末资金(初100) | 凯利最大回撤 | 原始赔率均值 CLV | 击败终盘率 (Beat Close) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for k, d in report["by_ev_threshold"].items():
        clv_r = f"{d['avg_clv_raw']*100:+.2f}%" if d["avg_clv_raw"] is not None else "N/A"
        beat_r = f"{d['beat_closing_rate']*100:.1f}%" if d["beat_closing_rate"] is not None else "N/A"
        md.append(
            f"| **{k}** | {d['n_bets']} | `{d['win_rate']*100:.2f}%` | `{d['flat_profit_units']:+.2f}` | "
            f"`{d['flat_roi']*100:+.2f}%` | `{d['sharpe_annualized']:.2f}` | `{d['flat_max_drawdown_units']:.2f}` | "
            f"`{d['kelly_final_bankroll']:.2f}` (`{d['kelly_return_pct']*100:+.1f}%`) | `{d['kelly_max_drawdown_pct']*100:.1f}%` | "
            f"`{clv_r}` | `{beat_r}` |"
        )

    md += [
        "",
        "## 3. 分盘口拆解表现（`EV >= 3%` 口径）",
        "",
        "| 玩法盘口 | 注数 | 去走水胜率 | 平注净利(U) | 平注 ROI | 年化夏普 | 最大回撤(U) | 原始赔率均值 CLV | 击败终盘率 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for mkt, d in report["by_market_at_ev_3pct"].items():
        clv_r = f"{d['avg_clv_raw']*100:+.2f}%" if d["avg_clv_raw"] is not None else "N/A"
        beat_r = f"{d['beat_closing_rate']*100:.1f}%" if d["beat_closing_rate"] is not None else "N/A"
        md.append(
            f"| **{mkt.upper()}** | {d['n_bets']} | `{d['win_rate']*100:.2f}%` | `{d['flat_profit_units']:+.2f}` | "
            f"`{d['flat_roi']*100:+.2f}%` | `{d['sharpe_annualized']:.2f}` | `{d['flat_max_drawdown_units']:.2f}` | "
            f"`{clv_r}` | `{beat_r}` |"
        )

    (out_dir / "phase2_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
