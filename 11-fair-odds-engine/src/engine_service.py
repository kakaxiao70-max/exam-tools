r"""纯本地生产级公平赔率精算推理服务（对标职业机构双窗口 + 26 人身价先验锚 + 五大联赛万场联合校准 + 赛制宏观修正）。

核心精算配置：
1. 常规国内联赛与五大联赛（`E0, SP1, D1, I1, F1` 等）：
   - 实力有效窗：指数衰减半衰期 ≈ 1 年（`xi=0.0022`）+ **每年夏窗 20% 均值回归（`offseason_reversion=0.20`）**；
   - 机器学习校准层：合并五大联赛 `2021-22` 起（避开疫情空场期）近万场干净样本联合训练 `LightGBM` 残差模型，极低方差；
2. 世界杯 / 洲际国家队大赛（`GLOBAL_INTL` 三层拼装）：
   - 实力主干：严格截取 **近 3.5 年（`1,280` 天）全口径国际赛**，分级含金量（正赛 `1.00` / 预选 `0.80` / 欧国联 `0.65` / 友谊 `0.30`），彻底摒弃 8 年前陈旧战绩；
   - 核心防爆锚：内置 **26 人大名单德转身价（Transfermarkt M€）对数先验锚**（支持看板临场微调大名单身价），消除跨大洲预选赛虐菜汇率失真；
   - 赛制宏观规律层：支持 **全场中立（$\gamma=1.0$）/ 东道主专属主场加权（$\gamma=1.24$）** 以及 **淘汰赛 90 分钟保守修正（进球预期 `-11%`，低比分平局相关 $\rho \to -0.17$）**。
"""


from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from .backtest.bet_ledger import BetLedgerStore, _extract_fixture_uid_from_row
from .data.fixture_fallbacks import (
    SOURCE_DIRECT,
    FixtureResolution,
    align_team_name_to_cn,
    fetch_espn_upcoming_fixtures,
    fetch_odds_api_upcoming_fixtures,
    resolve_upcoming_fixtures,
)
from .data.football_data_uk import EXTRA_NEW_LEAGUES, FootballDataUKLoader, canonical_team_name
from .data.leisu_guide import (
    _teams_overlap,
    fetch_leisu_guide_fixtures,
    infer_prior_from_ranking_tag,
    merge_sporttery_and_leisu,
)
from .data.schema import bjt_now_naive, to_bjt_aware
from .data.sporttery_realtime import (
    COMPETITION_IMPORTANCE_WEIGHTS,
    SportteryRealtimeCollector,
    UpcomingFixture,
    compute_team_tier_priors,
    import_legacy_sporttery_history,
)
from .data.squad_valuation import (
    build_national_team_priors,
    get_national_squad_value_meur,
    squad_value_to_log_prior,
)
from .data.storage import FairOddsStore
from .data.understat_xg import enrich_global_club_from_local_pools
from .data.xg_provider import SoccerDataXGProvider, enrich_records_with_npxg
from .models.dixon_coles import TimeDecayedDixonColes
from .models.features import RollingContextExtractor
from .models.lineup_adjuster import (
    LineupAdjustmentReport,
    MatchLineupAdjustmentInput,
    apply_lineup_adjustment,
)
from .models.ml_calibrator import (
    MLResidualCalibrator,
    ResidualModelConfig,
    calibrate_score_matrix,
)
from .pricing.asian_handicap import (
    generate_ah_ladder,
    generate_ou_ladder,
    price_asian_handicap,
    price_totals,
)
from .pricing.betfair_exchange import (
    BetfairMicrostructureReport,
    BetfairSnapshot,
    analyze_betfair_microstructure,
)
from .pricing.devig import devig_1x2, devig_power, devig_shin
from .pricing.htft import HTFTAnalysis, build_league_ht_profiles, price_half_full_time
from .pricing.kelly import (
    MarketAnomalyReport,
    analyze_market_anomalies,
    expected_value_1x2,
    fractional_kelly_binary,
    fractional_kelly_breakdown,
)
from .pricing.risk_policy import (
    DEFAULT_REFERENCE_BANKROLL,
    EV_ANOMALY_UPPER_CAP,
    GOALS_BLEND_MODEL_WEIGHT,
    RiskControlResult,
    SINGLE_BET_MAX_BANKROLL_PCT,
    apply_match_level_risk_controls,
    blend_goals_prob_with_market,
    blend_totals_outcome_breakdown,
    clamp_kelly_fraction,
    classify_execution_tier,
    compute_market_vig,
    get_correlation_group,
    get_direction_blend_weight,
    get_dynamic_min_ev,
    log_linear_blend_probs,
)
from .pricing.score_matrix import ScoreMatrix


def _compute_competition_home_advantages(
    matches: list[Any],
    global_home_adv: float,
    prior_strength: float = 60.0,
) -> tuple[dict[str, float], dict[str, str]]:
    """经验贝叶斯分层估计各赛事真实主场优势（消除全球通库单一主场系数对意甲/荷甲高估、西甲/欧罗巴低估的结构性偏差）。

    返回 `(comp_home_adv, team_primary_comp)`：
    - `comp_home_adv[comp] = exp((N * ln(avg_H / avg_A) + k0 * ln(global_ha)) / (N + k0))`，截断至 `[1.05, 1.40]`；
    - `team_primary_comp[team]` 为每支球队出现频次最高的所属联赛。
    """
    comp_goals: dict[str, list[tuple[float, float]]] = defaultdict(list)
    team_comp_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for m in matches:
        if not getattr(m, "is_finished", False):
            continue
        hg = getattr(m, "home_goals", None)
        ag = getattr(m, "away_goals", None)
        if hg is None or ag is None:
            continue
        comp = str(
            (getattr(m, "market_open_odds", None) or {}).get("competition")
            or (getattr(m, "market_close_odds", None) or {}).get("competition")
            or ""
        ).strip()
        if not comp:
            continue
        comp_goals[comp].append((float(hg), float(ag)))
        team_comp_counts[str(m.home_team)][comp] += 1
        team_comp_counts[str(m.away_team)][comp] += 1

    log_global = float(np.log(max(1.01, float(global_home_adv))))
    k0 = max(1.0, float(prior_strength))
    comp_ha: dict[str, float] = {}
    for comp, pairs in comp_goals.items():
        n = len(pairs)
        if n < 15:
            continue
        avg_h = float(np.mean([p[0] for p in pairs]))
        avg_a = float(np.mean([p[1] for p in pairs]))
        if avg_h <= 0.2 or avg_a <= 0.2:
            continue
        emp_log_ha = float(np.log(avg_h / avg_a))
        shrunk = (n * emp_log_ha + k0 * log_global) / (n + k0)
        comp_ha[comp] = float(np.clip(np.exp(shrunk), 1.05, 1.40))

    team_primary: dict[str, str] = {}
    for t, cmap in team_comp_counts.items():
        if cmap:
            team_primary[t] = max(cmap.items(), key=lambda kv: kv[1])[0]
    return comp_ha, team_primary

RETAINED_PHASE3_FEATURES = [
    "dc_p_h",
    "dc_p_d",
    "dc_p_a",
    "dc_lam_diff",
    "dc_lam_total",
    "elo_diff",
    "elo_prob_h",
    "elo_prob_a",
    "elo_vs_dc_h",
    "roll5_npxg_diff",
    "roll15_npxg_diff",
    "roll15_venue_npxg_diff",
    "roll15_sot_share_diff",
    "roll15_finishing_luck_diff",
    "roll5_gd_diff",
    "roll15_gd_diff",
    "roll5_sot_share_diff",
]

TOP5_LEAGUE_CODES = ("E0", "SP1", "D1", "I1", "F1")

SUPPORTED_LEAGUES = {
    "GLOBAL_CLUB": "全球俱乐部实时通库 (欧冠/欧罗巴/亚冠/五大联赛/日职/韩K/巴甲/澳超等)",
    "GLOBAL_INTL": "国际国家队大赛库 (世界杯/世预赛/欧国联/欧洲杯/亚洲杯 + 26人身价锚)",
    "E0": "英超 - Pinnacle历史精算库 (Premier League)",
    "SP1": "西甲 - Pinnacle历史精算库 (La Liga)",
    "D1": "德甲 - Pinnacle历史精算库 (Bundesliga)",
    "I1": "意甲 - Pinnacle历史精算库 (Serie A)",
    "F1": "法甲 - Pinnacle历史精算库 (Ligue 1)",
    "JPN": "日职联 - Pinnacle历史精算库 (J1 League)",
    "BRA": "巴甲 - Pinnacle历史精算库 (Brasileirão)",
    "N1": "荷甲 - Pinnacle历史精算库 (Eredivisie)",
    "P1": "葡超 - Pinnacle历史精算库 (Primeira Liga)",
    "E1": "英冠 - Pinnacle历史精算库 (Championship)",
    "D2": "德乙 - Pinnacle历史精算库 (2. Bundesliga)",
    "USA": "美职联 - Pinnacle历史精算库 (MLS)",
}

LIVE_SEASONS_DEFAULT = ["2122", "2223", "2324", "2425", "2526", "2627"]
VenueMode = Literal["standard", "neutral", "host_home", "host_away"]


@dataclass
class MatchPricingOutput:
    """单场比赛全维度定价、价值对比与盘口风控数据包。"""

    league: str
    home_team: str
    away_team: str
    neutral_venue: bool
    venue_mode: str
    knockout_stage: bool
    lambda_home: float
    lambda_away: float
    dc_probs_1x2: tuple[float, float, float]
    final_probs_1x2: tuple[float, float, float]
    fair_odds_1x2: tuple[float, float, float]
    score_matrix: ScoreMatrix
    top5_scores: list[dict[str, Any]]
    ah_ladder: list[dict[str, float]]
    ou_ladder: list[dict[str, float]]
    context_features: dict[str, float]
    opportunities: list[dict[str, Any]]
    best_opportunity: dict[str, Any] | None
    anomaly_report: MarketAnomalyReport
    home_sample_matches: int = 0
    away_sample_matches: int = 0
    low_sample_warning: bool = False
    htft_analysis: HTFTAnalysis | None = None
    home_luck_15: float = 0.0
    away_luck_15: float = 0.0
    lineup_report: LineupAdjustmentReport | None = None
    betfair_report: BetfairMicrostructureReport | None = None
    bankroll_used: float = DEFAULT_REFERENCE_BANKROLL
    effective_kelly_fraction: float = 0.25
    ttg_rows: list[dict[str, Any]] = field(default_factory=list)
    crs_rows: list[dict[str, Any]] = field(default_factory=list)


class FairOddsPricingService:
    """跨联赛状态化定价引擎服务。"""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir).resolve()
        self.db_path = self.data_dir / "fair_odds.db"
        self.raw_csv_dir = self.data_dir / "raw_csv"
        self.raw_xg_dir = self.data_dir / "raw_xg"
        _cand_legacy = self.data_dir.parent.parent / "data" / "football.db"
        if not _cand_legacy.exists():
            _alt_legacy = self.data_dir.parent.parent.parent / "football" / "data" / "football.db"
            if _alt_legacy.exists():
                _cand_legacy = _alt_legacy
        self.legacy_db_path = _cand_legacy

        self._fitted_leagues: dict[str, dict[str, Any]] = {}
        self._asof_replay_cache: dict[str, dict[str, Any]] = {}
        self._pooled_top5_ml: MLResidualCalibrator | None = None
        self._rt_collector = SportteryRealtimeCollector(timeout_sec=6, cache_dir=self.data_dir)
        # 最近一次赛程拉取实际生效的数据来源（供看板大厅顶部状态提示展示）
        self.last_fixture_source: str = SOURCE_DIRECT
        self.last_fixture_source_note: str = ""
        self.last_fixture_tier_diagnostic: str = ""

    def sync_realtime_global(self, days_back: int = 14) -> dict[str, int]:
        """实时同步刚完场的全球主流赛事比分并刷新今日待赛缓存。"""
        with FairOddsStore(self.db_path) as store:
            existing_club = store.count("GLOBAL_CLUB")
            existing_intl = store.count("GLOBAL_INTL")

        records = []
        if existing_club + existing_intl < 300:
            records.extend(import_legacy_sporttery_history(self.legacy_db_path))
            eff_days = max(days_back, 35)
        else:
            eff_days = days_back

        fresh = self._rt_collector.fetch_finished_matches(days_back=eff_days, include_live_finished=True)
        records.extend(fresh)

        with FairOddsStore(self.db_path) as store:
            upserted = store.upsert_matches(records)
            total_club = store.count("GLOBAL_CLUB")
            total_intl = store.count("GLOBAL_INTL")

        xg_sync = enrich_global_club_from_local_pools(self.db_path, persist_to_db=True)
        overseas_cnt = 0
        with BetLedgerStore(self.db_path, cloud_sync=True) as ledger:
            ledger.refresh_closing_odds_from_live_cache(self.data_dir)
            settle_stats = ledger.auto_settle_pending_bets()
            ledger.backfill_historical_fair_clv()
            rem_pending = ledger.list_pending_dicts()

        if rem_pending:
            from .data.odds_autofill import load_saved_odds_api_key
            from .data.overseas_scores import fetch_overseas_finished_scores_for_bets

            overseas_recs = fetch_overseas_finished_scores_for_bets(
                rem_pending,
                odds_api_key=load_saved_odds_api_key(self.data_dir),
            )
            if overseas_recs:
                overseas_cnt = len(overseas_recs)
                with FairOddsStore(self.db_path) as store:
                    upserted += store.upsert_matches(overseas_recs)
                with BetLedgerStore(self.db_path, cloud_sync=True) as ledger:
                    s2 = ledger.auto_settle_pending_bets()
                    settle_stats["settled"] += s2["settled"]

        self._fitted_leagues.pop("GLOBAL_CLUB", None)
        self._fitted_leagues.pop("GLOBAL_INTL", None)
        self._asof_replay_cache.clear()
        self._rt_collector.fetch_today_upcoming(use_cache_first=False)
        fetch_leisu_guide_fixtures(cache_dir=self.data_dir, use_cache_first=False)
        return {
            "fetched_fresh": len(fresh) + overseas_cnt,
            "upserted_total": upserted,
            "global_club_matches": total_club,
            "global_intl_matches": total_intl,
            "cross_pool_xg_matched": xg_sync["matched_xg"],
            "ledger_settled": settle_stats["settled"],
            "overseas_fetched": overseas_cnt,
        }

    def sync_recent_finished_and_settle(self, days_back: int = 7, odds_api_key: str = "") -> dict[str, int]:
        """轻量级账本专用同步：极速拉取近 N 天刚完场赛果入库（含海外节点 OpenLigaDB/ESPN 自动兜底）并自动批改待开奖注单。"""
        fresh = self._rt_collector.fetch_finished_matches(days_back=days_back, include_live_finished=True)
        upserted = 0
        if fresh:
            with FairOddsStore(self.db_path) as store:
                upserted = store.upsert_matches(fresh)
            self._fitted_leagues.pop("GLOBAL_CLUB", None)
            self._fitted_leagues.pop("GLOBAL_INTL", None)
            self._asof_replay_cache.clear()

        with BetLedgerStore(self.db_path, cloud_sync=True) as ledger:
            clv_updated = ledger.refresh_closing_odds_from_live_cache(self.data_dir)
            settle_stats = ledger.auto_settle_pending_bets()
            clv_updated += ledger.backfill_historical_fair_clv()
            rem_pending = ledger.list_pending_dicts()

        overseas_cnt = 0
        if rem_pending:
            from .data.odds_autofill import load_saved_odds_api_key
            from .data.overseas_scores import fetch_overseas_finished_scores_for_bets

            eff_key = odds_api_key.strip() or load_saved_odds_api_key(self.data_dir)
            overseas_recs = fetch_overseas_finished_scores_for_bets(rem_pending, odds_api_key=eff_key)
            if overseas_recs:
                overseas_cnt = len(overseas_recs)
                with FairOddsStore(self.db_path) as store:
                    upserted += store.upsert_matches(overseas_recs)
                self._fitted_leagues.pop("GLOBAL_CLUB", None)
                self._fitted_leagues.pop("GLOBAL_INTL", None)
                self._asof_replay_cache.clear()
                with BetLedgerStore(self.db_path, cloud_sync=True) as ledger:
                    s2 = ledger.auto_settle_pending_bets()
                    settle_stats["settled"] += s2["settled"]

        return {
            "fetched_fresh": len(fresh) + overseas_cnt,
            "sporttery_fetched": len(fresh),
            "overseas_fetched": overseas_cnt,
            "upserted": upserted,
            "clv_updated": clv_updated,
            "checked": settle_stats["checked"],
            "settled": settle_stats["settled"],
        }

    def _merge_with_rolling_archive(
        self,
        fresh_fixtures: list[UpcomingFixture],
        retention_hours: float = 36.0,
    ) -> list[UpcomingFixture]:
        """本地滚动归档池：即使体彩和雷速官网次日下架昨日赛程，本地仍自动保留近 36 小时（1.5 天）完整盘口与情报供复盘。"""
        archive_path = self.data_dir / "raw_live" / "rolling_fixtures_archive.json"
        now = bjt_now_naive()
        min_keep_time = now - timedelta(hours=retention_hours)

        def _absorb_fields(primary: UpcomingFixture, secondary: UpcomingFixture) -> UpcomingFixture:
            if primary.had_odds is None and secondary.had_odds is not None:
                primary.had_odds = secondary.had_odds
            if primary.hhad_odds is None and secondary.hhad_odds is not None:
                primary.hhad_line = secondary.hhad_line
                primary.hhad_odds = secondary.hhad_odds
            if primary.hafu_odds is None and secondary.hafu_odds is not None:
                primary.hafu_odds = secondary.hafu_odds
            if primary.ttg_odds is None and secondary.ttg_odds is not None:
                primary.ttg_odds = secondary.ttg_odds
            if not primary.leisu_intel and secondary.leisu_intel:
                primary.leisu_intel = secondary.leisu_intel
            if not primary.home_rank and secondary.home_rank:
                primary.home_rank = secondary.home_rank
            if not primary.away_rank and secondary.away_rank:
                primary.away_rank = secondary.away_rank
            if "体彩" in primary.source_tag and ("雷速" in secondary.source_tag or secondary.leisu_intel or secondary.home_rank):
                primary.source_tag = "体彩+雷速"
            return primary

        def _is_same_fixture(f1: UpcomingFixture, f2: UpcomingFixture) -> bool:
            if abs((f1.kickoff_time - f2.kickoff_time).total_seconds()) > 90 * 60:
                return False
            both = _teams_overlap(f1.home_team, f2.home_team) and _teams_overlap(f1.away_team, f2.away_team)
            same_comp_one = (
                f1.competition == f2.competition
                and (_teams_overlap(f1.home_team, f2.home_team) or _teams_overlap(f1.away_team, f2.away_team))
            )
            return both or same_comp_one

        # 将体彩/融合场次优先、雷速独立推荐其次，统一去重并合并别名错位残留项
        by_key: dict[str, UpcomingFixture] = {}
        combined_stream: list[UpcomingFixture] = []
        if archive_path.exists():
            try:
                raw_list = json.loads(archive_path.read_text(encoding="utf-8"))
                for item in raw_list:
                    kt = to_bjt_aware(datetime.fromisoformat(item["kickoff_time"])).replace(tzinfo=None)
                    if kt < min_keep_time:
                        continue
                    combined_stream.append(
                        UpcomingFixture(
                            match_id=item["match_id"],
                            match_num_str=item["match_num_str"],
                            competition=item["competition"],
                            pool_code=item["pool_code"],
                            kickoff_time=kt,
                            home_team=item["home_team"],
                            away_team=item["away_team"],
                            home_rank=item.get("home_rank", ""),
                            away_rank=item.get("away_rank", ""),
                            had_odds=tuple(item["had_odds"]) if item.get("had_odds") else None,  # type: ignore[arg-type]
                            hhad_line=item.get("hhad_line"),
                            hhad_odds=tuple(item["hhad_odds"]) if item.get("hhad_odds") else None,  # type: ignore[arg-type]
                            ou25_implied_odds=tuple(item["ou25_implied_odds"]) if item.get("ou25_implied_odds") else None,  # type: ignore[arg-type]
                            is_neutral_default=bool(item.get("is_neutral_default", False)),
                            source_tag=item.get("source_tag", "体彩"),
                            leisu_intel=item.get("leisu_intel", ""),
                            hafu_odds=item.get("hafu_odds"),
                            ttg_odds=item.get("ttg_odds"),
                        )
                    )
            except Exception:
                pass

        for fx in combined_stream + list(fresh_fixtures):
            k = f"{fx.kickoff_time.strftime('%Y-%m-%d')}::{fx.home_team}::{fx.away_team}"
            prev_key: str | None = k if k in by_key else None
            if prev_key is None:
                for cand_k, cand_fx in by_key.items():
                    if _is_same_fixture(fx, cand_fx):
                        prev_key = cand_k
                        break

            if prev_key is None:
                by_key[k] = fx
                continue

            prev_fx = by_key[prev_key]
            # 体彩/体彩+雷速 永远优先于纯雷速推荐（避免同场出现“体彩+雷速”和过期“雷速#xxxx”两条并存）
            fx_is_st = fx.source_tag != "雷速推荐"
            prev_is_st = prev_fx.source_tag != "雷速推荐"
            if fx_is_st and not prev_is_st:
                del by_key[prev_key]
                by_key[k] = _absorb_fields(fx, prev_fx)
            elif prev_is_st and not fx_is_st:
                by_key[prev_key] = _absorb_fields(prev_fx, fx)
            else:
                # 同源更新：保留最新抓到的记录并继承归档里的最后一口赔率/情报
                del by_key[prev_key]
                by_key[k] = _absorb_fields(fx, prev_fx)

        merged_all = [f for f in by_key.values() if f.kickoff_time >= min_keep_time]
        merged_all.sort(key=lambda x: (x.kickoff_time, x.match_num_str))

        try:
            serializable = [
                {
                    "match_id": f.match_id,
                    "match_num_str": f.match_num_str,
                    "competition": f.competition,
                    "pool_code": f.pool_code,
                    "kickoff_time": f.kickoff_time.isoformat(),
                    "home_team": f.home_team,
                    "away_team": f.away_team,
                    "home_rank": f.home_rank,
                    "away_rank": f.away_rank,
                    "had_odds": list(f.had_odds) if f.had_odds else None,
                    "hhad_line": f.hhad_line,
                    "hhad_odds": list(f.hhad_odds) if f.hhad_odds else None,
                    "ou25_implied_odds": list(f.ou25_implied_odds) if f.ou25_implied_odds else None,
                    "is_neutral_default": f.is_neutral_default,
                    "source_tag": f.source_tag,
                    "leisu_intel": f.leisu_intel,
                    "hafu_odds": f.hafu_odds,
                    "ttg_odds": f.ttg_odds,
                }
                for f in merged_all
            ]
            archive_path.write_text(json.dumps(serializable, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

        return merged_all

    def fetch_today_upcoming(
        self,
        use_cache_first: bool = True,
        include_leisu: bool = True,
        hide_finished: bool = False,
    ) -> list[UpcomingFixture]:
        """拉取并合并『体彩在售 + 雷速推荐页 + 近36小时本地保留池』焦点赛程。

        赛程拉取链路已升级为『直连实时源 -> Gist 云端快照 -> 海外免封公开赛程源』三层兜底：
        海外机房被 567/405 拦截时，仍能拿到未来未开球赛事，不再回退到全是完场的旧归档。
        """
        resolution = self.fetch_upcoming_resolution(use_cache_first=use_cache_first, include_leisu=include_leisu)
        self.last_fixture_source = resolution.source
        self.last_fixture_source_note = resolution.note
        self.last_fixture_tier_diagnostic = resolution.tier_diagnostic

        if resolution.use_rolling_archive:
            merged = self._merge_with_rolling_archive(resolution.fixtures, retention_hours=36.0)
        else:
            # 海外兜底赛程源生效时：不读写国内滚动归档，避免英文队名/完场旧场次污染本地快照
            merged = list(resolution.fixtures)
        if not use_cache_first and merged:
            try:
                from .backtest.cloud_sync import push_live_fixtures_to_cloud

                push_live_fixtures_to_cloud(self.data_dir)
            except Exception:
                pass

        if hide_finished:
            now_bjt_naive = bjt_now_naive()
            return [f for f in merged if to_bjt_aware(f.kickoff_time).replace(tzinfo=None) >= now_bjt_naive]
        return merged

    def fetch_upcoming_resolution(
        self,
        *,
        use_cache_first: bool = True,
        include_leisu: bool = True,
    ) -> FixtureResolution:
        """执行『直连 -> Gist 快照 -> 海外公开源』赛程兜底调度，并返回本次生效的数据来源。"""

        def _direct_fetcher() -> list[UpcomingFixture]:
            st_list = self._rt_collector.fetch_today_upcoming(use_cache_first=use_cache_first)
            if not include_leisu:
                return list(st_list)
            ls_list = fetch_leisu_guide_fixtures(cache_dir=self.data_dir, use_cache_first=use_cache_first)
            known_teams: set[str] = set()
            if "GLOBAL_CLUB" in self._fitted_leagues:
                known_teams.update(self._fitted_leagues["GLOBAL_CLUB"]["teams"])
            else:
                try:
                    known_teams.update(self.ensure_league_ready("GLOBAL_CLUB")["teams"])
                except Exception:
                    pass
            return merge_sporttery_and_leisu(st_list, ls_list, known_db_teams=known_teams)

        return resolve_upcoming_fixtures(
            self.data_dir,
            _direct_fetcher,
            espn_fetcher=self._fetch_espn_fallback_fixtures,
            odds_api_fetcher=self._fetch_odds_api_fallback_fixtures,
        )

    def _fetch_espn_fallback_fixtures(self) -> list[UpcomingFixture]:
        """海外免封公开赛程源：优先复用已拟合库内的中文队名做精准对齐（不触发额外建模开销）。"""
        known_teams: set[str] = set()
        for pool_code in ("GLOBAL_CLUB", "GLOBAL_INTL"):
            bundle = self._fitted_leagues.get(pool_code)
            if bundle:
                try:
                    known_teams.update(bundle["teams"])
                except Exception:
                    continue
        return fetch_espn_upcoming_fixtures(known_cn_teams=known_teams or None)

    def _fetch_odds_api_fallback_fixtures(self) -> list[UpcomingFixture]:
        """海外平博兜底源（The Odds API）：与 ESPN 互为补充，且自带平博盘口。

        复用已拟合库内的中文队名做精准对齐；未配置 API Key 时静默返回空。
        """
        known_teams: set[str] = set()
        for pool_code in ("GLOBAL_CLUB", "GLOBAL_INTL"):
            bundle = self._fitted_leagues.get(pool_code)
            if bundle:
                try:
                    known_teams.update(bundle["teams"])
                except Exception:
                    continue
        return fetch_odds_api_upcoming_fixtures(self.data_dir, known_cn_teams=known_teams or None)

    def sync_league_data(
        self,
        league: str = "E0",
        seasons: list[str] | None = None,
        force_refresh: bool = False,
    ) -> int:
        if league in ("GLOBAL_CLUB", "GLOBAL_INTL"):
            stats = self.sync_realtime_global(days_back=30 if force_refresh else 14)
            return stats["upserted_total"]

        loader = FootballDataUKLoader(raw_cache_dir=self.raw_csv_dir)
        if league in EXTRA_NEW_LEAGUES:
            all_recs = loader.fetch_and_parse(league=league, force_refresh=force_refresh)
        else:
            seasons = seasons or LIVE_SEASONS_DEFAULT
            all_recs = []
            for s in seasons:
                try:
                    recs = loader.fetch_and_parse(league=league, seasons=[s], force_refresh=force_refresh)
                    all_recs.extend(recs)
                except Exception:
                    continue

        ext_xg = SoccerDataXGProvider(self.raw_xg_dir)
        enrich_records_with_npxg(all_recs, external_provider=ext_xg)
        with FairOddsStore(self.db_path) as store:
            n = store.upsert_matches(all_recs)
        enrich_global_club_from_local_pools(self.db_path, persist_to_db=True)
        with BetLedgerStore(self.db_path, cloud_sync=True) as ledger:
            ledger.auto_settle_pending_bets()
        self._fitted_leagues.pop(league, None)
        self._fitted_leagues.pop("GLOBAL_CLUB", None)
        if league in TOP5_LEAGUE_CODES:
            self._pooled_top5_ml = None
        return n

    def _extract_league_training_stream(
        self,
        matches: list[Any],
        xi_val: float,
    ) -> tuple[RollingContextExtractor, list[list[float]], list[tuple[float, float, float]], list[int]]:
        """严格防穿越提取单联赛时序特征样本（供单联赛或五大联赛万场联合 GBDT 训练复用）。"""
        dc_rolling = TimeDecayedDixonColes(xi=xi_val, use_hybrid_xg=True, xg_weight=0.70, offseason_reversion=0.20)
        extractor = RollingContextExtractor(use_xg_in_elo=True)
        last_fit: datetime | None = None
        X_rows: list[list[float]] = []
        p_rows: list[tuple[float, float, float]] = []
        y_rows: list[int] = []

        for idx, m in enumerate(matches):
            if idx < 100:
                extractor.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
                continue
            if last_fit is None or (m.kickoff_time - last_fit) >= timedelta(days=28):
                cutoff = m.kickoff_time - timedelta(hours=2.2)
                past_m = [x for x in matches[:idx] if x.kickoff_time <= cutoff]
                if len(past_m) >= 80:
                    dc_rolling.fit(past_m, as_of_time=m.kickoff_time)
                    last_fit = m.kickoff_time
            if dc_rolling.is_fitted_:
                sm = dc_rolling.predict_score_matrix(m.home_team, m.away_team)
                dc_p = sm.probs_1x2()
                feats = extractor.extract_and_enqueue(m, dc_p, (sm.lambda_home, sm.lambda_away))
                if idx >= 360 and m.outcome_index is not None:
                    X_rows.append([feats[c] for c in RETAINED_PHASE3_FEATURES])
                    p_rows.append(dc_p)
                    y_rows.append(m.outcome_index)
            else:
                extractor.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))

        latest_cutoff = matches[-1].kickoff_time + timedelta(days=3)
        extractor._flush_before(latest_cutoff)
        extractor.elo.flush_finished_before(latest_cutoff)
        return extractor, X_rows, p_rows, y_rows

    def _get_or_fit_top5_pooled_ml(self) -> tuple[MLResidualCalibrator, int]:
        """合并本地已入库的五大联赛（`2021-22` 起避开空场期的干净样本，最高近万场）联合训练低方差 LightGBM 校准层。"""
        if self._pooled_top5_ml is not None:
            return self._pooled_top5_ml, getattr(self, "_pooled_top5_samples", 0)

        pooled_rows: list[tuple[datetime, list[float], tuple[float, float, float], int]] = []
        xg_prov = SoccerDataXGProvider(self.raw_xg_dir)

        with FairOddsStore(self.db_path) as store:
            for lg in TOP5_LEAGUE_CODES:
                if store.count(lg) < 450:
                    continue
                ms = store.list_all(league=lg)
                enrich_records_with_npxg(ms, external_provider=xg_prov)
                _, xs, ps, ys = self._extract_league_training_stream(ms, xi_val=0.0025)
                # 对齐时间戳做全局严格时间排序后拟合
                valid_ms = [m for m in ms[360:] if m.outcome_index is not None]
                for m_item, x_item, p_item, y_item in zip(valid_ms[-len(ys) :], xs, ps, ys):
                    pooled_rows.append((m_item.kickoff_time, x_item, p_item, y_item))

        pooled_rows.sort(key=lambda tup: tup[0])
        cfg = ResidualModelConfig(feature_names=RETAINED_PHASE3_FEATURES, calibration="none")
        ml_cal = MLResidualCalibrator(cfg)
        if len(pooled_rows) >= 200:
            X_all = np.asarray([r[1] for r in pooled_rows], dtype=float)
            P_all = np.asarray([r[2] for r in pooled_rows], dtype=float)
            Y_all = np.asarray([r[3] for r in pooled_rows], dtype=int)
            ml_cal.fit(X_all, P_all, Y_all)

        self._pooled_top5_ml = ml_cal
        self._pooled_top5_samples = len(pooled_rows)
        return ml_cal, len(pooled_rows)

    def ensure_league_ready(self, league: str = "E0") -> dict[str, Any]:
        """按你我对齐的『联赛 vs 国家队大赛双套精算配置表』拟合指定赛事库。"""
        if league in self._fitted_leagues:
            with FairOddsStore(self.db_path) as store:
                cur_cnt = store.count(league)
            if cur_cnt == self._fitted_leagues[league].get("matches_count"):
                return self._fitted_leagues[league]
            self._fitted_leagues.pop(league, None)
            self._asof_replay_cache.clear()

        with FairOddsStore(self.db_path) as store:
            min_needed = 40 if league == "GLOBAL_INTL" else 150
            if store.count(league=league) < min_needed:
                self.sync_league_data(league=league)
            matches = store.list_all(league=league)

        if len(matches) < 15:
            raise RuntimeError(f"赛事库 {league} 完场样本不足 ({len(matches)} 场)，请先点击同步数据。")

        if league == "GLOBAL_CLUB":
            enrich_global_club_from_local_pools(self.db_path, records=matches, persist_to_db=False)
        enrich_records_with_npxg(matches, external_provider=SoccerDataXGProvider(self.raw_xg_dir))
        latest_cutoff = matches[-1].kickoff_time + timedelta(days=1)

        is_intl = league == "GLOBAL_INTL"
        is_global_club = league == "GLOBAL_CLUB"

        if is_intl:
            # 国家队三层架构：
            # 1) 实力主干严格只取近 3.5 年 (1,280 天) 全口径国际赛 + ~1年半衰期 (xi=0.0019)，彻底斩断 8 年前陈旧战绩；
            # 2) 全队 26 人德转身价对数先验锚 (l2_reg=0.065 贝叶斯融合)；
            # 3) 正赛 1.00 / 预选 0.80 / 欧国联 0.65 / 友谊 0.30 分级权重。
            all_intl_teams = sorted({m.home_team for m in matches} | {m.away_team for m in matches})
            tier_priors = build_national_team_priors(all_intl_teams)
            dc_final = TimeDecayedDixonColes(
                xi=0.0019,
                l2_reg=4.5,
                min_team_matches=8,
                use_hybrid_xg=True,
                xg_weight=0.70,
                team_tier_priors=tier_priors,
                max_history_days=1280.0,
                competition_weights=COMPETITION_IMPORTANCE_WEIGHTS,
                offseason_reversion=0.0,
            )
            dc_final.fit(matches, as_of_time=latest_cutoff)

            extractor = RollingContextExtractor(use_xg_in_elo=True, competition_weights=COMPETITION_IMPORTANCE_WEIGHTS)
            extractor.elo.season_reversion = 0.05
            # 用身价对数先验初始化各国基准 Elo（消除跨洲 Elo 汇率孤岛！）
            for t_name, p_off in tier_priors.items():
                extractor.elo.ratings[t_name] = 1500.0 + p_off * 620.0
            recent_intl = [
                m for m in matches if (latest_cutoff - m.kickoff_time).total_seconds() / 86400.0 <= 1460.0
            ]
            for m in recent_intl:
                extractor.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
            extractor._flush_before(latest_cutoff + timedelta(days=3))
            extractor.elo.flush_finished_before(latest_cutoff + timedelta(days=3))
            ml_cal = MLResidualCalibrator(ResidualModelConfig(feature_names=RETAINED_PHASE3_FEATURES))
            pooled_n = 0

        elif is_global_club:
            # 全球俱乐部池：近 3 年黄金期 + 经 Pinnacle 收盘赔率实证标定的 l2_reg=0.45 + 跨库真实射门 NPxG + 万场联合 LightGBM 校准层
            tier_priors = compute_team_tier_priors(matches)
            dc_final = TimeDecayedDixonColes(
                xi=0.0025,
                l2_reg=0.45,
                use_hybrid_xg=True,
                xg_weight=0.70,
                team_tier_priors=tier_priors,
                max_history_days=1095.0,
                competition_weights=COMPETITION_IMPORTANCE_WEIGHTS,
                offseason_reversion=0.20,
            )
            dc_final.fit(matches, as_of_time=latest_cutoff)

            extractor = RollingContextExtractor(use_xg_in_elo=True, competition_weights=COMPETITION_IMPORTANCE_WEIGHTS)
            for t_name, p_off in tier_priors.items():
                extractor.elo.ratings[t_name] = 1500.0 + p_off * 520.0
            for m in matches:
                extractor.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
            extractor._flush_before(latest_cutoff + timedelta(days=3))
            extractor.elo.flush_finished_before(latest_cutoff + timedelta(days=3))
            ml_cal, pooled_n = self._get_or_fit_top5_pooled_ml()

        else:
            # 单国长历史库（五大联赛及日职/巴甲等）：指数衰减 + 夏窗 20% 均值回归 + 五大联赛万场联合校准层
            dc_final = TimeDecayedDixonColes(
                xi=0.0025,
                l2_reg=0.005,
                use_hybrid_xg=True,
                xg_weight=0.70,
                offseason_reversion=0.20,
            )
            dc_final.fit(matches, as_of_time=latest_cutoff)
            extractor, X_rows, p_rows, y_rows = self._extract_league_training_stream(matches, xi_val=0.0025)

            if league in TOP5_LEAGUE_CODES:
                ml_cal, pooled_n = self._get_or_fit_top5_pooled_ml()
            else:
                ml_cal = MLResidualCalibrator(ResidualModelConfig(feature_names=RETAINED_PHASE3_FEATURES, calibration="none"))
                if len(y_rows) >= 200:
                    ml_cal.fit(np.asarray(X_rows), np.asarray(p_rows), np.asarray(y_rows))
                pooled_n = len(y_rows)

        comp_teams: dict[str, set[str]] = defaultdict(set)
        for m in matches:
            comp = str((m.market_open_odds or {}).get("competition") or (m.market_close_odds or {}).get("competition") or league)
            comp_teams[comp].add(m.home_team)
            comp_teams[comp].add(m.away_team)

        ht_profiles, base_ht_share = build_league_ht_profiles(matches)
        comp_home_adv, team_primary_comp = _compute_competition_home_advantages(
            matches, global_home_adv=dc_final.home_adv_
        )

        bundle = {
            "league": league,
            "matches_count": len(matches),
            "all_matches": matches,
            "latest_match_dt": matches[-1].kickoff_time,
            "pooled_ml_samples": pooled_n,
            "latest_match_date": matches[-1].kickoff_time.strftime("%Y-%m-%d"),
            "latest_season": matches[-1].season,
            "teams": sorted(dc_final.teams_),
            "competitions_map": {k: sorted(v) for k, v in sorted(comp_teams.items(), key=lambda kv: -len(kv[1]))},
            "dc_model": dc_final,
            "extractor": extractor,
            "ml_model": ml_cal,
            "ht_profiles": ht_profiles,
            "base_ht_share": base_ht_share,
            "comp_home_adv": comp_home_adv,
            "team_primary_comp": team_primary_comp,
        }
        self._fitted_leagues[league] = bundle
        return bundle

    def _get_asof_replay_bundle(self, league: str, kickoff_time: datetime) -> dict[str, Any]:
        """严防赛后复盘穿越：当查看近 36h 归档中已完场的昨日比赛时，严格回滚至开球前 2.2 小时的赛前模型状态！"""
        base_b = self.ensure_league_ready(league)
        cutoff = kickoff_time - timedelta(hours=2.2)
        latest_dt: datetime = base_b["latest_match_dt"]
        if cutoff >= latest_dt:
            return base_b

        # 按 6 小时桶缓存历史回放模型，确保昨晚整轮 18 场欧罗巴共享同一次拟合（秒开不卡顿）
        bucket_hour = (cutoff.hour // 6) * 6
        cache_key = f"{league}::{cutoff.strftime('%Y-%m-%d')}_{bucket_hour:02d}"
        if cache_key in self._asof_replay_cache:
            return self._asof_replay_cache[cache_key]

        past_matches = [m for m in base_b["all_matches"] if m.kickoff_time <= cutoff]
        if len(past_matches) < 30:
            return base_b

        asof_cut = cutoff + timedelta(minutes=1)
        if league == "GLOBAL_INTL":
            all_intl_teams = sorted({m.home_team for m in past_matches} | {m.away_team for m in past_matches})
            tier_priors = build_national_team_priors(all_intl_teams)
            dc_hist = TimeDecayedDixonColes(
                xi=0.0019, l2_reg=4.5, min_team_matches=8, use_hybrid_xg=True, xg_weight=0.70,
                team_tier_priors=tier_priors, max_history_days=1280.0,
                competition_weights=COMPETITION_IMPORTANCE_WEIGHTS, offseason_reversion=0.0,
            )
            dc_hist.fit(past_matches, as_of_time=asof_cut)
            ext_hist = RollingContextExtractor(use_xg_in_elo=True, competition_weights=COMPETITION_IMPORTANCE_WEIGHTS)
            ext_hist.elo.season_reversion = 0.05
            for t_name, p_off in tier_priors.items():
                ext_hist.elo.ratings[t_name] = 1500.0 + p_off * 620.0
            for m in [x for x in past_matches if (asof_cut - x.kickoff_time).total_seconds() / 86400.0 <= 1460.0]:
                ext_hist.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
        elif league == "GLOBAL_CLUB":
            tier_priors = compute_team_tier_priors(past_matches)
            dc_hist = TimeDecayedDixonColes(
                xi=0.0025, l2_reg=0.45, use_hybrid_xg=True, xg_weight=0.70,
                team_tier_priors=tier_priors, max_history_days=1095.0,
                competition_weights=COMPETITION_IMPORTANCE_WEIGHTS, offseason_reversion=0.20,
            )
            dc_hist.fit(past_matches, as_of_time=asof_cut)
            ext_hist = RollingContextExtractor(use_xg_in_elo=True, competition_weights=COMPETITION_IMPORTANCE_WEIGHTS)
            for t_name, p_off in tier_priors.items():
                ext_hist.elo.ratings[t_name] = 1500.0 + p_off * 520.0
            for m in past_matches:
                ext_hist.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))
        else:
            dc_hist = TimeDecayedDixonColes(xi=0.0025, l2_reg=0.005, use_hybrid_xg=True, xg_weight=0.70, offseason_reversion=0.20)
            dc_hist.fit(past_matches, as_of_time=asof_cut)
            ext_hist = RollingContextExtractor(use_xg_in_elo=True)
            for m in past_matches:
                ext_hist.extract_and_enqueue(m, (0.45, 0.27, 0.28), (1.45, 1.15))

        ext_hist._flush_before(asof_cut)
        ext_hist.elo.flush_finished_before(asof_cut)
        ht_profs_h, base_ht_h = build_league_ht_profiles(past_matches)
        comp_ha_h, team_pc_h = _compute_competition_home_advantages(
            past_matches, global_home_adv=dc_hist.home_adv_
        )

        hist_b = {
            **base_b,
            "latest_season": past_matches[-1].season,
            "dc_model": dc_hist,
            "extractor": ext_hist,
            "ht_profiles": ht_profs_h,
            "base_ht_share": base_ht_h,
            "comp_home_adv": comp_ha_h,
            "team_primary_comp": team_pc_h,
        }
        self._asof_replay_cache[cache_key] = hist_b
        return hist_b

    def get_power_rankings(self, league: str = "E0", competition_filter: str | None = None) -> pd.DataFrame:
        b = self.ensure_league_ready(league)
        dc: TimeDecayedDixonColes = b["dc_model"]
        ext: RollingContextExtractor = b["extractor"]
        allowed_teams: set[str] | None = None
        if competition_filter and competition_filter != "全部赛事":
            allowed_teams = set(b["competitions_map"].get(competition_filter, []))

        is_intl = league == "GLOBAL_INTL"
        rows = []
        for r in dc.get_team_ratings():
            if allowed_teams is not None and r.team not in allowed_teams:
                continue
            logs = ext._team_logs.get(r.team, [])
            r15 = ext._rolling_stats(logs, 15)
            elo_val = ext.elo.ratings.get(r.team, 1500.0)
            item: dict[str, Any] = {
                "球队 (Team)": r.team,
                "动态 Elo": round(elo_val, 1),
            }
            if is_intl:
                item["26人参考德转身价(M€)"] = round(get_national_squad_value_meur(r.team), 1)
            item.update(
                {
                    "进攻强度 α": round(r.attack, 3),
                    "防守弱点 β (越低越稳)": round(r.defense, 3),
                    "近15场 NPxG净胜": round(r15["npxg_diff"], 3),
                    "近15场 运气偏差(G-xG)": round(r15["luck"], 3),
                    "有效样本场次": r.matches_played,
                }
            )
            rows.append(item)
        df = pd.DataFrame(rows)
        if not df.empty:
            df = df.sort_values(by=["动态 Elo", "进攻强度 α"], ascending=[False, False]).reset_index(drop=True)
            df.index = df.index + 1
        return df

    def price_match(
        self,
        league: str,
        home_team: str,
        away_team: str,
        neutral_venue: bool = False,
        venue_mode: VenueMode | None = None,
        knockout_stage: bool = False,
        home_squad_meur: float | None = None,
        away_squad_meur: float | None = None,
        home_rank_tag: str | None = None,
        away_rank_tag: str | None = None,
        hhad_line: float | None = None,
        hhad_odds: tuple[float, float, float] | None = None,
        hafu_odds: dict[str, float] | None = None,
        ttg_odds: dict[str, float] | None = None,
        crs_odds: dict[str, float] | None = None,
        kickoff_time: datetime | None = None,
        open_1x2: tuple[float, float, float] | None = None,
        live_1x2: tuple[float, float, float] | None = None,
        open_ah_line: float | None = None,
        live_ah_line: float | None = None,
        live_ah_odds: tuple[float, float] | None = None,
        live_ou_line: float | None = None,
        live_ou_odds: tuple[float, float] | None = None,
        devig_method: Literal["shin", "power"] = "shin",
        kelly_fraction: float = 0.25,
        bankroll: float = 10000.0,
        lineup_impact: MatchLineupAdjustmentInput | None = None,
        betfair_snapshot: BetfairSnapshot | None = None,
        competition: str | None = None,
    ) -> MatchPricingOutput:
        """执行完整精算定价（含场地东道主三态、分层联赛主场优势、对数线性市场贝叶斯后验与小样本防虚高保护）。"""
        k_time = kickoff_time or (bjt_now_naive() + timedelta(hours=3))
        b = self._get_asof_replay_bundle(league, k_time) if kickoff_time is not None else self.ensure_league_ready(league)
        dc: TimeDecayedDixonColes = b["dc_model"]
        ext: RollingContextExtractor = b["extractor"]
        ml: MLResidualCalibrator = b["ml_model"]

        eff_venue: VenueMode = venue_mode if venue_mode is not None else ("neutral" if neutral_venue else "standard")
        is_neutral_like = eff_venue != "standard"

        h_name = home_team.strip() if league.startswith("GLOBAL_") else canonical_team_name(home_team)
        a_name = away_team.strip() if league.startswith("GLOBAL_") else canonical_team_name(away_team)
        # 兜底对齐带重音/英文队名（如 Atlético Madrid -> 马德里竞技），杜绝未命中底库导致强队被错估成弱旅
        if league.startswith("GLOBAL_"):
            known_teams = set(dc._team_to_idx.keys())
            if h_name not in known_teams:
                h_name = align_team_name_to_cn(h_name, known_cn_teams=known_teams)
            if a_name not in known_teams:
                a_name = align_team_name_to_cn(a_name, known_cn_teams=known_teams)

        # 统计主客队在当前模型中的真实历史样本数（用于识别亚冠二级/欧协联资格赛等未收录次级联赛球队）
        n_home = int(dc.team_counts_[dc._team_to_idx[h_name]]) if h_name in dc._team_to_idx else 0
        n_away = int(dc.team_counts_[dc._team_to_idx[a_name]]) if a_name in dc._team_to_idx else 0
        min_sample_req = 4 if league == "GLOBAL_INTL" else 10
        low_sample = min(n_home, n_away) < min_sample_req

        # 1. 先按无主场偏置拿到纯实力基准 (lam_h_raw, lam_a_raw)
        lam_h, lam_a = dc.predict_expected_goals(h_name, a_name, neutral_venue=True)

        # 若某队在主库中仅踢过少量洲际杯赛 (< 20 场，无国内联赛长样本)，且雷速提供了国内联赛排名标签（如『新加坡联 2』『中超 7』），按缺口权重融合真实联赛梯度！
        if n_home < 20 and home_rank_tag:
            p_h_tag = infer_prior_from_ranking_tag(home_rank_tag)
            if p_h_tag is not None:
                cur_p_h = float(dc.team_tier_priors.get(h_name, -0.12)) if dc.team_tier_priors else -0.12
                w_h = max(0.0, 1.0 - n_home / 20.0)
                adj_h = w_h * (p_h_tag - cur_p_h)
                lam_h *= float(np.exp(0.85 * adj_h))
                lam_a *= float(np.exp(-0.65 * adj_h))
        if n_away < 20 and away_rank_tag:
            p_a_tag = infer_prior_from_ranking_tag(away_rank_tag)
            if p_a_tag is not None:
                cur_p_a = float(dc.team_tier_priors.get(a_name, -0.12)) if dc.team_tier_priors else -0.12
                w_a = max(0.0, 1.0 - n_away / 20.0)
                adj_a = w_a * (p_a_tag - cur_p_a)
                lam_a *= float(np.exp(0.85 * adj_a))
                lam_h *= float(np.exp(-0.65 * adj_a))

        if eff_venue == "standard":
            eff_home_adv = dc.home_adv_
            if league == "GLOBAL_CLUB":
                comp_ha_map: dict[str, float] = b.get("comp_home_adv") or {}
                team_pc_map: dict[str, str] = b.get("team_primary_comp") or {}
                eff_comp = (competition or "").strip()
                if not eff_comp:
                    pc_h, pc_a = team_pc_map.get(h_name, ""), team_pc_map.get(a_name, "")
                    if pc_h and pc_h == pc_a:
                        eff_comp = pc_h
                if eff_comp and eff_comp in comp_ha_map:
                    eff_home_adv = float(comp_ha_map[eff_comp])
            lam_h *= eff_home_adv
        elif eff_venue == "host_home":
            lam_h *= 1.24
        elif eff_venue == "host_away":
            lam_a *= 1.24

        # 2. 若用户在国家队模式手动微调了本届 26 人大名单实时德转身价，按对数身价差做贝叶斯残差修正
        if league == "GLOBAL_INTL" and (home_squad_meur is not None or away_squad_meur is not None):
            base_vh = get_national_squad_value_meur(h_name)
            base_va = get_national_squad_value_meur(a_name)
            cur_vh = float(home_squad_meur) if home_squad_meur is not None else base_vh
            cur_va = float(away_squad_meur) if away_squad_meur is not None else base_va
            dh = squad_value_to_log_prior(cur_vh) - squad_value_to_log_prior(base_vh)
            da = squad_value_to_log_prior(cur_va) - squad_value_to_log_prior(base_va)
            lam_h *= float(np.exp(0.65 * dh + 0.35 * (-da)))
            lam_a *= float(np.exp(0.65 * da + 0.35 * (-dh)))

        # 3. 大赛淘汰赛宏观修正（历届大赛 1/8 决赛起 90 分钟常规时间进球率平均下降 ~11%，低比分平局相关 rho 深探至 -0.17）
        eff_rho = dc.rho_
        if knockout_stage:
            lam_h *= 0.89
            lam_a *= 0.89
            eff_rho = min(dc.rho_ - 0.05, -0.17)

        # 3b. 提前读取近 15 场滚动射门转化运气，识别『双强终结火热对攻风险』（复盘阿森纳 2:2 曼城实证规律）
        h_r15_pre = ext._rolling_stats(ext._team_logs.get(h_name, []), 15)
        a_r15_pre = ext._rolling_stats(ext._team_logs.get(a_name, []), 15)
        h_luck = round(float(h_r15_pre.get("luck", 0.0)), 2)
        a_luck = round(float(a_r15_pre.get("luck", 0.0)), 2)
        dual_hot_finishing = (
            n_home >= 10
            and n_away >= 10
            and h_luck >= 0.42
            and a_luck >= 0.42
            and (lam_h + lam_a) >= 2.35
            and not knockout_stage
        )
        if dual_hot_finishing:
            lam_h *= 1.045
            lam_a *= 1.045

        # 4. 首发阵容 / 核心伤停与杯赛轮换定量 λ 折算（默认无输入时 100% 恒等不变）
        lineup_rep = apply_lineup_adjustment(lam_h, lam_a, lineup_impact, home_name=h_name, away_name=a_name)
        if lineup_rep.is_applied:
            lam_h = lineup_rep.adjusted_lambda_home
            lam_a = lineup_rep.adjusted_lambda_away

        base_sm = ScoreMatrix.from_dixon_coles(lam_h, lam_a, rho=eff_rho, max_goals=dc.max_goals)
        dc_1x2 = base_sm.probs_1x2()

        feats = ext.snapshot_Match_features_only(
            home_team=h_name,
            away_team=a_name,
            season=b["latest_season"],
            kickoff_time=k_time,
            dc_probs=dc_1x2,
            dc_lambdas=(base_sm.lambda_home, base_sm.lambda_away),
        )
        if eff_venue == "neutral":
            feats["elo_diff"] -= ext.elo.home_advantage_elo
        elif eff_venue == "host_home":
            feats["elo_diff"] += (65.0 - ext.elo.home_advantage_elo)
        elif eff_venue == "host_away":
            feats["elo_diff"] -= (ext.elo.home_advantage_elo + 65.0)

        # 若已手动执行首发阵容/大轮换定量 λ 折算，则保持泊松矩阵导出的 1X2 一致性，避免静态历史 Elo 把轮换效果拉回原位
        if lineup_rep.is_applied:
            final_1x2 = dc_1x2
            cal_sm = base_sm
        elif ml.is_fitted_ and eff_venue == "standard" and not knockout_stage and (not league.startswith("GLOBAL_") or min(n_home, n_away) >= 15):
            x_vec = np.array([[feats[c] for c in RETAINED_PHASE3_FEATURES]], dtype=float)
            cal_arr = ml.predict_proba(x_vec, np.array([dc_1x2], dtype=float))[0]
            if league == "GLOBAL_CLUB":
                # 全球通库中融合 70% 万场 LightGBM 残差校准 + 30% 跨级泊松基线，兼顾强队赔率锐度与跨洲际杯赛稳定性
                mh = 0.70 * float(cal_arr[0]) + 0.30 * dc_1x2[0]
                md = 0.70 * float(cal_arr[1]) + 0.30 * dc_1x2[1]
                ma = 0.70 * float(cal_arr[2]) + 0.30 * dc_1x2[2]
                s_m = mh + md + ma
                final_1x2 = (mh / s_m, md / s_m, ma / s_m)
            else:
                final_1x2 = (float(cal_arr[0]), float(cal_arr[1]), float(cal_arr[2]))
            cal_sm = calibrate_score_matrix(base_sm, final_1x2)
        elif league.startswith("GLOBAL_"):
            ep_h, ep_d, ep_a = ext.elo._elo_diff_to_1x2(feats["elo_diff"])
            w_elo = 0.14 if not knockout_stage else 0.10
            mh = (1.0 - w_elo) * dc_1x2[0] + w_elo * ep_h
            md = (1.0 - w_elo) * dc_1x2[1] + w_elo * ep_d
            ma = (1.0 - w_elo) * dc_1x2[2] + w_elo * ep_a
            s = mh + md + ma
            final_1x2 = (mh / s, md / s, ma / s)
            cal_sm = calibrate_score_matrix(base_sm, final_1x2)
        else:
            final_1x2 = dc_1x2
            cal_sm = base_sm

        # 5. 必发交易所（Betfair Exchange）量价微观结构融合与防雷诊断（低于 50 万港币自动恒等屏蔽）
        bf_rep = analyze_betfair_microstructure(betfair_snapshot, final_1x2)
        if bf_rep.is_active and bf_rep.blend_weight > 0.0 and bf_rep.exchange_fair_probs_1x2 is not None and not low_sample:
            w_bf = bf_rep.blend_weight
            ex_p = bf_rep.exchange_fair_probs_1x2
            mh_b = (1.0 - w_bf) * final_1x2[0] + w_bf * ex_p[0]
            md_b = (1.0 - w_bf) * final_1x2[1] + w_bf * ex_p[1]
            ma_b = (1.0 - w_bf) * final_1x2[2] + w_bf * ex_p[2]
            s_b = mh_b + md_b + ma_b
            final_1x2 = (mh_b / s_b, md_b / s_b, ma_b / s_b)
            cal_sm = calibrate_score_matrix(base_sm, final_1x2)

        fair_1x2 = cal_sm.fair_odds_1x2()
        top5 = cal_sm.top_correct_scores(top_k=5)
        ah_lad = generate_ah_ladder(cal_sm)
        ou_lad = generate_ou_ladder(cal_sm)

        opportunities: list[dict[str, Any]] = []
        devig_fn = devig_shin if devig_method == "shin" else devig_power
        eff_kelly_frac = clamp_kelly_fraction(kelly_fraction)

        active_1x2 = live_1x2 or open_1x2
        if active_1x2 is not None and isinstance(active_1x2, (tuple, list)) and len(active_1x2) == 3 and all(x is not None and float(x) > 1.0 for x in active_1x2):
            vig_1x2 = compute_market_vig(active_1x2)
            min_ev_1x2 = get_dynamic_min_ev("1x2", vig_1x2)
            mkt_fair_1x2 = devig_1x2(*active_1x2, method=devig_method)
            w_dir_1x2 = get_direction_blend_weight(vig_1x2, lineup_applied=lineup_rep.is_applied)
            post_1x2 = log_linear_blend_probs(final_1x2, mkt_fair_1x2, model_weight=w_dir_1x2)
            labels_1x2 = [("H", "主胜 (1)"), ("D", "平局 (X)"), ("A", "客胜 (2)")]
            for idx, (code, label) in enumerate(labels_1x2):
                raw_mp = final_1x2[idx]
                mp = post_1x2[idx]
                mo = active_1x2[idx]
                ev = expected_value_1x2(mp, mo)
                kf = fractional_kelly_binary(
                    mp, mo, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                )
                opportunities.append(
                    {
                        "玩法": "1X2 胜平负",
                        "选项代码": code,
                        "市场": "1x2",
                        "方向": label,
                        "盘口线": "-",
                        "原始模型概率": round(raw_mp, 4),
                        "模型概率": round(mp, 4),
                        "模型公平赔率": round(1.0 / max(mp, 1e-9), 3),
                        "庄家去水概率": round(mkt_fair_1x2[idx], 4),
                        "当前市场赔率": round(mo, 3),
                        "盘口抽水率": round(vig_1x2, 4),
                        "动态EV门槛": round(min_ev_1x2, 4),
                        "执行分层": classify_execution_tier("1x2"),
                        "预期收益率 EV": round(ev, 4),
                        "0.25x凯利比例": round(kf, 4),
                        "建议注额": round(bankroll * kf, 1),
                    }
                )

        # 1b) 竞彩三项让球胜平负 (HHAD，如主让 -1 或受让 +1，由 10x10 比分矩阵精确计算三项概率)
        if (
            hhad_line is not None
            and hhad_odds is not None
            and isinstance(hhad_odds, (tuple, list))
            and len(hhad_odds) == 3
            and all(x is not None and float(x) > 1.0 for x in hhad_odds)
        ):
            vig_hhad = compute_market_vig(hhad_odds)
            min_ev_hhad = get_dynamic_min_ev("hhad", vig_hhad)
            n_r, n_c = cal_sm.matrix.shape
            ig, jg = np.meshgrid(np.arange(n_r), np.arange(n_c), indexing="ij")
            adj_diff = (ig + float(hhad_line)) - jg
            ph_h = float(cal_sm.matrix[adj_diff > 1e-9].sum())
            pd_h = float(cal_sm.matrix[np.abs(adj_diff) <= 1e-9].sum())
            pa_h = float(cal_sm.matrix[adj_diff < -1e-9].sum())
            s_hh = max(ph_h + pd_h + pa_h, 1e-12)
            hh_probs = (ph_h / s_hh, pd_h / s_hh, pa_h / s_hh)
            mkt_hh_fair = devig_1x2(*hhad_odds, method=devig_method)
            hh_labels = [
                ("HH", f"让胜 ({hhad_line:+g})"),
                ("HD", f"让平 ({hhad_line:+g})"),
                ("HA", f"让负 ({hhad_line:+g})"),
            ]
            for idx_h, (code, label) in enumerate(hh_labels):
                mp = hh_probs[idx_h]
                mo = hhad_odds[idx_h]
                ev = expected_value_1x2(mp, mo)
                kf = fractional_kelly_binary(
                    mp, mo, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                )
                opportunities.append(
                    {
                        "玩法": "让球胜平负",
                        "选项代码": code,
                        "市场": "hhad",
                        "方向": label,
                        "盘口线": f"{hhad_line:+g}",
                        "原始模型概率": round(mp, 4),
                        "模型概率": round(mp, 4),
                        "模型公平赔率": round(1.0 / max(mp, 1e-9), 3),
                        "庄家去水概率": round(mkt_hh_fair[idx_h], 4),
                        "当前市场赔率": round(mo, 3),
                        "盘口抽水率": round(vig_hhad, 4),
                        "动态EV门槛": round(min_ev_hhad, 4),
                        "执行分层": classify_execution_tier("hhad"),
                        "预期收益率 EV": round(ev, 4),
                        "0.25x凯利比例": round(kf, 4),
                        "建议注额": round(bankroll * kf, 1),
                    }
                )

        eff_ah_line = live_ah_line if live_ah_line is not None else open_ah_line
        if (
            eff_ah_line is not None
            and live_ah_odds is not None
            and isinstance(live_ah_odds, (tuple, list))
            and len(live_ah_odds) == 2
            and all(x is not None and float(x) > 1.0 for x in live_ah_odds)
        ):
            vig_ah = compute_market_vig(live_ah_odds)
            min_ev_ah = get_dynamic_min_ev("ah", vig_ah)
            h_bk, a_bk = price_asian_handicap(cal_sm, eff_ah_line)
            mkt_ah_p = devig_fn(live_ah_odds)
            w_dir_ah = get_direction_blend_weight(vig_ah, lineup_applied=lineup_rep.is_applied)
            post_ah_p = log_linear_blend_probs(
                (h_bk.effective_prob, a_bk.effective_prob),
                (float(mkt_ah_p[0]), float(mkt_ah_p[1])),
                model_weight=w_dir_ah,
            )
            for idx_s, (side_code, label, raw_bk, line_disp) in enumerate(
                [
                    ("home", f"主队 {eff_ah_line:+g}", h_bk, f"{eff_ah_line:+g}"),
                    ("away", f"客队 {-eff_ah_line:+g}", a_bk, f"{-eff_ah_line:+g}"),
                ]
            ):
                mo = live_ah_odds[idx_s]
                blended_bk = blend_totals_outcome_breakdown(
                    raw_bk, float(post_ah_p[idx_s]), model_weight=0.0
                )
                ev = blended_bk.expected_value(mo)
                kf = fractional_kelly_breakdown(
                    blended_bk, mo, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                )
                opportunities.append(
                    {
                        "玩法": "亚盘 (AH)",
                        "选项代码": side_code,
                        "市场": "ah",
                        "方向": label,
                        "盘口线": line_disp,
                        "原始模型概率": round(raw_bk.effective_prob, 4),
                        "模型概率": round(blended_bk.effective_prob, 4),
                        "模型公平赔率": round(blended_bk.fair_odds, 3),
                        "庄家去水概率": round(float(mkt_ah_p[idx_s]), 4),
                        "当前市场赔率": round(mo, 3),
                        "盘口抽水率": round(vig_ah, 4),
                        "动态EV门槛": round(min_ev_ah, 4),
                        "执行分层": classify_execution_tier("ah"),
                        "预期收益率 EV": round(ev, 4),
                        "0.25x凯利比例": round(kf, 4),
                        "建议注额": round(bankroll * kf, 1),
                    }
                )

        if (
            live_ou_line is not None
            and live_ou_odds is not None
            and isinstance(live_ou_odds, (tuple, list))
            and len(live_ou_odds) == 2
            and all(x is not None and float(x) > 1.0 for x in live_ou_odds)
        ):
            vig_ou = compute_market_vig(live_ou_odds)
            min_ev_ou = get_dynamic_min_ev("ou", vig_ou)
            o_bk, u_bk = price_totals(cal_sm, live_ou_line)
            mkt_ou_p = devig_fn(live_ou_odds)
            for idx_t, (side_code, label, raw_bk) in enumerate(
                [
                    ("over", f"大球 Over {live_ou_line:g}", o_bk),
                    ("under", f"小球 Under {live_ou_line:g}", u_bk),
                ]
            ):
                mo = live_ou_odds[idx_t]
                mkt_fp = float(mkt_ou_p[idx_t])
                # 大小球市场先验融合：P_blend = 0.30 * P_model + 0.70 * P_market_fair
                blended_bk = blend_totals_outcome_breakdown(
                    raw_bk, mkt_fp, model_weight=GOALS_BLEND_MODEL_WEIGHT
                )
                ev = blended_bk.expected_value(mo)
                kf = fractional_kelly_breakdown(
                    blended_bk, mo, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                )
                opportunities.append(
                    {
                        "玩法": "大小球 (OU)",
                        "选项代码": side_code,
                        "市场": "ou",
                        "方向": label,
                        "盘口线": f"{live_ou_line:g}",
                        "原始模型概率": round(raw_bk.effective_prob, 4),
                        "模型概率": round(blended_bk.effective_prob, 4),
                        "模型公平赔率": round(blended_bk.fair_odds, 3),
                        "庄家去水概率": round(mkt_fp, 4),
                        "当前市场赔率": round(mo, 3),
                        "盘口抽水率": round(vig_ou, 4),
                        "动态EV门槛": round(min_ev_ou, 4),
                        "执行分层": classify_execution_tier("ou"),
                        "预期收益率 EV": round(ev, 4),
                        "0.25x凯利比例": round(kf, 4),
                        "建议注额": round(bankroll * kf, 1),
                    }
                )

        if bf_rep.is_active:
            for opp in opportunities:
                bf_m = float(bf_rep.kelly_multipliers.get(str(opp["选项代码"]), 1.0))
                if bf_m < 1.0:
                    opp["0.25x凯利比例"] = round(opp["0.25x凯利比例"] * bf_m, 4)
                    opp["建议注额"] = round(bankroll * opp["0.25x凯利比例"], 1)

        # 优先在通过动态 EV 门槛的候选中挑选头号主推；若无达标项则回退展示最高 EV 供参考
        opportunities.sort(key=lambda x: (x["0.25x凯利比例"], x["预期收益率 EV"]), reverse=True)
        gated_opps = [o for o in opportunities if float(o["预期收益率 EV"]) >= float(o.get("动态EV门槛", 0.025))]
        pos_opps = [o for o in opportunities if o["预期收益率 EV"] > 0]
        if gated_opps:
            best_opp = max(gated_opps, key=lambda x: (x["0.25x凯利比例"], x["预期收益率 EV"]))
        elif pos_opps:
            best_opp = max(pos_opps, key=lambda x: (x["0.25x凯利比例"], x["预期收益率 EV"]))
        else:
            best_opp = max(opportunities, key=lambda x: x["预期收益率 EV"]) if opportunities else None
        best_ev = float(best_opp["预期收益率 EV"]) if best_opp else 0.0
        max_raw_ev = max((float(o["预期收益率 EV"]) for o in opportunities), default=0.0)

        anomaly = analyze_market_anomalies(
            best_ev=best_ev,
            recommended_market=best_opp["市场"] if best_opp else None,
            recommended_side=best_opp["选项代码"] if best_opp else None,
            open_ah_line=open_ah_line,
            close_ah_line=live_ah_line,
            total_line=live_ou_line,
            open_1x2=open_1x2,
            close_1x2=live_1x2,
        )

        if lineup_rep.is_applied:
            for note in lineup_rep.summary_notes:
                anomaly.warnings.append(f"阵容定量修正已生效：{note}")

        if bf_rep.is_active and bf_rep.warnings:
            anomaly.warnings.extend(bf_rep.warnings)
            if best_opp and bf_rep.kelly_multipliers.get(str(best_opp["选项代码"]), 1.0) < 1.0:
                anomaly.rating = "必发大热防雷 (降仓)"

        if dual_hot_finishing:
            anomaly.warnings.append(
                f"双强终结火热预警（对攻大球信号）：『{h_name} ({h_luck:+.2f}) vs {a_name} ({a_luck:+.2f})』双方近期射门转化率双双处于高位，"
                "强强对话极易因早段破门打破平衡演变为高比分互捅（已上浮 +4.5% 节奏预期，慎买赛前小球 Under）！"
            )

        # 自动将原本藏在 Tab 4 的『运气透支 / 倒霉反弹』核心抓冷信号直接推送至单场预警栏！
        if n_home >= 10 and h_luck >= 0.45:
            anomaly.warnings.append(
                f"运气透支预警（抓冷信号）：主队『{h_name}』近15场场均运气偏差高达 {h_luck:+.2f} 球（实际进球远超射门质量），谨防主场大热回吐不胜！"
            )
        elif n_home >= 10 and h_luck <= -0.45:
            anomaly.warnings.append(
                f"运气欠佳提示（反弹信号）：主队『{h_name}』近15场场均运气偏差 {h_luck:+.2f} 球（创造机会多但欠缺进球运），具备反弹潜力。"
            )
        if n_away >= 10 and a_luck >= 0.45:
            anomaly.warnings.append(
                f"运气透支预警（抓冷信号）：客队『{a_name}』近15场场均运气偏差高达 {a_luck:+.2f} 球（近期靠超额射门转化续命），客场极易回吐输盘或爆冷！"
            )
        elif n_away >= 10 and a_luck <= -0.45:
            anomaly.warnings.append(
                f"运气欠佳提示（反弹信号）：客队『{a_name}』近15场场均运气偏差 {a_luck:+.2f} 球（场面优于实际得分），具备客场抢分潜力。"
            )

        ev_freeze_cap = 0.60 if lineup_rep.is_applied else 0.45
        raw_freeze_cap = 0.70 if lineup_rep.is_applied else 0.55
        if low_sample:
            anomaly.warnings.append(
                f"小样本保护：历史库中『{h_name}({n_home}场) / {a_name}({n_away}场)』有效样本不足 {min_sample_req} 场，仅提供公平赔率参考，已自动冻结实盘凯利注额。"
            )
            anomaly.rating = "样本少 (仅参考公平赔率)"
            anomaly.kelly_multiplier = 0.0
        elif best_ev > ev_freeze_cap or max_raw_ev > raw_freeze_cap:
            anomaly.warnings.append(
                f"分歧极大预警 (表观最高 EV={max_raw_ev*100:+.1f}% > 45%)：高度疑似杯赛大幅轮换、战意缺失或次级跨国盲区，已自动冻结盲目凯利注额，请核查首发后再定。"
            )
            anomaly.rating = "分歧过大 (核查首发轮换)"
            anomaly.kelly_multiplier = 0.0
        elif best_ev > 0.25:
            anomaly.warnings.append(
                f"模型与庄家分歧较大 (表观 EV={best_ev*100:+.1f}%)：建议核查临场伤停与战意，已将凯利上限折半保护。"
            )
            anomaly.kelly_multiplier *= 0.5

        if anomaly.kelly_multiplier < 1.0:
            for opp in opportunities:
                opp["0.25x凯利比例"] = round(opp["0.25x凯利比例"] * anomaly.kelly_multiplier, 4)
                opp["建议注额"] = round(bankroll * opp["0.25x凯利比例"], 1)

        ht_profs = b.get("ht_profiles") or {}
        htft_res = price_half_full_time(
            lambda_home=cal_sm.lambda_home,
            lambda_away=cal_sm.lambda_away,
            final_probs_1x2=final_1x2,
            rho_ft=eff_rho,
            home_profile=ht_profs.get(h_name),
            away_profile=ht_profs.get(a_name),
            base_ht_share=float(b.get("base_ht_share", 0.44)),
            market_hafu_odds=hafu_odds,
            low_sample_freeze=low_sample,
        )

        # 总进球 (TTG 8项) 真实盘口去水 + 0.30 市场先验融合定价
        ttg_rows: list[dict[str, Any]] = []
        if ttg_odds:
            ttg_keys = ("0", "1", "2", "3", "4", "5", "6", "7+")
            norm_ttg: dict[str, float] = {}
            for rk, rv in ttg_odds.items():
                if rv is None or float(rv) <= 1.0:
                    continue
                ks = str(rk).strip().lower().replace("球", "")
                if ks.startswith("s") and ks[1:].isdigit():
                    ks = "7+" if int(ks[1:]) >= 7 else ks[1:]
                elif ks in ("7plus", ">=7", "7"):
                    ks = "7+"
                if ks in ttg_keys:
                    norm_ttg[ks] = float(rv)
            if len(norm_ttg) == 8:
                odds_8 = [norm_ttg[k] for k in ttg_keys]
                vig_ttg = compute_market_vig(odds_8)
                min_ev_ttg = get_dynamic_min_ev("ttg", vig_ttg)
                try:
                    mkt_ttg_8 = devig_fn(odds_8)
                except Exception:
                    mkt_ttg_8 = devig_power(odds_8)
                mat_t = cal_sm.matrix
                nr_t, nc_t = mat_t.shape
                ig_t, jg_t = np.meshgrid(np.arange(nr_t), np.arange(nc_t), indexing="ij")
                tot_g = ig_t + jg_t
                raw_ttg_8 = [float(mat_t[tot_g == k].sum()) for k in range(7)] + [float(mat_t[tot_g >= 7].sum())]
                s_ttg = max(sum(raw_ttg_8), 1e-12)
                raw_ttg_8 = [p / s_ttg for p in raw_ttg_8]

                for idx_g, k_lbl in enumerate(ttg_keys):
                    raw_p = raw_ttg_8[idx_g]
                    mkt_p = float(mkt_ttg_8[idx_g])
                    p_blend = blend_goals_prob_with_market(raw_p, mkt_p, model_weight=GOALS_BLEND_MODEL_WEIGHT)
                    mo_g = odds_8[idx_g]
                    ev_g = expected_value_1x2(p_blend, mo_g)
                    kf_g = (
                        fractional_kelly_binary(
                            p_blend, mo_g, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                        )
                        * anomaly.kelly_multiplier
                    )
                    ttg_rows.append(
                        {
                            "selection_code": k_lbl,
                            "selection_label": f"总进球 {k_lbl}球",
                            "raw_model_prob": round(raw_p, 4),
                            "market_fair_prob": round(mkt_p, 4),
                            "model_prob": round(p_blend, 4),
                            "fair_odds": round(1.0 / max(p_blend, 1e-9), 2),
                            "taken_odds": round(mo_g, 2),
                            "vig": round(vig_ttg, 4),
                            "min_ev_required": round(min_ev_ttg, 4),
                            "ev": round(ev_g, 4),
                            "kelly_fraction": round(kf_g, 4),
                            "stake": round(bankroll * kf_g, 1),
                        }
                    )

        # 精确比分 (CRS) 真实盘口定价（若外部提供实盘波胆赔率字典）
        crs_rows: list[dict[str, Any]] = []
        if crs_odds:
            norm_crs: dict[str, float] = {}
            for rk, rv in crs_odds.items():
                if rv is not None and float(rv) > 1.0:
                    norm_crs[str(rk).strip().replace(":", "-").replace(" ", "")] = float(rv)
            if norm_crs:
                vig_crs = compute_market_vig(norm_crs.values())
                min_ev_crs = get_dynamic_min_ev("crs", vig_crs)
                crs_mkt_map: dict[str, float] = {}
                if len(norm_crs) >= 10:
                    c_keys = list(norm_crs.keys())
                    c_probs = devig_power([norm_crs[k] for k in c_keys])
                    crs_mkt_map = {k: float(p) for k, p in zip(c_keys, c_probs)}

                mat_c = cal_sm.matrix
                nr_c, nc_c = mat_c.shape
                for sc_key, mo_c in norm_crs.items():
                    raw_pc = 0.0
                    if "-" in sc_key:
                        parts = sc_key.split("-", 1)
                        if parts[0].isdigit() and parts[1].isdigit():
                            hi, ai = int(parts[0]), int(parts[1])
                            if 0 <= hi < nr_c and 0 <= ai < nc_c:
                                raw_pc = float(mat_c[hi, ai])
                    if raw_pc <= 1e-6:
                        continue
                    ev_c = expected_value_1x2(raw_pc, mo_c)
                    kf_c = (
                        fractional_kelly_binary(
                            raw_pc, mo_c, fraction=eff_kelly_frac, max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT
                        )
                        * anomaly.kelly_multiplier
                    )
                    crs_rows.append(
                        {
                            "selection_code": sc_key,
                            "selection_label": f"波胆 {sc_key}",
                            "raw_model_prob": round(raw_pc, 4),
                            "market_fair_prob": round(crs_mkt_map[sc_key], 4) if sc_key in crs_mkt_map else None,
                            "model_prob": round(raw_pc, 4),
                            "fair_odds": round(1.0 / max(raw_pc, 1e-9), 2),
                            "taken_odds": round(mo_c, 2),
                            "vig": round(vig_crs, 4),
                            "min_ev_required": round(min_ev_crs, 4),
                            "ev": round(ev_c, 4),
                            "kelly_fraction": round(kf_c, 4),
                            "stake": round(bankroll * kf_c, 1),
                        }
                    )

        return MatchPricingOutput(
            league=league,
            home_team=h_name,
            away_team=a_name,
            neutral_venue=is_neutral_like,
            venue_mode=eff_venue,
            knockout_stage=knockout_stage,
            lambda_home=round(cal_sm.lambda_home, 3),
            lambda_away=round(cal_sm.lambda_away, 3),
            dc_probs_1x2=dc_1x2,
            final_probs_1x2=final_1x2,
            fair_odds_1x2=fair_1x2,
            score_matrix=cal_sm,
            top5_scores=top5,
            ah_ladder=ah_lad,
            ou_ladder=ou_lad,
            context_features=feats,
            opportunities=opportunities,
            best_opportunity=best_opp,
            anomaly_report=anomaly,
            home_sample_matches=n_home,
            away_sample_matches=n_away,
            low_sample_warning=low_sample,
            htft_analysis=htft_res,
            home_luck_15=h_luck,
            away_luck_15=a_luck,
            lineup_report=lineup_rep,
            betfair_report=bf_rep,
            bankroll_used=float(bankroll),
            effective_kelly_fraction=eff_kelly_frac,
            ttg_rows=ttg_rows,
            crs_rows=crs_rows,
        )


def build_match_confident_picks_with_audit(
    out: MatchPricingOutput,
    kickoff_time: datetime,
    league_pool: str,
    competition: str,
    bankroll: float | None = None,
    include_multi_categories: bool = True,
) -> RiskControlResult:
    """基于真实市场盘口提取单场比赛达标信号，并返回风控裁剪结果与完整拦截审计日志。

    核心铁律：
    1. 彻底废除无真实盘口时的负 EV 虚拟赔率凑单逻辑；
    2. 按玩法与盘口抽水率 `vig` 动态过滤最低 EV（`ah/1x2 >= 2.5%`、`ou/hhad >= 4.0%`、`hafu/ttg/crs >= max(8.0%, 0.5*vig)`）；
    3. `ou` 与 `ttg` 统一采用 `0.30 * P_model + 0.70 * P_market_fair` 融合概率；
    4. 高赔衍生组 (`hafu/crs`) 强制乘以 `0.40` 注码折扣，凯利上限锁死 `<= 0.25x`，单注 `<= 2.0%`；
    5. 同一场比赛在三大相关性组内每组仅保留最高 EV 的 1 单，且单场总敞口超 `3.0%` 时按比例等比缩放。
    """
    if out.low_sample_warning or out.anomaly_report.kelly_multiplier <= 0.0:
        return RiskControlResult()

    eff_bankroll = float(bankroll) if (bankroll is not None and float(bankroll) > 0) else float(out.bankroll_used or DEFAULT_REFERENCE_BANKROLL)
    raw_candidates: list[dict[str, Any]] = []

    # 1. 主盘口机会池（1x2 / ah / hhad / ou）：收集所有 EV > 0 的真实盘口项交由风控引擎执行动态 EV 门控与组内去重
    for opp in out.opportunities:
        ev_v = float(opp.get("预期收益率 EV", 0.0))
        stk_v = float(opp.get("建议注额", 0.0))
        if 0.0 < ev_v <= EV_ANOMALY_UPPER_CAP and stk_v > 0.0:
            mkt_code = str(opp["市场"]).lower()
            vig_v = float(opp.get("盘口抽水率", 0.0))
            min_ev_v = float(opp.get("动态EV门槛", get_dynamic_min_ev(mkt_code, vig_v)))
            raw_candidates.append(
                {
                    "kickoff_time": kickoff_time,
                    "league_pool": league_pool,
                    "competition": competition,
                    "home_team": out.home_team,
                    "away_team": out.away_team,
                    "market": mkt_code,
                    "selection_code": str(opp["选项代码"]),
                    "selection_label": str(opp["方向"]),
                    "line": opp.get("盘口线"),
                    "raw_model_prob": float(opp.get("原始模型概率", opp["模型概率"])),
                    "market_fair_prob": float(opp["庄家去水概率"]) if opp.get("庄家去水概率") is not None else None,
                    "model_prob": float(opp["模型概率"]),
                    "fair_odds": float(opp["模型公平赔率"]),
                    "taken_odds": float(opp["当前市场赔率"]),
                    "ev_at_placement": round(ev_v, 4),
                    "vig": vig_v,
                    "min_ev_required": min_ev_v,
                    "execution_tier": classify_execution_tier(mkt_code),
                    "stake": stk_v,
                    "_exotic_discounted": False,
                    "notes": f"正EV信号 ({ev_v*100:+.1f}% | 门槛{min_ev_v*100:.1f}%)",
                }
            )

    if include_multi_categories:
        # 2. 总进球 (TTG) 真实盘口融合后正 EV 候选
        for tr in out.ttg_rows:
            ev_t = float(tr["ev"])
            stk_t = float(tr["stake"])
            if 0.0 < ev_t <= EV_ANOMALY_UPPER_CAP and stk_t > 0.0:
                raw_candidates.append(
                    {
                        "kickoff_time": kickoff_time,
                        "league_pool": league_pool,
                        "competition": competition,
                        "home_team": out.home_team,
                        "away_team": out.away_team,
                        "market": "ttg",
                        "selection_code": str(tr["selection_code"]),
                        "selection_label": str(tr["selection_label"]),
                        "line": None,
                        "raw_model_prob": float(tr["raw_model_prob"]),
                        "market_fair_prob": float(tr["market_fair_prob"]),
                        "model_prob": float(tr["model_prob"]),
                        "fair_odds": float(tr["fair_odds"]),
                        "taken_odds": float(tr["taken_odds"]),
                        "ev_at_placement": round(ev_t, 4),
                        "vig": float(tr["vig"]),
                        "min_ev_required": float(tr["min_ev_required"]),
                        "execution_tier": classify_execution_tier("ttg"),
                        "stake": stk_t,
                        "_exotic_discounted": False,
                        "notes": f"融合总进球 ({ev_t*100:+.1f}% | vig {float(tr['vig'])*100:.1f}%)",
                    }
                )

        # 3. 半全场 (HAFU) 真实盘口正 EV 候选（仅当具备真实体彩/市场半全场赔率时评估）
        if out.htft_analysis and out.htft_analysis.rows:
            hafu_quoted = [r for r in out.htft_analysis.rows if r.get("体彩半全场赔率") and float(r["体彩半全场赔率"]) > 1.0]
            if hafu_quoted:
                vig_hf = compute_market_vig([float(r["体彩半全场赔率"]) for r in hafu_quoted])
                min_ev_hf = get_dynamic_min_ev("hafu", vig_hf)
                for hr in hafu_quoted:
                    mp_hf = float(hr["模型概率"])
                    mo_hf = float(hr["体彩半全场赔率"])
                    ev_hf = float(hr["预期收益率 EV"]) if hr.get("预期收益率 EV") is not None else (mp_hf * mo_hf - 1.0)
                    if mp_hf < 0.06 or not (0.0 < ev_hf <= EV_ANOMALY_UPPER_CAP):
                        continue
                    kf_hf = (
                        fractional_kelly_binary(
                            mp_hf,
                            mo_hf,
                            fraction=out.effective_kelly_fraction,
                            max_stake_pct=SINGLE_BET_MAX_BANKROLL_PCT,
                        )
                        * out.anomaly_report.kelly_multiplier
                    )
                    stk_hf = round(eff_bankroll * kf_hf, 1)
                    if stk_hf <= 0.0:
                        continue
                    raw_candidates.append(
                        {
                            "kickoff_time": kickoff_time,
                            "league_pool": league_pool,
                            "competition": competition,
                            "home_team": out.home_team,
                            "away_team": out.away_team,
                            "market": "hafu",
                            "selection_code": str(hr["代码"]).lower(),
                            "selection_label": f"半全场 {hr['半全场选项']}",
                            "line": None,
                            "raw_model_prob": round(mp_hf, 4),
                            "market_fair_prob": float(hr["庄家去水概率"]) if hr.get("庄家去水概率") is not None else None,
                            "model_prob": round(mp_hf, 4),
                            "fair_odds": float(hr["无水公平赔率"]),
                            "taken_odds": mo_hf,
                            "ev_at_placement": round(ev_hf, 4),
                            "vig": round(vig_hf, 4),
                            "min_ev_required": round(min_ev_hf, 4),
                            "execution_tier": classify_execution_tier("hafu"),
                            "stake": stk_hf,
                            "_exotic_discounted": False,
                            "notes": f"高价值半全场 ({ev_hf*100:+.1f}% | vig {vig_hf*100:.1f}%)",
                        }
                    )

        # 4. 精确比分 (CRS) 真实盘口正 EV 候选
        for cr in out.crs_rows:
            ev_c = float(cr["ev"])
            stk_c = float(cr["stake"])
            if 0.0 < ev_c <= EV_ANOMALY_UPPER_CAP and stk_c > 0.0:
                raw_candidates.append(
                    {
                        "kickoff_time": kickoff_time,
                        "league_pool": league_pool,
                        "competition": competition,
                        "home_team": out.home_team,
                        "away_team": out.away_team,
                        "market": "crs",
                        "selection_code": str(cr["selection_code"]),
                        "selection_label": str(cr["selection_label"]),
                        "line": None,
                        "raw_model_prob": float(cr["raw_model_prob"]),
                        "market_fair_prob": cr.get("market_fair_prob"),
                        "model_prob": float(cr["model_prob"]),
                        "fair_odds": float(cr["fair_odds"]),
                        "taken_odds": float(cr["taken_odds"]),
                        "ev_at_placement": round(ev_c, 4),
                        "vig": float(cr["vig"]),
                        "min_ev_required": float(cr["min_ev_required"]),
                        "execution_tier": classify_execution_tier("crs"),
                        "stake": stk_c,
                        "_exotic_discounted": False,
                        "notes": f"正EV波胆 ({ev_c*100:+.1f}% | vig {float(cr['vig'])*100:.1f}%)",
                    }
                )

    return apply_match_level_risk_controls(
        raw_candidates,
        fixture_uid_fn=_extract_fixture_uid_from_row,
        bankroll=eff_bankroll,
        enforce_ev_gate=True,
    )


def build_match_confident_picks(
    out: MatchPricingOutput,
    kickoff_time: datetime,
    league_pool: str,
    competition: str,
    sim_stake: float = 100.0,
    include_multi_categories: bool = True,
    bankroll: float | None = None,
) -> list[dict[str, Any]]:
    """提取单场比赛经市场先验融合、动态 EV 门槛过滤、同场三组去重与 3% 敞口封顶后的达标买点列表。"""
    _ = sim_stake  # 保留参数签名向后兼容；实际注码严格由分数凯利与本金风控锁决定
    res = build_match_confident_picks_with_audit(
        out=out,
        kickoff_time=kickoff_time,
        league_pool=league_pool,
        competition=competition,
        bankroll=bankroll,
        include_multi_categories=include_multi_categories,
    )
    return res.accepted_picks
