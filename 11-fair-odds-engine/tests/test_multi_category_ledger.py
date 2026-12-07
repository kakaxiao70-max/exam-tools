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
    """验证进球先验融合(w=0.30)+动态EV门槛拦截+同场三组相关性去重，以及跨三组多高价值盘口同时入选与3%总敞口封顶。"""
    from src.pricing.risk_policy import TIER_LIVE_CORE, TIER_SHADOW_LAB, get_correlation_group

    engine_root = Path(__file__).resolve().parents[1]
    svc = FairOddsPricingService(engine_root / "data")

    # 场景 1：同向 1X2 与 AH 同时正 EV 时仅保留最高 EV 1 单；OU 2.5 @ 1.95/1.95 经 0.30 融合后 EV < 4.0% 被动态门槛拦截；无虚拟负 EV 凑单
    out_strict = svc.price_match(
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
    picks_strict = build_match_confident_picks(
        out_strict,
        kickoff_time=datetime(2026, 12, 7, 0, 30),
        league_pool="E0",
        competition="英超",
        include_multi_categories=True,
    )
    assert len(picks_strict) == 1
    assert picks_strict[0]["market"] == "1x2"
    assert picks_strict[0]["execution_tier"] == TIER_LIVE_CORE
    assert picks_strict[0]["stake"] <= 200.0  # 单注 <= 2.0%

    # 场景 2：当胜负组、进球组、高赔衍生组均存在突破动态 vig 门槛的真实盘口时，每组最多保留 1 单（共 3 单），总注码 <= 3.0% (300.0)
    out_multi = svc.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        live_1x2=(2.05, 3.60, 3.80),
        live_ah_line=-0.5,
        live_ah_odds=(2.10, 1.82),
        live_ou_line=2.5,
        live_ou_odds=(2.45, 1.60),
        hafu_odds={
            "hh": 3.30, "dh": 5.00, "ah": 22.0,
            "hd": 13.0, "dd": 5.00, "da": 7.20,
            "ha": 30.0, "ad": 13.0, "aa": 5.80,
        },
        bankroll=10000.0,
    )
    picks_multi = build_match_confident_picks(
        out_multi,
        kickoff_time=datetime(2026, 12, 7, 0, 30),
        league_pool="E0",
        competition="英超",
        include_multi_categories=True,
    )
    assert len(picks_multi) == 3
    groups = {get_correlation_group(p["market"]) for p in picks_multi}
    assert groups == {"DIRECTION", "GOALS", "EXOTIC"}
    tiers = {p["execution_tier"] for p in picks_multi}
    assert tiers == {TIER_LIVE_CORE, TIER_SHADOW_LAB}
    assert round(sum(float(p["stake"]) for p in picks_multi), 1) <= 300.0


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


def test_five_state_closure_dual_roi_fair_clv_backfill_and_void_isolation(tmp_path: Path) -> None:
    """验证五态整数闭合、拆半净胜率、独立覆盖场次、平注/动态双 ROI、历史去水 CLV 回填与单边未去水隔离、未知状态断言。"""
    import pytest
    from src.data.schema import MatchRecord
    from src.data.storage import FairOddsStore
    from src.pricing.devig import devig_shin

    db_p = tmp_path / "closure_diag.db"
    with FairOddsStore(db_p) as m_store:
        m_store.upsert_matches(
            [
                MatchRecord(
                    match_id="M_AH_CLOSE",
                    league="E0",
                    season="2526",
                    kickoff_time=datetime(2026, 12, 6, 20, 0),
                    home_team="阿森纳",
                    away_team="切尔西",
                    home_goals=1,
                    away_goals=0,
                    market_open_odds={},
                    market_close_odds={"pinnacle_ah": {"line": -0.75, "home": 1.90, "away": 2.00}},
                )
            ]
        )

    with BetLedgerStore(db_p, cloud_sync=False) as store:
        # 复现 2 笔赢半导致旧版红+走+黑比已结少 1 单的场景，并测试同场双语去重
        b1 = store.record_bet(
            datetime(2026, 12, 6, 20, 0), "E0", "英超", "Arsenal", "Chelsea",
            "ah", "home", "主 -0.75", -0.75, 0.60, 1.67, 2.02, 300.0, sync_cloud=False,
        )
        b2 = store.record_bet(
            datetime(2026, 12, 6, 20, 0), "E0", "英超", "阿森纳", "切尔西",
            "1x2", "H", "主胜", None, 0.58, 1.72, 1.90, 100.0, sync_cloud=False,
        )
        b3 = store.record_bet(
            datetime(2026, 12, 5, 21, 0), "D1", "德甲", "拜仁慕尼黑", "多特蒙德",
            "ah", "home", "主 -0.75", -0.75, 0.61, 1.64, 1.96, 200.0, sync_cloud=False,
        )
        b4 = store.record_bet(
            datetime(2026, 12, 4, 21, 0), "I1", "意甲", "国际米兰", "那不勒斯",
            "ah", "home", "主 -0.25", -0.25, 0.54, 1.85, 1.92, 100.0, sync_cloud=False,
        )
        b5 = store.record_bet(
            datetime(2026, 12, 3, 21, 0), "F1", "法甲", "巴黎圣曼", "马赛",
            "ou", "over", "大 2.0", 2.0, 0.55, 1.82, 1.88, 100.0, sync_cloud=False,
        )

        store.settle_bet_by_score(b1, 1, 0)  # HALF_WIN
        store.settle_bet_by_score(b2, 1, 0)  # WIN
        store.settle_bet_by_score(b3, 2, 1)  # HALF_WIN
        store.settle_bet_by_score(b4, 0, 0)  # HALF_LOSS
        store.settle_bet_by_score(b5, 1, 1)  # PUSH

        # b4 仅录入单边收盘赔率，不得混入去水均值
        store.update_closing_odds(b4, 1.85)
        # 幂等历史回填：b1 命中 pinnacle_ah (-0.75: 1.90 / 2.00)
        assert store.backfill_historical_fair_clv(sync_cloud=False) == 1
        assert store.backfill_historical_fair_clv(sync_cloud=False) == 0

        # 注入 1 笔 VOID 单，验证严格排除在 settled_bets 和 ROI 分母外
        store._conn.execute(
            """
            INSERT INTO bet_ledger (
                match_key, created_at, kickoff_time, league_pool, competition,
                home_team, away_team, market, selection_code, selection_label, line,
                model_prob, fair_odds, taken_odds, ev_at_placement, stake, status, pnl
            ) VALUES ('2026-12-02::V1::V2::1x2::H::none','2026-12-02T10:00:00','2026-12-02T20:00:00',
                      'E0','英超','VoidA','VoidB','1x2','H','主胜',NULL,0.5,2.0,1.0,0.0,999.0,'VOID',0.0)
            """
        )
        store._conn.commit()

        s = store.get_summary()
        cats = {c["market"]: c for c in store.get_category_accuracy_stats()}

        assert s.total_bets == 6 and s.settled_bets == 5 and s.void_bets == 1
        assert s.full_win_count + s.half_win_count + s.push_count + s.half_loss_count + s.full_loss_count == 5
        assert cats["ah"]["settled"] == 3
        assert cats["ah"]["full_wins"] + cats["ah"]["half_wins"] + cats["ah"]["pushes"] + cats["ah"]["half_losses"] + cats["ah"]["full_losses"] == 3

        # 独立场次去重：b1(Arsenal) 与 b2(阿森纳) 归一为同场 -> 共 4 场有效独立比赛
        assert s.unique_matches_total == 4
        assert s.settled_staked == 800.0  # 不含 VOID 的 999.0

        # 去水 CLV 仅统计已完成 Shin 去水的 b1，b4 作为单边未去水参考被隔离
        exp_ah_fp = float(devig_shin((1.90, 2.00))[0])
        assert s.clv_tracked_count == 1
        assert s.raw_clv_only_count == 1
        assert s.avg_clv_pct == round((2.02 * exp_ah_fp - 1.0) * 100.0, 2)

        # 非法状态必须抛出 ValueError 拒绝静默丢单
        store._conn.execute("UPDATE bet_ledger SET status = 'BAD_STATUS' WHERE bet_id = ?", (b2,))
        store._conn.commit()
        with pytest.raises(ValueError, match="未映射"):
            store.get_summary()


def test_locked_pending_protection_and_dual_track_tier_summaries(tmp_path: Path) -> None:
    """验证 record_signals_with_risk_lock 绝不篡改已有 PENDING 单，按剩余敞口等比缩放新单，且 LIVE_CORE / SHADOW_LAB 双轨统计严格隔离闭合。"""
    db_p = tmp_path / "risk_lock_tiers.db"
    bankroll = 10000.0
    ko = datetime(2026, 12, 9, 21, 0)

    with BetLedgerStore(db_p, cloud_sync=False) as store:
        # 预先存入一笔已锁定的 PENDING 单：阿森纳 vs 切尔西 1X2 主胜，注码 180.0（占用 DIRECTION 组，剩余单场敞口 120.0）
        locked_id = store.record_bet(
            ko, "E0", "英超", "阿森纳", "切尔西",
            "1x2", "H", "主胜", None, 0.58, 1.72, 1.95, 180.0,
            raw_model_prob=0.58, market_fair_prob=0.51, sync_cloud=False,
        )

        # 新打入同一场（英文队名 Arsenal vs Chelsea）的 3 个候选：
        # 1) AH -0.5（EV 更高，但因 DIRECTION 组已被历史 PENDING 占用，必须被拦截且不得覆盖原单）
        # 2) OU 大2.5（建议注码 160.0，GOALS 组）
        # 3) HAFU 胜胜（原始凯利注码 150.0 -> 0.4x 折扣后 60.0，EXOTIC 组）
        # 新单折后合计 160 + 60 = 220 > 剩余敞口 120.0 -> 等比缩放至合计 120.0！
        incoming = [
            {
                "kickoff_time": ko, "league_pool": "E0", "competition": "英超",
                "home_team": "Arsenal", "away_team": "Chelsea",
                "market": "ah", "selection_code": "home", "selection_label": "主 -0.5", "line": -0.5,
                "raw_model_prob": 0.62, "market_fair_prob": 0.50, "model_prob": 0.62,
                "fair_odds": 1.61, "taken_odds": 2.08, "ev_at_placement": 0.2896, "stake": 200.0,
            },
            {
                "kickoff_time": ko, "league_pool": "E0", "competition": "英超",
                "home_team": "Arsenal", "away_team": "Chelsea",
                "market": "ou", "selection_code": "over", "selection_label": "大 2.5", "line": 2.5,
                "raw_model_prob": 0.64, "market_fair_prob": 0.52, "model_prob": 0.556,
                "fair_odds": 1.80, "taken_odds": 1.98, "ev_at_placement": 0.1009, "stake": 160.0,
            },
            {
                "kickoff_time": ko, "league_pool": "E0", "competition": "英超",
                "home_team": "Arsenal", "away_team": "Chelsea",
                "market": "hafu", "selection_code": "hh", "selection_label": "半全场 胜胜", "line": None,
                "raw_model_prob": 0.38, "market_fair_prob": 0.30, "model_prob": 0.38,
                "fair_odds": 2.63, "taken_odds": 3.20, "ev_at_placement": 0.216,
                "vig": 0.22, "stake": 150.0, "_exotic_discounted": False,
            },
        ]
        res = store.record_signals_with_risk_lock(incoming, bankroll=bankroll, sync_cloud=False)
        assert len(res.accepted_picks) == 2
        assert {p["market"] for p in res.accepted_picks} == {"ou", "hafu"}

        df = store.list_dataframe()
        assert len(df) == 3
        locked_row = df[df["bet_id"] == locked_id].iloc[0]
        assert float(locked_row["stake"]) == 180.0 and locked_row["market"] == "1x2"
        assert round(float(df["stake"].sum()), 1) == 300.0

        # 结算全部 3 单（比分 2:1，半场 1:0 -> 1x2 赢，ou 赢，hafu 赢），验证双轨分流统计
        for bid in df["bet_id"].tolist():
            assert store.settle_bet_by_score(int(bid), 2, 1, 1, 0) is True

        s_all = store.get_summary()
        s_core = store.get_summary(execution_tier="LIVE_CORE")
        s_lab = store.get_summary(execution_tier="SHADOW_LAB")

        assert s_all.settled_bets == 3
        assert s_core.settled_bets == 1  # 1x2
        assert s_lab.settled_bets == 2   # ou + hafu
        assert round(s_core.net_pnl + s_lab.net_pnl, 2) == s_all.net_pnl
