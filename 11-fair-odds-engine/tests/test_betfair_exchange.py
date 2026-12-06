"""500.com 必发交易所微观结构模块端到端单测（含真实『曼联 vs 考文垂』量价背离诱盘案例）。"""

from pathlib import Path

from src.engine_service import FairOddsPricingService
from src.pricing.betfair_exchange import (
    analyze_betfair_microstructure,
    parse_500_betfair_text,
)


MAN_UTD_COVENTRY_PASTE = """
热度分析
百家欧指 交易比例 必发成交 指数分析
指数 概率 北单(-1) 必发 成交价 成交量 庄家盈亏 必发指数 冷热指数 盈亏指数
曼联 1.63 57.8% - 70.6% 1.72 7,887,424 -2,387,802 - 22 -22
平局 4.09 23.1% - 15.9% 4.1 1,779,344 3,883,257 - -32 34
考文垂 4.97 19.1% - 13.5% 5.7 1,511,799 2,561,313 - -30 22

必发交易
总交易额（港币）
11,178,567

大额交易量
总交易额（港币）
312,758

必发大额交易明细
综合 属性 成交量 交易时间 交易比例
主 买 26748.0 2026-12-05 22:59 70.6%
客 卖 1107.0 2026-12-05 22:59 13.5%
平 卖 5862.0 2026-12-05 22:59 15.9%
主 买 197121.0 2026-12-05 22:57 70.5%
"""


def test_parse_and_detect_public_trap_man_utd_coventry() -> None:
    snap = parse_500_betfair_text(MAN_UTD_COVENTRY_PASTE)
    assert snap is not None
    assert snap.total_volume_hkd == 11_178_567.0
    assert snap.big_volume_hkd == 312_758.0
    assert len(snap.big_trades) == 4
    assert abs((snap.rows["H"].bf_odds or 0.0) - 1.72) < 1e-6
    assert abs((snap.rows["H"].avg_odds or 0.0) - 1.63) < 1e-6
    assert abs((snap.rows["H"].volume_share or 0.0) - 0.706) < 1e-6

    rep = analyze_betfair_microstructure(snap, (0.60, 0.22, 0.18))
    assert rep.is_active is True
    assert rep.liquidity_tier == "HIGH"
    assert rep.blend_weight == 0.15
    assert rep.exchange_overround is not None and abs(rep.exchange_overround) < 0.005
    # 曼联成交占比 70.6% 远超 57.8%，但必发价 1.72 反而高于欧指 1.63 -> 精准识别 PUBLIC_TRAP 并触发 0.60x 凯利刹车
    assert rep.side_signals["H"] == "PUBLIC_TRAP"
    assert rep.kelly_multipliers["H"] == 0.60
    assert rep.kelly_multipliers["home"] == 0.65


def test_low_liquidity_auto_shield_and_smart_accumulation() -> None:
    # 1. 浅盘 < 50万港币：100% 屏蔽噪音，不注入权重、不改凯利
    shallow_txt = """
    主队A 2.10 45.0% - 88.0% 2.35 18,000 -20,000 - 40 -35
    平局 3.30 28.0% - 8.0% 3.40 2,000 15,000 - -20 18
    客队B 3.40 27.0% - 4.0% 3.60 1,000 18,000 - -22 20
    总交易额（港币） 21,000
    """
    snap_low = parse_500_betfair_text(shallow_txt)
    assert snap_low is not None
    rep_low = analyze_betfair_microstructure(snap_low, (0.45, 0.28, 0.27))
    assert rep_low.liquidity_tier == "LOW"
    assert rep_low.blend_weight == 0.0
    assert rep_low.kelly_multipliers["H"] == 1.0

    # 2. 真聪明钱抢筹：大单主买 + 必发成交价 1.74 跌穿百家欧指 1.85
    smart_txt = """
    阿森纳 1.85 51.0% - 66.0% 1.74 1,800,000 -850,000 - 15 -16
    平局 3.60 26.0% - 19.0% 3.85 520,000 900,000 - -7 12
    切尔西 4.10 23.0% - 15.0% 4.50 410,000 880,000 - -8 14
    总交易额（港币） 2,730,000
    主 买 180000.0 2026-12-06 20:10 66.0%
    """
    snap_smart = parse_500_betfair_text(smart_txt)
    assert snap_smart is not None
    rep_smart = analyze_betfair_microstructure(snap_smart, (0.54, 0.25, 0.21))
    assert rep_smart.side_signals["H"] == "SMART_ACCUMULATION"
    assert rep_smart.kelly_multipliers["H"] == 1.0


def test_pricing_service_integrates_betfair_kelly_brake() -> None:
    engine_root = Path(__file__).resolve().parents[1]
    svc = FairOddsPricingService(engine_root / "data")
    snap = parse_500_betfair_text(MAN_UTD_COVENTRY_PASTE)

    res_plain = svc.price_match(
        league="E0",
        home_team="Man United",
        away_team="Everton",
        live_1x2=(2.40, 3.40, 3.10),
        bankroll=10000.0,
    )
    res_bf = svc.price_match(
        league="E0",
        home_team="Man United",
        away_team="Everton",
        live_1x2=(2.40, 3.40, 3.10),
        bankroll=10000.0,
        betfair_snapshot=snap,
    )
    assert res_bf.betfair_report is not None and res_bf.betfair_report.is_active is True
    assert any("必发量价背离防雷" in w for w in res_bf.anomaly_report.warnings)
    h_plain = next(o for o in res_plain.opportunities if o["选项代码"] == "H")
    h_bf = next(o for o in res_bf.opportunities if o["选项代码"] == "H")
    if h_plain["建议注额"] > 0:
        assert h_bf["建议注额"] < h_plain["建议注额"]
