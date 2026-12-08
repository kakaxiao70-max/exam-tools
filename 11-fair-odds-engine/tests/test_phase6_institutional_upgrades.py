"""Phase 6 机构级四项核心升级集成测试：
1. 跨库双语真实射门质量 NPxG 映射与 Understat 解析器 (`understat_xg.py`)；
2. 全球俱乐部池外协杯赛先验校准、l2_reg=0.45 与万场 LightGBM 联合校准 (`sporttery_realtime.py` / `engine_service.py`)；
3. 首发阵容 / 核心伤停与杯赛轮换定量 λ 折算器 (`lineup_adjuster.py`)；
4. 实盘账本五态结算（含 ±0.25/±0.75 半赢半输、半全场 HAFU、跨语种自动对账与 CLV%）及 7 页签 Streamlit 无头渲染 (`bet_ledger.py` / `app.py`)。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.backtest.bet_ledger import BetLedgerStore, settle_single_bet
from src.data.schema import MatchRecord
from src.data.sporttery_realtime import compute_team_tier_priors
from src.data.storage import FairOddsStore
from src.data.understat_xg import UnderstatXGClient, enrich_global_club_from_local_pools
from src.engine_service import FairOddsPricingService
from src.models.lineup_adjuster import (
    MatchLineupAdjustmentInput,
    TeamLineupImpact,
    apply_lineup_adjustment,
    infer_lineup_from_intel_text,
)

ENGINE_ROOT = Path(__file__).resolve().parent.parent


def test_cross_pool_bilingual_xg_and_understat_parser(tmp_path: Path) -> None:
    """验证跨库双语射门 NPxG + Pinnacle 收盘赔率严格按日期(±2d)+比分100%一致注入，且 Understat 解析零网络依赖。"""
    db_file = tmp_path / "test_xg_bridge.db"
    e0_rec = MatchRecord(
        match_id="E0_2526_ARS_MCI",
        league="E0",
        season="2526",
        kickoff_time=datetime(2026, 11, 29, 16, 30),
        home_team="Arsenal",
        away_team="Manchester City",
        home_goals=2,
        away_goals=2,
        home_shots=15,
        away_shots=12,
        home_sot=6,
        away_sot=5,
        home_npxg=2.03,
        away_npxg=1.68,
        market_open_odds={},
        market_close_odds={"pinnacle_1x2": {"h": 2.10, "d": 3.55, "a": 3.65}},
    )
    # 北京时间次日凌晨完场的同一场比赛 -> 应成功注入
    gc_match = MatchRecord(
        match_id="JC_99001",
        league="GLOBAL_CLUB",
        season="2026",
        kickoff_time=datetime(2026, 11, 30, 0, 30),
        home_team="阿森纳",
        away_team="曼彻斯特城",
        home_goals=2,
        away_goals=2,
        market_open_odds={"competition": "英超"},
        market_close_odds={"competition": "英超"},
    )
    # 同队但比分不同（杯赛另一场）-> 绝不可误串注入
    gc_other_score = MatchRecord(
        match_id="JC_99002",
        league="GLOBAL_CLUB",
        season="2026",
        kickoff_time=datetime(2026, 11, 30, 12, 0),
        home_team="阿森纳",
        away_team="曼彻斯特城",
        home_goals=1,
        away_goals=0,
        market_open_odds={"competition": "英联赛杯"},
        market_close_odds={"competition": "英联赛杯"},
    )

    with FairOddsStore(db_file) as store:
        store.upsert_matches([e0_rec, gc_match, gc_other_score])

    stats = enrich_global_club_from_local_pools(db_file, persist_to_db=True)
    assert stats["matched_xg"] == 1
    assert stats["matched_odds"] == 1

    with FairOddsStore(db_file) as store:
        gc_all = {m.match_id: m for m in store.list_all(league="GLOBAL_CLUB")}
    assert gc_all["JC_99001"].home_npxg == 2.03
    assert gc_all["JC_99001"].away_npxg == 1.68
    assert gc_all["JC_99001"].market_close_odds["pinnacle_1x2"]["h"] == 2.10
    assert gc_all["JC_99002"].home_npxg is None

    # 验证 Understat 内嵌 hex 转义 JSON 解析
    mock_html = (
        r"<script>var datesData = JSON.parse('[{\x22isResult\x22:true,\x22datetime\x22:\x222026-11-29 16:30:00\x22,"
        r"\x22h\x22:{\x22title\x22:\x22Arsenal\x22},\x22a\x22:{\x22title\x22:\x22Manchester City\x22},"
        r"\x22xG\x22:{\x22h\x22:\x222.14\x22,\x22a\x22:\x221.52\x22}}]');</script>"
    )
    parsed_us = UnderstatXGClient.parse_understat_html_or_json(mock_html)
    assert len(parsed_us) == 1
    assert parsed_us[0]["home_team"] == "Arsenal"
    assert parsed_us[0]["home_npxg"] == 2.14


def test_global_club_continental_cup_priors_and_favorite_sharpness() -> None:
    """验证外协纯杯赛球队不再误继承『欧冠 +0.24』顶级先验，且霍芬海姆 vs 格拉茨风暴公平主胜校准至合理区间。"""
    sample_matches = [
        MatchRecord(
            match_id="M1",
            league="GLOBAL_CLUB",
            season="2026",
            kickoff_time=datetime(2026, 10, 1, 12, 0),
            home_team="霍芬海姆",
            away_team="拜仁慕尼黑",
            home_goals=1,
            away_goals=2,
            market_open_odds={"competition": "德甲"},
            market_close_odds={"competition": "德甲"},
        ),
        MatchRecord(
            match_id="M2",
            league="GLOBAL_CLUB",
            season="2026",
            kickoff_time=datetime(2026, 10, 2, 12, 0),
            home_team="格拉茨风暴",
            away_team="库奥皮奥",
            home_goals=2,
            away_goals=0,
            market_open_odds={"competition": "欧冠"},
            market_close_odds={"competition": "欧冠"},
        ),
    ]
    priors = compute_team_tier_priors(sample_matches)
    assert priors["霍芬海姆"] > 0.15
    assert priors["格拉茨风暴"] < 0.0
    assert priors["库奥皮奥"] < -0.25

    svc = FairOddsPricingService(ENGINE_ROOT / "data")
    out = svc.price_match("GLOBAL_CLUB", "霍芬海姆", "格拉茨风暴")
    # 校准前误给 2.02 平手盘，校准后主胜公平赔率显著低于 1.75
    assert out.fair_odds_1x2[0] < 1.75


def test_lineup_adjuster_deterministic_lambda_and_intel_parser() -> None:
    """验证首发伤停/轮换定量 λ 折算方向与边界，以及中文赛前情报自动提取准确性。"""
    intel = "赛前快讯：主队阿森纳头号射手因伤缺阵，且三天后分心欧冠确认大幅轮换；客队曼彻斯特城主力门将停赛无缘本战。"
    parsed = infer_lineup_from_intel_text(intel, "阿森纳", "曼彻斯特城")
    assert parsed.home.missing_star_attacker is True
    assert parsed.home.rotation_level == "heavy_b_team"
    assert parsed.away.missing_core_defender_or_gk is True

    rep = apply_lineup_adjustment(
        lam_home=1.80,
        lam_away=1.10,
        impact=MatchLineupAdjustmentInput(
            home=TeamLineupImpact(missing_star_attacker=True, rotation_level="heavy_b_team"),
            away=TeamLineupImpact(),
        ),
        home_name="阿森纳",
        away_name="布伦特福德",
    )
    assert rep.is_applied
    assert rep.adjusted_lambda_home < 1.35
    assert rep.adjusted_lambda_away > 1.25

    svc = FairOddsPricingService(ENGINE_ROOT / "data")
    base_out = svc.price_match("E0", "Arsenal", "Brentford")
    rot_out = svc.price_match(
        "E0",
        "Arsenal",
        "Brentford",
        lineup_impact=MatchLineupAdjustmentInput(
            home=TeamLineupImpact(missing_star_attacker=True, rotation_level="heavy_b_team")
        ),
    )
    assert rot_out.lambda_home < base_out.lambda_home
    assert rot_out.fair_odds_1x2[0] > base_out.fair_odds_1x2[0]


def test_bet_ledger_five_state_settlement_and_clv_audit(tmp_path: Path) -> None:
    """验证实盘账本对 1X2、±0.75 四分之一亚盘赢半/输半、整数走水、半全场 HAFU、跨语种队名匹配与 CLV% 的精确结算。"""
    # 1. 直接函数级校验亚盘 +0.75 净负 1 球 -> 输半 (-50)，主 -0.75 净胜 1 球 -> 赢半
    pnl_hl, st_hl = settle_single_bet("ah", "away", +0.75, taken_odds=1.96, stake=100.0, home_goals=2, away_goals=1)  # type: ignore[misc]
    assert st_hl == "HALF_LOSS" and pnl_hl == -50.0

    pnl_hw, st_hw = settle_single_bet("ah", "home", -0.75, taken_odds=2.00, stake=100.0, home_goals=2, away_goals=1)  # type: ignore[misc]
    assert st_hw == "HALF_WIN" and pnl_hw == 50.0

    pnl_push, st_push = settle_single_bet("ou", "over", 2.0, taken_odds=1.92, stake=100.0, home_goals=1, away_goals=1)  # type: ignore[misc]
    assert st_push == "PUSH" and pnl_push == 0.0

    pnl_hf, st_hf = settle_single_bet(
        "hafu", "dh", None, taken_odds=4.60, stake=100.0, home_goals=2, away_goals=0, ht_home_goals=0, ht_away_goals=0
    )  # type: ignore[misc]
    assert st_hf == "WIN" and pnl_hf == 360.0

    # 2. 数据库级跨语种（英文记单 Arsenal vs Chelsea -> 中文完场库 阿森纳 vs 切尔西）自动批改与 CLV 计算
    db_file = tmp_path / "ledger_test.db"
    with FairOddsStore(db_file) as m_store:
        m_store.upsert_matches(
            [
                MatchRecord(
                    match_id="JC_88801",
                    league="GLOBAL_CLUB",
                    season="2026",
                    kickoff_time=datetime(2026, 12, 1, 23, 0),
                    home_team="阿森纳",
                    away_team="切尔西",
                    home_goals=2,
                    away_goals=0,
                    ht_home_goals=0,
                    ht_away_goals=0,
                    market_open_odds={"competition": "英超"},
                    market_close_odds={"competition": "英超", "pinnacle_1x2": {"h": 1.80, "d": 3.80, "a": 4.60}},
                )
            ]
        )

    with BetLedgerStore(db_file) as ldg:
        b1 = ldg.record_bet(
            kickoff_time=datetime(2026, 12, 1, 20, 0),
            league_pool="E0",
            competition="英超",
            home_team="Arsenal",
            away_team="Chelsea",
            market="1x2",
            selection_code="H",
            selection_label="主胜 (1)",
            line="-",
            model_prob=0.56,
            fair_odds=1.786,
            taken_odds=1.98,
            stake=200.0,
        )
        assert b1 > 0
        res_st = ldg.auto_settle_pending_bets()
        assert res_st["settled"] == 1

        summary = ldg.get_summary()
        assert summary.settled_bets == 1
        assert summary.win_count == 1.0
        assert summary.net_pnl == 196.0
        # taken 1.98 vs closing Pinnacle (1.80, 3.80, 4.60) -> Shin 去水公平概率 0.53963 -> CLV = +6.85%
        from src.pricing.devig import devig_1x2

        exp_fair_h = devig_1x2(1.80, 3.80, 4.60, method="shin")[0]
        assert summary.clv_tracked_count == 1
        assert summary.avg_clv_pct == round((1.98 * exp_fair_h - 1.0) * 100.0, 2)

        # 3. 验证手动录比分结算（东京FC vs 川崎前锋 主-0.75 @ 1.88, 完场 1:0 -> HALF_WIN 赢半 +110.0）
        b2 = ldg.record_bet(
            kickoff_time=datetime(2026, 12, 4, 17, 30),
            league_pool="GLOBAL_CLUB",
            competition="日职",
            home_team="东京FC",
            away_team="川崎前锋",
            market="ah",
            selection_code="home",
            selection_label="主队 -0.75",
            line=-0.75,
            model_prob=0.62,
            fair_odds=1.29,
            taken_odds=1.88,
            stake=250.0,
        )
        assert ldg.settle_bet_by_score(b2, home_goals=1, away_goals=0) is True
        df_b2 = ldg.list_dataframe()
        row_b2 = df_b2[df_b2["bet_id"] == b2].iloc[0]
        assert row_b2["status"] == "HALF_WIN"
        assert float(row_b2["pnl"]) == 110.0
        assert row_b2["final_score"] == "1:0"


def test_beijing_timezone_upcoming_filter_strictly_drops_started_matches(monkeypatch, tmp_path: Path) -> None:
    """验证即使服务器处于 UTC 时区，『仅未开球』也严格按北京时间 (UTC+8) 过滤掉已开赛/完场场次。"""
    from datetime import timedelta, timezone
    from src.data.schema import BJT_TZ, bjt_now, to_bjt_aware
    from src.data.sporttery_realtime import UpcomingFixture

    assert BJT_TZ == timezone(timedelta(hours=8))
    now_bjt = bjt_now()
    assert now_bjt.utcoffset() == timedelta(hours=8)

    # 模拟北京时间 2026-12-05 00:45 (此时 UTC 仍为 2026-12-04 16:45)
    sim_now_bjt = datetime(2026, 12, 5, 0, 45, tzinfo=BJT_TZ)
    fx_finished = UpcomingFixture(
        match_id="JC_OLD",
        match_num_str="周五001",
        competition="日职",
        pool_code="GLOBAL_CLUB",
        kickoff_time=datetime(2026, 12, 4, 17, 30),  # 北京时间 17:30 已完场
        home_team="东京FC",
        away_team="川崎前锋",
        home_rank="",
        away_rank="",
        had_odds=None,
        hhad_line=None,
        hhad_odds=None,
        ou25_implied_odds=None,
        is_neutral_default=False,
    )
    fx_future = UpcomingFixture(
        match_id="JC_NEW",
        match_num_str="周五002",
        competition="德乙",
        pool_code="GLOBAL_CLUB",
        kickoff_time=datetime(2026, 12, 5, 1, 30),  # 北京时间 01:30 尚未开球
        home_team="比勒费尔德",
        away_team="德累斯顿",
        home_rank="",
        away_rank="",
        had_odds=None,
        hhad_line=None,
        hhad_odds=None,
        ou25_implied_odds=None,
        is_neutral_default=False,
    )

    kept = [f for f in (fx_finished, fx_future) if to_bjt_aware(f.kickoff_time) >= sim_now_bjt]
    assert [f.home_team for f in kept] == ["比勒费尔德"]

    svc = FairOddsPricingService(ENGINE_ROOT / "data")
    monkeypatch.setattr(svc, "_merge_with_rolling_archive", lambda merged, retention_hours=36.0: [fx_finished, fx_future])
    monkeypatch.setattr(svc._rt_collector, "fetch_today_upcoming", lambda use_cache_first=True: [])
    monkeypatch.setattr("src.engine_service.fetch_leisu_guide_fixtures", lambda cache_dir, use_cache_first=True: [])
    monkeypatch.setattr("src.engine_service.bjt_now_naive", lambda: sim_now_bjt.replace(tzinfo=None))
    # 隔离兜底链路：mock 掉 Gist/ESPN/OddsAPI，让 resolve 返回 SOURCE_ARCHIVE 走 _merge_with_rolling_archive
    monkeypatch.setattr("src.data.fixture_fallbacks.pull_live_fixtures_snapshot", lambda *a, **k: [])
    monkeypatch.setattr(svc, "_fetch_espn_fallback_fixtures", lambda: [])
    monkeypatch.setattr(svc, "_fetch_odds_api_fallback_fixtures", lambda: [])

    res_hide = svc.fetch_today_upcoming(use_cache_first=True, include_leisu=False, hide_finished=True)
    assert [f.home_team for f in res_hide] == ["比勒费尔德"]


def test_clv_rematch_guard_and_leisu_year_rollover(monkeypatch, tmp_path: Path) -> None:
    """验证平博缓存 CLV 不跨日期误匹配、不覆盖已手动平仓注单，且雷速解析支持 12月->1月 跨年。"""
    import json
    from datetime import date
    from src.backtest.bet_ledger import BetLedgerStore
    from src.data.leisu_guide import parse_leisu_guide_html

    # 1. CLV 日期隔离与已结单保护
    db_file = tmp_path / "clv_guard.db"
    cache_dir = tmp_path / "data"
    raw_live_dir = cache_dir / "raw_live"
    raw_live_dir.mkdir(parents=True, exist_ok=True)
    (raw_live_dir / "the_odds_api_cache.json").write_text(
        json.dumps(
            {
                "soccer_epl": {
                    "ts": 9999999999.0,
                    "remaining": 450,
                    "events": [
                        {
                            "home_team": "Arsenal",
                            "away_team": "Chelsea",
                            "commence_time": "2026-12-10T15:00:00Z",
                            "bookmakers": [
                                {
                                    "key": "pinnacle",
                                    "markets": [
                                        {
                                            "key": "h2h",
                                            "outcomes": [
                                                {"name": "Arsenal", "price": 2.40},
                                                {"name": "Draw", "price": 3.40},
                                                {"name": "Chelsea", "price": 3.10},
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with BetLedgerStore(db_file) as ldg:
        b_old = ldg.record_bet(
            kickoff_time=datetime(2026, 12, 1, 22, 0),
            league_pool="E0",
            competition="英超",
            home_team="阿森纳",
            away_team="切尔西",
            market="1x2",
            selection_code="H",
            selection_label="主胜",
            line="-",
            model_prob=0.55,
            fair_odds=1.82,
            taken_odds=1.95,
            stake=100.0,
        )
        ldg.update_closing_odds(b_old, 1.85)
        ldg.settle_bet_by_score(b_old, 2, 0)
        b_new = ldg.record_bet(
            kickoff_time=datetime(2026, 12, 10, 23, 0),
            league_pool="E0",
            competition="英超",
            home_team="阿森纳",
            away_team="切尔西",
            market="1x2",
            selection_code="H",
            selection_label="主胜",
            line="-",
            model_prob=0.50,
            fair_odds=2.00,
            taken_odds=2.50,
            stake=100.0,
        )
        upd = ldg.refresh_closing_odds_from_live_cache(cache_dir)
        assert upd == 1
        df = ldg.list_dataframe()
        row_old = df[df["bet_id"] == b_old].iloc[0]
        row_new = df[df["bet_id"] == b_new].iloc[0]
        assert float(row_old["closing_odds"]) == 1.85
        assert float(row_new["closing_odds"]) == 2.40

    # 2. 雷速 12 月浏览 1 月初赛程跨年推断
    monkeypatch.setattr("src.data.leisu_guide.bjt_today", lambda: date(2026, 12, 31))
    sample_html = """
    <div class="guide-match-date">
      <div class="match-date">01-02 星期六</div>
      <div class="guide-match-list"><div class="match-list">
        <p class="time">20:30</p>
        <a class="comp-name">英超</a>
        <div class="match-home"><a class="name">阿森纳</a></div>
        <div class="match-away"><a class="name">切尔西</a></div>
        <a href="/live/detail-99901"></a>
      </div></div>
    </div>
    """
    fxs = parse_leisu_guide_html(sample_html)
    assert len(fxs) == 1
    assert fxs[0].kickoff_time == datetime(2027, 1, 2, 20, 30)


def test_overseas_score_fallback_and_ledger_csv_restore(monkeypatch, tmp_path: Path) -> None:
    """验证海外公共比分接口（OpenLigaDB / ESPN）可命中『比勒费尔德 0:0 德累斯顿』并自动批改，且 CSV 恢复幂等去重。"""
    import requests
    from src.backtest.bet_ledger import BetLedgerStore
    from src.data.overseas_scores import fetch_overseas_finished_scores_for_bets

    class _FakeResp:
        def __init__(self, payload, ok=True):
            self._payload = payload
            self.ok = ok

        def json(self):
            return self._payload

    def _fake_get(url: str, *args, **kwargs):
        if "openligadb.de/getmatchdata/bl2" in url:
            return _FakeResp(
                [
                    {
                        "matchID": 77101,
                        "matchIsFinished": True,
                        "matchDateTimeUTC": "2026-12-04T17:30:00Z",
                        "team1": {"teamName": "DSC Arminia Bielefeld"},
                        "team2": {"teamName": "Dynamo Dresden"},
                        "matchResults": [
                            {"resultTypeKind": "HalfTime", "pointsTeam1": 0, "pointsTeam2": 0},
                            {"resultTypeKind": "After90Minutes", "pointsTeam1": 0, "pointsTeam2": 0},
                        ],
                    }
                ]
            )
        return _FakeResp({"events": []})

    monkeypatch.setattr(requests, "get", _fake_get)

    db_file = tmp_path / "overseas_test.db"
    with BetLedgerStore(db_file) as ldg:
        bid = ldg.record_bet(
            kickoff_time=datetime(2026, 12, 5, 1, 30),
            league_pool="GLOBAL_CLUB",
            competition="德乙",
            home_team="比勒费尔德",
            away_team="德累斯顿",
            market="hhad",
            selection_code="HA",
            selection_label="让负 (-1)",
            line=-1.0,
            model_prob=0.53,
            fair_odds=1.88,
            taken_odds=1.97,
            stake=100.0,
        )
        pending = ldg.list_pending_dicts()
        recs = fetch_overseas_finished_scores_for_bets(pending)
        assert len(recs) == 1
        assert recs[0].home_goals == 0 and recs[0].away_goals == 0 and recs[0].ht_home_goals == 0

    with FairOddsStore(db_file) as m_store:
        m_store.upsert_matches(recs)

    with BetLedgerStore(db_file) as ldg:
        st_res = ldg.auto_settle_pending_bets()
        assert st_res["settled"] == 1
        exported = ldg.list_dataframe()
        row = exported[exported["bet_id"] == bid].iloc[0]
        assert row["status"] == "WIN" and float(row["pnl"]) == 97.0

        # 验证幂等恢复：重复导入相同 CSV 不会产生重复单；导入到空库可无损还原
        dup_res = ldg.import_from_dataframe(exported)
        assert dup_res["inserted"] == 0

    db_restore = tmp_path / "restored.db"
    with BetLedgerStore(db_restore) as ldg2:
        imp_res = ldg2.import_from_dataframe(exported)
        assert imp_res["inserted"] == 1
        assert len(ldg2.list_dataframe()) == 1

    from src.data.overseas_scores import _team_matches_any

    for cn_or_fd, remote_en in [
        ("PSV埃因霍温", "PSV Eindhoven"),
        ("特温特", "FC Twente"),
        ("仁川联", "Incheon United"),
        ("西悉尼漫步者", "Western Sydney Wanderers"),
        ("普雷斯顿", "Preston North End"),
        ("Ein Frankfurt", "Eintracht Frankfurt"),
        ("Man United", "Manchester United"),
    ]:
        assert _team_matches_any(cn_or_fd, remote_en) is True

    # 验证滚动归档去重：别名差异的『雷速推荐 浦和红钻 vs 名古屋鲸鱼』与『体彩 周六001 浦和红钻 vs 名古屋鲸八』合并为一条
    from src.data.sporttery_realtime import UpcomingFixture

    svc_dedup = FairOddsPricingService(tmp_path / "dedup_data")
    (tmp_path / "dedup_data" / "raw_live").mkdir(parents=True, exist_ok=True)
    ko_shared = datetime(2026, 12, 5, 13, 0)
    monkeypatch.setattr("src.engine_service.bjt_now_naive", lambda: datetime(2026, 12, 5, 12, 0))
    ls_old = UpcomingFixture(
        match_id="LS_4555319",
        match_num_str="雷速#5319",
        competition="日职",
        pool_code="GLOBAL_CLUB",
        kickoff_time=ko_shared,
        home_team="浦和红钻",
        away_team="名古屋鲸鱼",
        home_rank="日职联 10",
        away_rank="日职联 12",
        had_odds=None,
        hhad_line=None,
        hhad_odds=None,
        ou25_implied_odds=None,
        is_neutral_default=False,
        source_tag="雷速推荐",
        leisu_intel="浦和主场不败",
    )
    svc_dedup._merge_with_rolling_archive([ls_old], retention_hours=36.0)
    jc_new = UpcomingFixture(
        match_id="JC_2043248",
        match_num_str="周六001",
        competition="日职",
        pool_code="GLOBAL_CLUB",
        kickoff_time=ko_shared,
        home_team="浦和红钻",
        away_team="名古屋鲸八",
        home_rank="",
        away_rank="",
        had_odds=(1.85, 3.30, 3.40),
        hhad_line=-1.0,
        hhad_odds=None,
        ou25_implied_odds=None,
        is_neutral_default=False,
        source_tag="体彩",
    )
    merged_out = svc_dedup._merge_with_rolling_archive([jc_new], retention_hours=36.0)
    assert len(merged_out) == 1
    assert merged_out[0].match_id == "JC_2043248"
    assert merged_out[0].home_team == "浦和红钻" and merged_out[0].away_team == "名古屋鲸八"
    assert merged_out[0].source_tag == "体彩+雷速" and merged_out[0].leisu_intel == "浦和主场不败"


def test_streamlit_app_7_tabs_headless_smoke() -> None:
    """验证集成全部 4 项机构级升级与 7 大页签后的 app.py 无头渲染 0 异常。"""
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ENGINE_ROOT / "app.py"), default_timeout=45)
    at.run()
    assert not at.exception, f"Streamlit 渲染异常: {at.exception}"
    assert len(at.tabs) >= 7
