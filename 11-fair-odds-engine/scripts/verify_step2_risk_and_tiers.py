"""第二步全链路离线沙盒自测：同场相关性分组去重、单场 3% 敞口等比缩放、PENDING 锁定敞口保护、
进球类市场先验融合 (w=0.30)、按抽水率 (vig) 动态 EV 拦截以及『实盘核心 / 纸面实验室』双轨分层校验。

安全保证：
- 强制设置 `PYTEST_CURRENT_TEST` 阻断环境变量且全程 `cloud_sync=False`，100% 离线运行，绝不触发任何远端 Gist 请求。
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile

os.environ["PYTEST_CURRENT_TEST"] = "verify_step2_offline_sandbox_guard"

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.bet_ledger import BetLedgerStore  # noqa: E402
from src.engine_service import (  # noqa: E402
    FairOddsPricingService,
    build_match_confident_picks,
    build_match_confident_picks_with_audit,
)
from src.pricing.risk_policy import (  # noqa: E402
    EXOTIC_STAKE_DISCOUNT,
    GOALS_BLEND_MODEL_WEIGHT,
    MATCH_TOTAL_MAX_BANKROLL_PCT,
    MAX_KELLY_FRACTION_CAP,
    SINGLE_BET_MAX_BANKROLL_PCT,
    TIER_LIVE_CORE,
    TIER_SHADOW_LAB,
    get_correlation_group,
)


def main() -> None:
    print("=" * 78)
    print("Step 2 离线沙盒风控、市场先验融合、动态 EV 门槛与双轨分层全链路自测")
    print("=" * 78)
    print(
        f"当前集中策略常量: 凯利硬上限={MAX_KELLY_FRACTION_CAP:.2f}x | 高赔折扣={EXOTIC_STAKE_DISCOUNT:.2f}x | "
        f"单注上限={SINGLE_BET_MAX_BANKROLL_PCT*100:.1f}% | 单场总敞口上限={MATCH_TOTAL_MAX_BANKROLL_PCT*100:.1f}% | "
        f"进球模型融合权重 w={GOALS_BLEND_MODEL_WEIGHT:.2f}"
    )

    # 1. 验证本地真实库幂等扩列与历史存量 execution_tier 自动回填（离线 cloud_sync=False）
    real_db = ENGINE_ROOT / "data" / "fair_odds.db"
    if real_db.exists():
        print("\n" + "-" * 78)
        print("[1/4] 本地存量数据库幂等扩列与 LIVE_CORE / SHADOW_LAB 自动回填核验")
        print("-" * 78)
        with BetLedgerStore(real_db, cloud_sync=False) as ldg_real:
            s_all = ldg_real.get_summary(execution_tier=None)
            s_core = ldg_real.get_summary(execution_tier=TIER_LIVE_CORE)
            s_lab = ldg_real.get_summary(execution_tier=TIER_SHADOW_LAB)
            assert s_core.total_bets + s_lab.total_bets == s_all.total_bets
            assert s_core.settled_bets + s_lab.settled_bets == s_all.settled_bets
            print(
                f"  全部总览 (ALL)        : {s_all.total_bets} 单 (已结 {s_all.settled_bets}) | "
                f"平注ROI {s_all.flat_roi_pct:+.2f}% | 动态ROI {s_all.dynamic_roi_pct:+.2f}%"
            )
            print(
                f"  实盘核心 (LIVE_CORE)  : {s_core.total_bets} 单 (已结 {s_core.settled_bets}) | "
                f"平注ROI {s_core.flat_roi_pct:+.2f}% | 动态ROI {s_core.dynamic_roi_pct:+.2f}%"
            )
            print(
                f"  纸面实验室(SHADOW_LAB): {s_lab.total_bets} 单 (已结 {s_lab.settled_bets}) | "
                f"平注ROI {s_lab.flat_roi_pct:+.2f}% | 动态ROI {s_lab.dynamic_roi_pct:+.2f}%"
            )

    svc = FairOddsPricingService(ENGINE_ROOT / "data")
    bankroll = 10000.0

    # 2. 比赛 A：验证 OU/TTG 0.30 市场先验融合压平过度自信、高抽水动态 EV 拦截、同场胜负方向组去重
    print("\n" + "-" * 78)
    print("[2/4] 比赛 A (Arsenal vs Chelsea)：进球先验融合 + 动态 EV 拦截 + 胜负方向组去重")
    print("-" * 78)
    # 构造一组高抽水体彩 TTG (vig≈13.5%) 与 HAFU (vig≈25.0% -> 动态门槛 max(8%, 12.5%) = 12.5%)
    ttg_high_vig = {"0": 13.0, "1": 4.90, "2": 3.30, "3": 3.40, "4": 5.10, "5": 9.00, "6": 16.5, "7+": 25.0}
    hafu_high_vig = {
        "hh": 2.76,  # 模型概率 ~39.9%，EV ≈ +10.0%（虽 >8%，但因 vig≈25% 导致动态门槛升至 ~12.5% 而被精准拦截！）
        "dh": 4.80,
        "ah": 20.0,
        "hd": 12.0,
        "dd": 4.80,
        "da": 7.00,
        "ha": 28.0,
        "ad": 12.5,
        "aa": 5.50,
    }
    out_a = svc.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        live_1x2=(2.05, 3.60, 3.80),
        live_ah_line=-0.5,
        live_ah_odds=(2.02, 1.88),
        live_ou_line=2.5,
        live_ou_odds=(1.95, 1.95),  # 原始模型 55.4% (+8.0% EV) -> 0.30 融合后 51.62% (+0.66% EV < 4.0% 门槛)
        ttg_odds=ttg_high_vig,
        hafu_odds=hafu_high_vig,
        kelly_fraction=0.50,  # 故意传 0.50x，验证内部被强制锁死在 <= 0.25x
        bankroll=bankroll,
    )
    assert out_a.effective_kelly_fraction == MAX_KELLY_FRACTION_CAP
    ou_over = next(o for o in out_a.opportunities if o["市场"] == "ou" and o["选项代码"] == "over")
    print(
        f"  OU 2.5 大球概率融合核验: 原始模型={ou_over['原始模型概率']*100:.2f}% | 庄家去水={ou_over['庄家去水概率']*100:.2f}% "
        f"=> 0.30 融合后={ou_over['模型概率']*100:.2f}% (EV 压至 {ou_over['预期收益率 EV']*100:+.2f}% < 4.00% 门槛)"
    )

    audit_a = build_match_confident_picks_with_audit(
        out_a,
        kickoff_time=datetime(2026, 12, 7, 0, 30),
        league_pool="E0",
        competition="英超",
        bankroll=bankroll,
        include_multi_categories=True,
    )
    print("  风控审计拦截日志:")
    for lg in audit_a.logs:
        print(f"    * {lg}")
    print(f"  最终保留信号 ({len(audit_a.accepted_picks)} 笔):")
    for p in audit_a.accepted_picks:
        print(
            f"    -> [{p['execution_tier']}] {p['market'].upper()} · {p['selection_label']} @ {p['taken_odds']:.2f} "
            f"| EV={p['ev_at_placement']*100:+.2f}% | 注码={p['stake']:.1f} (上限 {bankroll*0.02:.0f})"
        )
    assert len(audit_a.accepted_picks) == 1 and audit_a.accepted_picks[0]["market"] == "1x2"
    assert audit_a.dropped_by_ev >= 2  # OU (+0.66% < 4%) 与 HAFU (+10% < 0.5*vig) 均被拦截
    assert audit_a.dropped_by_group == 1  # AH -0.5 被同组更高 EV 的 1X2 H 去重剔除

    # 3. 比赛 B：三组同时命中高价值买点 (EV 处于 15%~23% 黄金区间，不触发 >25% 异常折半)
    # -> 完整展示：高赔 0.4x 折扣 + 单注 2% (200.0) 封顶 + 三组合计 > 300.0 触发单场 3.0% 等比缩放！
    print("\n" + "-" * 78)
    print("[3/4] 比赛 B (Arsenal vs Chelsea 高价值三组齐中)：0.4x 折扣 + 单场 3.0% 等比缩放")
    print("-" * 78)
    hafu_value = dict(hafu_high_vig)
    hafu_value["hh"] = 3.08  # 模型 39.87% -> EV = +22.8% (> 17.3% 动态门槛，且 <= 25%)
    out_b = svc.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        live_1x2=(1.92, 3.65, 4.10),  # 1X2 H EV = +20.2%
        live_ah_line=-0.5,
        live_ah_odds=(1.96, 1.94),    # AH -0.5 EV = +22.7% > 1X2 H (+20.2%)，胜负组保留 AH (满额 200.0)
        live_ou_line=2.5,
        live_ou_odds=(2.50, 1.58),    # OU 融合后 EV > +10% (> 4.0% 门槛)，进球组入选 (~150+)
        hafu_odds=hafu_value,         # HAFU 原始凯利注码 200.0 -> 0.4x 折后 80.0
        kelly_fraction=0.25,
        bankroll=bankroll,
    )
    audit_b = build_match_confident_picks_with_audit(
        out_b,
        kickoff_time=datetime(2026, 12, 8, 22, 0),
        league_pool="E0",
        competition="英超",
        bankroll=bankroll,
        include_multi_categories=True,
    )
    print("  风控审计与缩放日志:")
    for lg in audit_b.logs:
        print(f"    * {lg}")
    tot_stake_b = round(sum(float(p["stake"]) for p in audit_b.accepted_picks), 1)
    print(f"  缩放后保留信号 ({len(audit_b.accepted_picks)} 笔，同场合计注码 = {tot_stake_b:.1f} == 3.0% 上限 {bankroll*0.03:.1f}):")
    for p in audit_b.accepted_picks:
        print(
            f"    -> [{p['execution_tier']}] 组={get_correlation_group(p['market'])} | "
            f"{p['market'].upper()} · {p['selection_label']} | raw_p={p['raw_model_prob']:.4f}, "
            f"mkt_p={p['market_fair_prob']:.4f}, decision_p={p['model_prob']:.4f} | 注码={p['stake']:.1f}"
        )
    assert len(audit_b.accepted_picks) == 3
    assert audit_b.scaled_matches == 1, "三组合计超 300.0 应触发单场 3.0% 等比缩放"
    assert {get_correlation_group(p["market"]) for p in audit_b.accepted_picks} == {"DIRECTION", "GOALS", "EXOTIC"}
    assert abs(tot_stake_b - round(bankroll * MATCH_TOTAL_MAX_BANKROLL_PCT, 1)) <= 0.1

    # 4. 账本入库锁核验：保护已入库历史 PENDING 单绝不篡改 + 剩余敞口等比缩放 + 满额拦截 + 0 达标空结果兜底
    print("\n" + "-" * 78)
    print("[4/4] 离线沙盒入库测试：保护已存在 PENDING 单不篡改 + 剩余额度缩放 + 满额拦截")
    print("-" * 78)
    with tempfile.TemporaryDirectory() as tmp_dir:
        sb_db = Path(tmp_dir) / "step2_sandbox.db"
        with BetLedgerStore(sb_db, cloud_sync=False) as sb_store:
            # 先在账本锁定一笔 12-08 阿森纳 vs 切尔西 的历史 PENDING 单（1X2 H，注码 210.0，占用 DIRECTION 组，剩余额度 90.0）
            orig_bid = sb_store.record_bet(
                kickoff_time=datetime(2026, 12, 8, 22, 0),
                league_pool="E0",
                competition="英超",
                home_team="阿森纳",  # 中文队名，测试与英文 Arsenal 跨语种同场识别！
                away_team="切尔西",
                market="1x2",
                selection_code="H",
                selection_label="主胜 (1)",
                line=None,
                model_prob=0.61,
                fair_odds=1.64,
                taken_odds=1.95,
                stake=210.0,
                raw_model_prob=0.61,
                market_fair_prob=0.50,
                sync_cloud=False,
            )
            # 再打入英文 Arsenal vs Chelsea 的 2 笔未缩放候选（AH 200.0 + OU 160.0）：
            # AH 因 DIRECTION 组已锁定被跳过；OU (160.0 > 剩余 90.0) 在剩余 90.0 额度内等比缩至 90.0，总敞口恰好满 300.0！
            lock_res = sb_store.record_signals_with_risk_lock(
                [
                    {
                        "kickoff_time": datetime(2026, 12, 8, 22, 0),
                        "league_pool": "E0",
                        "competition": "英超",
                        "home_team": "Arsenal",
                        "away_team": "Chelsea",
                        "market": "ah",
                        "selection_code": "home",
                        "selection_label": "主队 -0.5",
                        "line": -0.5,
                        "raw_model_prob": 0.6261,
                        "market_fair_prob": 0.495,
                        "model_prob": 0.6261,
                        "fair_odds": 1.597,
                        "taken_odds": 1.96,
                        "ev_at_placement": 0.2272,
                        "stake": 200.0,
                    },
                    {
                        "kickoff_time": datetime(2026, 12, 8, 22, 0),
                        "league_pool": "E0",
                        "competition": "英超",
                        "home_team": "Arsenal",
                        "away_team": "Chelsea",
                        "market": "ou",
                        "selection_code": "over",
                        "selection_label": "大球 Over 2.5",
                        "line": 2.5,
                        "raw_model_prob": 0.554,
                        "market_fair_prob": 0.388,
                        "model_prob": 0.4378,
                        "fair_odds": 2.284,
                        "taken_odds": 2.50,
                        "ev_at_placement": 0.0945,
                        "stake": 160.0,
                    },
                ],
                bankroll=bankroll,
                sync_cloud=False,
            )
            print("  首次追加信号入账日志（已有 210.0 PENDING 锁定单，剩余额度 90.0）:")
            for lg in lock_res.logs:
                print(f"    * {lg}")

            df_now = sb_store.list_dataframe()
            orig_row = df_now[df_now["bet_id"] == orig_bid].iloc[0]
            assert float(orig_row["stake"]) == 210.0, "严禁静默修改已有 PENDING 单的注码！"
            assert orig_row["market"] == "1x2", "严禁替换已有 PENDING 单！"
            tot_match_exposure = round(float(df_now["stake"].sum()), 1)
            print(
                f"  入库后核验: 原 PENDING 单 #{orig_bid} 注码仍为 {orig_row['stake']:.1f} (零篡改) | "
                f"新增 {len(lock_res.accepted_picks)} 单 (缩放后注码 {lock_res.accepted_picks[0]['stake']:.1f}) | "
                f"同场总待开敞口 = {tot_match_exposure:.1f} / {bankroll*0.03:.1f}"
            )
            assert tot_match_exposure == 300.0

            # 此时该场已满 300.0 (剩余额度 0.0)，再打入未被占用的 EXOTIC 组新信号应触发『单场3%敞口满额拦截』！
            full_block_res = sb_store.record_signals_with_risk_lock(
                [
                    {
                        "kickoff_time": datetime(2026, 12, 8, 22, 0),
                        "league_pool": "E0",
                        "competition": "英超",
                        "home_team": "Arsenal",
                        "away_team": "Chelsea",
                        "market": "crs",
                        "selection_code": "2-0",
                        "selection_label": "波胆 2-0",
                        "line": None,
                        "model_prob": 0.14,
                        "fair_odds": 7.14,
                        "taken_odds": 9.00,
                        "ev_at_placement": 0.26,
                        "min_ev_required": 0.10,
                        "stake": 80.0,
                    }
                ],
                bankroll=bankroll,
                sync_cloud=False,
            )
            assert len(full_block_res.accepted_picks) == 0
            assert full_block_res.dropped_by_exposure == 1
            for lg in full_block_res.logs:
                print(f"    * {lg}")

    # 5. 验证 0 达标信号空结果兜底
    out_zero = svc.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        live_1x2=(1.55, 3.90, 5.80),  # 全部低于模型公平价，0 笔达标
        live_ah_line=-1.0,
        live_ah_odds=(1.75, 1.95),
        live_ou_line=2.5,
        live_ou_odds=(1.75, 1.95),
        bankroll=bankroll,
    )
    empty_picks = build_match_confident_picks(
        out_zero,
        kickoff_time=datetime(2026, 12, 10, 20, 0),
        league_pool="E0",
        competition="英超",
        bankroll=bankroll,
        include_multi_categories=True,
    )
    assert empty_picks == []
    print("  0 达标买点空结果兜底核验: 返回空列表 [] 无异常 [PASS]")
    print("\n✅ Step 2 全部风控、先验融合、动态门槛与双轨隔离离线自测 100% 通过！")


if __name__ == "__main__":
    main()
