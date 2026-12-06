"""500.com 必发交易所（Betfair Exchange）量价微观结构解析与防雷/抢筹诊断模块。

设计铁律（防噪音、只增效不添乱）：
1. 严格流动性门控（Liquidity Gate）：
   - 总成交额 < 50 万港币（`LOW`）：小联赛浅盘极易被单笔散户买单拉歪比例，100% 自动屏蔽，绝不污染底层模型！
   - 50 万 ~ 200 万港币（`MEDIUM`）：开启散户大热派发防雷刹车与聪明钱诊断，温和注入 8% 必发零水位锚。
   - >= 200 万港币（`HIGH`）：主流焦点战深盘（近乎 0 抽水），开启 15% 必发零水位公允价锚融合 + 完整凯利防雷折减。
2. 核心微观结构信号（量价背离原理）：
   - 散户大热派发陷阱（`PUBLIC_TRAP`）：成交占比显著高于欧指概率（或冷热指数 >= +18），但必发成交价反而明显高于百家欧指（`bf_odds - avg_odds >= +0.05`）
     => 说明大机构做市商正在高价无限挂卖单（Lay）派发筹码吃进散户买盘，自动对该热门方向触发 `0.60x` 凯利安全刹车！
   - 机构真金抢筹共振（`SMART_ACCUMULATION`）：大额净买单涌入（买主 + 卖平/卖客），且必发成交价被买盘砸穿至低于百家欧指（`bf_odds <= avg_odds - 0.03`）
     => 量增价跌，真金白银主动扫货信号。
"""

from dataclasses import dataclass, field
import re
from typing import Any


LIQUIDITY_MIN_HKD = 500_000.0
LIQUIDITY_HIGH_HKD = 2_000_000.0


@dataclass
class BetfairSideRow:
    """必发三项（主/平/客）单行盘口与成交指标。"""

    side: str  # "H" | "D" | "A"
    label: str
    avg_odds: float | None = None
    avg_prob: float | None = None
    volume_share: float | None = None
    bf_odds: float | None = None
    bf_volume_hkd: float = 0.0
    bookie_pnl_hkd: float | None = None
    hot_index: float | None = None
    pnl_index: float | None = None


@dataclass
class BetfairBigTrade:
    """必发大额交易逐笔明细。"""

    side: str  # "H" | "D" | "A"
    action: str  # "BACK" (买) | "LAY" (卖)
    amount_hkd: float
    trade_time: str = ""


@dataclass
class BetfairSnapshot:
    """单场必发交易所快照。"""

    total_volume_hkd: float
    rows: dict[str, BetfairSideRow]
    big_volume_hkd: float = 0.0
    big_trades: list[BetfairBigTrade] = field(default_factory=list)


@dataclass
class BetfairMicrostructureReport:
    """必发量价微观结构诊断与模型融合输出。"""

    is_active: bool
    liquidity_tier: str  # "NONE" | "LOW" | "MEDIUM" | "HIGH"
    total_volume_hkd: float
    exchange_overround: float | None
    exchange_fair_probs_1x2: tuple[float, float, float] | None
    blend_weight: float
    side_signals: dict[str, str]
    kelly_multipliers: dict[str, float]
    headline_verdict: str
    warnings: list[str]
    summary_rows: list[dict[str, Any]]


def _to_float_clean(tok: str) -> float | None:
    s = tok.strip().replace(",", "").replace("，", "").rstrip("%")
    if not s or s in ("-", "—", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_heat_row_tokens(side: str, label: str, tokens: list[str]) -> BetfairSideRow | None:
    """从热度分析单行 token 序列中解析百家欧指、必发比例、必发价、成交量、冷热与盈亏指数。

    标准列序：
      [0]百家指数 [1]百家概率% [2]北单比例(-或xx%) [3]必发比例% [4]必发成交价 [5]成交量 [6]庄家盈亏 [7]必发指数(-或数) [8]冷热指数 [9]盈亏指数
    """
    if len(tokens) < 6:
        return None
    avg_odds = _to_float_clean(tokens[0])
    avg_prob_pct = _to_float_clean(tokens[1])
    if avg_odds is None or avg_odds <= 1.0 or avg_prob_pct is None:
        return None

    # 定位必发比例%：跳过北单列（可能为 '-' 或百分比）
    bf_share_pct = None
    bf_idx = 3
    if len(tokens) >= 4 and tokens[3].endswith("%"):
        bf_share_pct = _to_float_clean(tokens[3])
        bf_idx = 4
    elif len(tokens) >= 3 and tokens[2].endswith("%"):
        bf_share_pct = _to_float_clean(tokens[2])
        bf_idx = 3

    if len(tokens) <= bf_idx + 1:
        return None
    bf_odds = _to_float_clean(tokens[bf_idx])
    bf_vol = _to_float_clean(tokens[bf_idx + 1]) or 0.0
    bookie_pnl = _to_float_clean(tokens[bf_idx + 2]) if len(tokens) > bf_idx + 2 else None

    hot_idx = None
    pnl_idx = None
    if len(tokens) >= bf_idx + 6:
        hot_idx = _to_float_clean(tokens[bf_idx + 4])
        pnl_idx = _to_float_clean(tokens[bf_idx + 5])
    elif len(tokens) >= bf_idx + 5:
        hot_idx = _to_float_clean(tokens[bf_idx + 3])
        pnl_idx = _to_float_clean(tokens[bf_idx + 4])

    return BetfairSideRow(
        side=side,
        label=label,
        avg_odds=avg_odds,
        avg_prob=(avg_prob_pct / 100.0) if avg_prob_pct is not None else None,
        volume_share=(bf_share_pct / 100.0) if bf_share_pct is not None else None,
        bf_odds=bf_odds if (bf_odds and bf_odds > 1.0) else None,
        bf_volume_hkd=max(0.0, bf_vol),
        bookie_pnl_hkd=bookie_pnl,
        hot_index=hot_idx,
        pnl_index=pnl_idx,
    )


def parse_500_betfair_text(raw_text: str) -> BetfairSnapshot | None:
    """解析从 live.500.com / odds.500.com『投注分析』页整页复制（Ctrl+A -> Ctrl+C）的文本。"""
    text = (raw_text or "").strip()
    if not text:
        return None

    # 统一提取扁平 token 流，兼容横向 Tab 表格复制与移动端纵向断行复制
    flat_tokens = [t.strip() for t in re.split(r"[\s\t]+", text) if t.strip()]

    # 1. 定位『平局』锚点行：往前找主队行，往后找客队行
    draw_indices = [
        i
        for i, tok in enumerate(flat_tokens)
        if tok in ("平局", "平")
        and i + 6 < len(flat_tokens)
        and (_to_float_clean(flat_tokens[i + 1]) or 0) > 1.0
        and flat_tokens[i + 2].endswith("%")
    ]

    parsed_rows: dict[str, BetfairSideRow] = {}
    if draw_indices:
        d_pos = draw_indices[0]
        # 向左回溯主队行（通常相距 9~12 个 token）
        h_pos = None
        for back in range(8, 15):
            cand = d_pos - back
            if cand >= 0 and (_to_float_clean(flat_tokens[cand + 1]) or 0) > 1.0 and flat_tokens[cand + 2].endswith("%"):
                h_pos = cand
                break
        # 向右寻找客队行（通常在 d_pos + 9~12）
        a_pos = None
        for fwd in range(8, 15):
            cand = d_pos + fwd
            if cand + 6 < len(flat_tokens) and (_to_float_clean(flat_tokens[cand + 1]) or 0) > 1.0 and flat_tokens[cand + 2].endswith("%"):
                a_pos = cand
                break

        if h_pos is not None:
            r_h = _parse_heat_row_tokens("H", flat_tokens[h_pos], flat_tokens[h_pos + 1 : d_pos])
            if r_h:
                parsed_rows["H"] = r_h
        if a_pos is not None:
            r_d = _parse_heat_row_tokens("D", "平局", flat_tokens[d_pos + 1 : a_pos])
            if r_d:
                parsed_rows["D"] = r_d
            r_a = _parse_heat_row_tokens("A", flat_tokens[a_pos], flat_tokens[a_pos + 1 : a_pos + 12])
            if r_a:
                parsed_rows["A"] = r_a

    # 2. 提取总交易额（港币）与大额交易总额
    vol_matches = re.findall(r"总交易额[（(]港币[）)]\s*([0-9,，]+(?:\.\d+)?)", text)
    parsed_vols = [v for m in vol_matches if (v := _to_float_clean(m)) is not None]
    sum_row_vol = sum(r.bf_volume_hkd for r in parsed_rows.values())
    total_vol = max([sum_row_vol] + parsed_vols[:1]) if (sum_row_vol > 0 or parsed_vols) else 0.0
    big_vol = parsed_vols[1] if len(parsed_vols) >= 2 else 0.0

    # 3. 提取必发大额交易明细（如：主 买 197121.0 2026-12-05 22:57 70.5%）
    side_map = {"主": "H", "主胜": "H", "平": "D", "平局": "D", "客": "A", "客胜": "A"}
    act_map = {"买": "BACK", "买入": "BACK", "卖": "LAY", "卖出": "LAY"}
    big_trades: list[BetfairBigTrade] = []
    trade_pat = re.compile(
        r"(?:^|\s)(主胜?|平局?|客胜?)\s+(买入?|卖出?)\s+([0-9,，]+(?:\.\d+)?)(?:\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}))?"
    )
    for m in trade_pat.finditer(text):
        s_code = side_map.get(m.group(1), "")
        a_code = act_map.get(m.group(2), "")
        amt = _to_float_clean(m.group(3)) or 0.0
        t_str = (m.group(4) or "").strip()
        if s_code and a_code and amt > 0:
            big_trades.append(BetfairBigTrade(side=s_code, action=a_code, amount_hkd=amt, trade_time=t_str))

    if big_vol <= 0 and big_trades:
        big_vol = sum(t.amount_hkd for t in big_trades)

    if len(parsed_rows) < 3 and total_vol <= 0:
        return None

    return BetfairSnapshot(
        total_volume_hkd=total_vol,
        rows=parsed_rows,
        big_volume_hkd=big_vol,
        big_trades=big_trades,
    )


def analyze_betfair_microstructure(
    snapshot: BetfairSnapshot | None,
    model_probs_1x2: tuple[float, float, float],
) -> BetfairMicrostructureReport:
    """结合必发量价结构与底层模型概率，输出防雷刹车、聪明钱共振与零水位融合权重。"""
    neutral_mults = {"H": 1.0, "D": 1.0, "A": 1.0, "HH": 1.0, "HD": 1.0, "HA": 1.0, "home": 1.0, "away": 1.0}
    if snapshot is None or len(snapshot.rows) < 3:
        return BetfairMicrostructureReport(
            is_active=False,
            liquidity_tier="NONE",
            total_volume_hkd=0.0,
            exchange_overround=None,
            exchange_fair_probs_1x2=None,
            blend_weight=0.0,
            side_signals={"H": "NEUTRAL", "D": "NEUTRAL", "A": "NEUTRAL"},
            kelly_multipliers=neutral_mults,
            headline_verdict="未输入必发数据，保持纯精算模型定价。",
            warnings=[],
            summary_rows=[],
        )

    tot_vol = float(snapshot.total_volume_hkd)
    r_h, r_d, r_a = snapshot.rows["H"], snapshot.rows["D"], snapshot.rows["A"]

    # 计算必发交易所零水位真实概率
    ex_overround: float | None = None
    ex_probs: tuple[float, float, float] | None = None
    if r_h.bf_odds and r_d.bf_odds and r_a.bf_odds:
        inv_sum = 1.0 / r_h.bf_odds + 1.0 / r_d.bf_odds + 1.0 / r_a.bf_odds
        ex_overround = inv_sum - 1.0
        ex_probs = (
            (1.0 / r_h.bf_odds) / inv_sum,
            (1.0 / r_d.bf_odds) / inv_sum,
            (1.0 / r_a.bf_odds) / inv_sum,
        )

    # 统计大额明细净看多流向：买该项 (+amt) + 卖其他两项 (间接看多) vs 卖该项 (-amt)
    direct_net_back = {"H": 0.0, "D": 0.0, "A": 0.0}
    lay_others_support = {"H": 0.0, "D": 0.0, "A": 0.0}
    for t in snapshot.big_trades:
        if t.action == "BACK":
            direct_net_back[t.side] += t.amount_hkd
        elif t.action == "LAY":
            direct_net_back[t.side] -= t.amount_hkd
            for other in ("H", "D", "A"):
                if other != t.side:
                    lay_others_support[other] += 0.5 * t.amount_hkd

    # 1. 流动性门控：低于 50 万港币直接屏蔽，绝不干扰模型
    if tot_vol < LIQUIDITY_MIN_HKD:
        return BetfairMicrostructureReport(
            is_active=True,
            liquidity_tier="LOW",
            total_volume_hkd=tot_vol,
            exchange_overround=ex_overround,
            exchange_fair_probs_1x2=ex_probs,
            blend_weight=0.0,
            side_signals={"H": "NEUTRAL", "D": "NEUTRAL", "A": "NEUTRAL"},
            kelly_multipliers=neutral_mults,
            headline_verdict=(
                f"总成交额仅 {tot_vol:,.0f} 港币（不足 50 万门槛），浅盘易受单笔散户干扰，已自动屏蔽必发噪音、维持纯模型定价。"
            ),
            warnings=[],
            summary_rows=[],
        )

    tier = "HIGH" if tot_vol >= LIQUIDITY_HIGH_HKD else "MEDIUM"
    blend_w = 0.15 if (tier == "HIGH" and ex_probs is not None) else (0.08 if ex_probs is not None else 0.0)

    side_signals: dict[str, str] = {}
    kelly_mults = dict(neutral_mults)
    warnings: list[str] = []
    summary_rows: list[dict[str, Any]] = []
    trap_labels: list[str] = []
    smart_labels: list[str] = []

    side_names = {"H": "主胜", "D": "平局", "A": "客胜"}
    for idx, code in enumerate(("H", "D", "A")):
        row = snapshot.rows[code]
        s_name = side_names[code]
        ex_p = ex_probs[idx] if ex_probs else None
        mod_p = model_probs_1x2[idx]
        share_gap = (row.volume_share - row.avg_prob) if (row.volume_share is not None and row.avg_prob is not None) else 0.0
        odds_diff = (row.bf_odds - row.avg_odds) if (row.bf_odds is not None and row.avg_odds is not None) else 0.0
        hot_v = row.hot_index or 0.0
        eff_flow = direct_net_back[code] + lay_others_support[code]

        # 相对价差比例（兼顾 1.60 低赔与 4.50 高赔的刻度差异）
        rel_odds_premium = odds_diff / max(row.avg_odds or 2.0, 1.2)

        is_trap = (
            (share_gap >= 0.08 or hot_v >= 18.0)
            and odds_diff >= 0.05
            and rel_odds_premium >= 0.025
        )
        is_smart = (
            not is_trap
            and row.bf_odds is not None
            and row.avg_odds is not None
            and odds_diff <= -0.03
            and (share_gap >= 0.03 or eff_flow >= 30_000.0)
        )

        if is_trap:
            sig = "PUBLIC_TRAP"
            sig_cn = "🚨 散户大热 / 机构高价派发"
            trap_labels.append(s_name)
            kelly_mults[code] = 0.60
            if code == "H":
                kelly_mults["HH"] = 0.65
                kelly_mults["home"] = 0.65
            elif code == "A":
                kelly_mults["HA"] = 0.65
                kelly_mults["away"] = 0.65
            warnings.append(
                f"必发量价背离防雷（{s_name}诱盘警报）：{s_name}成交占比高达 {(row.volume_share or 0)*100:.1f}%"
                f"（冷热指数 {hot_v:+.0f}），但必发成交价 `{row.bf_odds:.2f}` 反而高于百家欧指 `{row.avg_odds:.2f}`！"
                f"说明做市机构正在高位无限挂卖单（Lay）承接散户买盘，已对{s_name}方向自动执行 0.60x 凯利风控降仓。"
            )
        elif is_smart:
            sig = "SMART_ACCUMULATION"
            sig_cn = "🔥 机构真金抢筹（量增价跌）"
            smart_labels.append(s_name)
            warnings.append(
                f"必发聪明钱抢筹信号（{s_name}）：大单买入推动必发成交价 `{row.bf_odds:.2f}` 跌穿百家欧指 `{row.avg_odds:.2f}`"
                f"（成交占比 {(row.volume_share or 0)*100:.1f}%），真金白银主动扫货看多{s_name}！"
            )
        else:
            sig = "NEUTRAL"
            sig_cn = "🛡️ 正常撮合均衡"

        side_signals[code] = sig
        summary_rows.append(
            {
                "方向": f"{s_name} ({row.label})",
                "百家欧指": f"{row.avg_odds:.2f}" if row.avg_odds else "-",
                "必发零水成交价": f"{row.bf_odds:.2f}" if row.bf_odds else "-",
                "价差 (必发-欧指)": f"{odds_diff:+.2f}" if (row.bf_odds and row.avg_odds) else "-",
                "必发交易占比": f"{row.volume_share*100:.1f}%" if row.volume_share is not None else "-",
                "必发真实概率": f"{ex_p*100:.1f}%" if ex_p is not None else "-",
                "我方模型概率": f"{mod_p*100:.1f}%",
                "冷热指数": f"{hot_v:+.0f}" if row.hot_index is not None else "-",
                "大单净看多(HK$)": f"{direct_net_back[code]:+,.0f}" if snapshot.big_trades else "-",
                "微观结构诊断": sig_cn,
            }
        )

    if trap_labels:
        headline = (
            f"🚨 警惕大热陷阱：{'/'.join(trap_labels)} 成交过热但必发价高于欧指（机构挂卖单派发筹码），已自动开启防雷降仓！"
        )
    elif smart_labels:
        headline = f"🔥 聪明钱共振：{'/'.join(smart_labels)} 出现大单扫货且必发价跌穿欧指（真金抢筹信号）！"
    else:
        ov_str = f"{ex_overround*100:.2f}%" if ex_overround is not None else "-"
        headline = f"✅ 盘口健康均衡（总成交 {tot_vol/10000:.1f} 万港币 ｜ 必发极低水位 {ov_str}），已融合 {blend_w*100:.0f}% 必发零水锚。"

    return BetfairMicrostructureReport(
        is_active=True,
        liquidity_tier=tier,
        total_volume_hkd=tot_vol,
        exchange_overround=ex_overround,
        exchange_fair_probs_1x2=ex_probs,
        blend_weight=blend_w,
        side_signals=side_signals,
        kelly_multipliers=kelly_mults,
        headline_verdict=headline,
        warnings=warnings,
        summary_rows=summary_rows,
    )
