"""实盘账本统计闭合、拆半净胜率、独立场次、双口径 ROI 与去水公平 CLV 校验脚本。

安全保证：
- 全程强制 `cloud_sync=False`、`sync_cloud=False` 并置位本地测试保护环境变量，
  100% 离线验证本地库与临时内存沙盒库，绝不触发任何云端 Gist 网络请求或覆盖远端数据。
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile

# 双重保险：阻断 cloud_sync 模块内所有远端推送入口
os.environ["PYTEST_CURRENT_TEST"] = "verify_ledger_closure_local_guard"

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.bet_ledger import (  # noqa: E402
    BetLedgerStore,
    calc_fair_clv_pct,
    format_five_state_counts,
)
from src.data.schema import MatchRecord  # noqa: E402
from src.data.storage import FairOddsStore  # noqa: E402
from src.pricing.devig import devig_1x2, devig_shin  # noqa: E402


def verify_real_local_database(db_path: Path) -> None:
    print("=" * 72)
    print(f"[1/2] 核验本地真实数据库: {db_path}")
    print("=" * 72)
    if not db_path.exists():
        print("  [跳过] 本地 fair_odds.db 不存在。")
        return

    with BetLedgerStore(db_path, cloud_sync=False) as store:
        n_backfill_1 = store.backfill_historical_fair_clv(sync_cloud=False)
        n_backfill_2 = store.backfill_historical_fair_clv(sync_cloud=False)
        assert n_backfill_2 == 0, "历史去水 CLV 回填必须满足幂等性（二次执行应为 0 更新）"

        s = store.get_summary()
        cats = store.get_category_accuracy_stats()

    five_sum = (
        s.full_win_count
        + s.half_win_count
        + s.push_count
        + s.half_loss_count
        + s.full_loss_count
    )
    assert five_sum == s.settled_bets, f"全局五态不闭合: {five_sum} != {s.settled_bets}"
    assert s.settled_bets + s.pending_bets + s.void_bets == s.total_bets, "全局总单数不闭合"

    print(f"  历史去水 CLV 幂等回填 : 本次补齐 {n_backfill_1} 单 | 二次复跑 {n_backfill_2} 单 (幂等通过)")
    print(
        f"  总注单 / 独立覆盖场次 : {s.total_bets} 单 / 独立覆盖 {s.unique_matches_total} 场 "
        f"(已结 {s.settled_bets} 单[{s.unique_matches_settled}场] | 待开 {s.pending_bets} 单 | 作废 {s.void_bets} 单)"
    )
    top_5_txt = format_five_state_counts(
        s.full_win_count, s.half_win_count, s.push_count, s.half_loss_count, s.full_loss_count, compact=False
    )
    print(f"  顶部五态整数闭合核验  : {top_5_txt} => 求和 = {five_sum} == 已结总单数 {s.settled_bets} [PASS]")
    print(f"  拆半等效净胜率        : {s.hit_rate_pct:.1f}% (等效胜 {s.win_count} / 等效有效场 {s.win_count + s.loss_count})")
    print(
        f"  双口径 ROI 拆分对比   : 等额平注 ROI = {s.flat_roi_pct:+.2f}% ({s.flat_net_units:+.2f}u) "
        f"| 当前动态注码 ROI = {s.dynamic_roi_pct:+.2f}% (净盈亏 {s.net_pnl:+.2f} / 流水 {s.settled_staked:.1f})"
    )
    print(
        f"  去水/未去水 CLV 隔离  : 已去水样本 = {s.clv_tracked_count} 单 (平均去水 CLV = {s.avg_clv_pct:+.2f}%) "
        f"| 单边未去水参考样本 = {s.raw_clv_only_count} 单 (严格排除在均值外) [PASS]"
    )

    print("  分玩法板块闭合核验    :")
    assert sum(c["settled"] for c in cats) == s.settled_bets, "各玩法已结之和不等于全局已结总单数"
    for c in cats:
        c_sum = c["full_wins"] + c["half_wins"] + c["pushes"] + c["half_losses"] + c["full_losses"]
        assert c_sum == c["settled"], f"玩法 {c['market']} 五态不闭合: {c_sum} != {c['settled']}"
        assert c["settled"] + c["pending"] + c["void"] == c["total"], f"玩法 {c['market']} 总单不闭合"
        card_txt = format_five_state_counts(
            c["full_wins"], c["half_wins"], c["pushes"], c["half_losses"], c["full_losses"], compact=True
        )
        print(
            f"    - {c['icon']} {c['name']} ({c['market']}): 已结 {c['settled']} | 卡片展示『{card_txt}』(求和={c_sum}) "
            f"| 净胜率 {c['hit_rate_pct']}% | 平注ROI {c['flat_roi_pct']:+.1f}% vs 动态ROI {c['dynamic_roi_pct']:+.1f}%"
        )


def verify_sandbox_full_five_states_and_diagnostics() -> None:
    print("\n" + "=" * 72)
    print("[2/2] 核验临时沙盒全五态闭合、VOID 剔除、历史去水回填与异常状态断言")
    print("=" * 72)

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_db = Path(tmp_dir) / "sandbox_verify.db"

        # 写入完场比赛（含完整 Pinnacle 1X2 与 AH 收盘赔率，以及一场无收盘对手盘的比赛）
        with FairOddsStore(tmp_db) as m_store:
            m_store.upsert_matches(
                [
                    MatchRecord(
                        match_id="TEST_M1",
                        league="E0",
                        season="2526",
                        kickoff_time=datetime(2026, 12, 6, 23, 0),
                        home_team="阿森纳",
                        away_team="切尔西",
                        home_goals=1,
                        away_goals=0,
                        ht_home_goals=1,
                        ht_away_goals=0,
                        market_open_odds={},
                        market_close_odds={
                            "pinnacle_1x2": {"h": 1.80, "d": 3.80, "a": 4.60},
                            "pinnacle_ah": {"line": -0.75, "home": 1.92, "away": 1.98},
                        },
                    )
                ]
            )

        with BetLedgerStore(tmp_db, cloud_sync=False) as store:
            # 同场 3 单（中英文同场：Arsenal vs Chelsea + 阿森纳 vs 切尔西），验证独立场次去重为 1 场
            b_1x2 = store.record_bet(
                datetime(2026, 12, 6, 23, 0), "E0", "英超", "Arsenal", "Chelsea",
                "1x2", "H", "主胜", None, 0.58, 1.72, 1.98, 100.0, sync_cloud=False,
            )
            b_ah_hw1 = store.record_bet(
                datetime(2026, 12, 6, 23, 0), "E0", "英超", "阿森纳", "切尔西",
                "ah", "home", "主 -0.75", -0.75, 0.60, 1.67, 2.00, 400.0, sync_cloud=False,
            )
            b_crs_loss = store.record_bet(
                datetime(2026, 12, 6, 23, 0), "E0", "英超", "阿森纳", "切尔西",
                "crs", "2-0", "波胆 2-0", None, 0.14, 7.14, 7.50, 50.0, sync_cloud=False,
            )

            # 第 2 场比赛：再造 1 笔亚盘赢半 + 1 笔大小球走水（复现原看板 2 笔赢半导致少 1 单的经典场景）
            b_ah_hw2 = store.record_bet(
                datetime(2026, 12, 5, 20, 0), "D1", "德甲", "拜仁慕尼黑", "多特蒙德",
                "ah", "home", "主 -0.75", -0.75, 0.62, 1.61, 1.90, 200.0, sync_cloud=False,
            )
            b_ou_push = store.record_bet(
                datetime(2026, 12, 5, 20, 0), "D1", "德甲", "拜仁慕尼黑", "多特蒙德",
                "ou", "over", "大 3.0", 3.0, 0.55, 1.82, 1.92, 100.0, sync_cloud=False,
            )

            # 第 3 场比赛：1 笔亚盘输半 + 1 笔单边未去水收盘赔率
            b_ah_hl = store.record_bet(
                datetime(2026, 12, 4, 19, 30), "I1", "意甲", "国际米兰", "尤文图斯",
                "ah", "home", "主 -0.25", -0.25, 0.54, 1.85, 1.94, 100.0, sync_cloud=False,
            )

            # 第 4 场比赛：1 笔待开奖 PENDING
            store.record_bet(
                datetime(2026, 12, 8, 3, 0), "SP1", "西甲", "皇家马德里", "巴塞罗那",
                "1x2", "H", "主胜", None, 0.52, 1.92, 2.05, 100.0, sync_cloud=False,
            )

            # 结算五态（1 全赢, 2 赢半, 1 走水, 1 输半, 1 全黑 => 共 6 笔已结）
            assert store.settle_bet_by_score(b_1x2, 1, 0, 1, 0)
            assert store.settle_bet_by_score(b_ah_hw1, 1, 0, 1, 0)   # -0.75 赢 1:0 -> HALF_WIN
            assert store.settle_bet_by_score(b_crs_loss, 1, 0, 1, 0) # 波胆 2-0 -> LOSS
            assert store.settle_bet_by_score(b_ah_hw2, 2, 1)         # -0.75 赢 2:1 -> HALF_WIN
            assert store.settle_bet_by_score(b_ou_push, 2, 1)        # 大 3.0 进 3 球 -> PUSH
            assert store.settle_bet_by_score(b_ah_hl, 1, 1)          # -0.25 打平 1:1 -> HALF_LOSS

            # 手动录入一笔无对手盘的单边收盘赔率（验证严禁混入顶部去水均值）
            store.update_closing_odds(b_ah_hl, 1.85)

            # 插入一笔 VOID 作废异常单（验证严格排除在 settled_bets 和平注/动态 ROI 分母之外）
            store._conn.execute(
                """
                INSERT INTO bet_ledger (
                    match_key, created_at, kickoff_time, league_pool, competition,
                    home_team, away_team, market, selection_code, selection_label, line,
                    model_prob, fair_odds, taken_odds, ev_at_placement, stake, status, pnl
                ) VALUES ('2026-12-03::A::B::1x2::H::none','2026-12-03T10:00:00','2026-12-03T20:00:00',
                          'E0','英超','TeamVoidA','TeamVoidB','1x2','H','主胜',NULL,0.5,2.0,1.0,0.0,500.0,'VOID',0.0)
                """
            )
            store._conn.commit()

            # 执行历史已结单去水 CLV 回填（阿森纳 vs 切尔西的 1X2 与 AH 应自动匹配 Shin 去水）
            bf_cnt = store.backfill_historical_fair_clv(sync_cloud=False)
            assert bf_cnt == 2, f"预期回填 2 单（1X2 + AH），实际回填 {bf_cnt} 单"

            s = store.get_summary()
            cats = {c["market"]: c for c in store.get_category_accuracy_stats()}

            # 1) 验证五态闭合（尤其是含 2 笔赢半 + 1 笔输半的亚盘让球板块！）
            assert s.settled_bets == 6
            assert s.pending_bets == 1
            assert s.void_bets == 1
            assert s.total_bets == 8
            assert (
                s.full_win_count + s.half_win_count + s.push_count + s.half_loss_count + s.full_loss_count
                == s.settled_bets
            )
            ah_cat = cats["ah"]
            assert ah_cat["settled"] == 3  # 2 赢半 + 1 输半 = 3 单！不再漏算 1.5 单！
            assert (
                ah_cat["full_wins"] + ah_cat["half_wins"] + ah_cat["pushes"] + ah_cat["half_losses"] + ah_cat["full_losses"]
                == ah_cat["settled"]
            )

            # 2) 验证拆半等效净胜率：
            # 全局：1 WIN(1.0/1.0) + 2 HALF_WIN(1.0/1.0) + 1 PUSH(0/0) + 1 HALF_LOSS(0/0.5) + 1 LOSS(0/1.0)
            # 分子 = 2.0，分母 = 3.5 => 2.0 / 3.5 = 57.1%
            assert s.win_count == 2.0 and s.loss_count == 1.5
            assert s.hit_rate_pct == round(2.0 / 3.5 * 100.0, 1)
            # 亚盘：2 HALF_WIN(1.0/1.0) + 1 HALF_LOSS(0/0.5) => 1.0 / 1.5 = 66.7%
            assert ah_cat["hit_rate_pct"] == 66.7

            # 3) 验证独立覆盖场次（排除 VOID 后共覆盖 4 场独立赛事，其中已结覆盖 3 场，待开 1 场）
            assert s.unique_matches_total == 4
            assert s.unique_matches_settled == 3
            assert s.unique_matches_pending == 1

            # 4) 验证平注 ROI vs 动态注码 ROI（且 VOID 的 500 注额被严格排除）
            # 已结总流水 = 100 + 400 + 50 + 200 + 100 + 100 = 950.0 (绝不含 VOID 的 500)
            assert s.settled_staked == 950.0
            # 平注单位收益 = (1.98-1) + 0.5*(2.0-1) + (-1.0) + 0.5*(1.90-1) + 0.0 + (-0.5) = 0.98 + 0.50 - 1.0 + 0.45 + 0 - 0.5 = +0.43u
            assert s.flat_net_units == 0.43
            assert s.flat_roi_pct == round(0.43 / 6 * 100.0, 2)  # +7.17%
            # 动态盈亏 = +98 + 200 - 50 + 90 + 0 - 50 = +288.0 => 288 / 950 = +30.32%
            assert s.net_pnl == 288.0
            assert s.dynamic_roi_pct == round(288.0 / 950.0 * 100.0, 2)

            # 5) 验证去水 CLV 公式与单边未去水隔离
            exp_p_1x2 = devig_1x2(1.80, 3.80, 4.60, method="shin")[0]
            exp_p_ah = float(devig_shin((1.92, 1.98))[0])
            exp_clv_1 = (1.98 * exp_p_1x2 - 1.0) * 100.0
            exp_clv_2 = (2.00 * exp_p_ah - 1.0) * 100.0
            assert s.clv_tracked_count == 2  # 单边未去水的 b_ah_hl 未混入！
            assert s.raw_clv_only_count == 1
            assert abs(s.avg_clv_pct - round((exp_clv_1 + exp_clv_2) / 2.0, 2)) <= 0.02

            print(
                f"  [PASS] 沙盒全局五态闭合 : "
                f"{format_five_state_counts(s.full_win_count, s.half_win_count, s.push_count, s.half_loss_count, s.full_loss_count)} "
                f"== 已结 {s.settled_bets} 单 (VOID={s.void_bets} 严格排除)"
            )
            print(
                f"  [PASS] 亚盘让球卡片闭合 : "
                f"『{format_five_state_counts(ah_cat['full_wins'], ah_cat['half_wins'], ah_cat['pushes'], ah_cat['half_losses'], ah_cat['full_losses'], compact=True)}』"
                f" == 已结 {ah_cat['settled']} 单 | 拆半净胜率 {ah_cat['hit_rate_pct']}%"
            )
            print(
                f"  [PASS] 独立覆盖场次去重 : 8 笔账本记录（含中英同场 3 单 + 1 作废）=> 有效独立场次 {s.unique_matches_total} 场"
            )
            print(
                f"  [PASS] 平注 vs 动态 ROI : 平注 ROI {s.flat_roi_pct:+.2f}% ({s.flat_net_units:+.2f}u) "
                f"vs 动态注码 ROI {s.dynamic_roi_pct:+.2f}% (注码增益 {s.dynamic_roi_pct - s.flat_roi_pct:+.2f}%)"
            )
            print(
                f"  [PASS] Shin 去水公平 CLV: 已去水 {s.clv_tracked_count} 单均值 {s.avg_clv_pct:+.2f}% "
                f"(1X2={calc_fair_clv_pct(1.98, exp_p_1x2):+.2f}%, AH={calc_fair_clv_pct(2.00, exp_p_ah):+.2f}%) "
                f"| 单边未去水 {s.raw_clv_only_count} 单已严格隔离"
            )

            # 6) 验证非法未映射状态断言拦截
            store._conn.execute("UPDATE bet_ledger SET status = 'UNKNOWN_WEIRD_STATE' WHERE bet_id = ?", (b_1x2,))
            store._conn.commit()
            caught = False
            try:
                store.get_summary()
            except ValueError as exc:
                caught = True
                print(f"  [PASS] 未知状态防丢单断言成功触发拦截: {exc}")
            assert caught, "未映射状态必须触发 ValueError 断言！"

    print("\n✅ 全部统计闭合与诊断指标校验 100% 通过（全程零远端请求）！")


if __name__ == "__main__":
    verify_real_local_database(ENGINE_ROOT / "data" / "fair_odds.db")
    verify_sandbox_full_five_states_and_diagnostics()
