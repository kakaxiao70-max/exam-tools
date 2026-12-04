"""半全场（Half-Time / Full-Time, HT/FT 9 宫格）双阶段泊松-Dixon-Coles 精算定价模块。

核心算法原理：
1. 从本地 17,000+ 场带真实半场比分 (`ht_home_goals`, `ht_away_goals`) 的历史库中，
   采用经验贝叶斯收缩（Empirical Bayes Shrinkage）提取每支球队专属的『上下半场进球/丢球节奏画像』
   （如：抢开局型 `r_HT > 0.48` vs 下半场惹不起/慢热绝杀型 `r_HT < 0.40`，全局基准 `r_0 ≈ 0.44`）；
2. 将全场期望进球 `(λ_H, λ_A)` 拆解为上半场 `(λ_H1, λ_A1)` 与下半场 `(λ_H2, λ_A2)`，
   引入半场比分状态反馈（领先方下半场略微回收 `-4%`，一球落后方反扑 `+6%`）卷积生成联合分布；
3. 对 3x3 半全场矩阵做列边缘校准（Column Marginal Projection），确保：
   - `P(胜胜)+P(平胜)+P(负胜) == P_final(全场主胜)`
   - `P(胜平)+P(平平)+P(负平) == P_final(全场平局)`
   - `P(胜负)+P(平负)+P(负负) == P_final(全场客胜)`
   九宫格总概率严格等于 `1.000000`，与全场精算欧赔 100% 自洽！
4. 支持直连中国体彩实时 `hafu`（半全场池 `hh..aa`）做 Power 去水与正 EV 价值扫描。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import numpy as np

from ..data.schema import MatchRecord
from .devig import devig_power
from .score_matrix import ScoreMatrix

HAFU_ORDER: list[tuple[str, str, str]] = [
    ("hh", "胜胜 (1/1)", "主队上半场领先，全场顺势拿下"),
    ("dh", "平胜 (X/1)", "上半场僵持闷平，主队下半场发力绝杀"),
    ("ah", "负胜 (2/1)", "主队半场落后，下半场超级大逆转翻盘"),
    ("hd", "胜平 (1/X)", "主队半场领先，下半场保守被客队追平"),
    ("dd", "平平 (X/X)", "上下半场全程胶着闷战握手言和"),
    ("ad", "负平 (2/X)", "客队半场偷袭领先，主队下半场顽强扳平"),
    ("ha", "胜负 (1/2)", "主队半场领先，下半场体能崩盘遭客队逆转"),
    ("da", "平负 (X/2)", "主队死守撑过半场，下半场被客队破局带走"),
    ("aa", "负负 (2/2)", "客队早早反客为主破门并一路赢到底"),
]


@dataclass
class TeamHalfTempoProfile:
    """球队上下半场进球与失球节奏画像（经贝叶斯平滑防小样本噪声）。"""

    team: str
    matches_with_ht: int
    ht_scored_share: float  # 上半场进球占全场进球比例 (均值 ~0.44)
    ht_conceded_share: float  # 上半场失球占全场失球比例 (均值 ~0.44)
    tempo_tag: str  # '抢开局快热型' | '下半场后劲型' | '上下半场均衡'


@dataclass
class HTFTAnalysis:
    """单场半全场（HT/FT）九宫格完整精算输出。"""

    lambda_ht_home: float
    lambda_ht_away: float
    home_ht_share: float
    away_ht_share: float
    home_tempo_tag: str
    away_tempo_tag: str
    ht_probs_1x2: tuple[float, float, float]
    ht_fair_odds_1x2: tuple[float, float, float]
    ht_0_0_prob: float
    probs_9way: dict[str, float]  # keys: 'hh', 'hd', 'ha', 'dh', 'dd', 'da', 'ah', 'ad', 'aa'
    rows: list[dict[str, Any]]
    matrix_3x3_df_rows: list[dict[str, str]]
    best_value_pick: dict[str, Any] | None


def _classify_tempo(ht_share: float, n_matches: int) -> str:
    if n_matches < 6:
        return "样本少·按均值(44%)"
    if ht_share >= 0.475:
        return f"抢开局快热型 (半场进{ht_share*100:.0f}%)"
    if ht_share <= 0.405:
        return f"慢热后劲型 (下半场进{(1.0-ht_share)*100:.0f}%)"
    return f"节奏均衡型 (半场进{ht_share*100:.0f}%)"


def build_league_ht_profiles(
    matches: list[MatchRecord],
    shrinkage_goals: float = 22.0,
) -> tuple[dict[str, TeamHalfTempoProfile], float]:
    """统计赛事库内所有拥有半场比分的比赛，构建各队贝叶斯平滑后的半场节奏档案。"""
    valid = [
        m
        for m in matches
        if m.is_finished and m.ht_home_goals is not None and m.ht_away_goals is not None
    ]
    if not valid:
        return {}, 0.44

    tot_ht = sum(int(m.ht_home_goals or 0) + int(m.ht_away_goals or 0) for m in valid)
    tot_ft = sum(int(m.home_goals or 0) + int(m.away_goals or 0) for m in valid)
    base_share = float(np.clip(tot_ht / max(tot_ft, 1), 0.40, 0.48))

    stats: dict[str, list[float]] = {}  # team -> [n_games, ht_gf, ft_gf, ht_ga, ft_ga]
    for m in valid:
        hg1, ag1 = int(m.ht_home_goals or 0), int(m.ht_away_goals or 0)
        hg, ag = int(m.home_goals or 0), int(m.away_goals or 0)
        # 过滤极少数脏数据（半场进球大于全场进球）
        if hg1 > hg or ag1 > ag:
            continue
        for t, gf1, gf, ga1, ga in ((m.home_team, hg1, hg, ag1, ag), (m.away_team, ag1, ag, hg1, hg)):
            acc = stats.setdefault(t, [0.0, 0.0, 0.0, 0.0, 0.0])
            acc[0] += 1.0
            acc[1] += gf1
            acc[2] += gf
            acc[3] += ga1
            acc[4] += ga

    profiles: dict[str, TeamHalfTempoProfile] = {}
    for team, (n_g, gf1, gf, ga1, ga) in stats.items():
        s_att = float(np.clip((gf1 + shrinkage_goals * base_share) / (gf + shrinkage_goals), 0.34, 0.56))
        s_def = float(np.clip((ga1 + shrinkage_goals * base_share) / (ga + shrinkage_goals), 0.34, 0.56))
        profiles[team] = TeamHalfTempoProfile(
            team=team,
            matches_with_ht=int(n_g),
            ht_scored_share=round(s_att, 4),
            ht_conceded_share=round(s_def, 4),
            tempo_tag=_classify_tempo(s_att, int(n_g)),
        )
    return profiles, round(base_share, 4)


def price_half_full_time(
    lambda_home: float,
    lambda_away: float,
    final_probs_1x2: tuple[float, float, float],
    rho_ft: float = -0.11,
    home_profile: TeamHalfTempoProfile | None = None,
    away_profile: TeamHalfTempoProfile | None = None,
    base_ht_share: float = 0.44,
    market_hafu_odds: dict[str, float] | None = None,
    low_sample_freeze: bool = False,
) -> HTFTAnalysis:
    """计算半全场 9 宫格无水概率、理论公平赔率及体彩实时 HAFU 价值对比。"""
    # 融合主队半场进攻习惯与客队半场失球习惯
    h_att_s = home_profile.ht_scored_share if home_profile else base_ht_share
    a_def_s = away_profile.ht_conceded_share if away_profile else base_ht_share
    r_h = float(np.clip(0.65 * h_att_s + 0.35 * a_def_s, 0.35, 0.55))

    a_att_s = away_profile.ht_scored_share if away_profile else base_ht_share
    h_def_s = home_profile.ht_conceded_share if home_profile else base_ht_share
    r_a = float(np.clip(0.65 * a_att_s + 0.35 * h_def_s, 0.35, 0.55))

    lam_h1 = max(0.05, lambda_home * r_h)
    lam_a1 = max(0.05, lambda_away * r_a)
    lam_h2_base = max(0.05, lambda_home * (1.0 - r_h))
    lam_a2_base = max(0.05, lambda_away * (1.0 - r_a))

    # 上半场普遍试探谨慎，低比分平局修正更为显著
    rho_1 = float(np.clip(min(rho_ft * 1.10, -0.09), -0.22, -0.04))
    rho_2 = float(np.clip(rho_ft * 0.75, -0.18, -0.02))

    max_half_g = 6
    sm_ht = ScoreMatrix.from_dixon_coles(lam_h1, lam_a1, rho=rho_1, max_goals=max_half_g)
    ht_1x2 = sm_ht.probs_1x2()
    ht_0_0 = float(sm_ht.matrix[0, 0])

    # 按半场比分差状态分 3 类缓存下半场矩阵，兼顾真实战术反扑效应与极速计算
    sm_2h_tied = ScoreMatrix.from_dixon_coles(lam_h2_base, lam_a2_base, rho=rho_2, max_goals=max_half_g).matrix
    sm_2h_h_lead = ScoreMatrix.from_dixon_coles(
        lam_h2_base * 0.95, lam_a2_base * 1.06, rho=rho_2 * 0.7, max_goals=max_half_g
    ).matrix
    sm_2h_a_lead = ScoreMatrix.from_dixon_coles(
        lam_h2_base * 1.06, lam_a2_base * 0.95, rho=rho_2 * 0.7, max_goals=max_half_g
    ).matrix

    # 3x3 原始累积矩阵: 行 = HT (0:H, 1:D, 2:A), 列 = FT (0:H, 1:D, 2:A)
    raw_3x3 = np.zeros((3, 3), dtype=float)
    dim = max_half_g + 1
    ig2, jg2 = np.meshgrid(np.arange(dim), np.arange(dim), indexing="ij")
    diff2 = ig2 - jg2

    for h1 in range(dim):
        for a1 in range(dim):
            p_ht_cell = float(sm_ht.matrix[h1, a1])
            if p_ht_cell <= 1e-12:
                continue
            d1 = h1 - a1
            if d1 > 0:
                ht_idx = 0
                m2 = sm_2h_h_lead
            elif d1 == 0:
                ht_idx = 1
                m2 = sm_2h_tied
            else:
                ht_idx = 2
                m2 = sm_2h_a_lead

            tot_diff = d1 + diff2
            raw_3x3[ht_idx, 0] += p_ht_cell * float(m2[tot_diff > 0].sum())
            raw_3x3[ht_idx, 1] += p_ht_cell * float(m2[tot_diff == 0].sum())
            raw_3x3[ht_idx, 2] += p_ht_cell * float(m2[tot_diff < 0].sum())

    # 列边缘严格对齐全场校准概率 final_probs_1x2（确保与全场 1X2 零矛盾！）
    target_ft = np.asarray(final_probs_1x2, dtype=float)
    target_ft = np.clip(target_ft, 1e-6, 1.0)
    target_ft /= target_ft.sum()

    col_sums = np.maximum(raw_3x3.sum(axis=0), 1e-12)
    cal_3x3 = raw_3x3 * (target_ft / col_sums)[None, :]
    cal_3x3 = np.clip(cal_3x3, 1e-6, 1.0)
    cal_3x3 /= cal_3x3.sum()

    # 重新汇总校准后的半场 1X2 边缘概率
    cal_ht_row = cal_3x3.sum(axis=1)
    ht_probs_cal = (float(cal_ht_row[0]), float(cal_ht_row[1]), float(cal_ht_row[2]))
    ht_fair_cal = (
        round(1.0 / max(ht_probs_cal[0], 1e-6), 2),
        round(1.0 / max(ht_probs_cal[1], 1e-6), 2),
        round(1.0 / max(ht_probs_cal[2], 1e-6), 2),
    )

    code_map_idx = {
        "hh": (0, 0), "hd": (0, 1), "ha": (0, 2),
        "dh": (1, 0), "dd": (1, 1), "da": (1, 2),
        "ah": (2, 0), "ad": (2, 1), "aa": (2, 2),
    }
    probs_9way = {k: float(cal_3x3[r_i, c_i]) for k, (r_i, c_i) in code_map_idx.items()}

    # 若有体彩实时 9 项 HAFU 赔率，做 9 项 Power 去水
    mkt_devig_map: dict[str, float] = {}
    has_full_mkt = bool(market_hafu_odds and all(market_hafu_odds.get(k, 0.0) > 1.0 for k, _, _ in HAFU_ORDER))
    if has_full_mkt and market_hafu_odds:
        odds_vec = [float(market_hafu_odds[k]) for k, _, _ in HAFU_ORDER]
        devig_vec = devig_power(odds_vec)
        for (k, _, _), dp in zip(HAFU_ORDER, devig_vec):
            mkt_devig_map[k] = float(dp)

    rows: list[dict[str, Any]] = []
    for code, label, story in HAFU_ORDER:
        mp = probs_9way[code]
        fair_o = round(1.0 / max(mp, 1e-6), 2)
        mo = float(market_hafu_odds[code]) if (market_hafu_odds and market_hafu_odds.get(code, 0) > 1.0) else None
        ev = (mp * mo - 1.0) if mo is not None else None
        rows.append(
            {
                "代码": code.upper(),
                "半全场选项": label,
                "剧本解读": story,
                "模型概率": round(mp, 4),
                "无水公平赔率": fair_o,
                "体彩半全场赔率": round(mo, 2) if mo is not None else None,
                "庄家去水概率": round(mkt_devig_map[code], 4) if code in mkt_devig_map else None,
                "预期收益率 EV": round(ev, 4) if ev is not None else None,
            }
        )

    rows_sorted = sorted(rows, key=lambda r: r["模型概率"], reverse=True)

    # 生成直观的 3x3 九宫格展示表
    ht_names = [("半场主胜 (1)", "h"), ("半场平局 (X)", "d"), ("半场客胜 (2)", "a")]
    mat_3x3_rows: list[dict[str, str]] = []
    for ht_label, h_ch in ht_names:
        row_cells: dict[str, str] = {"半场 \\ 全场": ht_label}
        for ft_col_name, f_ch in (("全场主胜 (1)", "h"), ("全场平局 (X)", "d"), ("全场客胜 (2)", "a")):
            ck = f"{h_ch}{f_ch}"
            p_v = probs_9way[ck]
            fo_v = 1.0 / max(p_v, 1e-6)
            mo_v = market_hafu_odds.get(ck) if market_hafu_odds else None
            mkt_tail = f" | 实盘 {mo_v:.2f}" if mo_v else ""
            row_cells[ft_col_name] = f"{p_v*100:.1f}% (底价 {fo_v:.2f}{mkt_tail})"
        mat_3x3_rows.append(row_cells)

    # 筛选最值得关注的半全场正 EV 机会（要求模型发生概率 >= 6% 过滤纯彩票型 1% 极端逆转噪声）
    valid_value = [
        r
        for r in rows_sorted
        if r["预期收益率 EV"] is not None
        and r["预期收益率 EV"] > 0.02
        and r["模型概率"] >= 0.06
        and not low_sample_freeze
    ]
    best_val = max(valid_value, key=lambda r: r["预期收益率 EV"]) if valid_value else None

    return HTFTAnalysis(
        lambda_ht_home=round(lam_h1, 3),
        lambda_ht_away=round(lam_a1, 3),
        home_ht_share=round(r_h, 3),
        away_ht_share=round(r_a, 3),
        home_tempo_tag=home_profile.tempo_tag if home_profile else _classify_tempo(r_h, 0),
        away_tempo_tag=away_profile.tempo_tag if away_profile else _classify_tempo(r_a, 0),
        ht_probs_1x2=ht_probs_cal,
        ht_fair_odds_1x2=ht_fair_cal,
        ht_0_0_prob=round(ht_0_0, 4),
        probs_9way=probs_9way,
        rows=rows_sorted,
        matrix_3x3_df_rows=mat_3x3_rows,
        best_value_pick=best_val,
    )
