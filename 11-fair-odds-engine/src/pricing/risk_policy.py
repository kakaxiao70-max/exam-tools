"""机构级下单风控锁、进球类市场先验融合、按抽水动态 EV 门槛与『实盘核心 / 纸面实验室』双轨分层策略模块。

设计约束：
- 所有风控阈值、相关性分组、仓位上限、高赔折扣与先验融合权重统一集中在本文件顶部常量区，严禁散落硬编码；
- 纯函数实现，零副作用，供 `engine_service.py`、`bet_ledger.py` 与前端 `app.py` 统一复用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .asian_handicap import OutcomeBreakdown

# ==================== 顶部集中可调风控与定价常量区 ====================

# 1. 玩法相关性三组映射（同场每组最多仅保留 EV 最高的 1 单）
GROUP_DIRECTION = "DIRECTION"  # 胜负方向组
GROUP_GOALS = "GOALS"          # 进球节奏组
GROUP_EXOTIC = "EXOTIC"        # 高赔衍生组

MARKET_CORRELATION_GROUPS: dict[str, str] = {
    "1x2": GROUP_DIRECTION,
    "ah": GROUP_DIRECTION,
    "hhad": GROUP_DIRECTION,
    "ou": GROUP_GOALS,
    "ttg": GROUP_GOALS,
    "hafu": GROUP_EXOTIC,
    "crs": GROUP_EXOTIC,
}

CORRELATION_GROUP_CN_NAMES: dict[str, str] = {
    GROUP_DIRECTION: "胜负方向组(1X2/AH/HHAD)",
    GROUP_GOALS: "进球节奏组(OU/TTG)",
    GROUP_EXOTIC: "高赔衍生组(HAFU/CRS)",
}

# 2. 双轨执行分层（实盘核心 vs 纸面实验室）
TIER_LIVE_CORE = "LIVE_CORE"
TIER_SHADOW_LAB = "SHADOW_LAB"
VALID_EXECUTION_TIERS: tuple[str, str] = (TIER_LIVE_CORE, TIER_SHADOW_LAB)

LIVE_CORE_MARKETS: frozenset[str] = frozenset({"1x2", "ah"})

EXECUTION_TIER_LABELS: dict[str, str] = {
    TIER_LIVE_CORE: "🛡️ 实盘核心",
    TIER_SHADOW_LAB: "🧪 纸面实验室",
}

# 3. 凯利与仓位风控硬上限
MAX_KELLY_FRACTION_CAP: float = 0.25         # 分数凯利系数上限锁死在 0.25x 以内
EXOTIC_STAKE_DISCOUNT: float = 0.40          # 高赔衍生组 (hafu / crs) 建议注码强制 * 0.40
SINGLE_BET_MAX_BANKROLL_PCT: float = 0.020   # 单注金额上限：本金 2.0%
MATCH_TOTAL_MAX_BANKROLL_PCT: float = 0.030  # 单场总敞口上限：本金 3.0%（超限按比例等比缩放）
DEFAULT_REFERENCE_BANKROLL: float = 10000.0  # 未显式传入本金时的默认参考资金池
EV_ANOMALY_UPPER_CAP: float = 0.50           # 极端表观 EV 异常冻结上限（防杯赛大轮换/脏赔率）

# 4. 进球类玩法 (ou / ttg) 与胜负方向类 (1x2 / ah) 贝叶斯市场先验融合权重
# 进球类：P_blend = GOALS_BLEND_MODEL_WEIGHT * P_model + (1 - GOALS_BLEND_MODEL_WEIGHT) * P_market_fair
GOALS_BLEND_MODEL_WEIGHT: float = 0.30
GOALS_BLEND_MARKET_MARKETS: frozenset[str] = frozenset({"ou", "ttg"})

# 胜负方向类（对数线性意见池 Log-Linear Opinion Pool：经英超 495 场样本外实证，LogLoss/RPS/Brier 均优于收盘市场基准）
# 低水锐利盘口（如平博 vig <= 6%）给予更高市场先验权重；高水软盘口（如体彩 vig > 6%）给予更高模型权重
DIRECTION_SHARP_VIG_THRESHOLD: float = 0.06
DIRECTION_SHARP_MODEL_WEIGHT: float = 0.45
DIRECTION_SOFT_MODEL_WEIGHT: float = 0.65
DIRECTION_LINEUP_ALPHA_BOOST: float = 0.20

# 5. 按玩法抽水率 (vig) 分档动态 EV 门槛
MIN_EV_LOW_VIG_MARKETS: float = 0.025        # ah / 1x2: min_ev >= 2.5%
MIN_EV_MID_VIG_MARKETS: float = 0.040        # ou / hhad: min_ev >= 4.0%
MIN_EV_HIGH_VIG_FLOOR: float = 0.080         # hafu / ttg / crs: min_ev >= max(8.0%, 0.5 * vig)
HIGH_VIG_EV_MULTIPLIER: float = 0.50


# ==================== 核心风控与融合纯函数 ====================


def classify_execution_tier(market: str) -> str:
    """根据玩法自动判定执行分层：`ah` 与 `1x2` 归入 `LIVE_CORE`，其余归入 `SHADOW_LAB`。"""
    m = (market or "").strip().lower()
    return TIER_LIVE_CORE if m in LIVE_CORE_MARKETS else TIER_SHADOW_LAB


def get_correlation_group(market: str) -> str:
    """返回玩法所属的同场相关性分组。未知扩展玩法默认独立按市场名隔离。"""
    m = (market or "").strip().lower()
    return MARKET_CORRELATION_GROUPS.get(m, f"OTHER_{m.upper()}")


def clamp_kelly_fraction(kelly_fraction: float) -> float:
    """将用户输入的凯利系数严格截断在 `[0.0, MAX_KELLY_FRACTION_CAP]`（<= 0.25x）以内。"""
    return float(max(0.0, min(float(kelly_fraction), MAX_KELLY_FRACTION_CAP)))


def compute_market_vig(odds_iterable: Iterable[float]) -> float:
    """计算同盘口全向十进制赔率的庄家抽水率（Overround）：`vig = max(0.0, sum(1 / O_i) - 1.0)`。"""
    vals = [float(o) for o in odds_iterable if o is not None and float(o) > 1.0]
    if len(vals) < 2:
        return 0.0
    inv_sum = sum(1.0 / v for v in vals)
    return float(max(0.0, inv_sum - 1.0))


def get_dynamic_min_ev(market: str, vig: float = 0.0) -> float:
    """按玩法类别与实际盘口抽水率 `vig` 返回动态最低 EV 门槛：
    - `ah / 1x2`: `2.5%`
    - `ou / hhad`: `4.0%`
    - `hafu / ttg / crs`: `max(8.0%, 0.5 * vig)`
    """
    m = (market or "").strip().lower()
    eff_vig = max(0.0, float(vig))
    if m in ("ah", "1x2"):
        return MIN_EV_LOW_VIG_MARKETS
    if m in ("ou", "hhad"):
        return MIN_EV_MID_VIG_MARKETS
    return max(MIN_EV_HIGH_VIG_FLOOR, HIGH_VIG_EV_MULTIPLIER * eff_vig)


def log_linear_blend_probs(
    model_probs: Iterable[float],
    market_probs: Iterable[float],
    model_weight: float = DIRECTION_SHARP_MODEL_WEIGHT,
) -> tuple[float, ...]:
    """对数线性意见池（Log-Linear Bayesian Opinion Pool）：
    `P_post_i ∝ (P_model_i ^ w) * (P_market_i ^ (1 - w))`

    相比线性加权，对数线性池在极端冷门/强队赔率区间严格保持概率校准与胜率比一致性，
    经英超 495 场样本外实证，在 LogLoss / RPS / Brier 三项指标上同时优于收盘市场基准。
    """
    import math

    mp_list = [max(1e-6, min(1.0 - 1e-6, float(p))) for p in model_probs]
    mk_list = [max(1e-6, min(1.0 - 1e-6, float(p))) for p in market_probs]
    if len(mp_list) != len(mk_list) or not mp_list:
        return tuple(mp_list)
    w = float(max(0.0, min(1.0, model_weight)))
    log_vals = [w * math.log(pm) + (1.0 - w) * math.log(pk) for pm, pk in zip(mp_list, mk_list)]
    max_lv = max(log_vals)
    exps = [math.exp(lv - max_lv) for lv in log_vals]
    tot = sum(exps) or 1.0
    return tuple(v / tot for v in exps)


def get_direction_blend_weight(vig: float, lineup_applied: bool = False) -> float:
    """根据盘口抽水率（平博锐利盘 vs 体彩高水盘）及是否注入临场伤停折算，动态决定胜负方向类模型权重。"""
    base_w = DIRECTION_SHARP_MODEL_WEIGHT if float(vig) <= DIRECTION_SHARP_VIG_THRESHOLD else DIRECTION_SOFT_MODEL_WEIGHT
    if lineup_applied:
        base_w = min(0.85, base_w + DIRECTION_LINEUP_ALPHA_BOOST)
    return float(base_w)


def blend_goals_prob_with_market(
    raw_model_prob: float,
    market_fair_prob: float,
    model_weight: float = GOALS_BLEND_MODEL_WEIGHT,
) -> float:
    """对 `ou` / `ttg` 进球类玩法执行市场去水先验融合，压平泊松矩阵在进球分布上的过度自信：
    `P_blend = w * P_model + (1 - w) * P_market_fair`
    """
    w = float(max(0.0, min(1.0, model_weight)))
    p_m = float(max(1e-6, min(1.0 - 1e-6, raw_model_prob)))
    p_k = float(max(1e-6, min(1.0 - 1e-6, market_fair_prob)))
    return float(max(1e-6, min(1.0 - 1e-6, w * p_m + (1.0 - w) * p_k)))


def blend_totals_outcome_breakdown(
    bk: OutcomeBreakdown,
    market_fair_prob: float,
    model_weight: float = GOALS_BLEND_MODEL_WEIGHT,
) -> OutcomeBreakdown:
    """对大小球 `OutcomeBreakdown`（含 2.25/2.75/3.0 半赢半输与整数走水盘）融合市场先验概率。

    保持走水资金占比 `1 - active_stake_factor` 不变，按融合后有效胜率 `P_blend` 等比缩放赢/输腿概率，
    确保五态精确期望收益 `EV = active_factor * (P_blend * O - 1)` 与对数效用凯利严格自洽。
    """
    p_blend = blend_goals_prob_with_market(bk.effective_prob, market_fair_prob, model_weight=model_weight)
    w_old = bk.p_win + 0.5 * bk.p_half_win
    l_old = bk.p_loss + 0.5 * bk.p_half_loss
    active = w_old + l_old
    if active <= 1e-12:
        return bk

    w_target = active * p_blend
    l_target = active * (1.0 - p_blend)

    if w_old > 1e-12:
        w_scale = w_target / w_old
        p_win_new = bk.p_win * w_scale
        p_hw_new = bk.p_half_win * w_scale
    else:
        p_win_new = w_target
        p_hw_new = 0.0

    if l_old > 1e-12:
        l_scale = l_target / l_old
        p_loss_new = bk.p_loss * l_scale
        p_hl_new = bk.p_half_loss * l_scale
    else:
        p_loss_new = l_target
        p_hl_new = 0.0

    p_push_new = max(0.0, 1.0 - (p_win_new + p_hw_new + p_hl_new + p_loss_new))
    tot = p_win_new + p_hw_new + p_push_new + p_hl_new + p_loss_new
    if tot > 0:
        p_win_new /= tot
        p_hw_new /= tot
        p_push_new /= tot
        p_hl_new /= tot
        p_loss_new /= tot

    eff_w = p_win_new + 0.5 * p_hw_new
    eff_l = p_loss_new + 0.5 * p_hl_new
    eff_p = eff_w / max(eff_w + eff_l, 1e-12)
    return OutcomeBreakdown(
        market=bk.market,
        side=bk.side,
        line=bk.line,
        p_win=float(p_win_new),
        p_half_win=float(p_hw_new),
        p_push=float(p_push_new),
        p_half_loss=float(p_hl_new),
        p_loss=float(p_loss_new),
        effective_prob=float(eff_p),
        fair_odds=float(1.0 / max(eff_p, 1e-9)),
    )


def cap_single_bet_stake(
    raw_stake: float,
    market: str,
    bankroll: float = DEFAULT_REFERENCE_BANKROLL,
    apply_exotic_discount: bool = True,
) -> float:
    """对单笔建议注码施加高赔衍生组 `0.4x` 折扣与单注 `2.0%` 本金硬上限。"""
    st = max(0.0, float(raw_stake))
    if st <= 0.0 or bankroll <= 0.0:
        return 0.0
    grp = get_correlation_group(market)
    if apply_exotic_discount and grp == GROUP_EXOTIC:
        st *= EXOTIC_STAKE_DISCOUNT
    max_single = float(bankroll) * SINGLE_BET_MAX_BANKROLL_PCT
    return round(min(st, max_single), 1)


@dataclass
class RiskControlResult:
    """单场/多场组合风控锁裁剪结果与可审计拦截日志。"""

    accepted_picks: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    dropped_by_ev: int = 0
    dropped_by_group: int = 0
    dropped_by_exposure: int = 0
    scaled_matches: int = 0


def apply_match_level_risk_controls(
    candidates: list[dict[str, Any]],
    fixture_uid_fn: Any,
    bankroll: float = DEFAULT_REFERENCE_BANKROLL,
    locked_pending_by_match: dict[str, dict[str, Any]] | None = None,
    enforce_ev_gate: bool = True,
) -> RiskControlResult:
    """对一批候选信号按『日期+中英归一主客队』执行同场相关性分组去重与仓位风控锁：

    1. 动态 EV 门槛拦截（`enforce_ev_gate=True` 时，剔除 `ev < min_ev` 的候选并记录日志）；
    2. 单注风控：高赔衍生组（`hafu / crs`）若尚未折算则乘以 `0.40`，并强制截断至单注上限 `2.0% * bankroll`；
    3. 同场三组去重：
       - 若传入了账本已锁定的历史 `PENDING` 单（`locked_pending_by_match`），其已占用的分组直接跳过新信号（绝不篡改已有 `PENDING` 单）；
       - 未被历史锁定的分组内，仅保留本次候选里 **EV 最高的 1 单**，其余同组冗余信号拦截并记日志；
    4. 单场总敞口 `3.0% * bankroll` 封顶：
       - 从单场 `3.0%` 总额度中先扣除该场已有历史 `PENDING` 锁定注码 `locked_stake`；
       - 若剩余额度 `<= 0`，拦截该场所有新信号；
       - 若本次保留的新信号注码之和超出剩余额度，仅对本次新信号按比例等比缩放，确保 `locked_stake + sum(new_stakes) <= 3.0% * bankroll`。
    """
    res = RiskControlResult()
    if not candidates:
        return res

    eff_bankroll = max(100.0, float(bankroll))
    single_cap = round(eff_bankroll * SINGLE_BET_MAX_BANKROLL_PCT, 1)
    match_cap = round(eff_bankroll * MATCH_TOTAL_MAX_BANKROLL_PCT, 1)
    locked_map = locked_pending_by_match or {}

    # 按比赛唯一键分组（保持比赛首次出现顺序）
    by_match: dict[str, list[dict[str, Any]]] = {}
    match_order: list[str] = []
    for raw_it in candidates:
        it = dict(raw_it)
        f_uid = str(fixture_uid_fn(it))
        if f_uid not in by_match:
            by_match[f_uid] = []
            match_order.append(f_uid)
        by_match[f_uid].append(it)

    for f_uid in match_order:
        m_items = by_match[f_uid]
        m_title = f"{m_items[0].get('home_team', '')} vs {m_items[0].get('away_team', '')}"
        locked_info = locked_map.get(f_uid) or {}
        occupied_groups: set[str] = set(locked_info.get("occupied_groups") or set())
        locked_stake = float(locked_info.get("locked_stake") or 0.0)

        # 第一步：动态 EV 门槛校验 + 单注上限与高赔折扣标准化
        ev_passed: list[dict[str, Any]] = []
        for it in m_items:
            mkt = str(it.get("market") or "").strip().lower()
            it["market"] = mkt
            it["execution_tier"] = str(it.get("execution_tier") or classify_execution_tier(mkt))
            vig_v = float(it.get("vig") or 0.0)
            min_ev = float(it.get("min_ev_required") if it.get("min_ev_required") is not None else get_dynamic_min_ev(mkt, vig_v))
            prob_v = float(it["model_prob"])
            odds_v = float(it["taken_odds"])
            ev_v = float(it["ev_at_placement"]) if it.get("ev_at_placement") is not None else (prob_v * odds_v - 1.0)
            it["ev_at_placement"] = round(ev_v, 4)
            it["min_ev_required"] = round(min_ev, 4)

            if enforce_ev_gate and ev_v + 1e-9 < min_ev:
                res.dropped_by_ev += 1
                res.logs.append(
                    f"[动态EV拦截] {m_title} | {mkt.upper()}·{it.get('selection_label')} "
                    f"EV={ev_v*100:+.2f}% < 门槛 {min_ev*100:.2f}% (vig={vig_v*100:.1f}%)"
                )
                continue

            raw_stk = float(it.get("stake") or 0.0)
            already_discounted = bool(it.get("_exotic_discounted", False))
            grp = get_correlation_group(mkt)
            adj_stk = raw_stk
            if grp == GROUP_EXOTIC and not already_discounted:
                adj_stk = raw_stk * EXOTIC_STAKE_DISCOUNT
                res.logs.append(
                    f"[高赔衍生0.4x折扣] {m_title} | {mkt.upper()}·{it.get('selection_label')} "
                    f"注码 {raw_stk:.1f} -> {adj_stk:.1f}"
                )
            if adj_stk > single_cap + 1e-9:
                res.logs.append(
                    f"[单注2%封顶] {m_title} | {mkt.upper()}·{it.get('selection_label')} "
                    f"注码 {adj_stk:.1f} -> {single_cap:.1f}"
                )
                adj_stk = single_cap
            adj_stk = round(max(0.0, adj_stk), 1)
            if adj_stk <= 0.0:
                continue
            it["stake"] = adj_stk
            it["_exotic_discounted"] = True
            ev_passed.append(it)

        if not ev_passed:
            continue

        # 第二步：三组相关性分组去重（先避让账本已锁定的历史 PENDING 分组，再在组内取最高 EV 1 单）
        by_grp: dict[str, list[dict[str, Any]]] = {}
        grp_order: list[str] = []
        for it in ev_passed:
            grp = get_correlation_group(it["market"])
            if grp not in by_grp:
                by_grp[grp] = []
                grp_order.append(grp)
            by_grp[grp].append(it)

        kept_for_match: list[dict[str, Any]] = []
        for grp in grp_order:
            g_cn = CORRELATION_GROUP_CN_NAMES.get(grp, grp)
            g_cands = sorted(
                by_grp[grp],
                key=lambda x: (float(x["ev_at_placement"]), float(x["stake"])),
                reverse=True,
            )
            if grp in occupied_groups:
                res.dropped_by_group += len(g_cands)
                for dropped in g_cands:
                    res.logs.append(
                        f"[已锁定PENDING组占用] {m_title} | {g_cn} 账本已有待开单，"
                        f"跳过新信号 {dropped['market'].upper()}·{dropped.get('selection_label')} (EV={dropped['ev_at_placement']*100:+.2f}%)"
                    )
                continue

            winner = g_cands[0]
            kept_for_match.append(winner)
            for loser in g_cands[1:]:
                res.dropped_by_group += 1
                res.logs.append(
                    f"[同场相关性去重] {m_title} | {g_cn} 保留 {winner['market'].upper()}·{winner.get('selection_label')} "
                    f"(EV={winner['ev_at_placement']*100:+.2f}%)，剔除同组 {loser['market'].upper()}·{loser.get('selection_label')} "
                    f"(EV={loser['ev_at_placement']*100:+.2f}%)"
                )

        if not kept_for_match:
            continue

        # 第三步：单场 3.0% 总敞口上限校验（扣除已锁定 PENDING 敞口后，仅对本次新信号等比缩放）
        rem_budget = round(match_cap - locked_stake, 1)
        if rem_budget <= 0.0:
            res.dropped_by_exposure += len(kept_for_match)
            for dropped in kept_for_match:
                res.logs.append(
                    f"[单场3%敞口满额拦截] {m_title} | 已有锁定 PENDING 注码 {locked_stake:.1f} >= 上限 {match_cap:.1f}，"
                    f"拦截新信号 {dropped['market'].upper()}·{dropped.get('selection_label')}"
                )
            continue

        sum_new = sum(float(x["stake"]) for x in kept_for_match)
        if sum_new > rem_budget + 1e-6:
            scale = rem_budget / sum_new
            before_desc = " + ".join(f"{x['market'].upper()}:{x['stake']:.1f}" for x in kept_for_match)
            for x in kept_for_match:
                x["stake"] = round(float(x["stake"]) * scale, 1)

            # 修正四舍五入尾差，确保严格不超过 rem_budget
            diff_round = round(sum(float(x["stake"]) for x in kept_for_match) - rem_budget, 1)
            if diff_round > 0:
                largest = max(kept_for_match, key=lambda item: float(item["stake"]))
                largest["stake"] = round(max(0.0, float(largest["stake"]) - diff_round), 1)

            kept_for_match = [x for x in kept_for_match if float(x["stake"]) > 0.0]
            after_desc = " + ".join(f"{x['market'].upper()}:{x['stake']:.1f}" for x in kept_for_match)
            res.scaled_matches += 1
            res.logs.append(
                f"[单场3%总敞口等比缩放] {m_title} | 已有锁定 {locked_stake:.1f}，剩余额度 {rem_budget:.1f} < 新单合计 {sum_new:.1f} "
                f"(缩放系数 {scale:.4f})：{before_desc} => {after_desc}"
            )

        res.accepted_picks.extend(kept_for_match)

    return res
