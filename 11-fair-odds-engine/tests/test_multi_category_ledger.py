"""全维度七大预测类别（胜平负/亚盘/让球/大小球/总进球/半全场/精确比分）入账、自动结算与分类准确率矩阵单测。"""

from datetime import datetime
from pathlib import Path

from src.backtest.bet_ledger import BetLedgerStore, settle_single_bet
from src.engine_service import FairOddsPricingService, build_match_confident_picks


def test_settle_ttg_crs_hafu_and_category_accuracy_stats(tmp_path: Path) -> None:
    # 1. 验证总进球 (ttg) 与精确比分 (crs) 结算规则
    assert settle_single_bet("ttg", "2-3", None, 2.00, 100.0, 2, 1) == (100.0, "WIN")
    assert settle_single_bet("ttg", "2-3", None, 2.00, 100.0, 3, 1) == (-100.0, "LOSS")
    assert settle_single_bet("ttg", "4+", None, 2.60, 100.0, 2, 2) == (160.0, "WIN")
    assert settle_single_bet("ttg", "7+", None, 15.0, 50.0, 4, 3) == (700.0, "WIN")
    assert settle_single_bet("crs", "2-1", None, 8.50, 50.0, 2, 1) == (375.0, "WIN")
    assert settle_single_bet("crs", "2-1", None, 8.50, 50.0, 1, 1) == (-50.0, "LOSS")

    # 2. 验证批量写入多维度注单 + 手动带半场比分结算 + 分类准确率统计
    db_p = tmp_path / "ledger_multi.db"
    ko = datetime(2026, 12, 6, 22, 0)
    with BetLedgerStore(db_p, cloud_sync=False) as store:
        n = store.record_many_bets(
            [
                {
                    "kickoff_time": ko,
                    "league_pool": "E0",
                    "competition": "英超",
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "market": "1x2",
                    "selection_code": "H",
                    "selection_label": "主胜 (1)",
                    "line": None,
                    "model_prob": 0.62,
                    "fair_odds": 1.61,
                    "taken_odds": 1.75,
                    "stake": 100.0,
                },
                {
                    "kickoff_time": ko,
                    "league_pool": "E0",
                    "competition": "英超",
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "market": "ttg",
                    "selection_code": "2-3",
                    "selection_label": "总进球 2-3球",
                    "line": None,
                    "model_prob": 0.49,
                    "fair_odds": 2.04,
                    "taken_odds": 1.98,
                    "stake": 100.0,
                },
                {
                    "kickoff_time": ko,
                    "league_pool": "E0",
                    "competition": "英超",
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "market": "hafu",
                    "selection_code": "hh",
                    "selection_label": "半全场 胜胜 (1/1)",
                    "line": None,
                    "model_prob": 0.36,
                    "fair_odds": 2.78,
                    "taken_odds": 2.65,
                    "stake": 100.0,
                },
                {
                    "kickoff_time": ko,
                    "league_pool": "E0",
                    "competition": "英超",
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "market": "crs",
                    "selection_code": "2-0",
                    "selection_label": "波胆 2-0",
                    "line": None,
                    "model_prob": 0.13,
                    "fair_odds": 7.69,
                    "taken_odds": 7.00,
                    "stake": 50.0,
                },
            ]
        )
        assert n == 4

        # 赛果：全场 2:1，半场 1:0 -> 1x2 赢、ttg(2-3) 赢、hafu(hh) 赢、crs(2-0) 输
        for bid in (1, 2, 3, 4):
            assert store.settle_bet_by_score(bid, 2, 1, 1, 0) is True

        cat_stats = {c["market"]: c for c in store.get_category_accuracy_stats()}
        assert cat_stats["1x2"]["hit_rate_pct"] == 100.0
        assert cat_stats["ttg"]["hit_rate_pct"] == 100.0
        assert cat_stats["hafu"]["hit_rate_pct"] == 100.0
        assert cat_stats["crs"]["hit_rate_pct"] == 0.0


def test_build_match_confident_picks_generates_multiple_categories() -> None:
    engine_root = Path(__file__).resolve().parents[1]
    svc = FairOddsPricingService(engine_root / "data")
    out = svc.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        live_1x2=(2.05, 3.60, 3.80),
        live_ah_line=-0.5,
        live_ah_odds=(2.02, 1.88),
        live_ou_line=2.5,
        live_ou_odds=(1.95, 1.95),
        bankroll=10000.0,
    )
    picks = build_match_confident_picks(
        out,
        kickoff_time=datetime(2026, 12, 7, 0, 30),
        league_pool="E0",
        competition="英超",
        include_multi_categories=True,
    )
    # 突破单场仅限1条限制，自动提取多项高信心预测（如盘口正EV、总进球、半全场、波胆等）
    assert len(picks) >= 2
    markets = {p["market"] for p in picks}
    assert len(markets) >= 2
