"""Phase 5 庄家级双窗口与大赛三层拼装测试：
验证 26 人德转身价先验锚、国家队 3.5 年窗口截断、欧国联/友谊赛权重、东道主专属主场及淘汰赛保守修正。
"""

from __future__ import annotations

from pathlib import Path

from src.data.leisu_guide import infer_prior_from_ranking_tag, merge_sporttery_and_leisu, parse_leisu_guide_html
from src.data.sporttery_realtime import (
    COMPETITION_IMPORTANCE_WEIGHTS,
    LEAGUE_STRENGTH_PRIOR,
    pool_for_competition,
)
from src.data.squad_valuation import get_national_squad_value_meur, squad_value_to_log_prior
from src.engine_service import FairOddsPricingService


def test_competition_pool_routing_and_importance_weights():
    """验证大赛正赛 (1.0) > 世预赛 (0.8) > 欧国联 (0.65) > 友谊赛 (0.30) 精确符合精算配置表。"""
    assert pool_for_competition("欧冠") == "GLOBAL_CLUB"
    assert pool_for_competition("亚冠精英") == "GLOBAL_CLUB"
    assert pool_for_competition("日职") == "GLOBAL_CLUB"
    assert pool_for_competition("韩职") == "GLOBAL_CLUB"
    assert pool_for_competition("巴甲") == "GLOBAL_CLUB"
    assert pool_for_competition("世界杯") == "GLOBAL_INTL"
    assert pool_for_competition("欧国联") == "GLOBAL_INTL"
    assert pool_for_competition("世预赛") == "GLOBAL_INTL"
    assert LEAGUE_STRENGTH_PRIOR["英超"] > LEAGUE_STRENGTH_PRIOR["荷甲"] > LEAGUE_STRENGTH_PRIOR["亚冠乙"]

    assert COMPETITION_IMPORTANCE_WEIGHTS["世界杯"] == 1.00
    assert COMPETITION_IMPORTANCE_WEIGHTS["世预赛"] == 0.80
    assert COMPETITION_IMPORTANCE_WEIGHTS["欧国联"] == 0.65
    assert COMPETITION_IMPORTANCE_WEIGHTS["国际赛"] == 0.30


def test_squad_valuation_priors_and_macro_tournament_modes():
    """验证 26 人身价对数先验梯度、东道主专属加权以及淘汰赛 90 分钟降速与平局强化逻辑。"""
    v_fra = get_national_squad_value_meur("法国")
    v_mar = get_national_squad_value_meur("摩洛哥")
    v_chn = get_national_squad_value_meur("中国")
    assert v_fra > v_mar > v_chn
    assert squad_value_to_log_prior(v_fra) > squad_value_to_log_prior(v_mar) > squad_value_to_log_prior(v_chn)

    engine_root = Path(__file__).resolve().parents[1]
    service = FairOddsPricingService(engine_root / "data")

    b_intl = service.ensure_league_ready("GLOBAL_INTL")
    assert len(b_intl["teams"]) >= 40

    # 1) 对比中立场 vs 东道主模式：东道主出战时主胜率与期望进球严格高于纯中立场
    res_neu = service.price_match("GLOBAL_INTL", "日本", "摩洛哥", venue_mode="neutral", knockout_stage=False)
    res_host = service.price_match("GLOBAL_INTL", "日本", "摩洛哥", venue_mode="host_home", knockout_stage=False)
    assert res_host.lambda_home > res_neu.lambda_home
    assert res_host.final_probs_1x2[0] > res_neu.final_probs_1x2[0]

    # 2) 对比小组赛 vs 淘汰赛阶段：淘汰赛 90 分钟总期望进球严格更低，且 0-0 比分概率显著上升
    res_ko = service.price_match("GLOBAL_INTL", "日本", "摩洛哥", venue_mode="neutral", knockout_stage=True)
    assert (res_ko.lambda_home + res_ko.lambda_away) < (res_neu.lambda_home + res_neu.lambda_away)
    assert res_ko.score_matrix.matrix[0, 0] > res_neu.score_matrix.matrix[0, 0]

    # 3) 验证临场微调 26 人大名单身价实时联动期望进球
    res_boost_mv = service.price_match(
        "GLOBAL_INTL", "日本", "摩洛哥", venue_mode="neutral", home_squad_meur=650.0, away_squad_meur=390.0
    )
    assert res_boost_mv.lambda_home > res_neu.lambda_home


def test_leisu_guide_parser_and_low_sample_protection():
    """验证雷速推荐页 HTML 解析、联赛排名梯度推断、体彩+雷速合并去重及小样本防盲注保护。"""
    p_epl = infer_prior_from_ranking_tag("英超 4")
    p_csl = infer_prior_from_ranking_tag("中超 7")
    p_sgp = infer_prior_from_ranking_tag("新加坡联 2")
    assert p_epl is not None and p_csl is not None and p_sgp is not None
    assert p_epl > p_csl > p_sgp

    sample_html = """
    <div class="guide-match-date">
      <div class="match-date">11-26 星期四</div>
      <div class="guide-match-list">
        <div class="match-list">
          <p class="time">18:00</p>
          <a class="comp-name">亚冠二级</a>
          <div class="match-home"><a class="name">江原FC</a><p class="ranking">韩K联 5</p></div>
          <div class="match-away"><a class="name">杰志</a><p class="ranking">香港超 2</p></div>
          <a class="live" href="https://live.leisu.com/detail-4621386">直播</a>
        </div>
      </div>
    </div>
    """
    parsed = parse_leisu_guide_html(sample_html, ref_year=2026)
    assert len(parsed) == 1
    assert parsed[0].competition == "亚冠乙"
    assert parsed[0].home_team == "江原FC" and parsed[0].away_team == "杰志"
    assert parsed[0].source_tag == "雷速推荐"

    merged = merge_sporttery_and_leisu([], parsed)
    assert len(merged) == 1

    # 验证库内无样本的弱旅触发小样本冻结保护（建议注额强制归零）
    engine_root = Path(__file__).resolve().parents[1]
    service = FairOddsPricingService(engine_root / "data")
    out_unknown = service.price_match(
        "GLOBAL_CLUB",
        "淡宾尼士流浪",
        "上海申花",
        home_rank_tag="新加坡联 2",
        away_rank_tag="中超 7",
        live_1x2=(7.10, 5.20, 1.24),
    )
    assert out_unknown.low_sample_warning is True
    assert all(opp["建议注额"] == 0.0 for opp in out_unknown.opportunities)


def test_odds_autofill_paste_parser_and_pinnacle_api_extractor(tmp_path):
    """验证方案 B 雷速三合一粘贴智能解析（含整页多机构截取平博、受让正号、香港盘+1）与方案 A Pinnacle JSON 提取。"""
    from src.data.odds_autofill import TheOddsAPIClient, parse_pasted_odds_text

    # 模拟用户在雷速三合一页整页 Ctrl+A 复制（混杂皇冠、平博、365 多机构及初/即时盘口）
    raw_leisu_paste = """
    亚盘对比
    皇冠 初盘 0.88 受半球/一球 0.94 即时 0.80 受一球/球半 1.02
    平博 初盘 0.85 受半球/一球 0.95 即时 0.76 受一球/球半 0.91 11-26 17:50
    Bet365 初盘 0.90 受一球 0.90 即时 0.82 受一球/球半 0.98
    欧赔对比
    皇冠 4.20 3.60 1.62 5.50 4.75 1.45 92.5%
    平博 初盘 4.10 3.59 1.64 即时 5.43 4.82 1.44 94.8%
    大小球对比
    平博 初盘 0.90 2.5/3 0.90 即时 0.87 3/3.5 0.92
    """
    b = parse_pasted_odds_text(raw_leisu_paste)
    assert "平博" in b.source_label
    assert b.open_1x2 == (4.10, 3.59, 1.64)
    assert b.live_1x2 == (5.43, 4.82, 1.44)
    # 关键验证：『受半球/一球 -> 受一球/球半』自动转为正数 +0.75 -> +1.25（绝不会再填反成负数！）
    assert b.open_ah_line == +0.75
    assert b.live_ah_line == +1.25
    # 关键验证：香港盘净水位 0.76 / 0.91 自动 +1 转为十进制含本 1.76 / 1.91
    assert b.live_ah_odds == (1.76, 1.91)
    # 关键验证：大小球 3/3.5 -> 3.25 且香港盘净水位 0.87 / 0.92 -> 1.87 / 1.92
    assert b.live_ou_line == 3.25
    assert b.live_ou_odds == (1.87, 1.92)

    # 验证方案 A：The Odds API 官方 JSON 中优先提取 Pinnacle 平博全盘口与中英队名对齐
    mock_event = {
        "home_team": "Olympiacos",
        "away_team": "AC Milan",
        "bookmakers": [
            {
                "key": "williamhill",
                "title": "William Hill",
                "markets": [{"key": "h2h", "outcomes": [{"name": "Olympiacos", "price": 2.90}, {"name": "Draw", "price": 3.30}, {"name": "AC Milan", "price": 2.30}]}],
            },
            {
                "key": "pinnacle",
                "title": "Pinnacle",
                "markets": [
                    {"key": "h2h", "outcomes": [{"name": "Olympiacos", "price": 3.05}, {"name": "Draw", "price": 3.42}, {"name": "AC Milan", "price": 2.41}]},
                    {"key": "spreads", "outcomes": [{"name": "Olympiacos", "point": 0.25, "price": 1.83}, {"name": "AC Milan", "point": -0.25, "price": 2.06}]},
                    {"key": "totals", "outcomes": [{"name": "Over", "point": 2.5, "price": 1.95}, {"name": "Under", "point": 2.5, "price": 1.93}]},
                ],
            },
        ],
    }
    client = TheOddsAPIClient(tmp_path, api_key="dummy_key")
    client._save_cache({"soccer_uefa_europa_league": {"ts": 9999999999.0, "remaining": "498", "events": [mock_event]}})
    api_b = client.fetch_match_pinnacle_odds("奥林匹亚科斯", "AC米兰", league_or_comp="欧罗巴")
    assert api_b is not None
    assert "Pinnacle 平博" in api_b.source_label
    assert api_b.live_1x2 == (3.05, 3.42, 2.41)
    assert api_b.live_ah_line == +0.25
    assert api_b.live_ah_odds == (1.83, 2.06)
    assert api_b.live_ou_line == 2.5
    assert api_b.live_ou_odds == (1.95, 1.93)


def test_half_full_time_9way_pricing_and_marginal_consistency():
    """验证半全场（HT/FT）九宫格总概率严格为 1.0，且列边缘概率与全场校准 1X2 零误差自洽。"""
    import numpy as np
    from src.engine_service import FairOddsPricingService

    engine_root = Path(__file__).resolve().parents[1]
    service = FairOddsPricingService(engine_root / "data")
    sample_hafu = {
        "hh": 8.00, "hd": 16.00, "ha": 19.00,
        "dh": 11.50, "dd": 7.70, "da": 4.35,
        "ah": 35.00, "ad": 16.00, "aa": 2.10,
    }
    out = service.price_match("GLOBAL_CLUB", "奥林匹亚科斯", "AC米兰", hafu_odds=sample_hafu)
    htft = out.htft_analysis
    assert htft is not None
    p9 = htft.probs_9way
    assert len(p9) == 9
    assert np.isclose(sum(p9.values()), 1.0, atol=1e-6)
    # 验证列和严格等于全场校准主胜 / 平局 / 客胜概率
    assert np.isclose(p9["hh"] + p9["dh"] + p9["ah"], out.final_probs_1x2[0], atol=1e-5)
    assert np.isclose(p9["hd"] + p9["dd"] + p9["ad"], out.final_probs_1x2[1], atol=1e-5)
    assert np.isclose(p9["ha"] + p9["da"] + p9["aa"], out.final_probs_1x2[2], atol=1e-5)


def test_data_script_clustering_and_inplay_live_pricer():
    """验证 10,000 次非齐次马尔可夫数据剧本聚类（总概率=1.0）及滚球剩余时间+红牌不对称重定价准确性。"""
    import numpy as np
    from src.pricing.inplay_scenario import price_inplay_state, simulate_and_cluster_scripts

    rep = simulate_and_cluster_scripts("诺丁汉森林", "切尔西", lambda_home=1.33, lambda_away=1.35)
    assert len(rep.scripts) == 5
    assert np.isclose(sum(s.probability for s in rep.scripts), 1.0, atol=1e-3)
    assert len(rep.period_labels) == 6
    assert len(rep.conditional_triggers) == 4

    # 验证滚球逻辑：第 60 分钟 0:0 无红牌 vs 客队吃 1 张红牌时，主队剩余进球期望与胜率显著上升
    ip_even = price_inplay_state(1.40, 1.40, minute=60, cur_home_goals=0, cur_away_goals=0, red_home=0, red_away=0)
    ip_red_away = price_inplay_state(1.40, 1.40, minute=60, cur_home_goals=0, cur_away_goals=0, red_home=0, red_away=1)
    assert ip_red_away.rem_lambda_home > ip_even.rem_lambda_home
    assert ip_red_away.rem_lambda_away < ip_even.rem_lambda_away
    assert ip_red_away.final_probs_1x2[0] > ip_even.final_probs_1x2[0]
    assert np.isclose(sum(ip_even.final_probs_1x2), 1.0, atol=1e-6)
    assert np.isclose(sum(ip_even.next_goal_probs.values()), 1.0, atol=1e-4)




