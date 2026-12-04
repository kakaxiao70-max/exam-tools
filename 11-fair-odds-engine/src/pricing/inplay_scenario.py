"""10,000 次非齐次马尔可夫『数据剧本聚类』与滚球（In-Play）实时重定价引擎。

解决的核心痛点：
1. 告别抖音『单跑 1 遍随机动画冒充神剧本』的伪科学：
   基于两队真实历史半场/全场进球习性、领先守胜率与期望进球 `(λ_H, λ_A)`，在后台向量化运行 **10,000 次 6 时段（每15分钟）状态反馈推演**，
   将一万条随机轨迹自动聚类归纳为 4~5 类高置信度『典型数据剧本簇』（附发生概率、中场条件触发概率与历史同模镜像战统计）；
2. 滚球（In-Play）实时重定价器：
   输入当前比赛分钟 `(1'~89')`、当前实时比分、红牌人数与场面压制力，按剩余有效时间积分 + 红牌冲击系数 + 比分紧迫度修正，
   精确计算剩余时间比分矩阵 `P_rem(Δh, Δa)`，同步输出：
   - 滚球全场独赢 1X2 无水赔率（含已进球）；
   - 下一球归属概率 & 维持当前比分终场（绝杀 vs 死水）概率；
   - 皇冠/平博标准滚球亚盘（从当前时刻 `0:0` 清零起算剩余时间净胜球）；
   - 滚球大小球梯队（含当前已进球的全场总进球线）及实时滚球 `+EV` 凯利注额。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
import numpy as np

from ..data.schema import MatchRecord
from .asian_handicap import OutcomeBreakdown, price_asian_handicap, price_totals
from .devig import devig_1x2, devig_power, devig_shin
from .htft import TeamHalfTempoProfile
from .kelly import expected_value_1x2, fractional_kelly_binary, fractional_kelly_breakdown
from .score_matrix import ScoreMatrix

PERIOD_LABELS = ["0-15'", "16-30'", "31-45+'", "46-60'", "61-75'", "76-90+'"]
# 半场内部三段自然递增权重（含 45+' 与 90+' 伤停补时进球高峰，FIFA/Opta 实证均值）
_WITHIN_1H_WEIGHTS = np.array([0.27, 0.33, 0.40], dtype=float)
_WITHIN_2H_WEIGHTS = np.array([0.26, 0.31, 0.43], dtype=float)


@dataclass
class DataScriptCluster:
    """从 10,000 次时序推演中聚类提炼出的单类典型数据剧本。"""

    rank: int
    title: str
    probability: float
    fair_odds: float
    typical_ht: str
    typical_ft: str
    narrative: str
    prematch_action: str
    inplay_trigger: str


@dataclass
class ScenarioSimulationReport:
    """赛前 10,000 次 6 时段动态推演与历史同模镜像战完整报告。"""

    home_team: str
    away_team: str
    period_labels: list[str]
    home_period_lambdas: list[float]
    away_period_lambdas: list[float]
    period_any_goal_probs: list[float]
    scripts: list[DataScriptCluster]
    conditional_triggers: list[dict[str, str]]
    historical_twins_summary: dict[str, Any]
    historical_twins_rows: list[dict[str, Any]]


@dataclass
class InPlayPricingOutput:
    """滚球（In-Play）实时状态重定价完整输出。"""

    minute: int
    cur_home_goals: int
    cur_away_goals: int
    red_home: int
    red_away: int
    rem_lambda_home: float
    rem_lambda_away: float
    final_probs_1x2: tuple[float, float, float]
    final_fair_odds_1x2: tuple[float, float, float]
    next_goal_probs: dict[str, float]  # {'home': p, 'away': p, 'none': p}
    late_goal_after_75_prob: float
    rem_score_matrix: ScoreMatrix
    top5_final_scores: list[dict[str, Any]]
    inplay_ah_ladder: list[dict[str, Any]]  # 剩余时间 0:0 起算（皇冠/平博滚球让球标准）
    inplay_ou_ladder: list[dict[str, Any]]  # 全场总进球结算（当前已进球 + 剩余进球）
    opportunities: list[dict[str, Any]]
    best_opportunity: dict[str, Any] | None


def compute_period_lambdas(
    lambda_home: float,
    lambda_away: float,
    home_ht_share: float = 0.44,
    away_ht_share: float = 0.44,
) -> tuple[np.ndarray, np.ndarray]:
    """将主客队全场期望进球拆解为 6 个 15 分钟时段期望进球向量。"""
    rh = float(np.clip(home_ht_share, 0.34, 0.56))
    ra = float(np.clip(away_ht_share, 0.34, 0.56))
    h_vec = np.concatenate([lambda_home * rh * _WITHIN_1H_WEIGHTS, lambda_home * (1.0 - rh) * _WITHIN_2H_WEIGHTS])
    a_vec = np.concatenate([lambda_away * ra * _WITHIN_1H_WEIGHTS, lambda_away * (1.0 - ra) * _WITHIN_2H_WEIGHTS])
    return h_vec, a_vec


def _extract_historical_twins(
    matches: list[MatchRecord],
    lambda_home: float,
    lambda_away: float,
    top_k: int = 25,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """在本地完场底库中检索进球期望结构与强弱差最接近的历史同模比赛，统计真实半全场演变规律。"""
    valid = [
        m
        for m in matches
        if m.is_finished and m.ht_home_goals is not None and m.ht_away_goals is not None
    ]
    if not valid:
        return {}, []

    target_tot = lambda_home + lambda_away
    target_diff = lambda_home - lambda_away

    scored_candidates: list[tuple[float, MatchRecord]] = []
    for m in valid[-4500:]:  # 聚焦近几年战术节奏接近的现代样本
        # 用混合射门 NPxG（若有）或实际比分平滑近似该场赛前体量，避免直接按比分完全过拟合
        mh = float(m.home_npxg if m.home_npxg is not None else (0.55 * int(m.home_goals or 0) + 0.65))
        ma = float(m.away_npxg if m.away_npxg is not None else (0.55 * int(m.away_goals or 0) + 0.55))
        dist = abs((mh - ma) - target_diff) * 1.35 + abs((mh + ma) - target_tot) * 0.85
        scored_candidates.append((dist, m))

    scored_candidates.sort(key=lambda x: x[0])
    twins = [m for _, m in scored_candidates[:top_k]]
    if not twins:
        return {}, []

    n = len(twins)
    ht_00 = sum(1 for m in twins if int(m.ht_home_goals or 0) == 0 and int(m.ht_away_goals or 0) == 0)
    ht_draw = sum(1 for m in twins if int(m.ht_home_goals or 0) == int(m.ht_away_goals or 0))
    h2_goals_when_ht00_num = sum(
        1
        for m in twins
        if int(m.ht_home_goals or 0) == 0
        and int(m.ht_away_goals or 0) == 0
        and (int(m.home_goals or 0) + int(m.away_goals or 0)) >= 1
    )
    over25 = sum(1 for m in twins if (int(m.home_goals or 0) + int(m.away_goals or 0)) >= 3)
    comeback = sum(
        1
        for m in twins
        if (int(m.ht_home_goals or 0) - int(m.ht_away_goals or 0)) * (int(m.home_goals or 0) - int(m.away_goals or 0)) < 0
    )

    summary = {
        "sample_size": n,
        "ht_00_rate": round(ht_00 / n * 100, 1),
        "ht_draw_rate": round(ht_draw / n * 100, 1),
        "2h_break_after_ht00_rate": round(h2_goals_when_ht00_num / max(ht_00, 1) * 100, 1),
        "over25_rate": round(over25 / n * 100, 1),
        "reversal_rate": round(comeback / n * 100, 1),
    }

    sample_rows = [
        {
            "日期": m.kickoff_time.strftime("%Y-%m-%d"),
            "历史同模对阵": f"{m.home_team} vs {m.away_team}",
            "半场比分": f"{m.ht_home_goals}:{m.ht_away_goals}",
            "全场比分": f"{m.home_goals}:{m.away_goals}",
            "下半场净增球": (int(m.home_goals or 0) + int(m.away_goals or 0)) - (int(m.ht_home_goals or 0) + int(m.ht_away_goals or 0)),
        }
        for m in twins[:8]
    ]
    return summary, sample_rows


def simulate_and_cluster_scripts(
    home_team: str,
    away_team: str,
    lambda_home: float,
    lambda_away: float,
    home_profile: TeamHalfTempoProfile | None = None,
    away_profile: TeamHalfTempoProfile | None = None,
    historical_matches: list[MatchRecord] | None = None,
    n_sims: int = 10000,
    seed: int = 202611,
) -> ScenarioSimulationReport:
    """运行 10,000 次 6 时段状态反馈推演，自动聚类出本场最核心的数据剧本与滚球触发阈值。"""
    rh = home_profile.ht_scored_share if home_profile else 0.44
    ra = away_profile.ht_scored_share if away_profile else 0.44
    h_p_lam, a_p_lam = compute_period_lambdas(lambda_home, lambda_away, rh, ra)
    period_goal_probs = [round(float(1.0 - np.exp(-(h_p_lam[k] + a_p_lam[k]))) * 100.0, 1) for k in range(6)]

    rng = np.random.default_rng(seed + int(round(lambda_home * 1000)) + int(round(lambda_away * 1000)))
    h_goals = np.zeros((n_sims, 6), dtype=int)
    a_goals = np.zeros((n_sims, 6), dtype=int)

    cur_h = np.zeros(n_sims, dtype=int)
    cur_a = np.zeros(n_sims, dtype=int)

    for p in range(6):
        diff = cur_h - cur_a
        # 状态反馈：领先方略回收控制节奏，落后方压上反扑（第 5,6 段末段反扑与身后空当同步放大）
        late_boost = 1.14 if p == 5 else (1.07 if p >= 3 else 1.0)
        h_mult = np.where(diff < 0, late_boost, np.where(diff == 1, 0.93, np.where(diff >= 2, 0.88, 1.0)))
        a_mult = np.where(diff > 0, late_boost, np.where(diff == -1, 0.93, np.where(diff <= -2, 0.88, 1.0)))

        gh = rng.poisson(np.maximum(0.01, h_p_lam[p] * h_mult))
        ga = rng.poisson(np.maximum(0.01, a_p_lam[p] * a_mult))
        h_goals[:, p] = gh
        a_goals[:, p] = ga
        cur_h += gh
        cur_a += ga

    ht_h = h_goals[:, :3].sum(axis=1)
    ht_a = a_goals[:, :3].sum(axis=1)
    early30_tot = (h_goals[:, :2] + a_goals[:, :2]).sum(axis=1)
    min60_tot = (h_goals[:, :4] + a_goals[:, :4]).sum(axis=1)
    ft_h = cur_h
    ft_a = cur_a
    ft_tot = ft_h + ft_a

    # 判断哪一方是本场期望占优方（强队/主攻方）
    fav_is_home = lambda_home >= lambda_away
    fav_name = home_team if fav_is_home else away_team
    dog_name = away_team if fav_is_home else home_team
    fav_ht = ht_h if fav_is_home else ht_a
    dog_ht = ht_a if fav_is_home else ht_h
    fav_ft = ft_h if fav_is_home else ft_a
    dog_ft = ft_a if fav_is_home else ft_h

    # 五大严格互斥完备战术剧本簇划分（之和严格 = 100.0%）
    m_blitz_win = (fav_ht > dog_ht) & (fav_ft > dog_ft)
    m_late_break = (fav_ht == dog_ht) & (fav_ft > dog_ft)
    m_lead_blown = (fav_ht > dog_ht) & (fav_ft <= dog_ft)
    m_stifled_draw = (~m_lead_blown) & (ft_h == ft_a) & (ft_tot <= 2)
    m_wild_shootout_draw_or_rev = m_lead_blown | ((~m_lead_blown) & (ft_h == ft_a) & (ft_tot >= 3))
    m_underdog_upset = ~(m_blitz_win | m_late_break | m_stifled_draw | m_wild_shootout_draw_or_rev)

    raw_defs = [
        (
            f"【顺风碾压剧本】{fav_name} 上半场抢先破僵，全场稳控胜局",
            float(m_blitz_win.mean()),
            "1:0 / 2:0" if fav_is_home else "0:1 / 0:2",
            "2:0 / 2:1 / 3:1" if fav_is_home else "0:2 / 1:2 / 1:3",
            f"{fav_name} 凭借场面优势在上半场就取得领先，迫使 {dog_name} 压出后利用反击扩大或守住胜果。",
            f"赛前看『{'胜胜(1/1)' if fav_is_home else '负负(2/2)'}』或 {fav_name} 让球盘",
            f"若前 25 分钟 {fav_name} 围攻射正 >=3 次仍 0:0，可抢半场破蛋或全场让球浅盘",
        ),
        (
            f"【慢热绝杀剧本】上半场铁桶僵持战平，下半场 {fav_name} 体能破局",
            float(m_late_break.mean()),
            "0:0 / 1:1",
            "1:0 / 2:1" if fav_is_home else "0:1 / 1:2",
            f"{dog_name} 上半场体能充沛密集死守顶住 45 分钟，下半场 60' 后防线体能下滑被 {fav_name} 破门带走。",
            f"赛前防高赔半全场『{'平胜(X/1)' if fav_is_home else '平负(X/2)'}』",
            f"黄金滚球点：若 45' 中场休息比分仍是 0:0，趁 {fav_name} 让球盘退浅（如 -0.25/-0.5）或大球跌至 1.0/1.25 时切入！",
        ),
        (
            f"【死守闷平剧本】全程防守缠斗锁死，0:0 或 1:1 握手言和",
            float(m_stifled_draw.mean()),
            "0:0 / 1:0 / 0:1",
            "0:0 / 1:1",
            f"双方中场绞杀激烈、破密集效率偏低，比赛陷入低节奏消耗战，谁都无法拉开两球差距。",
            f"赛前关注『小球』与『{dog_name} 受让下盘』",
            f"黄金滚球点：若 55'-60' 仍为 0:0 且场上射正寥寥、无红牌，滚球小球安全垫极厚",
        ),
        (
            f"【下狗偷袭爆冷剧本】{dog_name} 高效反击/定位球得手客主颠倒",
            float(m_underdog_upset.mean()),
            "0:1 / 0:0" if fav_is_home else "1:0 / 0:0",
            "0:1 / 1:2" if fav_is_home else "1:0 / 2:1",
            f"{fav_name} 久攻不下后防线前提留出大片身后空当，被 {dog_name} 抓住反击或定位球偷袭爆冷赢球。",
            f"赛前用『{dog_name} 受让亚盘 (+0.5/+1.0)』高容错防冷，忌重注热门独赢低水",
            f"若 {dog_name} 意外率先进球 1:0，先观察 10 分钟反扑射正数，切勿盲目无脑梭哈落后热门翻盘",
        ),
        (
            f"【领先翻车/对攻失控剧本】先进球方守不住，演变为平局追分或互捅大战",
            float(m_wild_shootout_draw_or_rev.mean()),
            "1:0 / 2:1" if fav_is_home else "0:1 / 1:2",
            "1:1 / 2:2 / 1:2",
            f"{fav_name} 取得领先后防线松懈或过早保守回收，下半场遭 {dog_name} 搏命反扑追平甚至逆转。",
            "半全场防冷可留意『胜平 / 负平』高赔保护",
            f"若上半场早早打出 1:1 或一方领先但防线频频告急，滚球优先追『大球』而非独赢",
        ),
    ]

    raw_defs.sort(key=lambda x: x[1], reverse=True)
    scripts = [
        DataScriptCluster(
            rank=idx + 1,
            title=item[0],
            probability=round(item[1], 4),
            fair_odds=round(1.0 / max(item[1], 1e-4), 2),
            typical_ht=item[2],
            typical_ft=item[3],
            narrative=item[4],
            prematch_action=item[5],
            inplay_trigger=item[6],
        )
        for idx, item in enumerate(raw_defs)
    ]

    # 计算实战最有价值的 4 条『盘中条件分支触发器（Conditional Triggers）』
    mask_e30_goal = early30_tot >= 1
    p_o25_base = float((ft_tot >= 3).mean()) * 100.0
    p_o25_if_e30 = float((ft_tot[mask_e30_goal] >= 3).mean()) * 100.0 if mask_e30_goal.any() else p_o25_base

    mask_ht00 = (ht_h == 0) & (ht_a == 0)
    p_2h_goal_if_ht00 = float((ft_tot[mask_ht00] >= 1).mean()) * 100.0 if mask_ht00.any() else 65.0

    mask_fav_trail_ht = (fav_ht + 1 == dog_ht)
    p_fav_unbeaten_if_trail = (
        float((fav_ft[mask_fav_trail_ht] >= dog_ft[mask_fav_trail_ht]).mean()) * 100.0
        if mask_fav_trail_ht.any()
        else 30.0
    )
    p_fav_win_if_trail = (
        float((fav_ft[mask_fav_trail_ht] > dog_ft[mask_fav_trail_ht]).mean()) * 100.0
        if mask_fav_trail_ht.any()
        else 12.0
    )

    mask_60_00 = min60_tot == 0
    p_under15_if_60_00 = float((ft_tot[mask_60_00] <= 1).mean()) * 100.0 if mask_60_00.any() else 70.0

    cond_triggers = [
        {
            "盘中实时局面": "若前 30 分钟内早早出现破门 (>=1球)",
            "数据推演条件概率": f"全场打出 >=3 球大球的概率从赛前 {p_o25_base:.1f}% 飙升至 **{p_o25_if_e30:.1f}%**",
            "滚球应对策略": "铁桶阵被迫解体，逢中场前后水位回落可顺势跟进滚球大球",
        },
        {
            "盘中实时局面": "若踢满上半场 45' 比分仍为 0 : 0 闷平",
            "数据推演条件概率": f"下半场至少进 1 球（破蛋）的概率高达 **{p_2h_goal_if_ht00:.1f}%**（无水底价 `{100.0/max(p_2h_goal_if_ht00,1):.2f}`）",
            "滚球应对策略": "等下半场 50'-58' 滚球『大 0.75 / 大 0.5』赔率升破无水底价时狙击破蛋",
        },
        {
            "盘中实时局面": f"若占优方『{fav_name}』半场意外 0:1 一球落后",
            "数据推演条件概率": f"下半场扳平或反超（不败）率 **{p_fav_unbeaten_if_trail:.1f}%**，直接逆转赢球率仅 **{p_fav_win_if_trail:.1f}%**",
            "滚球应对策略": f"切忌盲目重注 {fav_name} 全场独赢翻盘！优先买『滚球剩余时间让球盘』或『扳平受让 +0.5』更稳",
        },
        {
            "盘中实时局面": "若踢到第 60 分钟场上比分依然是 0 : 0",
            "数据推演条件概率": f"全场总进球 <=1 球的概率升至 **{p_under15_if_60_00:.1f}%**（0:0 终场率 `{100.0 - float((ft_tot[mask_60_00] >= 1).mean()*100 if mask_60_00.any() else 50):.1f}%`）",
            "滚球应对策略": "若场上射正数低迷，严禁无脑追绝杀大球，反买『滚球小 1.25 / 小 1.0』占尽数学便宜",
        },
    ]

    tw_sum, tw_rows = _extract_historical_twins(historical_matches or [], lambda_home, lambda_away)

    return ScenarioSimulationReport(
        home_team=home_team,
        away_team=away_team,
        period_labels=list(PERIOD_LABELS),
        home_period_lambdas=[round(float(x), 3) for x in h_p_lam],
        away_period_lambdas=[round(float(x), 3) for x in a_p_lam],
        period_any_goal_probs=period_goal_probs,
        scripts=scripts,
        conditional_triggers=cond_triggers,
        historical_twins_summary=tw_sum,
        historical_twins_rows=tw_rows,
    )


def _remaining_intensity_fraction(minute: int, ht_share: float) -> float:
    """精确积分计算从 `minute` 到 90'（含伤停补时尾部）剩余进球强度占全场的比例。"""
    m = float(np.clip(minute, 0, 89))
    r1 = float(np.clip(ht_share, 0.34, 0.56))
    r2 = 1.0 - r1
    bounds = [0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 93.0]  # 末段延伸至 93' 自然纳入补时绝杀期望
    weights = list(r1 * _WITHIN_1H_WEIGHTS) + list(r2 * _WITHIN_2H_WEIGHTS)

    rem = 0.0
    for idx in range(6):
        lo, hi = bounds[idx], bounds[idx + 1]
        if m <= lo:
            rem += weights[idx]
        elif m < hi:
            rem += weights[idx] * ((hi - m) / (hi - lo))
    return float(np.clip(rem, 0.02, 1.0))


def price_inplay_state(
    lambda_home_pre: float,
    lambda_away_pre: float,
    minute: int,
    cur_home_goals: int = 0,
    cur_away_goals: int = 0,
    red_home: int = 0,
    red_away: int = 0,
    momentum_bias: float = 0.0,
    home_ht_share: float = 0.44,
    away_ht_share: float = 0.44,
    rho_pre: float = -0.10,
    inplay_1x2_odds: tuple[float, float, float] | None = None,
    inplay_ah_rem_line: float | None = None,
    inplay_ah_rem_odds: tuple[float, float] | None = None,
    inplay_ou_line: float | None = None,
    inplay_ou_odds: tuple[float, float] | None = None,
    devig_method: Literal["shin", "power"] = "shin",
    kelly_fraction: float = 0.25,
    bankroll: float = 10000.0,
) -> InPlayPricingOutput:
    """滚球（In-Play）实时剩余时间非齐次泊松重定价引擎。"""
    f_rem_h = _remaining_intensity_fraction(minute, home_ht_share)
    f_rem_a = _remaining_intensity_fraction(minute, away_ht_share)

    rem_h = lambda_home_pre * f_rem_h
    rem_a = lambda_away_pre * f_rem_a

    # 1. 红牌人数不对称修正（Opta 实证：少 1 人进攻期望 ×0.62，多 1 人对手进攻期望 ×1.36）
    net_red_diff = int(red_away) - int(red_home)  # >0 表示客队红牌更多，主队多打少
    if net_red_diff > 0:
        rem_h *= 1.36 ** min(net_red_diff, 2)
        rem_a *= 0.62 ** min(net_red_diff, 2)
    elif net_red_diff < 0:
        rem_a *= 1.36 ** min(-net_red_diff, 2)
        rem_h *= 0.62 ** min(-net_red_diff, 2)

    # 2. 实时比分紧迫度修正
    cur_diff = int(cur_home_goals) - int(cur_away_goals)
    late_factor = 1.15 if minute >= 60 else 1.07
    if cur_diff == -1:
        rem_h *= late_factor
        rem_a *= 0.95
    elif cur_diff == 1:
        rem_a *= late_factor
        rem_h *= 0.95
    elif abs(cur_diff) >= 2:
        # 两球及以上分差时比赛节奏普遍放缓，垃圾时间消耗增加
        rem_h *= 0.91
        rem_a *= 0.91

    # 3. 盘中场面压制微调（如用户看直播发现主队狂轰滥炸 `momentum_bias = +0.18`）
    rem_h *= float(np.exp(momentum_bias))
    rem_a *= float(np.exp(-momentum_bias))

    rem_h = float(np.clip(rem_h, 0.015, 6.0))
    rem_a = float(np.clip(rem_a, 0.015, 6.0))

    # 剩余时间越短，Dixon-Coles 低比分相关性随剩余时间线性衰减
    rem_rho = float(rho_pre * min(1.0, (90.0 - minute) / 90.0))
    sm_rem = ScoreMatrix.from_dixon_coles(rem_h, rem_a, rho=rem_rho, max_goals=8)

    # 汇总含当前已进球的全场最终胜平负概率与比分排行
    dim_r, dim_c = sm_rem.matrix.shape
    ig, jg = np.meshgrid(np.arange(dim_r), np.arange(dim_c), indexing="ij")
    final_h_grid = int(cur_home_goals) + ig
    final_a_grid = int(cur_away_goals) + jg
    final_diff = final_h_grid - final_a_grid

    p_ft_h = float(sm_rem.matrix[final_diff > 0].sum())
    p_ft_d = float(sm_rem.matrix[final_diff == 0].sum())
    p_ft_a = float(sm_rem.matrix[final_diff < 0].sum())
    s_ft = max(p_ft_h + p_ft_d + p_ft_a, 1e-12)
    ft_1x2 = (p_ft_h / s_ft, p_ft_d / s_ft, p_ft_a / s_ft)
    ft_fair = (
        round(1.0 / max(ft_1x2[0], 1e-6), 2),
        round(1.0 / max(ft_1x2[1], 1e-6), 2),
        round(1.0 / max(ft_1x2[2], 1e-6), 2),
    )

    # 下一粒进球归属概率（竞争风险泊松比）
    p_no_more_goals = float(sm_rem.matrix[0, 0])
    p_any_goal = max(0.0, 1.0 - p_no_more_goals)
    next_h = p_any_goal * (rem_h / max(rem_h + rem_a, 1e-9))
    next_a = p_any_goal * (rem_a / max(rem_h + rem_a, 1e-9))

    # 75 分钟后绝杀/破门概率
    if minute < 75:
        lam_75_h = lambda_home_pre * _remaining_intensity_fraction(75, home_ht_share)
        lam_75_a = lambda_away_pre * _remaining_intensity_fraction(75, away_ht_share)
        late_75_prob = float(1.0 - np.exp(-(lam_75_h + lam_75_a)))
    else:
        late_75_prob = p_any_goal

    # 最终全场比分 Top 5
    flat_scores: list[tuple[float, int, int]] = []
    for dh in range(dim_r):
        for da in range(dim_c):
            flat_scores.append((float(sm_rem.matrix[dh, da]), int(cur_home_goals) + dh, int(cur_away_goals) + da))
    flat_scores.sort(key=lambda x: x[0], reverse=True)
    top5_final = [
        {
            "最终比分": f"{fh}-{fa}",
            "发生概率": f"{prob*100:.1f}%",
            "无水公平赔率": round(1.0 / max(prob, 1e-6), 2),
        }
        for prob, fh, fa in flat_scores[:5]
    ]

    # 滚球亚盘梯队（严格遵循皇冠/平博滚球亚盘规则：从下注时刻起比分清零按 0:0 算剩余时间净胜球！）
    ah_rem_lines = [-1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0]
    inplay_ah_lad: list[dict[str, Any]] = []
    for ln in ah_rem_lines:
        hb, ab = price_asian_handicap(sm_rem, ln)
        inplay_ah_lad.append(
            {
                "滚球亚盘线(0:0起算)": f"{ln:+.2f}",
                "主队有效胜率": f"{hb.effective_prob*100:.1f}%",
                "主队公平赔率": round(hb.fair_odds, 3),
                "客队有效胜率": f"{ab.effective_prob*100:.1f}%",
                "客队公平赔率": round(ab.fair_odds, 3),
                "走水退本率": f"{hb.p_push*100:.1f}%",
            }
        )

    # 滚球大小球梯队（按全场最终总进球 = 当前已进总球数 + 剩余进球数 结算！）
    cur_tot = int(cur_home_goals) + int(cur_away_goals)
    ou_lines = [cur_tot + delta for delta in (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5)]
    inplay_ou_lad: list[dict[str, Any]] = []
    for tot_ln in ou_lines:
        rem_target = tot_ln - cur_tot
        ob, ub = price_totals(sm_rem, rem_target)
        inplay_ou_lad.append(
            {
                "滚球全场大小球线": f"{tot_ln:.2f}",
                "还需进几球全赢": f">={int(np.floor(rem_target)+1)} 球",
                "大球(Over)公平赔率": round(ob.fair_odds, 3),
                "小球(Under)公平赔率": round(ub.fair_odds, 3),
                "大球有效胜率": f"{ob.effective_prob*100:.1f}%",
                "走水退本率": f"{ob.p_push*100:.1f}%",
            }
        )

    # 若用户输入了当前实时滚球赔率，计算精确滚球 EV 与 0.25x 凯利注额
    opps: list[dict[str, Any]] = []
    devig_fn = devig_shin if devig_method == "shin" else devig_power

    if inplay_1x2_odds and all(x > 1.01 for x in inplay_1x2_odds):
        mkt_p = devig_1x2(*inplay_1x2_odds, method=devig_method)
        for idx, lbl in enumerate(("滚球主胜 (1)", "滚球平局 (X)", "滚球客胜 (2)")):
            mp = ft_1x2[idx]
            mo = inplay_1x2_odds[idx]
            ev = expected_value_1x2(mp, mo)
            kf = fractional_kelly_binary(mp, mo, fraction=kelly_fraction)
            opps.append(
                {
                    "滚球玩法": "滚球全场独赢",
                    "方向": lbl,
                    "当前滚球赔率": round(mo, 2),
                    "模型无水赔率": ft_fair[idx],
                    "模型概率": f"{mp*100:.1f}%",
                    "庄家去水概率": f"{mkt_p[idx]*100:.1f}%",
                    "预期收益率 EV": round(ev, 4),
                    "建议注额": round(bankroll * kf, 1),
                }
            )

    if inplay_ah_rem_line is not None and inplay_ah_rem_odds and all(x > 1.01 for x in inplay_ah_rem_odds):
        hb, ab = price_asian_handicap(sm_rem, inplay_ah_rem_line)
        mkt_ah = devig_fn(inplay_ah_rem_odds)
        for idx_s, (lbl, bk) in enumerate(
            [(f"滚球主队 {inplay_ah_rem_line:+.2f}(0:0起)", hb), (f"滚球客队 {-inplay_ah_rem_line:+.2f}(0:0起)", ab)]
        ):
            mo = inplay_ah_rem_odds[idx_s]
            ev = bk.expected_value(mo)
            kf = fractional_kelly_breakdown(bk, mo, fraction=kelly_fraction)
            opps.append(
                {
                    "滚球玩法": "滚球亚盘(剩余时间)",
                    "方向": lbl,
                    "当前滚球赔率": round(mo, 2),
                    "模型无水赔率": round(bk.fair_odds, 3),
                    "模型概率": f"{bk.effective_prob*100:.1f}%",
                    "庄家去水概率": f"{float(mkt_ah[idx_s])*100:.1f}%",
                    "预期收益率 EV": round(ev, 4),
                    "建议注额": round(bankroll * kf, 1),
                }
            )

    if inplay_ou_line is not None and inplay_ou_odds and all(x > 1.01 for x in inplay_ou_odds):
        rem_need = float(inplay_ou_line) - cur_tot
        if rem_need > 0.05:
            ob: OutcomeBreakdown
            ub: OutcomeBreakdown
            ob, ub = price_totals(sm_rem, rem_need)
            mkt_ou = devig_fn(inplay_ou_odds)
            for idx_t, (lbl, bk) in enumerate([(f"滚球大球 Over {inplay_ou_line:g}", ob), (f"滚球小球 Under {inplay_ou_line:g}", ub)]):
                mo = inplay_ou_odds[idx_t]
                ev = bk.expected_value(mo)
                kf = fractional_kelly_breakdown(bk, mo, fraction=kelly_fraction)
                opps.append(
                    {
                        "滚球玩法": "滚球大小球(含已进球)",
                        "方向": lbl,
                        "当前滚球赔率": round(mo, 2),
                        "模型无水赔率": round(bk.fair_odds, 3),
                        "模型概率": f"{bk.effective_prob*100:.1f}%",
                        "庄家去水概率": f"{float(mkt_ou[idx_t])*100:.1f}%",
                        "预期收益率 EV": round(ev, 4),
                        "建议注额": round(bankroll * kf, 1),
                    }
                )

    opps.sort(key=lambda r: (r["建议注额"], r["预期收益率 EV"]), reverse=True)
    pos_opps = [r for r in opps if r["预期收益率 EV"] > 0]
    best_opp = pos_opps[0] if pos_opps else (opps[0] if opps else None)

    return InPlayPricingOutput(
        minute=int(minute),
        cur_home_goals=int(cur_home_goals),
        cur_away_goals=int(cur_away_goals),
        red_home=int(red_home),
        red_away=int(red_away),
        rem_lambda_home=round(rem_h, 3),
        rem_lambda_away=round(rem_a, 3),
        final_probs_1x2=ft_1x2,
        final_fair_odds_1x2=ft_fair,
        next_goal_probs={
            "home": round(next_h, 4),
            "away": round(next_a, 4),
            "none": round(p_no_more_goals, 4),
        },
        late_goal_after_75_prob=round(late_75_prob, 4),
        rem_score_matrix=sm_rem,
        top5_final_scores=top5_final,
        inplay_ah_ladder=inplay_ah_lad,
        inplay_ou_ladder=inplay_ou_lad,
        opportunities=opps,
        best_opportunity=best_opp,
    )
