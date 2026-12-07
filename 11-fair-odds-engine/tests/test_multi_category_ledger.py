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


def test_sync_fixtures_targeted_saves_quota_and_merges_cache(monkeypatch, tmp_path: Path) -> None:
    """仅刷新勾选的今晚意甲 2 场时：带紧缩 UTC 时间窗、不抹掉旧缓存、不碰次日其它联赛、不污染次日未勾选场次。"""
    from dataclasses import dataclass
    from src.data.odds_autofill import TheOddsAPIClient

    @dataclass
    class _StubFx:
        competition: str
        home_team: str
        away_team: str
        kickoff_time: datetime

    called_urls: list[tuple[str, dict]] = []

    class _MockResp:
        status_code = 200
        headers = {"x-requests-remaining": "488"}

        def raise_for_status(self) -> None:
            pass

        def json(self):
            return [
                {
                    "id": "ev_juve",
                    "home_team": "Juventus",
                    "away_team": "Udinese",
                    "commence_time": "2026-12-06T17:00:00Z",
                    "bookmakers": [
                        {
                            "key": "pinnacle",
                            "markets": [
                                {
                                    "key": "h2h",
                                    "outcomes": [
                                        {"name": "Juventus", "price": 1.50},
                                        {"name": "Draw", "price": 4.20},
                                        {"name": "Udinese", "price": 7.20},
                                    ],
                                }
                            ],
                        }
                    ],
                },
                {
                    "id": "ev_venezia_tomorrow",
                    "home_team": "Venezia",
                    "away_team": "Sassuolo",
                    "commence_time": "2026-12-07T17:30:00Z",
                    "bookmakers": [],
                },
            ]

    def fake_get(url: str, params=None, timeout=12):
        called_urls.append((url, dict(params or {})))
        return _MockResp()

    monkeypatch.setattr("src.data.odds_autofill.requests.get", fake_get)

    client = TheOddsAPIClient(tmp_path, api_key="test_key_123")
    # 仅勾选今晚的『尤文图斯 vs 乌迪内斯』，不勾明晚『威尼斯 vs 萨索洛』或『法乙』
    sel = [_StubFx("意甲", "尤文图斯", "乌迪内斯", datetime(2026, 12, 7, 1, 0))]
    res = client.sync_fixtures_targeted(sel, force_refresh=True)

    assert len(called_urls) == 1
    assert "soccer_italy_serie_a" in called_urls[0][0]
    assert "commenceTimeFrom" in called_urls[0][1]
    assert "commenceTimeTo" in called_urls[0][1]
    assert res["matched_fixtures"] == 1
    assert res["remaining"] == "488"

    # 验证只缓存了勾选的尤文图斯，未混入未勾选的明晚威尼斯
    assert client.lookup_cached_only("尤文图斯", "乌迪内斯") is not None
    assert client.lookup_cached_only("威尼斯", "萨索洛") is None


def test_hafu_ft_mismatch_short_circuit_and_espn_ht_extraction() -> None:
    """无半场比分时全场不符直接判负（全场0:0直接推知半场0:0），且 ESPN linescores/details 可提取上半场比分。"""
    from src.data.overseas_scores import parse_espn_scoreboard_events

    # 1. 无半场比分但全场已不符 -> 100% 确定 LOSS（覆盖拉齐奥 2:2 买 hh、前进之鹰 3:2 买 aa、纽卡 0:1 买 hh）
    assert settle_single_bet("hafu", "hh", None, 2.80, 100.0, 2, 2, None, None) == (-100.0, "LOSS")
    assert settle_single_bet("hafu", "aa", None, 2.40, 100.0, 3, 2, None, None) == (-100.0, "LOSS")
    assert settle_single_bet("hafu", "hh", None, 2.60, 100.0, 0, 1, None, None) == (-100.0, "LOSS")
    # 全场 0:0 必然半场 0:0 -> dd 全赢
    assert settle_single_bet("hafu", "dd", None, 4.50, 100.0, 0, 0, None, None) == (350.0, "WIN")
    # 全场相符但半场未知（如全场 3:2 买 hh/dh/ah）-> 仍保持 None 待补半场比分
    assert settle_single_bet("hafu", "hh", None, 2.80, 100.0, 3, 2, None, None) is None

    # 2. ESPN linescores 与 details 上半场比分提取
    mock_espn = {
        "events": [
            {
                "id": "7001",
                "date": "2026-12-06T14:00Z",
                "status": {"type": {"completed": True}},
                "competitions": [
                    {
                        "competitors": [
                            {
                                "homeAway": "home",
                                "score": "2",
                                "team": {"id": "10", "displayName": "Lazio"},
                                "linescores": [{"value": 1.0, "period": 1}, {"value": 1.0, "period": 2}],
                            },
                            {
                                "homeAway": "away",
                                "score": "2",
                                "team": {"id": "20", "displayName": "Atalanta"},
                                "linescores": [{"value": 0.0, "period": 1}, {"value": 2.0, "period": 2}],
                            },
                        ]
                    }
                ],
            }
        ]
    }
    parsed = parse_espn_scoreboard_events(mock_espn, "ita.1")
    assert len(parsed) == 1
    assert parsed[0][3:7] == (2, 2, 1, 0)

    # 3. 验证无 linescores、仅含 details 进球分钟数时也能提取半场比分（不抛 NameError）
    mock_espn_details_only = {
        "events": [
            {
                "id": "7002",
                "date": "2026-12-06T15:15Z",
                "status": {"type": {"completed": True}},
                "competitions": [
                    {
                        "competitors": [
                            {"homeAway": "home", "score": "1", "team": {"id": "11", "displayName": "Athletic Club"}},
                            {"homeAway": "away", "score": "1", "team": {"id": "22", "displayName": "Real Madrid"}},
                        ],
                        "details": [
                            {"scoringPlay": True, "team": {"id": "11"}, "clock": {"displayValue": "38'"}},
                            {"scoringPlay": True, "team": {"id": "22"}, "clock": {"displayValue": "78'"}},
                        ],
                    }
                ],
            }
        ]
    }
    parsed2 = parse_espn_scoreboard_events(mock_espn_details_only, "esp.1")
    assert len(parsed2) == 1
    assert parsed2[0][3:7] == (1, 1, 1, 0)
