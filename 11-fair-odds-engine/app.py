"""足球公平赔率定价与回测系统 — 全球全赛事实时看盘工作台。

覆盖赛事：
- 全球俱乐部实时通库：欧冠、欧罗巴、欧协联、亚冠精英、亚冠乙、解放者杯、五大联赛、英冠、德乙、荷甲、葡超、日职联、韩K联、巴甲、美职联、澳超、沙职等（赛后分钟级同步 + 今日待赛大厅自动拉取）
- 国际国家队大赛库：世界杯、世预赛、欧国联、欧洲杯、欧预赛、美洲杯、亚洲杯、亚预赛（支持中立场地模式）
- Pinnacle 历史精算长库：英超、西甲、德甲、意甲、法甲、日职联、巴甲、荷甲、葡超、英冠、德乙、美职联
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import importlib
import io
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ENGINE_ROOT = Path(__file__).resolve().parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

BJT_TZ = timezone(timedelta(hours=8))


def to_bjt_aware(dt: datetime) -> datetime:
    """将任意 datetime 规范化为北京时间 (UTC+8)；naive 时间默认视为北京时间。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BJT_TZ)
    return dt.astimezone(BJT_TZ)


def _pick_preferred_fixture(fixtures: list, home_team: str, away_team: str):
    """在今日+36h归档池中匹配主客队时，优先返回尚未开赛的最近一场，其次返回最新一场。"""
    cands = [f for f in fixtures if f.home_team == home_team and f.away_team == away_team]
    if not cands:
        return None
    now_bjt = datetime.now(BJT_TZ)
    upcoming = [f for f in cands if to_bjt_aware(f.kickoff_time) >= now_bjt]
    if upcoming:
        return min(upcoming, key=lambda f: to_bjt_aware(f.kickoff_time))
    return max(cands, key=lambda f: to_bjt_aware(f.kickoff_time))


import threading

# 进程级全局导入锁 + 代码指纹检查：
# 仅当磁盘源码在 git pull 热更新后真正发生变化时才串行刷新模块，
# 彻底杜绝每次页面交互重跑都触发多线程并发 reload 导致 Python 3.14 dataclasses 报 NoneType.__dict__
_IMPORT_LOCK: threading.Lock = getattr(sys, "_fair_odds_import_lock", None) or threading.Lock()
setattr(sys, "_fair_odds_import_lock", _IMPORT_LOCK)

_RELOAD_ORDER = (
    "src.data.schema",
    "src.pricing.score_matrix",
    "src.models.dixon_coles",
    "src.data.sporttery_realtime",
    "src.data.leisu_guide",
    "src.data.fixture_fallbacks",
    "src.data.odds_autofill",
    "src.data.understat_xg",
    "src.data.overseas_scores",
    "src.models.lineup_adjuster",
    "src.pricing.risk_policy",
    "src.backtest.cloud_sync",
    "src.backtest.bet_ledger",
    "src.pricing.htft",
    "src.pricing.betfair_exchange",
    "src.pricing.inplay_scenario",
    "src.ui_cockpit",
    "src.engine_service",
)


def _compute_src_signature() -> tuple[tuple[str, int], ...]:
    src_dir = ENGINE_ROOT / "src"
    items: list[tuple[str, int]] = []
    for p in sorted(src_dir.rglob("*.py")):
        try:
            items.append((str(p.relative_to(ENGINE_ROOT)), p.stat().st_mtime_ns))
        except OSError:
            pass
    return tuple(items)


with _IMPORT_LOCK:
    _cur_sig = _compute_src_signature()
    _prev_sig = getattr(sys, "_fair_odds_src_sig", None)
    if _prev_sig is not None and _prev_sig != _cur_sig:
        for _stale_mod in _RELOAD_ORDER:
            _mod_obj = sys.modules.get(_stale_mod)
            if _mod_obj is not None:
                try:
                    importlib.reload(_mod_obj)
                except Exception:
                    pass
    setattr(sys, "_fair_odds_src_sig", _cur_sig)
    _SRC_SIG_HASH = hash(_cur_sig)

    from src.backtest.bet_ledger import (  # noqa: E402
        BetLedgerStore,
        MARKET_DISPLAY_META,
        SETTLED_STATUSES,
        format_five_state_counts,
        get_market_cn_name,
        normalize_bet_status,
    )
    from src.backtest.cloud_sync import (  # noqa: E402
        format_github_sync_error,
        get_last_sync_error,
        pull_and_merge_from_cloud,
        push_api_key_to_cloud,
        resolve_cloud_sync_config,
        save_cloud_sync_credentials,
    )
    from src.data.odds_autofill import (  # noqa: E402
        ParsedOddsBundle,
        SPORT_KEY_MAP,
        TheOddsAPIClient,
        autofill_from_upcoming_fixture,
        load_saved_odds_api_key,
        parse_pasted_odds_text,
        save_odds_api_key,
    )
    from src.data.sporttery_realtime import MAINSTREAM_TOURNAMENT_CATEGORIES, UpcomingFixture  # noqa: E402
    from src.data.fixture_fallbacks import SOURCE_ARCHIVE, SOURCE_DIRECT  # noqa: E402
    from src.data.squad_valuation import get_national_squad_value_meur  # noqa: E402
    from src.data.understat_xg import UnderstatXGClient  # noqa: E402
    from src.engine_service import (  # noqa: E402
        FairOddsPricingService,
        SUPPORTED_LEAGUES,
        build_match_confident_picks,
    )
    from src.intel.llm_parser import ExternalIntelParser  # noqa: E402
    from src.models.lineup_adjuster import (  # noqa: E402
        MatchLineupAdjustmentInput,
        ROTATION_LABELS,
        TeamLineupImpact,
        infer_lineup_from_intel_text,
    )
    from src.pricing.betfair_exchange import parse_500_betfair_text  # noqa: E402
    from src.pricing.inplay_scenario import price_inplay_state, simulate_and_cluster_scripts  # noqa: E402
    from src.pricing.risk_policy import (  # noqa: E402
        EXECUTION_TIER_LABELS,
        MAX_KELLY_FRACTION_CAP,
        TIER_LIVE_CORE,
        TIER_SHADOW_LAB,
        classify_execution_tier,
    )
    from src.ui_cockpit import (  # noqa: E402
        inject_institutional_theme_css,
        render_category_accuracy_wall,
        render_leisu_broadcast_theater,
        render_live_tactical_cockpit,
        render_lobby_pulse_header,
        render_team_radar_chart,
    )

st.set_page_config(
    page_title="全球足球公平赔率精算定价系统",
    page_icon=":material/query_stats:",
    layout="wide",
    initial_sidebar_state="expanded",
)
inject_institutional_theme_css()


@st.cache_resource
def get_pricing_service(_ver: int = 21, _sig: int = 0) -> FairOddsPricingService:
    """初始化精算服务（自动绑定源码签名哈希，任何 src/*.py 热更新后自动重建实例，杜绝持有旧类引用）。"""
    return FairOddsPricingService(ENGINE_ROOT / "data")


@st.cache_data(ttl=600)
def _cached_today_upcoming_payload(_ver: int = 25, _sig: int = 0) -> dict:
    """以纯基础字典列表缓存今日全球实时待赛列表与本次生效的数据来源，彻底杜绝热重载后 dataclass Pickle 序列化报错。"""
    _svc = get_pricing_service(_sig=_SRC_SIG_HASH)
    _fixtures = _svc.fetch_today_upcoming(include_leisu=True)
    return {
        "fixtures": [asdict(f) for f in _fixtures],
        "source": str(getattr(_svc, "last_fixture_source", "") or ""),
        "note": str(getattr(_svc, "last_fixture_source_note", "") or ""),
        "tier_diagnostic": str(getattr(_svc, "last_fixture_tier_diagnostic", "") or ""),
    }


def cached_today_upcoming() -> list[UpcomingFixture]:
    """缓存 10 分钟的今日全球实时待赛列表（体彩 + 雷速 + Gist 快照 + 海外兜底源 + 近36h归档 + 半全场HAFU）。"""
    return [UpcomingFixture(**row) for row in _cached_today_upcoming_payload(_sig=_SRC_SIG_HASH).get("fixtures", [])]


def cached_fixture_source_info() -> tuple[str, str, str]:
    """返回本次赛程池实际生效的数据来源标签、补充说明、完整降级链路诊断（直连实时源 / Gist 云端快照 / 海外兜底赛程源 / 海外平博兜底源）。"""
    _payload = _cached_today_upcoming_payload(_sig=_SRC_SIG_HASH)
    return (
        str(_payload.get("source") or ""),
        str(_payload.get("note") or ""),
        str(_payload.get("tier_diagnostic") or ""),
    )


cached_today_upcoming.clear = _cached_today_upcoming_payload.clear  # type: ignore[attr-defined]


def render_score_heatmap(matrix: np.ndarray, home_team: str, away_team: str) -> go.Figure:
    sub = matrix[:7, :7] * 100.0
    text_mat = [[f"{val:.1f}%" for val in row] for row in sub]
    fig = go.Figure(
        data=go.Heatmap(
            z=sub,
            x=[f"客 {j}球" for j in range(7)],
            y=[f"主 {i}球" for i in range(7)],
            text=text_mat,
            texttemplate="%{text}",
            colorscale=[
                [0.0, "#0b1324"],
                [0.22, "#0f2f3f"],
                [0.55, "#0d9488"],
                [0.82, "#10b981"],
                [1.0, "#6ee7b7"],
            ],
            hoverongaps=False,
            colorbar={"title": {"text": "概率 (%)", "font": {"color": "#cbd5e1"}}, "tickfont": {"color": "#94a3b8"}},
        )
    )
    fig.update_layout(
        title={"text": f"{home_team} vs {away_team} — 精确比分概率矩阵 (0–6 球核心视图)", "font": {"size": 14, "color": "#e2e8f0"}},
        xaxis={"title": f"客队进球 ({away_team})", "tickfont": {"color": "#cbd5e1"}, "title_font": {"color": "#94a3b8"}},
        yaxis={"title": f"主队进球 ({home_team})", "autorange": "reversed", "tickfont": {"color": "#cbd5e1"}, "title_font": {"color": "#94a3b8"}},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        height=405,
        margin={"l": 40, "r": 20, "t": 46, "b": 40},
    )
    return fig


service = get_pricing_service(_sig=_SRC_SIG_HASH)

if not st.session_state.get("_cloud_sync_bootstrapped"):
    st.session_state["_cloud_sync_bootstrapped"] = True
    try:
        _cs_res = pull_and_merge_from_cloud(service.db_path, service.data_dir)
        st.session_state["_cloud_sync_status"] = _cs_res
        if _cs_res.get("fixtures_updated_local"):
            cached_today_upcoming.clear()
    except Exception as _cs_exc:
        st.session_state["_cloud_sync_status"] = {
            "ok": False,
            "enabled": True,
            "error": format_github_sync_error(_cs_exc),
        }


def apply_odds_bundle_to_session(b: ParsedOddsBundle) -> None:
    """在控件渲染前把解析好或 API 拉取到的标准盘口一键写入 Session State。"""
    st.session_state["w_odds_fmt"] = "十进制含本 (如 1.87)"
    if b.open_1x2:
        st.session_state["w_en_1x2"] = True
        st.session_state["w_oh_open"] = float(b.open_1x2[0])
        st.session_state["w_od_open"] = float(b.open_1x2[1])
        st.session_state["w_oa_open"] = float(b.open_1x2[2])
    if b.live_1x2:
        st.session_state["w_en_1x2"] = True
        st.session_state["w_oh_live"] = float(b.live_1x2[0])
        st.session_state["w_od_live"] = float(b.live_1x2[1])
        st.session_state["w_oa_live"] = float(b.live_1x2[2])
    if b.open_ah_line is not None:
        st.session_state["w_en_ah"] = True
        st.session_state["w_open_ah_ln"] = float(b.open_ah_line)
    if b.live_ah_line is not None:
        st.session_state["w_en_ah"] = True
        st.session_state["w_live_ah_ln"] = float(b.live_ah_line)
    if b.live_ah_odds:
        st.session_state["w_en_ah"] = True
        st.session_state["w_ah_h_odds"] = float(b.live_ah_odds[0])
        st.session_state["w_ah_a_odds"] = float(b.live_ah_odds[1])
    if b.live_ou_line is not None:
        st.session_state["w_en_ou"] = True
        st.session_state["w_live_ou_ln"] = float(b.live_ou_line)
    if b.live_ou_odds:
        st.session_state["w_en_ou"] = True
        st.session_state["w_ou_o_odds"] = float(b.live_ou_odds[0])
        st.session_state["w_ou_u_odds"] = float(b.live_ou_odds[1])
    if b.notes:
        st.session_state["autofill_status_msg"] = f"当前盘口来源【{b.source_label}】：{' ｜ '.join(b.notes)}"


# 初始化默认盘口控件状态
_DEFAULT_WIDGET_STATE: dict[str, object] = {
    "selected_league": "GLOBAL_CLUB",
    "w_odds_fmt": "十进制含本 (如 1.87)",
    "w_en_1x2": True,
    "w_oh_open": 1.85,
    "w_od_open": 3.75,
    "w_oa_open": 4.30,
    "w_oh_live": 1.88,
    "w_od_live": 3.70,
    "w_oa_live": 4.20,
    "w_en_ah": True,
    "w_open_ah_ln": -0.5,
    "w_live_ah_ln": -0.5,
    "w_ah_h_odds": 1.92,
    "w_ah_a_odds": 1.98,
    "w_en_ou": True,
    "w_live_ou_ln": 2.75,
    "w_ou_o_odds": 1.93,
    "w_ou_u_odds": 1.97,
}
for _k, _v in _DEFAULT_WIDGET_STATE.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v

st.title("全球足球公平赔率精算定价与实时看盘工作台")
st.caption(
    "全赛事覆盖：欧冠 · 欧罗巴 · 欧协联 · 世界杯/世预赛 · 欧国联 · 亚冠 · 五大联赛 · 日职联 · 韩K联 · 巴甲 · 澳超 · 美职 "
    "| 100% 纯本地确定性精算核心 + 赛后分钟级实时同步"
)

with st.sidebar:
    st.header("全局数据源与风控设置")
    league_code = st.selectbox(
        "选择赛事引擎库",
        options=list(SUPPORTED_LEAGUES.keys()),
        format_func=lambda k: SUPPORTED_LEAGUES[k],
        key="selected_league",
    )

    if st.button(":material/sync: 实时同步刚完场比分与今日赛程", type="primary", width="stretch"):
        with st.spinner("正在直连实时网关同步刚完场的全球赛果与今日待赛盘口..."):
            rt_stats = service.sync_realtime_global(days_back=14)
            cached_today_upcoming.clear()
            if not league_code.startswith("GLOBAL_"):
                service.sync_league_data(league=league_code, force_refresh=True)
            st.success(
                f"实时同步完成！新增/刷新完场 {rt_stats['fetched_fresh']} 场 "
                f"（全球俱乐部池 {rt_stats['global_club_matches']} 场 | 跨库射门xG注入 +{rt_stats.get('cross_pool_xg_matched', 0)} 场 | "
                f"账本自动批改 {rt_stats.get('ledger_settled', 0)} 单）。"
            )

    devig_choice = st.segmented_control(
        "市场赔率去水算法",
        options=["shin", "power"],
        format_func=lambda m: "Shin 辛氏去水" if m == "shin" else "Power 幂次去水",
        default="shin",
    )
    devig_method = devig_choice or "shin"

    bankroll = st.number_input("参考总资金池", min_value=100.0, max_value=10000000.0, value=10000.0, step=1000.0)
    kelly_frac = st.slider(
        f"分数凯利系数 (Fractional Kelly，风控上限 {MAX_KELLY_FRACTION_CAP:.2f}x)",
        min_value=0.05,
        max_value=float(MAX_KELLY_FRACTION_CAP),
        value=min(0.25, float(MAX_KELLY_FRACTION_CAP)),
        step=0.05,
    )

    bundle = service.ensure_league_ready(league_code)
    pooled_line = f"\n\n联合校准池样本：**{bundle['pooled_ml_samples']}** 场" if bundle.get("pooled_ml_samples") else ""
    st.info(
        f"完场底库：**{bundle['matches_count']}** 场{pooled_line}\n\n"
        f"最新赛果日期：`{bundle['latest_match_date']}`\n\n"
        f"有效建模球队：**{len(bundle['teams'])}** 支",
        title="当前引擎状态",
    )

    with st.expander("配置平博 Pinnacle 自动接口 (The Odds API)", expanded=False):
        st.caption(
            "官网 [the-odds-api.com](https://the-odds-api.com/) 免费注册秒领 Key（每月 500 额度）。"
            "打开/刷新大厅走 `/events` **0 额度免费接口**；仅当你手动点「定向刷新平博」且未命中 20 分钟缓存时，按未缓存联赛 × 3 额度计费。"
        )
        _sidebar_rem = TheOddsAPIClient(ENGINE_ROOT / "data").get_cached_remaining_requests()
        if _sidebar_rem is not None:
            st.caption(f"最近记录剩余额度：**{_sidebar_rem} / 500**")
        saved_key = load_saved_odds_api_key(ENGINE_ROOT / "data")
        odds_api_key = st.text_input(
            "The Odds API Key",
            value=saved_key,
            type="password",
            placeholder="粘贴你的免费 API Key...",
        ).strip()
        if st.button("保存 API Key 到本地", width="stretch"):
            save_odds_api_key(ENGINE_ROOT / "data", odds_api_key)
            _synced_key = push_api_key_to_cloud(ENGINE_ROOT / "data", odds_api_key)
            if _synced_key:
                st.success("API Key 已保存在本地并同步至云端私有 Gist，下次重启自动恢复！")
            else:
                st.success("API Key 已保存在当前容器；若要云端休眠/重部署永久不掉，建议写入 Streamlit Secrets！")

    _cs_cfg = resolve_cloud_sync_config(ENGINE_ROOT / "data")
    _cs_last = st.session_state.get("_cloud_sync_status") or {}
    _cs_err = str(_cs_last.get("error") or get_last_sync_error(ENGINE_ROOT / "data") or "").strip()
    with st.expander("云端永久同步设置 (GitHub 私有 Gist)", expanded=(not _cs_cfg.is_enabled) or bool(_cs_err)):
        if _cs_cfg.is_enabled and not _cs_err:
            st.success(
                f"已开启云端永久同步（来源：`{_cs_cfg.source}`"
                + (f" ｜ Gist：`{_cs_cfg.gist_id[:8]}…`" if _cs_cfg.gist_id else " ｜ 自动创建私有 Gist")
                + "）"
            )
            if st.button(":material/cloud_done: 立即双向同步云端账本与 Key", width="stretch", key="sb_cloud_sync_now"):
                try:
                    _cs_now = pull_and_merge_from_cloud(service.db_path, service.data_dir)
                    st.session_state["_cloud_sync_status"] = _cs_now
                    if _cs_now.get("fixtures_updated_local"):
                        cached_today_upcoming.clear()
                    st.success(
                        f"云端同步完成！当前账本共 {_cs_now.get('total_bets', 0)} 单"
                        f"（云端拉取 +{_cs_now.get('inserted_from_cloud', 0)} 单 ｜ 待赛盘口 {_cs_now.get('fixtures_synced', 0)} 场）"
                    )
                    st.rerun()
                except Exception as _exc:
                    _fmt_e = format_github_sync_error(_exc)
                    st.session_state["_cloud_sync_status"] = {"ok": False, "enabled": True, "error": _fmt_e}
                    st.error(f"云端同步失败：{_fmt_e}")
        else:
            if _cs_err:
                st.error(f"⚠️ 云端同步未生效（来源 `{_cs_cfg.source}` 报错，新注单尚未备份到云端）：\n{_cs_err}")
                if st.button(":material/refresh: 重试云端同步", width="stretch", key="sb_cloud_retry_btn"):
                    try:
                        _cs_now = pull_and_merge_from_cloud(service.db_path, service.data_dir)
                        st.session_state["_cloud_sync_status"] = _cs_now
                        st.rerun()
                    except Exception as _exc:
                        st.session_state["_cloud_sync_status"] = {
                            "ok": False,
                            "enabled": True,
                            "error": format_github_sync_error(_exc),
                        }
                        st.rerun()
            st.caption(
                "在 Streamlit Cloud 右下角 **Manage app → ⋮ → Settings → Secrets** 填入真实 GitHub PAT（右上角头像 → Settings → Developer settings → Personal access tokens → Tokens (classic) → 勾选 **gist**）："
            )
            st.code(
                'THE_ODDS_API_KEY = "你的TheOddsAPIKey"\n'
                'GITHUB_TOKEN = "ghp_你的真实GitHubToken"',
                language="toml",
            )
            _in_tok = st.text_input(
                "或在此直接填入/替换新 GitHub Token 立即生效",
                type="password",
                placeholder="ghp_... / github_pat_...",
                key="sb_gist_tok_input",
            ).strip()
            _in_gid = st.text_input(
                "可选：指定 Gist ID (留空自动创建私有 Gist)",
                value="",
                placeholder="留空自动管理",
                key="sb_gist_id_input",
            ).strip()
            if st.button("验证并启用云端私有 Gist 同步", width="stretch", key="sb_gist_save_btn"):
                if not _in_tok:
                    st.warning("请先填入以 ghp_ 或 github_pat_ 开头的真实 GitHub Token（需具备 gist 读写权限）")
                else:
                    save_cloud_sync_credentials(ENGINE_ROOT / "data", _in_tok, _in_gid, override=True)
                    try:
                        _cs_now = pull_and_merge_from_cloud(service.db_path, service.data_dir)
                        st.session_state["_cloud_sync_status"] = _cs_now
                        st.success(f"云端同步已激活并完成合并（共 {_cs_now.get('total_bets', 0)} 单）！")
                        st.rerun()
                    except Exception as _exc:
                        _fmt_e = format_github_sync_error(_exc)
                        st.session_state["_cloud_sync_status"] = {"ok": False, "enabled": True, "error": _fmt_e}
                        st.error(f"GitHub Gist 连接失败：{_fmt_e}")

    with st.expander("按需同步五大联赛 Understat 单场真实 xG 外部源", expanded=False):
        st.caption("本地已默认开启五大联赛跨库射门质量 NPxG 注入；网络畅通时可额外拉取 Understat 赛季单场 xG 缓存。")
        us_lg = st.selectbox("选择五大联赛", options=["E0", "SP1", "D1", "I1", "F1"], key="us_sync_lg")
        us_ss = st.selectbox("选择赛季代码", options=["2425", "2526"], index=1, key="us_sync_ss")
        if st.button("尝试拉取 Understat 单场 xG 缓存", width="stretch"):
            us_client = UnderstatXGClient(ENGINE_ROOT / "data" / "raw_xg")
            n_us = us_client.sync_season_to_csv(us_lg, us_ss, force_refresh=True)
            if n_us > 0:
                st.success(f"成功缓存 {us_lg} ({us_ss}) 共 {n_us} 场 Understat 单场真实 xG！")
            else:
                st.info("当前网络未能直连 Understat，系统已无缝使用本地完场射门质量 NPxG 引擎。")

    with st.expander("查看已覆盖全球主流赛事目录"):
        for cat, items in MAINSTREAM_TOURNAMENT_CATEGORIES.items():
            st.markdown(f"**{cat}**：{'、'.join(items)}")

tab_live, tab_single, tab_inplay, tab_ledger, tab_batch, tab_rank, tab_audit = st.tabs(
    [
        ":material/bolt: 今日全球实时待赛大厅",
        ":material/calculate: 单场精算定价与亚盘看盘",
        ":material/sports_soccer: 数据剧本聚类与滚球推演",
        ":material/account_balance_wallet: 实盘账本与CLV审计",
        ":material/table_view: 批量盘口导入扫描",
        ":material/leaderboard: 全球/分赛事球队实力榜",
        ":material/verified: Walk-Forward 回测审计",
    ]
)

# ==================== Tab 1: 今日全球实时待赛大厅 ====================
with tab_live:
    st.subheader("今日全球主流赛事实时待赛与自动精算扫描（体彩 + 雷速推荐双源合并）")
    st.caption(
        "双源实时直连：自动合并『中国体彩实时盘口』与『雷速体育推荐页 (leisu.com/guide) 焦点赛事』，覆盖体彩未开售的亚冠、欧战、澳超、韩K及周末五大联赛焦点场，并自动做小样本与极端分歧防坑保护。"
    )

    upcoming_list = cached_today_upcoming()
    _fx_src, _fx_src_note, _fx_tier_diag = cached_fixture_source_info()

    # ===== 赛程来源状态提示与手动刷新（无论是否 0 场都清晰展示，杜绝黑箱失败）=====
    _src_c1, _src_c2 = st.columns([6.2, 1.0], vertical_alignment="center")
    with _src_c1:
        if _fx_src:
            _fx_src_line = f"**赛程来源：{_fx_src}** ｜ {_fx_src_note}" if _fx_src_note else f"**赛程来源：{_fx_src}**"
            if _fx_tier_diag and _fx_src != SOURCE_DIRECT:
                _fx_src_line += f"\n\n降级链路：`{_fx_tier_diag}`"
            if _fx_src == SOURCE_DIRECT:
                st.caption(_fx_src_line)
            elif _fx_src == SOURCE_ARCHIVE:
                st.warning(_fx_src_line)
            else:
                st.info(_fx_src_line)
        else:
            st.warning("**赛程来源：未知** ｜ 赛程拉取链路未返回数据来源标签，建议点右侧刷新或检查控制台日志。")
    with _src_c2:
        if st.button(":material/refresh: 刷新赛程", key="btn_refresh_live_fixtures", use_container_width=True):
            cached_today_upcoming.clear()
            st.rerun()
    if not upcoming_list:
        st.info("当前时段暂无待赛场次（或处于休赛日间隙），可前往右侧『单场精算定价与亚盘看盘』自由选择任意球队对阵分析。")
    else:
        # 确保全球俱乐部池与国际池就绪
        service.ensure_league_ready("GLOBAL_CLUB")
        if any(f.pool_code == "GLOBAL_INTL" for f in upcoming_list):
            service.ensure_league_ready("GLOBAL_INTL")

        n_total = len(upcoming_list)
        n_both = sum(1 for f in upcoming_list if f.source_tag == "体彩+雷速")
        n_sp_only = sum(1 for f in upcoming_list if f.source_tag == "体彩")
        n_leisu_extra = sum(1 for f in upcoming_list if f.source_tag == "雷速推荐")
        n_cloud_extra = n_total - n_both - n_sp_only - n_leisu_extra

        odds_client_live = TheOddsAPIClient(ENGINE_ROOT / "data", api_key=odds_api_key)

        now_bjt = datetime.now(BJT_TZ)
        now_ts = now_bjt.replace(tzinfo=None)

        flt_c1, flt_c2, flt_c3 = st.columns([1.15, 0.95, 1.25], vertical_alignment="bottom")
        with flt_c1:
            _src_count_lbl = f"数据源范围（近1天半归档共 {n_total} 场：体彩 {n_both + n_sp_only} + 雷速多出 {n_leisu_extra}"
            if n_cloud_extra > 0:
                _src_count_lbl += f" + 云端/海外兜底 {n_cloud_extra}"
            src_mode = st.segmented_control(
                _src_count_lbl + "）",
                options=["全部合并", "仅体彩有赔率场次", "雷速多出焦点场"],
                default="全部合并",
            ) or "全部合并"
        with flt_c2:
            all_comps = sorted({f.competition for f in upcoming_list})
            sel_comps = st.multiselect("① 按赛事筛选", options=all_comps, default=[])
        with flt_c3:
            time_win_mode = st.segmented_control(
                "② 开球时间窗（点『今晚/近12h』自动剔除次日场次！）",
                options=["近1天半(含完场)", "今晚/近12h", "近24h内", "全部未开球"],
                default="近1天半(含完场)",
            ) or "近1天半(含完场)"

        # 第一阶段：按数据源 + 赛事 + 时间窗粗筛候选场次
        stage1_fixtures = []
        for f in upcoming_list:
            f_ko_bjt = to_bjt_aware(f.kickoff_time)
            if time_win_mode == "今晚/近12h":
                if not (now_bjt - timedelta(minutes=20) <= f_ko_bjt <= now_bjt + timedelta(hours=12)):
                    continue
            elif time_win_mode == "近24h内":
                if not (now_bjt - timedelta(minutes=20) <= f_ko_bjt <= now_bjt + timedelta(hours=24)):
                    continue
            elif time_win_mode == "全部未开球":
                if f_ko_bjt < now_bjt:
                    continue
            if src_mode == "仅体彩有赔率场次" and f.source_tag in ("雷速推荐", "海外兜底"):
                continue
            if src_mode == "雷速多出焦点场" and f.source_tag != "雷速推荐":
                continue
            if sel_comps and f.competition not in sel_comps:
                continue
            stage1_fixtures.append(f)

        # 第二阶段：支持具体单场/多场自由勾选（勾哪几场就只看、只刷、只入账哪几场！）
        stage1_fx_map: dict[str, UpcomingFixture] = {
            f"{f.match_num_str} | [{f.competition}] {f.home_team} vs {f.away_team} ({f.kickoff_time.strftime('%m-%d %H:%M')})": f
            for f in stage1_fixtures
        }
        pick_c1, pick_c2 = st.columns([1.85, 0.95], vertical_alignment="bottom")
        with pick_c1:
            sel_match_labels = st.multiselect(
                "③ 再按具体场次精准勾选（留空=显示上方筛出的全部场次；勾选后只刷新、只展示你勾的这几场，绝不带上次日比赛！）",
                options=list(stage1_fx_map.keys()),
                default=[],
                placeholder="点击可勾选今晚最想重点刷新的 1~N 场具体比赛（例如只勾今晚两场，排除明晚场次）...",
                key="tab1_specific_match_multiselect",
            )

        filtered_fixtures = [stage1_fx_map[k] for k in sel_match_labels] if sel_match_labels else stage1_fixtures

        # 计算本次按钮将精准刷新的目标场次：
        # - 若用户主动勾选了具体场次：100% 严格只刷勾选的场次；
        # - 若未勾选具体场次，但选了赛事或时间窗：只刷当前筛选结果中尚未完场的场次（若未选时间窗且未选赛事，自动收缩至未来 16h 内省额度）
        if sel_match_labels:
            sync_target_fxs = [f for f in filtered_fixtures if to_bjt_aware(f.kickoff_time) >= now_bjt - timedelta(hours=2)]
            if not sync_target_fxs:
                sync_target_fxs = list(filtered_fixtures)
        elif sel_comps or time_win_mode in ("今晚/近12h", "近24h内"):
            sync_target_fxs = [f for f in filtered_fixtures if to_bjt_aware(f.kickoff_time) >= now_bjt - timedelta(minutes=20)]
        else:
            near_16h = now_bjt + timedelta(hours=16)
            sync_target_fxs = [
                f for f in filtered_fixtures if now_bjt - timedelta(minutes=20) <= to_bjt_aware(f.kickoff_time) <= near_16h
            ]
            if not sync_target_fxs:
                sync_target_fxs = [f for f in filtered_fixtures if to_bjt_aware(f.kickoff_time) >= now_bjt]

        force_pin_bypass = st.checkbox(
            "穿透20分钟本地缓存（不勾选时重复点击 0 额度）",
            value=False,
            key="tab1_force_pin_bypass",
        )
        est_sync = odds_client_live.estimate_targeted_sync_cost(sync_target_fxs, force_refresh=force_pin_bypass)
        est_credits = int(est_sync["estimated_credits"])
        est_leagues = int(est_sync["leagues_total"])

        with pick_c2:
            if not sync_target_fxs:
                btn_lbl = ":material/cloud_sync: 当前无待刷场次"
            elif est_credits == 0:
                btn_lbl = f":material/cloud_sync: 定向刷新平博 ({len(sync_target_fxs)}场 · 命中缓存0额度)"
            else:
                btn_lbl = f":material/cloud_sync: 定向刷新平博 ({len(sync_target_fxs)}场 · {est_leagues}联赛 · 约耗{est_credits}额度)"
            if st.button(
                btn_lbl,
                type="primary",
                width="stretch",
                disabled=(len(sync_target_fxs) == 0),
                key="tab1_targeted_pin_sync_btn",
            ):
                if not odds_api_key:
                    st.warning("请先在左侧栏配置免费 The Odds API Key")
                else:
                    target_names = "、".join(f"{x.home_team}v{x.away_team}" for x in sync_target_fxs[:4])
                    if len(sync_target_fxs) > 4:
                        target_names += f" 等{len(sync_target_fxs)}场"
                    with st.spinner(f"正在定向拉取【{target_names}】平博实时欧赔+亚盘+大小球..."):
                        sync_res = odds_client_live.sync_fixtures_targeted(
                            sync_target_fxs, force_refresh=force_pin_bypass
                        )
                        with BetLedgerStore(service.db_path, cloud_sync=True) as _ldg:
                            _clv_upd = _ldg.refresh_closing_odds_from_live_cache(ENGINE_ROOT / "data")
                    st.success(
                        f"已精准同步选定的 {sync_res['matched_fixtures']}/{len(sync_target_fxs)} 场比赛"
                        f"（覆盖 {len(sync_res['synced_sport_keys'])} 个联赛 | 预估消耗 {est_credits} 额度 | 刷新账本收盘 CLV {_clv_upd} 单）"
                        f" | 剩余免费额度：{sync_res['remaining']}/500"
                    )
        if not sel_match_labels and est_credits > 12:
            st.caption(
                f"💡 省额度提示：当前未勾选具体场次，直接点刷新将覆盖 {est_leagues} 个联赛（约耗 {est_credits} 额度）；"
                "建议先在上方勾选 1–3 场想看的焦点战再刷新（每联赛仅 3 额度，且 20 分钟内重复点击 0 额度）。"
            )

        auto_lineup_lobby = st.toggle(
            "自动读取雷速赛前情报执行『核心伤停/杯赛轮换定量 λ 折算』",
            value=False,
            key="tab1_auto_lineup_toggle",
        )

        if not filtered_fixtures:
            if time_win_mode != "近1天半(含完场)":
                st.info(f"当前时间窗『{time_win_mode}』（北京时间 {now_bjt.strftime('%m-%d %H:%M')}）下暂无匹配场次，可切换时间窗查看。")
            else:
                st.info("当前数据源与赛事筛选条件下暂无匹配场次，请放宽上方筛选条件。")

        lobby_rows = []
        fixture_lookup: dict[str, UpcomingFixture] = {}
        pin_matched_cnt = 0
        pos_ev_marquee: list[str] = []
        ledger_batch_candidates: list[dict[str, Any]] = []
        ledger_full_pack_candidates: list[dict[str, Any]] = []
        for fx in filtered_fixtures:
            label_key = f"[{fx.source_tag}] {fx.match_num_str} | [{fx.competition}] {fx.home_team} vs {fx.away_team} ({fx.kickoff_time.strftime('%m-%d %H:%M')})"
            fixture_lookup[label_key] = fx
            pin_b = odds_client_live.lookup_cached_only(fx.home_team, fx.away_team)
            if pin_b and pin_b.has_any:
                pin_matched_cnt += 1
            eff_1x2 = (pin_b.live_1x2 if (pin_b and pin_b.live_1x2) else fx.had_odds)
            eff_ah_ln = pin_b.live_ah_line if pin_b else None
            eff_ah_odds = pin_b.live_ah_odds if pin_b else None
            if pin_b and pin_b.live_ou_line is not None and pin_b.live_ou_odds:
                eff_ou_ln = pin_b.live_ou_line
                eff_ou_odds = pin_b.live_ou_odds
            elif fx.ou25_implied_odds and len(fx.ou25_implied_odds) >= 2:
                eff_ou_ln = 2.5
                eff_ou_odds = (float(fx.ou25_implied_odds[0]), float(fx.ou25_implied_odds[1]))
            else:
                eff_ou_ln = None
                eff_ou_odds = None
            fx_lineup = (
                infer_lineup_from_intel_text(fx.leisu_intel, fx.home_team, fx.away_team)
                if (auto_lineup_lobby and fx.leisu_intel)
                else None
            )

            _pm_kwargs = dict(
                league=fx.pool_code,
                home_team=fx.home_team,
                away_team=fx.away_team,
                neutral_venue=fx.is_neutral_default,
                home_rank_tag=fx.home_rank,
                away_rank_tag=fx.away_rank,
                hhad_line=fx.hhad_line if not pin_b else None,
                hhad_odds=fx.hhad_odds if not pin_b else None,
                hafu_odds=getattr(fx, "hafu_odds", None),
                ttg_odds=getattr(fx, "ttg_odds", None),
                kickoff_time=fx.kickoff_time,
                open_1x2=eff_1x2,
                live_1x2=eff_1x2,
                open_ah_line=eff_ah_ln,
                live_ah_line=eff_ah_ln,
                live_ah_odds=eff_ah_odds,
                live_ou_line=eff_ou_ln,
                live_ou_odds=eff_ou_odds,
                devig_method=devig_method,  # type: ignore[arg-type]
                kelly_fraction=kelly_frac,
                bankroll=bankroll,
                lineup_impact=fx_lineup,
            )
            try:
                out = service.price_match(**_pm_kwargs, competition=fx.competition)
            except TypeError:
                out = service.price_match(**_pm_kwargs)
            bo = out.best_opportunity or {}
            ev_val = float(bo.get("预期收益率 EV", -1.0)) if bo else -1.0
            min_ev_bo = float(bo.get("动态EV门槛", 0.025)) if bo else 0.025
            stake_val = float(bo.get("建议注额", 0.0)) if (bo and ev_val >= min_ev_bo) else 0.0
            top2 = " / ".join(f"{s['score']}({float(s['prob'])*100:.1f}%)" for s in out.top5_scores[:2])

            if pin_b and pin_b.live_1x2:
                ah_part = f" | 亚({pin_b.live_ah_line:+.2f})" if pin_b.live_ah_line is not None else ""
                mkt_str = f"[平博] {pin_b.live_1x2[0]:.2f}/{pin_b.live_1x2[1]:.2f}/{pin_b.live_1x2[2]:.2f}{ah_part}"
            elif fx.had_odds:
                mkt_str = f"[体彩] {fx.had_odds[0]:.2f} / {fx.had_odds[1]:.2f} / {fx.had_odds[2]:.2f}"
            elif fx.hhad_odds and fx.hhad_line is not None:
                mkt_str = f"[体彩让{fx.hhad_line:+g}] {fx.hhad_odds[0]:.2f}/{fx.hhad_odds[1]:.2f}/{fx.hhad_odds[2]:.2f}"
            else:
                mkt_str = "待开盘 / 仅参考公平赔率"

            has_mkt = bool(eff_1x2 or fx.hhad_odds or eff_ah_odds or eff_ou_odds)
            if not has_mkt:
                rec_dir = "参考公平欧赔/亚盘"
            elif out.low_sample_warning:
                rec_dir = "样本少·观望"
            elif ev_val > 0.45:
                rec_dir = "分歧过大·核查轮换"
            elif ev_val >= min_ev_bo and stake_val > 0:
                rec_dir = f"{bo.get('玩法', '')[:2]}·{bo.get('方向', '-')}"
                pos_ev_marquee.append(f"[{fx.competition}] {fx.home_team} vs {fx.away_team} → {rec_dir} (EV {ev_val*100:+.1f}%)")
            elif ev_val > 0:
                rec_dir = f"观望(<门槛{min_ev_bo*100:.1f}%)"
            else:
                rec_dir = "观望(无正EV)"

            if to_bjt_aware(fx.kickoff_time) >= now_bjt - timedelta(minutes=5):
                ledger_batch_candidates.extend(
                    build_match_confident_picks(
                        out,
                        kickoff_time=fx.kickoff_time,
                        league_pool=fx.pool_code,
                        competition=fx.competition,
                        include_multi_categories=False,
                        bankroll=float(bankroll),
                    )
                )
                ledger_full_pack_candidates.extend(
                    build_match_confident_picks(
                        out,
                        kickoff_time=fx.kickoff_time,
                        league_pool=fx.pool_code,
                        competition=fx.competition,
                        include_multi_categories=True,
                        bankroll=float(bankroll),
                    )
                )

            rank_suffix = ""
            if fx.home_rank or fx.away_rank:
                rank_suffix = f" ({fx.home_rank or '-'} vs {fx.away_rank or '-'})"

            lobby_rows.append(
                {
                    "来源": fx.source_tag,
                    "场次编号": fx.match_num_str,
                    "赛事": fx.competition,
                    "开球时间": fx.kickoff_time.strftime("%m-%d %H:%M"),
                    "主队 vs 客队": f"{fx.home_team} vs {fx.away_team}{rank_suffix}",
                    "期望进球 (λ)": f"{out.lambda_home:.2f} : {out.lambda_away:.2f}",
                    "模型无水公平欧赔": f"{out.fair_odds_1x2[0]:.2f} / {out.fair_odds_1x2[1]:.2f} / {out.fair_odds_1x2[2]:.2f}",
                    "当前实时盘口 (优先平博)": mkt_str,
                    "最优信号": rec_dir,
                    "最高 EV": f"{ev_val*100:+.2f}%" if (bo and has_mkt) else "-",
                    "建议注额": stake_val,
                    "Top-2 波胆": top2,
                }
            )

        render_lobby_pulse_header(
            total_db_matches=int(bundle["matches_count"]),
            total_upcoming=len(filtered_fixtures),
            pinnacle_matched=pin_matched_cnt,
            positive_ev_items=pos_ev_marquee,
            key="tab1_lobby_pulse",
        )

        if lobby_rows:
            with st.container(border=True):
                st.dataframe(pd.DataFrame(lobby_rows), width="stretch", hide_index=True, alt="今日全球实时待赛精算总览表")

        # 一键选中任意今日比赛透视完整 10x10 矩阵、亚盘梯队与雷速赛前情报
        st.markdown("**快速深度拆解单场（10x10 精确比分矩阵 + 全档位公平亚盘水位表 + 雷速赛前优劣势情报）：**")
        if fixture_lookup:
            def _send_fixture_to_tab2_callback(label_key_arg: str, api_key_arg: str) -> None:
                """在所有控件实例化之前执行的 on_click 回调，避免修改已渲染控件 key 报错。"""
                fx_target = fixture_lookup.get(label_key_arg)
                if fx_target is None:
                    return
                st.session_state["selected_league"] = fx_target.pool_code
                st.session_state["single_sub_comp"] = "全部球队 (支持跨联赛欧冠/亚冠自由对阵)"
                st.session_state["single_home_team"] = fx_target.home_team
                st.session_state["single_away_team"] = fx_target.away_team
                st.session_state["ip_home_sel"] = fx_target.home_team
                st.session_state["ip_away_sel"] = fx_target.away_team
                st.session_state["_last_autofill_pair"] = f"{fx_target.pool_code}::{fx_target.home_team}::{fx_target.away_team}"
                pin_sel_cb = TheOddsAPIClient(ENGINE_ROOT / "data", api_key=api_key_arg).lookup_cached_only(
                    fx_target.home_team, fx_target.away_team
                )
                b_pre = pin_sel_cb if (pin_sel_cb and pin_sel_cb.has_any) else autofill_from_upcoming_fixture(fx_target)
                if b_pre.has_any:
                    apply_odds_bundle_to_session(b_pre)
                st.session_state["_sent_tab2_notice"] = (
                    f"已将『{fx_target.home_team} vs {fx_target.away_team}』及【{b_pre.source_label or '默认盘口'}】全盘口装入『Tab 2 单场看盘器』，请直接点击上方第二个页签查看！"
                )

            sel_c1, sel_c2, sel_c3, sel_c4 = st.columns([1.75, 0.85, 0.95, 1.15], vertical_alignment="bottom")
            with sel_c1:
                picked_label = st.selectbox(
                    "选择一场比赛查看完整精算拆解与亚盘公平水位",
                    options=list(fixture_lookup.keys()),
                    key="tab1_picked_fixture",
                )
            with sel_c2:
                st.button(
                    ":material/open_in_new: 送入『Tab 2 单场看盘器』",
                    width="stretch",
                    on_click=_send_fixture_to_tab2_callback,
                    args=(picked_label, odds_api_key),
                )
            with sel_c3:
                if st.button(
                    f":material/bookmark_add: 记入达标主盘买点 ({len(ledger_batch_candidates)}项)",
                    width="stretch",
                    disabled=(len(ledger_batch_candidates) == 0),
                    key="tab1_batch_ev_btn",
                ):
                    with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_store:
                        res_ev = ldg_store.record_signals_with_risk_lock(
                            ledger_batch_candidates, bankroll=float(bankroll)
                        )
                    n_added = len(res_ev.accepted_picks)
                    if n_added > 0:
                        st.success(f"已通过同场三组去重与 3% 敞口风控锁存入 **{n_added}** 项达标买点（保护已有待开单不篡改）！")
                    else:
                        st.info("当前候选对应的比赛分组已在账本锁定或敞口已满，本次未新增注单。")
            with sel_c4:
                if st.button(
                    f":material/auto_awesome: 一键记入全维度风控包 ({len(ledger_full_pack_candidates)}项)",
                    type="primary",
                    width="stretch",
                    disabled=(len(ledger_full_pack_candidates) == 0),
                    key="tab1_batch_full_btn",
                ):
                    with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_store:
                        res_full = ldg_store.record_signals_with_risk_lock(
                            ledger_full_pack_candidates, bankroll=float(bankroll)
                        )
                    n_full = len(res_full.accepted_picks)
                    if n_full > 0:
                        st.success(
                            f"已将今日未开球场次共 **{n_full}** 项达标信号（自动归入实盘核心 LIVE_CORE / 纸面实验室 SHADOW_LAB）收入账本！"
                        )
                    else:
                        st.info("当前候选对应的比赛相关性分组已在账本锁定或单场 3% 敞口已满，本次未新增注单。")
            if filtered_fixtures and not ledger_full_pack_candidates:
                st.caption("提示：当前筛选场次暂无通过动态 EV 门槛的达标买点（亚盘/欧赔 ≥2.5%，大小/让球 ≥4.0%，高赔衍生 ≥max(8%, 0.5×抽水)）。")

            if st.session_state.get("_sent_tab2_notice"):
                st.success(str(st.session_state.pop("_sent_tab2_notice")))

            if picked_label:
                fx_sel = fixture_lookup[picked_label]
                pin_sel_drill = odds_client_live.lookup_cached_only(fx_sel.home_team, fx_sel.away_team)
                drill_1x2 = pin_sel_drill.live_1x2 if (pin_sel_drill and pin_sel_drill.live_1x2) else fx_sel.had_odds

                fx_sel_lineup = (
                    infer_lineup_from_intel_text(fx_sel.leisu_intel, fx_sel.home_team, fx_sel.away_team)
                    if (auto_lineup_lobby and fx_sel.leisu_intel)
                    else None
                )
                fx_out = service.price_match(
                    league=fx_sel.pool_code,
                    home_team=fx_sel.home_team,
                    away_team=fx_sel.away_team,
                    neutral_venue=fx_sel.is_neutral_default,
                    home_rank_tag=fx_sel.home_rank,
                    away_rank_tag=fx_sel.away_rank,
                    hhad_line=fx_sel.hhad_line if not pin_sel_drill else None,
                    hhad_odds=fx_sel.hhad_odds if not pin_sel_drill else None,
                    hafu_odds=getattr(fx_sel, "hafu_odds", None),
                    ttg_odds=getattr(fx_sel, "ttg_odds", None),
                    kickoff_time=fx_sel.kickoff_time,
                    open_1x2=drill_1x2,
                    live_1x2=drill_1x2,
                    open_ah_line=pin_sel_drill.live_ah_line if pin_sel_drill else None,
                    live_ah_line=pin_sel_drill.live_ah_line if pin_sel_drill else None,
                    live_ah_odds=pin_sel_drill.live_ah_odds if pin_sel_drill else None,
                    live_ou_line=(
                        pin_sel_drill.live_ou_line
                        if (pin_sel_drill and pin_sel_drill.live_ou_line is not None and pin_sel_drill.live_ou_odds)
                        else (2.5 if (fx_sel.ou25_implied_odds and len(fx_sel.ou25_implied_odds) >= 2) else None)
                    ),
                    live_ou_odds=(
                        pin_sel_drill.live_ou_odds
                        if (pin_sel_drill and pin_sel_drill.live_ou_line is not None and pin_sel_drill.live_ou_odds)
                        else (
                            (float(fx_sel.ou25_implied_odds[0]), float(fx_sel.ou25_implied_odds[1]))
                            if (fx_sel.ou25_implied_odds and len(fx_sel.ou25_implied_odds) >= 2)
                            else None
                        )
                    ),
                    devig_method=devig_method,  # type: ignore[arg-type]
                    kelly_fraction=kelly_frac,
                    bankroll=bankroll,
                    lineup_impact=fx_sel_lineup,
                )
                if fx_out.anomaly_report.warnings:
                    for w_msg in fx_out.anomaly_report.warnings:
                        st.warning(w_msg)
                if fx_sel.leisu_intel:
                    st.info(f"**雷速推荐页赛前情报摘要**：{fx_sel.leisu_intel}")

                render_live_tactical_cockpit(
                    fx_out,
                    competition=f"{fx_sel.competition} · {fx_sel.match_num_str}",
                    key="tab1_tactical_cockpit",
                )

                lc1, lc2 = st.columns([1.15, 1.0])
                with lc1:
                    with st.container(border=True):
                        st.plotly_chart(
                            render_score_heatmap(fx_out.score_matrix.matrix, fx_out.home_team, fx_out.away_team),
                            width="stretch",
                            key="tab1_score_heatmap",
                        )
                with lc2:
                    with st.container(border=True):
                        rt0, rt1, rt2 = st.tabs(
                            [
                                ":material/paid: 本场全部买点(凯利排序)",
                                ":material/balance: 公平亚盘梯队",
                                ":material/schedule: 半全场九宫格",
                            ]
                        )
                        with rt0:
                            st.caption(
                                f"**近15场运气体检 (G-xG)**：{fx_out.home_team} `{getattr(fx_out, 'home_luck_15', 0.0):+.2f}` "
                                f"｜ {fx_out.away_team} `{getattr(fx_out, 'away_luck_15', 0.0):+.2f}` "
                                "*(>+0.45 代表严重运气透支易爆冷，<-0.45 代表倒霉欠运易反弹)*"
                            )
                            if fx_out.opportunities:
                                t1_opp = pd.DataFrame(fx_out.opportunities)[
                                    ["玩法", "方向", "当前市场赔率", "模型公平赔率", "预期收益率 EV", "建议注额"]
                                ].copy()
                                t1_opp["预期收益率 EV"] = (t1_opp["预期收益率 EV"] * 100).map("{:+.1f}%".format)
                                st.dataframe(t1_opp, width="stretch", hide_index=True, alt="单场全部正负EV买点凯利排行表", key="tab1_all_opps")
                                t1_conf_picks = build_match_confident_picks(
                                    fx_out,
                                    kickoff_time=fx_sel.kickoff_time,
                                    league_pool=fx_sel.pool_code,
                                    competition=fx_sel.competition,
                                    include_multi_categories=True,
                                    bankroll=float(bankroll),
                                )
                                if t1_conf_picks:
                                    if st.button(
                                        f":material/auto_awesome: 一键记入本场达标风控包（共 {len(t1_conf_picks)} 项：三组去重 ≤3%敞口）",
                                        type="primary",
                                        width="stretch",
                                        key="tab1_rec_multi_btn",
                                    ):
                                        with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_s1m:
                                            res_s1m = ldg_s1m.record_signals_with_risk_lock(
                                                t1_conf_picks, bankroll=float(bankroll)
                                            )
                                        if res_s1m.accepted_picks:
                                            st.success(f"已将本场 **{len(res_s1m.accepted_picks)}** 项达标信号通过风控锁记入账本！")
                                        else:
                                            st.info("本场相关分组或 3% 敞口已在账本中存在待开锁定单，未重复入账。")
                                else:
                                    st.caption("本场暂无达标买点（所有候选均未超过对应盘口抽水档位的动态 EV 门槛）。")
                                if fx_out.best_opportunity:
                                    b_op1 = fx_out.best_opportunity
                                    b_ev1 = float(b_op1.get("预期收益率 EV", 0.0))
                                    b_min1 = float(b_op1.get("动态EV门槛", 0.025))
                                    if b_ev1 >= b_min1 and float(b_op1.get("建议注额", 0.0)) > 0:
                                        if st.button(
                                            f":material/add_task: 将头号达标信号『{b_op1['玩法']} · {b_op1['方向']} @ {b_op1['当前市场赔率']}』记入账本",
                                            width="stretch",
                                            key="tab1_rec_single_btn",
                                        ):
                                            with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_s1:
                                                res_s1 = ldg_s1.record_signals_with_risk_lock(
                                                    [
                                                        {
                                                            "kickoff_time": fx_sel.kickoff_time,
                                                            "league_pool": fx_sel.pool_code,
                                                            "competition": fx_sel.competition,
                                                            "home_team": fx_sel.home_team,
                                                            "away_team": fx_sel.away_team,
                                                            "market": str(b_op1["市场"]),
                                                            "selection_code": str(b_op1["选项代码"]),
                                                            "selection_label": str(b_op1["方向"]),
                                                            "line": b_op1["盘口线"],
                                                            "raw_model_prob": float(b_op1.get("原始模型概率", b_op1["模型概率"])),
                                                            "market_fair_prob": float(b_op1["庄家去水概率"]) if b_op1.get("庄家去水概率") is not None else None,
                                                            "model_prob": float(b_op1["模型概率"]),
                                                            "fair_odds": float(b_op1["模型公平赔率"]),
                                                            "taken_odds": float(b_op1["当前市场赔率"]),
                                                            "ev_at_placement": b_ev1,
                                                            "min_ev_required": b_min1,
                                                            "execution_tier": str(b_op1.get("执行分层") or classify_execution_tier(str(b_op1["市场"]))),
                                                            "stake": float(b_op1["建议注额"]),
                                                            "notes": "大厅单场拆解风控记账",
                                                        }
                                                    ],
                                                    bankroll=float(bankroll),
                                                )
                                            if res_s1.accepted_picks:
                                                st.success("已通过风控锁存入『实盘账本与 CLV 审计』页签！")
                                            else:
                                                st.info("该场同组已在账本存在待开锁定单或单场 3% 敞口已满，未重复覆写已有注单。")
                            else:
                                st.caption("当前场次暂无实时盘口，请参考右侧公平亚盘梯队或送入 Tab 2 粘贴赔率。")
                        with rt1:
                            st.markdown(f"**{fx_sel.competition}：{fx_out.home_team} vs {fx_out.away_team} — 衍生公平亚盘梯队**")
                            st.dataframe(pd.DataFrame(fx_out.ah_ladder), width="stretch", hide_index=True, alt="今日单场公平亚盘表", key="tab1_ah_ladder")
                        with rt2:
                            htft = fx_out.htft_analysis
                            if htft:
                                st.caption(
                                    f"**上下半场节奏画像**：{fx_out.home_team} `{htft.home_tempo_tag}` ｜ {fx_out.away_team} `{htft.away_tempo_tag}`  \n"
                                    f"**半场期望进球**：`{htft.lambda_ht_home:.2f} : {htft.lambda_ht_away:.2f}` ｜ "
                                    f"**半场无水欧赔**：`{htft.ht_fair_odds_1x2[0]:.2f} / {htft.ht_fair_odds_1x2[1]:.2f} / {htft.ht_fair_odds_1x2[2]:.2f}` ｜ "
                                    f"**半场 0-0 率**：`{htft.ht_0_0_prob*100:.1f}%`"
                                )
                                if htft.best_value_pick:
                                    bvp = htft.best_value_pick
                                    st.success(
                                        f"半全场高价值信号：**{bvp['半全场选项']}** @ 体彩 `{bvp['体彩半全场赔率']}` "
                                        f"（无水底价 `{bvp['无水公平赔率']}`，EV `{bvp['预期收益率 EV']*100:+.1f}%`）— {bvp['剧本解读']}"
                                    )
                                st.dataframe(pd.DataFrame(htft.matrix_3x3_df_rows), width="stretch", hide_index=True, alt="半全场3x3九宫格", key="tab1_htft_3x3")
                                htft_disp = pd.DataFrame(htft.rows)[["半全场选项", "模型概率", "无水公平赔率", "体彩半全场赔率", "预期收益率 EV", "剧本解读"]].copy()
                                htft_disp["模型概率"] = (htft_disp["模型概率"] * 100).map("{:.1f}%".format)
                                htft_disp["预期收益率 EV"] = htft_disp["预期收益率 EV"].map(lambda v: f"{v*100:+.1f}%" if pd.notna(v) else "-")
                                st.dataframe(htft_disp, width="stretch", hide_index=True, alt="半全场9项概率与价值表", key="tab1_htft_9rows")

# ==================== Tab 2: 单场精算定价与亚盘看盘 ====================
with tab_single:
    comp_map = bundle.get("competitions_map") or {}
    if league_code.startswith("GLOBAL_") and len(comp_map) > 1:
        filter_opts = ["全部球队 (支持跨联赛欧冠/亚冠自由对阵)"] + list(comp_map.keys())
        if st.session_state.get("single_sub_comp") not in filter_opts:
            st.session_state["single_sub_comp"] = filter_opts[0]
        sub_comp = st.selectbox(
            "按赛事快速筛选候选球队（选『全部球队』可自由组合任意跨国欧冠/亚冠/世界杯对阵）",
            options=filter_opts,
            key="single_sub_comp",
        )
        active_teams = bundle["teams"] if sub_comp.startswith("全部") else comp_map.get(sub_comp, bundle["teams"])
    else:
        sub_comp = league_code
        active_teams = bundle["teams"]

    if st.session_state.get("single_home_team") not in active_teams:
        st.session_state["single_home_team"] = active_teams[0]

    col_t1, col_t2 = st.columns(2)
    with col_t1:
        home_team = st.selectbox("主队 (Home Team)", options=active_teams, key="single_home_team")
    with col_t2:
        away_opts = [t for t in active_teams if t != home_team] or active_teams
        if st.session_state.get("single_away_team") not in away_opts:
            st.session_state["single_away_team"] = away_opts[0]
        away_team = st.selectbox("客队 (Away Team)", options=away_opts, key="single_away_team")

    # 切换主客队时：优先从本地平博缓存自动填满 12 格（欧赔+亚盘+大小球），次选体彩实时欧赔！
    today_fxs = cached_today_upcoming()
    matched_today_fx = _pick_preferred_fixture(today_fxs, home_team, away_team)
    cur_pair_sig = f"{league_code}::{home_team}::{away_team}"
    if st.session_state.get("_last_autofill_pair") != cur_pair_sig:
        st.session_state["_last_autofill_pair"] = cur_pair_sig
        cached_pin = TheOddsAPIClient(ENGINE_ROOT / "data", api_key=odds_api_key).lookup_cached_only(home_team, away_team)
        if cached_pin and cached_pin.has_any:
            apply_odds_bundle_to_session(cached_pin)
        elif matched_today_fx and matched_today_fx.had_odds:
            apply_odds_bundle_to_session(autofill_from_upcoming_fixture(matched_today_fx))
        else:
            st.session_state.pop("autofill_status_msg", None)

    col_m1, col_m2 = st.columns([1.8, 1.0], vertical_alignment="bottom")
    with col_m1:
        venue_labels = {
            "standard": "常规主客场 (启用联赛主场系数)",
            "neutral": "大赛中立场 (γ=1.0 主场归零)",
            "host_home": "东道主模式 (主队享东道主加成)",
            "host_away": "东道主模式 (客队享东道主加成)",
        }
        default_v = "neutral" if league_code == "GLOBAL_INTL" else "standard"
        venue_sel = st.segmented_control(
            "场地与东道主宏观设定",
            options=list(venue_labels.keys()),
            format_func=lambda k: venue_labels[k],
            default=default_v,
        ) or default_v
    with col_m2:
        knockout_flag = st.toggle("大赛淘汰赛阶段 (90分钟降速 + 平局 ρ 收紧)", value=False)

    # ==================== 机构级升级：首发阵容 / 核心伤停与杯赛轮换定量 λ 折算器 ====================
    with st.expander(":material/medical_services: 首发阵容 / 核心伤停与杯赛轮换定量 λ 折算器（直接重算期望进球与公平盘口）", expanded=False):
        st.caption(
            "对标职业庄家临场首发折算模型：当出现头号射手伤停、后防核心红牌或杯赛二队大轮换时，在对数泊松空间定量修正主客期望进球 (λ_主, λ_客)，并同步联动全部 1X2、亚盘、大小球与半全场底价。"
        )
        lu_pref = f"lu_{home_team}_{away_team}"

        def _auto_fill_lineup_from_intel_cb(intel_str: str, h_t: str, a_t: str, pref: str) -> None:
            parsed_lu = infer_lineup_from_intel_text(intel_str, h_t, a_t)
            st.session_state[f"{pref}_h_att"] = parsed_lu.home.missing_star_attacker
            st.session_state[f"{pref}_h_mid"] = parsed_lu.home.missing_key_playmaker
            st.session_state[f"{pref}_h_def"] = parsed_lu.home.missing_core_defender_or_gk
            st.session_state[f"{pref}_h_rot"] = parsed_lu.home.rotation_level
            st.session_state[f"{pref}_a_att"] = parsed_lu.away.missing_star_attacker
            st.session_state[f"{pref}_a_mid"] = parsed_lu.away.missing_key_playmaker
            st.session_state[f"{pref}_a_def"] = parsed_lu.away.missing_core_defender_or_gk
            st.session_state[f"{pref}_a_rot"] = parsed_lu.away.rotation_level

        if matched_today_fx and matched_today_fx.leisu_intel:
            st.button(
                ":material/auto_awesome: 一键从本场雷速赛前情报自动识别伤停与轮换",
                on_click=_auto_fill_lineup_from_intel_cb,
                args=(matched_today_fx.leisu_intel, home_team, away_team, lu_pref),
                key=f"{lu_pref}_btn_auto",
            )

        lu_c1, lu_c2 = st.columns(2)
        with lu_c1:
            st.markdown(f"**主队『{home_team}』临场阵容修正**")
            h_miss_att = st.checkbox("头号射手 / 锋线核心缺阵 (-13.5% 进攻)", key=f"{lu_pref}_h_att")
            h_miss_mid = st.checkbox("中场组织核心缺阵 (-8% 进攻 / +4.6% 失球)", key=f"{lu_pref}_h_mid")
            h_miss_def = st.checkbox("主力门将 / 后防统帅缺阵 (+13.3% 对手进球)", key=f"{lu_pref}_h_def")
            h_rot_lvl = st.selectbox(
                "主队轮换幅度",
                options=list(ROTATION_LABELS.keys()),
                format_func=lambda k: ROTATION_LABELS[k],
                key=f"{lu_pref}_h_rot",
            )
            h_str_pct = st.slider("主队首发战力微调 (%)", min_value=70, max_value=108, value=100, step=2, key=f"{lu_pref}_h_pct")
        with lu_c2:
            st.markdown(f"**客队『{away_team}』临场阵容修正**")
            a_miss_att = st.checkbox("头号射手 / 锋线核心缺阵 (-13.5% 进攻)", key=f"{lu_pref}_a_att")
            a_miss_mid = st.checkbox("中场组织核心缺阵 (-8% 进攻 / +4.6% 失球)", key=f"{lu_pref}_a_mid")
            a_miss_def = st.checkbox("主力门将 / 后防统帅缺阵 (+13.3% 对手进球)", key=f"{lu_pref}_a_def")
            a_rot_lvl = st.selectbox(
                "客队轮换幅度",
                options=list(ROTATION_LABELS.keys()),
                format_func=lambda k: ROTATION_LABELS[k],
                key=f"{lu_pref}_a_rot",
            )
            a_str_pct = st.slider("客队首发战力微调 (%)", min_value=70, max_value=108, value=100, step=2, key=f"{lu_pref}_a_pct")

        tab2_lineup_inp = MatchLineupAdjustmentInput(
            home=TeamLineupImpact(
                missing_star_attacker=h_miss_att,
                missing_key_playmaker=h_miss_mid,
                missing_core_defender_or_gk=h_miss_def,
                rotation_level=h_rot_lvl,  # type: ignore[arg-type]
                custom_strength_pct=float(h_str_pct),
            ),
            away=TeamLineupImpact(
                missing_star_attacker=a_miss_att,
                missing_key_playmaker=a_miss_mid,
                missing_core_defender_or_gk=a_miss_def,
                rotation_level=a_rot_lvl,  # type: ignore[arg-type]
                custom_strength_pct=float(a_str_pct),
            ),
        )

    h_mv_override: float | None = None
    a_mv_override: float | None = None
    if league_code == "GLOBAL_INTL":
        with st.container(border=True):
            st.markdown("**26 人大名单德转身价先验锚（百万欧元 M€，可按本届最新征召名单实时微调）**")
            mv_c1, mv_c2 = st.columns(2)
            with mv_c1:
                h_mv_override = st.number_input(
                    f"{home_team} 26人总身价 (M€)",
                    min_value=2.0,
                    max_value=2500.0,
                    value=float(get_national_squad_value_meur(home_team)),
                    step=10.0,
                    key=f"mv_h_{home_team}",
                )
            with mv_c2:
                a_mv_override = st.number_input(
                    f"{away_team} 26人总身价 (M€)",
                    min_value=2.0,
                    max_value=2500.0,
                    value=float(get_national_squad_value_meur(away_team)),
                    step=10.0,
                    key=f"mv_a_{away_team}",
                )

    # ==================== 免手敲自动填盘双通道（方案 A + 方案 B，严格位于输入控件创建前） ====================
    with st.container(border=True):
        st.markdown("**免手敲自动填盘中心（支持平博官方 API 全自动拉取 / 雷速网页复制 1 秒智能解析 / 体彩自动带入）**")
        auto_c1, auto_c2 = st.columns([1.0, 1.45])
        with auto_c1:
            st.caption("**方案 A：官方接口直连平博 Pinnacle（全自动）**")
            if st.button(":material/cloud_sync: 一键拉取平博 Pinnacle 实时全盘口", type="primary", width="stretch"):
                if not odds_api_key:
                    st.warning("请先在左侧边栏展开『配置平博 Pinnacle 自动接口 (The Odds API)』填入免费 API Key（或直接使用右侧方案 B 粘贴秒填）！")
                else:
                    comp_hint = (
                        matched_today_fx.competition
                        if matched_today_fx
                        else (league_code if not sub_comp.startswith("全部") else league_code)
                    )
                    try:
                        with st.spinner(f"正在查询 The Odds API ({home_team} vs {away_team}) 平博盘口..."):
                            client = TheOddsAPIClient(ENGINE_ROOT / "data", api_key=odds_api_key)
                            api_bundle = client.fetch_match_pinnacle_odds(home_team, away_team, league_or_comp=comp_hint)
                        if api_bundle and api_bundle.has_any:
                            apply_odds_bundle_to_session(api_bundle)
                        else:
                            st.warning("当前官方接口暂未查到该场次（可能属于次级洲际资格赛或尚未开盘），可使用右侧方案 B 粘贴雷速文字一键填入。")
                    except Exception as exc:
                        st.error(f"拉取 The Odds API 失败：{exc}")
            if matched_today_fx and matched_today_fx.had_odds:
                if st.button(":material/refresh: 重置为今日中国体彩实时欧赔", width="stretch"):
                    apply_odds_bundle_to_session(autofill_from_upcoming_fixture(matched_today_fx))

        with auto_c2:
            st.caption("**方案 B：雷速三合一/亚盘/欧赔复制 1 秒填满 12 格（支持整页 `Ctrl+A` 复制自动找『平博』、自动转受让正负号与香港盘 `+1`）**")
            paste_raw = st.text_area(
                "粘贴雷速文字",
                height=72,
                label_visibility="collapsed",
                placeholder="示例：直接在雷速网页框选复制平博行（或 Ctrl+A 全选复制整页）粘贴到这里，如：平博 4.10 3.59 1.64 5.43 4.82 1.44 0.85 受半球/一球 0.95 0.76 受一球/球半 0.91 0.87 3/3.5 0.92",
            )
            if st.button(":material/auto_fix_high: 智能解析粘贴内容并自动填满下方全部盘口", width="stretch"):
                parsed_b = parse_pasted_odds_text(paste_raw)
                if parsed_b.has_any:
                    apply_odds_bundle_to_session(parsed_b)
                else:
                    st.warning("未在粘贴内容中识别出有效欧赔/亚盘/大小球数字，请确认复制了包含赔率数字的文本行。")

        if st.session_state.get("autofill_status_msg"):
            st.success(str(st.session_state["autofill_status_msg"]))

    with st.expander("核对或微调市场初盘与临场赔率（已由上方自动填入，也可随时手动微调）", expanded=True):
        ah_cn_names = {
            -2.5: "-2.50 (主让两球半)",
            -2.25: "-2.25 (主让两球/两球半)",
            -2.0: "-2.00 (主让两球)",
            -1.75: "-1.75 (主让球半/两球)",
            -1.5: "-1.50 (主让球半)",
            -1.25: "-1.25 (主让一球/球半)",
            -1.0: "-1.00 (主让一球)",
            -0.75: "-0.75 (主让半球/一球)",
            -0.5: "-0.50 (主让半球)",
            -0.25: "-0.25 (主让平手/半球)",
            0.0: "0.00 (平手盘)",
            0.25: "+0.25 (受平手/半球 · 客让0.25)",
            0.5: "+0.50 (受半球 · 客让0.5)",
            0.75: "+0.75 (受半球/一球 · 客让0.75)",
            1.0: "+1.00 (受一球 · 客让1.0)",
            1.25: "+1.25 (受一球/球半 · 客让1.25)",
            1.5: "+1.50 (受球半 · 客让1.5)",
            1.75: "+1.75 (受球半/两球 · 客让1.75)",
            2.0: "+2.00 (受两球 · 客让2.0)",
            2.25: "+2.25 (受两球/两球半 · 客让2.25)",
            2.5: "+2.50 (受两球半 · 客让2.5)",
        }
        odds_fmt = st.segmented_control(
            "手动输入时亚盘与大小球水位格式（通过上方『方案 A / 方案 B』自动填入时已自动换算为十进制含本）",
            options=["十进制含本 (如 1.87)", "雷速香港盘净水位 (如 0.87，自动+1)"],
            key="w_odds_fmt",
        ) or "十进制含本 (如 1.87)"
        is_hk_water = odds_fmt.startswith("雷速香港盘")

        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown("**1X2 胜平负赔率（初盘 -> 临场）**")
            enable_1x2 = st.checkbox("启用 1X2 价值比对", key="w_en_1x2")
            oh_open = st.number_input("初盘 主胜", min_value=1.01, step=0.02, format="%.2f", key="w_oh_open")
            od_open = st.number_input("初盘 平局", min_value=1.01, step=0.05, format="%.2f", key="w_od_open")
            oa_open = st.number_input("初盘 客胜", min_value=1.01, step=0.05, format="%.2f", key="w_oa_open")
            oh_live = st.number_input("临场 主胜", min_value=1.01, step=0.02, format="%.2f", key="w_oh_live")
            od_live = st.number_input("临场 平局", min_value=1.01, step=0.05, format="%.2f", key="w_od_live")
            oa_live = st.number_input("临场 客胜", min_value=1.01, step=0.05, format="%.2f", key="w_oa_live")

        with c2:
            st.markdown("**亚盘让球 AH（雷速写『受...』请选正数 `+`）**")
            enable_ah = st.checkbox("启用亚盘价值与跨档监控", key="w_en_ah")
            ah_lines_choices = list(ah_cn_names.keys())
            open_ah_ln = st.selectbox(
                "初盘 主队亚盘线",
                options=ah_lines_choices,
                format_func=lambda v: ah_cn_names[v],
                key="w_open_ah_ln",
            )
            live_ah_ln = st.selectbox(
                "临场 主队亚盘线",
                options=ah_lines_choices,
                format_func=lambda v: ah_cn_names[v],
                key="w_live_ah_ln",
            )
            if is_hk_water:
                ah_h_raw = st.number_input("临场 主队香港盘净水位 (如 0.76)", min_value=0.05, value=0.92, step=0.02, format="%.2f")
                ah_a_raw = st.number_input("临场 客队香港盘净水位 (如 0.91)", min_value=0.05, value=0.98, step=0.02, format="%.2f")
                ah_h_odds, ah_a_odds = 1.0 + ah_h_raw, 1.0 + ah_a_raw
            else:
                ah_h_odds = st.number_input("临场 主队亚盘赔率 (十进制含本)", min_value=1.01, step=0.02, format="%.2f", key="w_ah_h_odds")
                ah_a_odds = st.number_input("临场 客队亚盘赔率 (十进制含本)", min_value=1.01, step=0.02, format="%.2f", key="w_ah_a_odds")

        with c3:
            st.markdown("**大小球 Over/Under（支持 2.25 / 2.75 / 3.25 等）**")
            enable_ou = st.checkbox("启用大小球价值比对", key="w_en_ou")
            ou_lines_choices = [1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5, 3.75, 4.0]
            live_ou_ln = st.selectbox("临场 大小球盘口线", options=ou_lines_choices, key="w_live_ou_ln")
            if is_hk_water:
                ou_o_raw = st.number_input("临场 大球香港盘净水位 (Over)", min_value=0.05, value=0.93, step=0.02, format="%.2f")
                ou_u_raw = st.number_input("临场 小球香港盘净水位 (Under)", min_value=0.05, value=0.97, step=0.02, format="%.2f")
                ou_over_odds, ou_under_odds = 1.0 + ou_o_raw, 1.0 + ou_u_raw
            else:
                ou_over_odds = st.number_input("临场 大球赔率 (Over 含本)", min_value=1.01, step=0.02, format="%.2f", key="w_ou_o_odds")
                ou_under_odds = st.number_input("临场 小球赔率 (Under 含本)", min_value=1.01, step=0.02, format="%.2f", key="w_ou_u_odds")

        # 智能正负号防填反校验：欧赔客队明显热门而亚盘误选成主让负数（或反之）
        if enable_1x2 and enable_ah:
            if oa_live + 0.35 < oh_live and live_ah_ln < -0.01:
                st.error(
                    f"亚盘正负号核对提醒：你输入的欧赔显示客队『{away_team}』是强队低赔方（客胜 {oa_live:.2f} << 主胜 {oh_live:.2f}），"
                    f"雷速上的『受...』代表主队受让正数盘口！请将上方亚盘线从 `{live_ah_ln:+.2f}` 改为 **`+{abs(open_ah_ln):.2f} -> +{abs(live_ah_ln):.2f}`（受让）**。"
                )
            elif oh_live + 0.35 < oa_live and live_ah_ln > 0.01:
                st.error(
                    f"亚盘正负号核对提醒：你输入的欧赔显示主队『{home_team}』是强队低赔方（主胜 {oh_live:.2f} << 客胜 {oa_live:.2f}），"
                    f"主队让球应选负数盘口（如 **`-{abs(live_ah_ln):.2f}`**），请核对是否误选成了主受让正数！"
                )

    tab2_bf_snap = None
    with st.expander("必发交易所量价防雷与聪明钱扫描（可选：在 500.com『投注分析』页按 Ctrl+A 全选复制粘贴，自动识别真抢筹与大热诱盘）", expanded=False):
        st.caption(
            "不懂必发也没关系：打开 `live.500.com` 对应比赛的 **『投注分析』** 页，`Ctrl+A` 全选复制粘贴到下方即可。"
            "系统会自动过滤 <50万港币的小比赛噪音；对大比赛自动融合零水位真值，并在发现『散户大热但机构挂卖单派发』时自动踩刹车降仓！"
        )
        bf_paste_raw = st.text_area(
            "粘贴 500.com 投注分析整页文本",
            height=84,
            key=f"bf_paste_{league_code}_{home_team}_{away_team}",
            label_visibility="collapsed",
            placeholder="在 500.com『投注分析』页面直接按 Ctrl+A、Ctrl+C，然后粘贴到这里（包含热度分析表、总交易额、必发大额交易明细均可自动识别）...",
        )
        if bf_paste_raw.strip():
            tab2_bf_snap = parse_500_betfair_text(bf_paste_raw)
            if tab2_bf_snap is None:
                st.warning("未识别到完整的必发主/平/客三行成交数据，请确认在 500.com『投注分析』页复制了包含『热度分析』表格的内容。")

    # 自动同步今日实时大厅已抓取到的国内联赛排名标签（确保次级联赛杯赛球队在 Tab 2 与 Tab 1 定价完全一致）
    team_rank_lookup: dict[str, str] = {}
    for _fx in cached_today_upcoming():
        if _fx.home_rank:
            team_rank_lookup[_fx.home_team] = _fx.home_rank
        if _fx.away_rank:
            team_rank_lookup[_fx.away_team] = _fx.away_rank

    res = service.price_match(
        league=league_code,
        home_team=home_team,
        away_team=away_team,
        venue_mode=venue_sel,  # type: ignore[arg-type]
        knockout_stage=knockout_flag,
        home_squad_meur=h_mv_override,
        away_squad_meur=a_mv_override,
        kickoff_time=matched_today_fx.kickoff_time if matched_today_fx else None,
        home_rank_tag=team_rank_lookup.get(home_team),
        away_rank_tag=team_rank_lookup.get(away_team),
        hafu_odds=getattr(matched_today_fx, "hafu_odds", None) if matched_today_fx else None,
        ttg_odds=getattr(matched_today_fx, "ttg_odds", None) if matched_today_fx else None,
        open_1x2=(oh_open, od_open, oa_open) if enable_1x2 else None,
        live_1x2=(oh_live, od_live, oa_live) if enable_1x2 else None,
        open_ah_line=open_ah_ln if enable_ah else None,
        live_ah_line=live_ah_ln if enable_ah else None,
        live_ah_odds=(ah_h_odds, ah_a_odds) if enable_ah else None,
        live_ou_line=live_ou_ln if enable_ou else None,
        live_ou_odds=(ou_over_odds, ou_under_odds) if enable_ou else None,
        devig_method=devig_method,  # type: ignore[arg-type]
        kelly_fraction=kelly_frac,
        bankroll=bankroll,
        lineup_impact=tab2_lineup_inp,
        betfair_snapshot=tab2_bf_snap,
    )

    if res.betfair_report and res.betfair_report.is_active:
        bfr = res.betfair_report
        with st.container(border=True):
            if "PUBLIC_TRAP" in bfr.side_signals.values():
                st.warning(bfr.headline_verdict)
            elif "SMART_ACCUMULATION" in bfr.side_signals.values():
                st.success(bfr.headline_verdict)
            else:
                st.info(bfr.headline_verdict)
            if bfr.summary_rows:
                bm1, bm2, bm3 = st.columns(3)
                bm1.metric("必发总成交额 (港币)", f"HK$ {bfr.total_volume_hkd:,.0f}", f"资金池评级: {bfr.liquidity_tier}")
                ov_pct = f"{bfr.exchange_overround*100:.2f}%" if bfr.exchange_overround is not None else "-"
                bm2.metric("必发撮合水位 (越近0%越纯)", ov_pct, f"零水锚融合权重: {bfr.blend_weight*100:.0f}%")
                bm3.metric("大额异动笔数", f"{len(tab2_bf_snap.big_trades) if tab2_bf_snap else 0} 笔", f"大额总额 HK$ {(tab2_bf_snap.big_volume_hkd if tab2_bf_snap else 0):,.0f}")
                st.dataframe(pd.DataFrame(bfr.summary_rows), width="stretch", hide_index=True, key="tab2_bf_diag_df")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("校准期望进球 (λ_主 : λ_客)", f"{res.lambda_home:.2f} : {res.lambda_away:.2f}", f"总期望 {res.lambda_home + res.lambda_away:.2f} 球", border=True)
    k2.metric(
        "无水公平欧赔 (1 / X / 2)",
        f"{res.fair_odds_1x2[0]:.2f} / {res.fair_odds_1x2[1]:.2f} / {res.fair_odds_1x2[2]:.2f}",
        f"胜率 {res.final_probs_1x2[0]*100:.1f}% / {res.final_probs_1x2[1]*100:.1f}% / {res.final_probs_1x2[2]*100:.1f}%",
        border=True,
    )
    if res.best_opportunity and res.best_opportunity["预期收益率 EV"] > 0:
        bo = res.best_opportunity
        k3.metric(
            "最优正 EV 方向",
            f"{bo['方向']} @ {bo['当前市场赔率']:.2f}",
            f"EV {bo['预期收益率 EV']*100:+.2f}% | 建议 {bo['建议注额']:.0f}",
            border=True,
        )
    else:
        k3.metric("最优正 EV 方向", "暂无正期望买点", "建议空仓观望", border=True)
    k4.metric("盘口异动风控评级", res.anomaly_report.rating, f"有效 Elo 差 {res.context_features['elo_diff']:+.0f}", border=True)

    if res.anomaly_report.warnings:
        for w_msg in res.anomaly_report.warnings:
            st.warning(w_msg, title="盘口异动风控提示")

    # 动态绿茵攻防脉冲沙盘 + 10,000 次真·蒙特卡洛抽样推演器
    render_live_tactical_cockpit(
        res,
        competition=f"{league_code} · 单场深度推演舱",
        key="tab2_tactical_cockpit",
    )

    left_col, right_col = st.columns([1.15, 1.0])
    with left_col:
        with st.container(border=True):
            viz_t1, viz_t2 = st.tabs([":material/grid_on: 10x10 精确比分热力图", ":material/radar: 主客队六维战力雷达图"])
            with viz_t1:
                st.plotly_chart(
                    render_score_heatmap(res.score_matrix.matrix, res.home_team, res.away_team),
                    width="stretch",
                    key="tab2_score_heatmap",
                )
            with viz_t2:
                st.plotly_chart(
                    render_team_radar_chart(res, bundle["dc_model"]),
                    width="stretch",
                    key="tab2_team_radar",
                )
            st.markdown("**Top 5 最可能波胆及理论公平赔率**")
            score_df = pd.DataFrame(
                [
                    {
                        "排名": idx + 1,
                        "精确比分 (主-客)": s["score"],
                        "发生概率": f"{float(s['prob'])*100:.2f}%",
                        "无水公平赔率": f"{float(s['fair_odds']):.2f}",
                    }
                    for idx, s in enumerate(res.top5_scores)
                ]
            )
            st.dataframe(score_df, width="stretch", hide_index=True, alt="Top 5 波胆理论赔率表")

    with right_col:
        with st.container(border=True):
            st.markdown("**市场赔率去水对比、EV 与分数凯利仓位表**")
            if res.opportunities:
                opp_df = pd.DataFrame(res.opportunities)[
                    ["玩法", "方向", "模型概率", "模型公平赔率", "庄家去水概率", "当前市场赔率", "预期收益率 EV", "0.25x凯利比例", "建议注额"]
                ].copy()
                opp_df["模型概率"] = (opp_df["模型概率"] * 100).map("{:.2f}%".format)
                opp_df["庄家去水概率"] = (opp_df["庄家去水概率"] * 100).map("{:.2f}%".format)
                opp_df["预期收益率 EV"] = (opp_df["预期收益率 EV"] * 100).map("{:+.2f}%".format)
                opp_df["0.25x凯利比例"] = (opp_df["0.25x凯利比例"] * 100).map("{:.2f}%".format)
                st.dataframe(opp_df, width="stretch", hide_index=True, alt="市场与模型价值对比表")

                ko_dt_t2 = matched_today_fx.kickoff_time if matched_today_fx else datetime.now(BJT_TZ).replace(tzinfo=None, microsecond=0)
                comp_tag_t2 = matched_today_fx.competition if matched_today_fx else (sub_comp if not str(sub_comp).startswith("全部") else league_code)
                tab2_conf_picks = build_match_confident_picks(
                    res,
                    kickoff_time=ko_dt_t2,
                    league_pool=league_code,
                    competition=str(comp_tag_t2),
                    include_multi_categories=True,
                    bankroll=float(bankroll),
                )
                if tab2_conf_picks:
                    with st.container(border=True):
                        st.markdown(f"**✨ 本场通过动态 EV 门槛与三组去重的风控信号包（共 `{len(tab2_conf_picks)}` 项，单场总敞口 ≤3%）**")
                        conf_map = {
                            f"[{EXECUTION_TIER_LABELS.get(p.get('execution_tier', ''), p.get('execution_tier', ''))}] "
                            f"{get_market_cn_name(p['market'])} · {p['selection_label']} @ {p['taken_odds']:.2f} "
                            f"(EV {p['ev_at_placement']*100:+.1f}% | 建议 {p['stake']:.0f})": p
                            for p in tab2_conf_picks
                        }
                        picked_conf_keys = st.multiselect(
                            "可自由增删要一并记入账本的达标买点",
                            options=list(conf_map.keys()),
                            default=list(conf_map.keys()),
                            key=f"tab2_multi_conf_{league_code}_{home_team}_{away_team}",
                        )
                        if st.button(
                            f":material/auto_awesome: 一键将所选 {len(picked_conf_keys)} 项风控信号收入账本",
                            type="primary",
                            width="stretch",
                            disabled=(len(picked_conf_keys) == 0),
                            key="tab2_rec_multi_pack_btn",
                        ):
                            chosen_pack = [conf_map[k] for k in picked_conf_keys]
                            with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_t2m:
                                res_t2m = ldg_t2m.record_signals_with_risk_lock(
                                    chosen_pack, bankroll=float(bankroll)
                                )
                            _rec_err_m = get_last_sync_error(service.data_dir)
                            n_acc_t2 = len(res_t2m.accepted_picks)
                            if n_acc_t2 == 0:
                                st.info("所选买点所属相关性分组或本场 3% 敞口已在账本中锁定，未修改已有待开注单。")
                            elif resolve_cloud_sync_config(service.data_dir).is_enabled and _rec_err_m:
                                st.warning(f"已记入当前容器共 {n_acc_t2} 项，但云端 Gist 备份失败（{_rec_err_m}）！")
                            else:
                                st.success(f"已将本场 **{n_acc_t2}** 项达标信号锁存入『实盘账本与 CLV 审计』！")
                else:
                    st.caption("当前盘口下暂无达标买点（所有候选均未超过对应盘口抽水档位的动态 EV 门槛，建议空仓观望）。")

                rec_c1, rec_c2, rec_c3 = st.columns([1.5, 0.8, 1.0], vertical_alignment="bottom")
                opp_labels_map = {
                    f"{o['玩法']} · {o['方向']} @ {o['当前市场赔率']:.2f} (EV {o['预期收益率 EV']*100:+.1f}%)": o
                    for o in res.opportunities
                }
                with rec_c1:
                    chosen_opp_lbl = st.selectbox(
                        "或单独选择某一项盘口买点手动记入账本",
                        options=list(opp_labels_map.keys()),
                        key="tab2_ledger_opp_sel",
                    )
                sel_op_obj = opp_labels_map[chosen_opp_lbl]
                default_st = float(sel_op_obj["建议注额"]) if float(sel_op_obj["建议注额"]) >= 10.0 else 100.0
                with rec_c2:
                    custom_stake_t2 = st.number_input(
                        "拟下注额",
                        min_value=10.0,
                        max_value=1000000.0,
                        value=default_st,
                        step=50.0,
                        key=f"tab2_stk_{home_team}_{away_team}_{sel_op_obj['市场']}_{sel_op_obj['选项代码']}",
                    )
                with rec_c3:
                    if st.button(":material/bookmark_add: 单独锁存此项", width="stretch", key="tab2_rec_btn"):
                        ko_dt = ko_dt_t2
                        comp_tag = comp_tag_t2
                        with BetLedgerStore(service.db_path, cloud_sync=True) as ldg_t2:
                            ldg_t2.record_bet(
                                kickoff_time=ko_dt,
                                league_pool=league_code,
                                competition=str(comp_tag),
                                home_team=res.home_team,
                                away_team=res.away_team,
                                market=str(sel_op_obj["市场"]),
                                selection_code=str(sel_op_obj["选项代码"]),
                                selection_label=str(sel_op_obj["方向"]),
                                line=sel_op_obj["盘口线"],
                                model_prob=float(sel_op_obj["模型概率"]),
                                fair_odds=float(sel_op_obj["模型公平赔率"]),
                                taken_odds=float(sel_op_obj["当前市场赔率"]),
                                stake=float(custom_stake_t2),
                                raw_model_prob=float(sel_op_obj.get("原始模型概率", sel_op_obj["模型概率"])),
                                market_fair_prob=float(sel_op_obj["庄家去水概率"]) if sel_op_obj.get("庄家去水概率") is not None else None,
                                execution_tier=str(sel_op_obj.get("执行分层") or classify_execution_tier(str(sel_op_obj["市场"]))),
                                notes="单场看盘器手动锁存" + (" (含阵容修正)" if tab2_lineup_inp.is_active else ""),
                            )
                        _rec_err = get_last_sync_error(service.data_dir)
                        if resolve_cloud_sync_config(service.data_dir).is_enabled and _rec_err:
                            st.session_state["_cloud_sync_status"] = {"ok": False, "enabled": True, "error": _rec_err}
                            st.warning(
                                f"注单已记入当前临时容器，但云端 Gist 备份失败（{_rec_err}）！请先修复左侧 GitHub Token 或导出 CSV，否则容器休眠后会丢失。"
                            )
                        else:
                            st.success("已锁存入『实盘账本与 CLV 审计』页签！完场同步后将自动批改红黑与结算盈亏。")
            else:
                st.info("请勾选上方盘口开关以查看 EV 与凯利建议。")

            with st.expander("查看半全场 (HT/FT) 九宫格精算与上下半场节奏画像", expanded=True):
                htft2 = res.htft_analysis
                if htft2:
                    st.caption(
                        f"**节奏画像**：{res.home_team} `{htft2.home_tempo_tag}` ｜ {res.away_team} `{htft2.away_tempo_tag}`  \n"
                        f"**半场期望进球**：`{htft2.lambda_ht_home:.2f} : {htft2.lambda_ht_away:.2f}` ｜ "
                        f"**半场无水欧赔**：`{htft2.ht_fair_odds_1x2[0]:.2f} / {htft2.ht_fair_odds_1x2[1]:.2f} / {htft2.ht_fair_odds_1x2[2]:.2f}` ｜ "
                        f"**半场 0-0 率**：`{htft2.ht_0_0_prob*100:.1f}%`"
                    )
                    if htft2.best_value_pick:
                        bvp2 = htft2.best_value_pick
                        st.success(
                            f"半全场高价值买点：**{bvp2['半全场选项']}** @ 体彩 `{bvp2['体彩半全场赔率']}` "
                            f"（无水底价 `{bvp2['无水公平赔率']}`，EV `{bvp2['预期收益率 EV']*100:+.1f}%`）— {bvp2['剧本解读']}"
                        )
                    st.dataframe(pd.DataFrame(htft2.matrix_3x3_df_rows), width="stretch", hide_index=True, alt="半全场九宫格表", key="tab2_htft_3x3")
                    htft2_disp = pd.DataFrame(htft2.rows)[["半全场选项", "模型概率", "无水公平赔率", "体彩半全场赔率", "预期收益率 EV", "剧本解读"]].copy()
                    htft2_disp["模型概率"] = (htft2_disp["模型概率"] * 100).map("{:.1f}%".format)
                    htft2_disp["预期收益率 EV"] = htft2_disp["预期收益率 EV"].map(lambda v: f"{v*100:+.1f}%" if pd.notna(v) else "-")
                    st.dataframe(htft2_disp, width="stretch", hide_index=True, alt="半全场9项明细表", key="tab2_htft_9rows")
            with st.expander("查看全档位无水公平亚盘梯队表 (-1.5 ~ +1.0)"):
                st.dataframe(pd.DataFrame(res.ah_ladder), width="stretch", hide_index=True, alt="全档位亚盘梯队表", key="tab2_ah_ladder")
            with st.expander("查看全档位无水公平大小球梯队表 (1.75 ~ 3.50)"):
                st.dataframe(pd.DataFrame(res.ou_ladder), width="stretch", hide_index=True, alt="全档位大小球梯队表", key="tab2_ou_ladder")

    st.divider()
    with st.container(border=True):
        st.subheader("可选外挂情报解析器（不改模型数学概率，仅作突发伤停/轮换风控刹车）")
        intel_c1, intel_c2 = st.columns([2, 1])
        with intel_c1:
            intel_text = st.text_area(
                "粘贴赛前伤停、发布会轮换摘要或必发交易备注（无 API Key 时自动运行本地规则引擎）：",
                placeholder="例如：主队头号射手红牌停赛，三天后有欧冠淘汰赛次回合，主帅确认本轮大幅轮换...",
                height=90,
            )
        with intel_c2:
            api_base = st.text_input("OpenAI 兼容接口地址 (可选)", value="https://api.openai.com/v1")
            api_model = st.text_input("模型名称 (可选)", value="gpt-4o-mini")
            api_key_in = st.text_input("API Key (留空则纯本地规则解析)", type="password")

        if st.button("解析赛前情报并复核仓位安全系数"):
            parser = ExternalIntelParser(api_key=api_key_in, base_url=api_base, model=api_model)
            best_dir = res.best_opportunity["方向"] if res.best_opportunity else "观望"
            intel_res = parser.parse(intel_text, res.home_team, res.away_team, best_dir)
            st.markdown(
                f"- **解析引擎模式**：`{intel_res.mode}` | **情报风险等级**：**`{intel_res.risk_level}`** "
                f"| **凯利安全刹车系数**：`{intel_res.kelly_brake_factor:.2f}x`\n"
                f"- **提取标签**：{', '.join(intel_res.tags) if intel_res.tags else '无异常标签'}\n"
                f"- **风控结论**：{intel_res.summary_cn}"
            )

# ==================== Tab 3: 万次数据剧本聚类 & 滚球(In-Play)实时推演 ====================
with tab_inplay:
    st.subheader("10,000 次非齐次马尔可夫『数据剧本聚类』与滚球 (In-Play) 实时精算台")
    st.caption(
        "用历史数据推演未来剧本的正确打开方式：拒绝单次随机动画忽悠，基于两队真实半全场进球习性与 10,000 次 6 时段状态转移模拟，"
        "提炼本场最高频『数据剧本簇』与『历史同模镜像战』，并在开球后实时计算剩余分钟滚球无水底价与高 EV 狙击点。"
    )

    ip_teams = bundle["teams"]
    if st.session_state.get("ip_home_sel") not in ip_teams:
        st.session_state["ip_home_sel"] = home_team if home_team in ip_teams else ip_teams[0]
    ip_c1, ip_c2 = st.columns(2)
    with ip_c1:
        ip_home = st.selectbox("推演主队", options=ip_teams, key="ip_home_sel")
    with ip_c2:
        ip_away_opts = [t for t in ip_teams if t != ip_home] or ip_teams
        if st.session_state.get("ip_away_sel") not in ip_away_opts:
            st.session_state["ip_away_sel"] = away_team if away_team in ip_away_opts else ip_away_opts[0]
        ip_away = st.selectbox("推演客队", options=ip_away_opts, key="ip_away_sel")

    ip_fx_match = _pick_preferred_fixture(cached_today_upcoming(), ip_home, ip_away)
    ip_pre = service.price_match(
        league=league_code,
        home_team=ip_home,
        away_team=ip_away,
        home_rank_tag=ip_fx_match.home_rank if ip_fx_match else None,
        away_rank_tag=ip_fx_match.away_rank if ip_fx_match else None,
        kickoff_time=ip_fx_match.kickoff_time if ip_fx_match else None,
    )
    ht_profs_map = bundle.get("ht_profiles") or {}
    h_prof_ip = ht_profs_map.get(ip_home)
    a_prof_ip = ht_profs_map.get(ip_away)

    hist_cutoff_matches = bundle.get("all_matches") or []
    if ip_fx_match:
        cut_dt = ip_fx_match.kickoff_time - pd.Timedelta(hours=2.2)
        hist_cutoff_matches = [m for m in hist_cutoff_matches if m.kickoff_time <= cut_dt]

    scen_rep = simulate_and_cluster_scripts(
        home_team=ip_home,
        away_team=ip_away,
        lambda_home=ip_pre.lambda_home,
        lambda_away=ip_pre.lambda_away,
        home_profile=h_prof_ip,
        away_profile=a_prof_ip,
        historical_matches=hist_cutoff_matches,
    )

    # ---------- 焦点大屏：雷速动画直播同款 90 分钟多剧本实时推演演播厅 ----------
    render_leisu_broadcast_theater(
        scen_rep=scen_rep,
        lambda_home=ip_pre.lambda_home,
        lambda_away=ip_pre.lambda_away,
        home_tempo=h_prof_ip.tempo_tag if h_prof_ip else "节奏均衡",
        away_tempo=a_prof_ip.tempo_tag if a_prof_ip else "节奏均衡",
        key=f"tab3_leisu_bcast_{ip_home}_{ip_away}",
    )

    # ---------- 中区折叠/并列：6 时段波峰图 + 盘中条件触发器 + 历史同模镜像 ----------
    sc_left, sc_right = st.columns([1.05, 1.25])
    with sc_left:
        with st.container(border=True):
            fig_p = go.Figure()
            fig_p.add_trace(
                go.Bar(
                    x=scen_rep.period_labels,
                    y=scen_rep.home_period_lambdas,
                    name=f"{ip_home} 时段期望进球",
                    marker_color="#10b981",
                )
            )
            fig_p.add_trace(
                go.Bar(
                    x=scen_rep.period_labels,
                    y=scen_rep.away_period_lambdas,
                    name=f"{ip_away} 时段期望进球",
                    marker_color="#f43f5e",
                )
            )
            fig_p.add_trace(
                go.Scatter(
                    x=scen_rep.period_labels,
                    y=scen_rep.period_any_goal_probs,
                    name="该15分钟破门概率(%)",
                    yaxis="y2",
                    mode="lines+markers+text",
                    text=[f"{v:.0f}%" for v in scen_rep.period_any_goal_probs],
                    textposition="top center",
                    line={"color": "#38bdf8", "width": 2.5},
                )
            )
            fig_p.update_layout(
                title={"text": "90 分钟六时段攻防节奏与破门波峰推演", "font": {"size": 14, "color": "#e2e8f0"}},
                barmode="group",
                yaxis={"title": "期望进球 (λ)", "tickfont": {"color": "#cbd5e1"}},
                yaxis2={"title": "破门率 (%)", "overlaying": "y", "side": "right", "range": [0, 75], "showgrid": False, "tickfont": {"color": "#38bdf8"}},
                legend={"orientation": "h", "y": -0.22, "x": 0.5, "xanchor": "center", "font": {"color": "#cbd5e1"}},
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                height=345,
                margin={"l": 35, "r": 35, "t": 42, "b": 55},
            )
            st.plotly_chart(fig_p, width="stretch", key="tab3_period_wave")

            if scen_rep.historical_twins_summary:
                tw_s = scen_rep.historical_twins_summary
                st.caption(
                    f"**历史同模基因镜像战（底库最相似 {tw_s['sample_size']} 场真实赛果统计）**：  \n"
                    f"半场 `0:0` 率 `{tw_s['ht_00_rate']}%` ｜ 半场战平率 `{tw_s['ht_draw_rate']}%` ｜ "
                    f"**半场 `0:0` 后下半场破蛋率 `{tw_s['2h_break_after_ht00_rate']}%`** ｜ "
                    f"全场大 2.5 球率 `{tw_s['over25_rate']}%` ｜ 半全场大逆转率 `{tw_s['reversal_rate']}%`"
                )
                with st.expander("查看底库最相似的 8 场历史镜像比赛真实半全场比分"):
                    st.dataframe(pd.DataFrame(scen_rep.historical_twins_rows), width="stretch", hide_index=True, alt="历史镜像比赛表", key="tab3_twins_df")

    with sc_right:
        with st.container(border=True):
            st.markdown(f"**{ip_home} vs {ip_away} — 10,000 次推演自动聚类的五大『数据剧本簇』**")
            for sc in scen_rep.scripts[:3]:
                st.markdown(
                    f"**Top {sc.rank} · {sc.title}** — 占比 **`{sc.probability*100:.1f}%`** *(等效公平赔率 `{sc.fair_odds:.2f}` | 典型半场 `{sc.typical_ht}` → 全场 `{sc.typical_ft}`)*  \n"
                    f"- **数据推演逻辑**：{sc.narrative}  \n"
                    f"- **赛前布局**：{sc.prematch_action} ｜ **滚球狙击点**：{sc.inplay_trigger}"
                )
            with st.expander("查看全部 5 类数据剧本完整概率表 & 四大盘中条件分支触发器", expanded=True):
                st.dataframe(pd.DataFrame(scen_rep.conditional_triggers), width="stretch", hide_index=True, alt="盘中条件概率触发器表", key="tab3_cond_triggers")

    # ---------- 下半区：开球后滚球 (In-Play) 实时剩余时间重定价器 ----------
    st.subheader(":material/timer: 滚球 (In-Play) 实时剩余时间精算与错价狙击器")
    with st.container(border=True):
        live_k1, live_k2, live_k3, live_k4, live_k5, live_k6 = st.columns([1.5, 0.75, 0.75, 0.7, 0.7, 1.2])
        with live_k1:
            ip_minute = st.slider("当前比赛分钟 (Minute)", min_value=1, max_value=89, value=45, step=1)
        with live_k2:
            ip_hg = st.number_input(f"{ip_home} 当前进球", min_value=0, max_value=9, value=0, step=1)
        with live_k3:
            ip_ag = st.number_input(f"{ip_away} 当前进球", min_value=0, max_value=9, value=0, step=1)
        with live_k4:
            ip_rh = st.number_input("主队红牌", min_value=0, max_value=2, value=0, step=1)
        with live_k5:
            ip_ra = st.number_input("客队红牌", min_value=0, max_value=2, value=0, step=1)
        with live_k6:
            mom_map = {
                -0.20: f"{ip_away} 狂攻压制",
                -0.10: f"{ip_away} 场面略优",
                0.0: "场面均势正常",
                0.10: f"{ip_home} 场面略优",
                0.20: f"{ip_home} 狂攻压制",
            }
            ip_mom = st.selectbox("直播场面观察微调", options=list(mom_map.keys()), index=2, format_func=lambda k: mom_map[k])

        with st.expander("输入外围实时滚球盘口算 +EV（可选：不填也可直接看下方全档位无水滚球底价表）", expanded=False):
            ic1, ic2, ic3 = st.columns(3)
            with ic1:
                en_ip_1x2 = st.checkbox("比对滚球全场独赢 (1X2)", value=False)
                ip_o1 = st.number_input("滚球主胜赔率", min_value=1.02, value=2.40, step=0.05, format="%.2f")
                ip_ox = st.number_input("滚球平局赔率", min_value=1.02, value=2.60, step=0.05, format="%.2f")
                ip_o2 = st.number_input("滚球客胜赔率", min_value=1.02, value=3.20, step=0.05, format="%.2f")
            with ic2:
                en_ip_ah = st.checkbox("比对滚球亚盘 (按皇冠/平博 0:0 起算)", value=False)
                ip_ah_ln = st.selectbox("滚球主队让球线 (0:0起算)", options=[-1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0], index=3)
                ip_ah_h = st.number_input("滚球主队含本水位", min_value=1.02, value=1.95, step=0.02, format="%.2f")
                ip_ah_a = st.number_input("滚球客队含本水位", min_value=1.02, value=1.93, step=0.02, format="%.2f")
            with ic3:
                en_ip_ou = st.checkbox("比对滚球全场大小球 (含已进球)", value=True)
                cur_sum_g = int(ip_hg) + int(ip_ag)
                dyn_ou_opts = [cur_sum_g + d for d in (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5)]
                ip_ou_ln = st.selectbox("滚球大小球盘口线", options=dyn_ou_opts, index=2)
                ip_ou_o = st.number_input("滚球大球含本赔率 (Over)", min_value=1.02, value=1.95, step=0.02, format="%.2f")
                ip_ou_u = st.number_input("滚球小球含本赔率 (Under)", min_value=1.02, value=1.91, step=0.02, format="%.2f")

        ip_res = price_inplay_state(
            lambda_home_pre=ip_pre.lambda_home,
            lambda_away_pre=ip_pre.lambda_away,
            minute=ip_minute,
            cur_home_goals=int(ip_hg),
            cur_away_goals=int(ip_ag),
            red_home=int(ip_rh),
            red_away=int(ip_ra),
            momentum_bias=float(ip_mom),
            home_ht_share=h_prof_ip.ht_scored_share if h_prof_ip else 0.44,
            away_ht_share=a_prof_ip.ht_scored_share if a_prof_ip else 0.44,
            rho_pre=bundle["dc_model"].rho_,
            inplay_1x2_odds=(ip_o1, ip_ox, ip_o2) if en_ip_1x2 else None,
            inplay_ah_rem_line=ip_ah_ln if en_ip_ah else None,
            inplay_ah_rem_odds=(ip_ah_h, ip_ah_a) if en_ip_ah else None,
            inplay_ou_line=ip_ou_ln if en_ip_ou else None,
            inplay_ou_odds=(ip_ou_o, ip_ou_u) if en_ip_ou else None,
            devig_method=devig_method,  # type: ignore[arg-type]
            kelly_fraction=kelly_frac,
            bankroll=bankroll,
        )

        m1, m2, m3, m4 = st.columns(4)
        m1.metric(
            f"剩余 {90 - ip_minute}' 期望再进球",
            f"{ip_res.rem_lambda_home:.2f} : {ip_res.rem_lambda_away:.2f}",
            f"预计还能进 {ip_res.rem_lambda_home + ip_res.rem_lambda_away:.2f} 球",
            border=True,
        )
        m2.metric(
            "滚球全场无水欧赔 (含当前比分)",
            f"{ip_res.final_fair_odds_1x2[0]:.2f} / {ip_res.final_fair_odds_1x2[1]:.2f} / {ip_res.final_fair_odds_1x2[2]:.2f}",
            f"胜率 {ip_res.final_probs_1x2[0]*100:.1f}% / {ip_res.final_probs_1x2[1]*100:.1f}% / {ip_res.final_probs_1x2[2]*100:.1f}%",
            border=True,
        )
        m3.metric(
            "下一球归属 vs 维持比分死水率",
            f"主 {ip_res.next_goal_probs['home']*100:.0f}% | 客 {ip_res.next_goal_probs['away']*100:.0f}%",
            f"全场不再进球率 {ip_res.next_goal_probs['none']*100:.1f}% | 75'后绝杀率 {ip_res.late_goal_after_75_prob*100:.1f}%",
            border=True,
        )
        if ip_res.best_opportunity and ip_res.best_opportunity["预期收益率 EV"] > 0:
            bo_ip = ip_res.best_opportunity
            m4.metric(
                "滚球最佳 +EV 狙击点",
                f"{bo_ip['方向']} @ {bo_ip['当前滚球赔率']}",
                f"EV {bo_ip['预期收益率 EV']*100:+.1f}% | 建议 {bo_ip['建议注额']:.0f}",
                border=True,
            )
        else:
            m4.metric("滚球最佳 +EV 狙击点", "参照下方无水底价表", "高于公平赔率即可切入", border=True)

        if ip_res.opportunities:
            ip_opp_df = pd.DataFrame(ip_res.opportunities).copy()
            ip_opp_df["预期收益率 EV"] = (ip_opp_df["预期收益率 EV"] * 100).map("{:+.1f}%".format)
            st.dataframe(ip_opp_df, width="stretch", hide_index=True, alt="滚球实盘价值对比表", key="tab3_ip_opps")

        ip_l1, ip_l2, ip_l3 = st.columns([1.15, 1.15, 0.85])
        with ip_l1:
            st.markdown("**滚球大小球无水底价梯队（按全场最终总球数结算）**")
            st.dataframe(pd.DataFrame(ip_res.inplay_ou_ladder), width="stretch", hide_index=True, alt="滚球大小球公平赔率表", key="tab3_ip_ou")
        with ip_l2:
            st.markdown("**滚球亚盘无水底价梯队（按皇冠/平博标准：此刻 0:0 起算剩余时间净胜球）**")
            st.dataframe(pd.DataFrame(ip_res.inplay_ah_ladder), width="stretch", hide_index=True, alt="滚球亚盘公平赔率表", key="tab3_ip_ah")
        with ip_l3:
            st.markdown("**当前比分起最终波胆 Top 5**")
            st.dataframe(pd.DataFrame(ip_res.top5_final_scores), width="stretch", hide_index=True, alt="滚球最终比分表", key="tab3_ip_scores")

# ==================== Tab 4: 实盘账本与收盘线 CLV 审计台 ====================
with tab_ledger:
    st.subheader("实盘/关注单自动账本 · 次日红黑自动批改与收盘线价值 (CLV) 审计台")
    st.caption(
        "机构衡量模型真伪的黄金标准是长期 **去水公平 CLV% (`下单赔率 × Shin去水收盘公平概率 - 1`)**："
        "支持一键自动扫描完场库结算 `1X2 / 亚盘0.25拆单半赢半输 / 大小球 / 让球 / 半全场`，严格隔离去水与单边未去水样本，并拆分平注/动态注码双 ROI。"
    )

    act_c1, act_c2, act_c3 = st.columns([1.3, 1.1, 1.0])
    tab4_sync_msg: tuple[str, str] | None = None
    with act_c1:
        if st.button(":material/fact_check: 立即拉取完场比分自动批改红黑 & 刷新平博收盘 CLV", type="primary", width="stretch"):
            with st.spinner("正在直连体彩 + 海外公共赛果接口 (OpenLigaDB / ESPN) 核对账本注单..."):
                sync_res = service.sync_recent_finished_and_settle(days_back=7, odds_api_key=odds_api_key)
                if sync_res.get("fetched_fresh", 0) > 0:
                    cached_today_upcoming.clear()
            if sync_res["fetched_fresh"] == 0:
                tab4_sync_msg = (
                    "warning",
                    f"已扫描本地完场库（检查待赛单 {sync_res['checked']} 笔 → 新批改 **{sync_res['settled']}** 笔 ｜ 刷新 CLV **{sync_res['clv_updated']}** 笔）。"
                    "当前节点暂未从体彩或海外公共源匹配到新的已完场赛果（常见于比赛尚在进行或小众杯赛），可在下方「手动录比分结算」输入比分一键批改！",
                )
            else:
                src_note = (
                    f"（含海外接口兜底 {sync_res['overseas_fetched']} 场）"
                    if sync_res.get("overseas_fetched", 0) > 0
                    else ""
                )
                tab4_sync_msg = (
                    "success",
                    f"已同步完场 {sync_res['fetched_fresh']} 场{src_note} → 检查待赛单 {sync_res['checked']} 笔 → "
                    f"新批改完场 **{sync_res['settled']}** 笔 ｜ 刷新临场收盘 CLV **{sync_res['clv_updated']}** 笔！",
                )
    if tab4_sync_msg:
        if tab4_sync_msg[0] == "warning":
            st.warning(tab4_sync_msg[1])
        else:
            st.success(tab4_sync_msg[1])

    _cs_tab4_cfg = resolve_cloud_sync_config(ENGINE_ROOT / "data")
    _cs_tab4_last = st.session_state.get("_cloud_sync_status") or {}
    _cs_tab4_err = str(_cs_tab4_last.get("error") or get_last_sync_error(ENGINE_ROOT / "data") or "").strip()
    if _cs_tab4_cfg.is_enabled and not _cs_tab4_err:
        st.caption(
            "☁️ 云端永久同步已开启（GitHub 私有 Gist）：新增注单、红黑结算与平博 API Key 均自动双向备份，容器休眠或更新代码不丢失！"
        )
    elif _cs_tab4_err:
        st.warning(
            f"⚠️ 云端 Gist 备份当前未生效（{_cs_tab4_err}）！在左侧边栏修复 GitHub Token 前，容器休眠或重新部署会重置临时账本，请先修复 Token 或导出 CSV 备份。"
        )
    else:
        st.caption(
            "云端提示：Streamlit Cloud 每次更新代码或休眠重启后会重置临时容器磁盘。建议在左侧展开『云端永久同步设置』或写入 Streamlit Secrets 开启永久同步，也可导出 CSV 备份。"
        )

    with BetLedgerStore(service.db_path, cloud_sync=True) as ledger_ui:
        # 打开账本页时先做一次零网络的毫秒级本地完场库+同场兄弟单自动扫描批改及历史去水 CLV 幂等回填
        ledger_ui.auto_settle_pending_bets()
        ledger_ui.backfill_historical_fair_clv()
        ldg_df_all = ledger_ui.list_dataframe()

        with act_c2:
            if not ldg_df_all.empty:
                st.download_button(
                    ":material/download: 导出完整实盘审计账本 CSV",
                    data=ldg_df_all.to_csv(index=False).encode("utf-8-sig"),
                    file_name="fair_odds_bet_ledger.csv",
                    mime="text/csv",
                    width="stretch",
                )
        with act_c3:
            st.caption("提示：点击左侧边栏红色『实时同步刚完场比分』按钮时，也会全自动触发账本批改！")

        # 双轨分层视图切换器（全部 / 仅实盘核心 LIVE_CORE / 仅纸面实验室 SHADOW_LAB）
        if ldg_df_all.empty:
            n_all_t = n_core_t = n_lab_t = 0
        else:
            prepared_all = ledger_ui._prepare_and_filter_df(ldg_df_all, execution_tier=None)
            n_all_t = len(prepared_all)
            n_core_t = int((prepared_all["_norm_tier"] == TIER_LIVE_CORE).sum())
            n_lab_t = int((prepared_all["_norm_tier"] == TIER_SHADOW_LAB).sum())

        tier_labels_map = {
            "ALL": f"📊 全部总览 ({n_all_t})",
            TIER_LIVE_CORE: f"🛡️ 仅实盘核心 LIVE_CORE · 亚盘/欧赔 ({n_core_t})",
            TIER_SHADOW_LAB: f"🧪 仅纸面实验室 SHADOW_LAB · 进球/让球/高赔 ({n_lab_t})",
        }
        chosen_tier_view = (
            st.segmented_control(
                "选择账本评估轨道（隔离实验室高方差玩法，保护核心实盘净值曲线）",
                options=["ALL", TIER_LIVE_CORE, TIER_SHADOW_LAB],
                default="ALL",
                format_func=lambda k: tier_labels_map.get(k, k),
                key="tab_ledger_tier_switcher",
            )
            or "ALL"
        )
        active_tier_arg = None if chosen_tier_view == "ALL" else chosen_tier_view

        ldg_summary = ledger_ui.get_summary(execution_tier=active_tier_arg)
        ldg_df = ledger_ui._prepare_and_filter_df(ldg_df_all, execution_tier=active_tier_arg) if not ldg_df_all.empty else ldg_df_all

        s1, s2, s3, s4, s5, s6 = st.columns([1.12, 1.28, 0.96, 1.05, 1.05, 1.18])
        void_tail = f" | 作废 {ldg_summary.void_bets}" if ldg_summary.void_bets > 0 else ""
        s1.metric(
            "总注单 / 独立覆盖场次",
            f"{ldg_summary.total_bets}单 · {ldg_summary.unique_matches_total}场",
            f"已结 {ldg_summary.settled_bets}({ldg_summary.unique_matches_settled}场) | 待开 {ldg_summary.pending_bets}{void_tail}",
            border=True,
        )
        s2.metric(
            "实盘净命中率 (拆半等效)",
            f"{ldg_summary.hit_rate_pct:.1f}%",
            format_five_state_counts(
                ldg_summary.full_win_count,
                ldg_summary.half_win_count,
                ldg_summary.push_count,
                ldg_summary.half_loss_count,
                ldg_summary.full_loss_count,
                compact=False,
            ),
            border=True,
        )
        s3.metric(
            "累计已结净盈亏 (PnL)",
            f"{ldg_summary.net_pnl:+.1f}",
            f"已结总流水 {ldg_summary.settled_staked:.0f}",
            border=True,
        )
        s4.metric(
            "等额平注 ROI (1单位)",
            f"{ldg_summary.flat_roi_pct:+.2f}%",
            f"平注净赢 {ldg_summary.flat_net_units:+.2f}u | 预期EV {ldg_summary.avg_ev_pct:+.1f}%",
            border=True,
        )
        stake_alpha = ldg_summary.dynamic_roi_pct - ldg_summary.flat_roi_pct
        s5.metric(
            "当前动态注码 ROI",
            f"{ldg_summary.dynamic_roi_pct:+.2f}%",
            f"注码分布增益 {stake_alpha:+.2f}%",
            border=True,
        )
        if ldg_summary.clv_tracked_count > 0:
            clv_main_val = f"{ldg_summary.avg_clv_pct:+.2f}%"
            raw_note = f" · 另{ldg_summary.raw_clv_only_count}单未去水" if ldg_summary.raw_clv_only_count > 0 else ""
            clv_sub_val = f"正CLV {ldg_summary.positive_clv_rate_pct:.0f}% (已去水 {ldg_summary.clv_tracked_count} 单){raw_note}"
        else:
            clv_main_val = "—"
            clv_sub_val = (
                f"已去水 0 单 (另 {ldg_summary.raw_clv_only_count} 单未去水)"
                if ldg_summary.raw_clv_only_count > 0
                else "已去水 0 单"
            )
        s6.metric(
            "平均跑赢收盘线 (去水CLV%)",
            clv_main_val,
            clv_sub_val,
            border=True,
        )

        cat_stats = ledger_ui.get_category_accuracy_stats(execution_tier=active_tier_arg)
        render_category_accuracy_wall(cat_stats, execution_tier=active_tier_arg)

        if ldg_df.empty:
            if ldg_df_all.empty:
                st.info(
                    "当前实盘账本暂无记录。你可以在『Tab 1 今日实时大厅』点击 **一键记入全维度风控包**，或在『Tab 2 单场看盘器』收入本场达标风控信号！"
                )
            else:
                st.info(f"当前所选轨道『{tier_labels_map.get(chosen_tier_view, chosen_tier_view)}』下暂无注单记录，可切换上方轨道查看。")
        else:
            settled_chrono = ldg_df[ldg_df["status"].map(normalize_bet_status).isin(SETTLED_STATUSES)].sort_values(
                by=["kickoff_time", "bet_id"], ascending=[True, True]
            )
            if not settled_chrono.empty:
                eq_c1, eq_c2 = st.columns([1.25, 1.1])
                with eq_c1:
                    with st.container(border=True):
                        cum_pnl = settled_chrono["pnl"].fillna(0.0).cumsum()
                        x_labels = [
                            f"#{idx + 1} {r['home_team']}v{r['away_team']}"
                            for idx, (_, r) in enumerate(settled_chrono.iterrows())
                        ]
                        fig_eq = go.Figure()
                        fig_eq.add_trace(
                            go.Scatter(
                                x=x_labels,
                                y=cum_pnl,
                                mode="lines+markers",
                                name="累计净盈亏 (PnL)",
                                line={"color": "#10b981", "width": 3.0},
                                marker={"size": 7, "color": "#34d399"},
                                fill="tozeroy",
                                fillcolor="rgba(16, 185, 129, 0.14)",
                            )
                        )
                        fig_eq.add_hline(y=0.0, line_dash="dash", line_color="#64748b")
                        fig_eq.update_layout(
                            title={"text": "已结算注单累计净盈亏资金曲线 (Equity Curve)", "font": {"size": 14, "color": "#e2e8f0"}},
                            yaxis={"title": "累计净盈亏", "tickfont": {"color": "#cbd5e1"}, "gridcolor": "rgba(148,163,184,0.12)"},
                            xaxis={"tickfont": {"color": "#94a3b8"}},
                            paper_bgcolor="rgba(0,0,0,0)",
                            plot_bgcolor="rgba(0,0,0,0)",
                            height=315,
                            margin={"l": 35, "r": 20, "t": 42, "b": 35},
                        )
                        st.plotly_chart(fig_eq, width="stretch", key="tab_ledger_equity_curve")

                with eq_c2:
                    with st.container(border=True):
                        settled_cats = [c for c in cat_stats if c["hit_rate_pct"] is not None]
                        if settled_cats:
                            fig_acc = go.Figure()
                            c_names = [f"{c['icon']} {c['name']}" for c in settled_cats]
                            fig_acc.add_trace(
                                go.Bar(
                                    name="实测准确率%",
                                    x=c_names,
                                    y=[c["hit_rate_pct"] for c in settled_cats],
                                    marker_color="#10b981",
                                    text=[f"{c['hit_rate_pct']:.1f}%" for c in settled_cats],
                                    textposition="outside",
                                )
                            )
                            fig_acc.add_trace(
                                go.Bar(
                                    name="模型理论预期%",
                                    x=c_names,
                                    y=[c["expected_pct"] for c in settled_cats],
                                    marker_color="#38bdf8",
                                    opacity=0.68,
                                    text=[f"{c['expected_pct']:.1f}%" for c in settled_cats],
                                    textposition="outside",
                                )
                            )
                            fig_acc.update_layout(
                                barmode="group",
                                title={"text": "各玩法实测准确率 vs 模型理论预期率对比", "font": {"size": 14, "color": "#e2e8f0"}},
                                yaxis={"title": "百分比 (%)", "range": [0, 115], "tickfont": {"color": "#cbd5e1"}, "gridcolor": "rgba(148,163,184,0.12)"},
                                xaxis={"tickfont": {"color": "#e2e8f0"}},
                                legend={"orientation": "h", "y": 1.12, "x": 1.0, "xanchor": "right", "font": {"color": "#cbd5e1"}},
                                paper_bgcolor="rgba(0,0,0,0)",
                                plot_bgcolor="rgba(0,0,0,0)",
                                height=315,
                                margin={"l": 35, "r": 16, "t": 46, "b": 35},
                            )
                            st.plotly_chart(fig_acc, width="stretch", key="tab_ledger_cat_bar")

            # 玩法类别胶囊快速筛选栏
            filter_opts = ["ALL"] + [c["market"] for c in cat_stats]
            filter_labels = {"ALL": f"📋 全部玩法 ({len(ldg_df)})"}
            for c in cat_stats:
                filter_labels[c["market"]] = f"{c['icon']} {c['name']} ({c['total']})"
            chosen_mkt_filter = (
                st.segmented_control(
                    "按玩法筛选账本明细",
                    options=filter_opts,
                    default="ALL",
                    format_func=lambda k: filter_labels.get(k, k),
                    key="tab_ledger_mkt_filter",
                )
                or "ALL"
            )
            filtered_ldg_df = ldg_df if chosen_mkt_filter == "ALL" else ldg_df[ldg_df["market"].str.lower() == chosen_mkt_filter]

            status_badge = {
                "PENDING": "⏳ 待开奖",
                "WIN": "✅ 全赢",
                "HALF_WIN": "🟢 赢半",
                "PUSH": "⚪ 走水",
                "HALF_LOSS": "🟠 输半",
                "LOSS": "❌ 全输",
                "VOID": "➖ 作废",
            }
            def _format_detail_clv_cell(r: pd.Series) -> str:
                if pd.notna(r.get("closing_fair_prob")):
                    v_fair = (float(r["taken_odds"]) * float(r["closing_fair_prob"]) - 1.0) * 100.0
                    return f"{v_fair:+.2f}%"
                if pd.notna(r.get("closing_odds")) and float(r["closing_odds"]) > 1.0:
                    raw_v = (
                        float(r["clv_pct"])
                        if pd.notna(r.get("clv_pct"))
                        else (float(r["taken_odds"]) / float(r["closing_odds"]) - 1.0) * 100.0
                    )
                    return f"{raw_v:+.2f}% (未去水参考)"
                return "-"

            disp_ldg = pd.DataFrame(
                {
                    "单号": filtered_ldg_df["bet_id"],
                    "分层轨道": filtered_ldg_df.apply(
                        lambda r: EXECUTION_TIER_LABELS.get(
                            str(r.get("execution_tier") or classify_execution_tier(str(r.get("market") or ""))).upper(),
                            "🧪 纸面实验室",
                        ),
                        axis=1,
                    ),
                    "状态": filtered_ldg_df["status"].map(lambda s: status_badge.get(normalize_bet_status(s), str(s))),
                    "开球时间": filtered_ldg_df["kickoff_time"].str.slice(5, 16).str.replace("T", " "),
                    "赛事": filtered_ldg_df["competition"],
                    "对阵": filtered_ldg_df["home_team"] + " vs " + filtered_ldg_df["away_team"],
                    "完场(半场)": filtered_ldg_df.apply(
                        lambda r: f"{r['final_score']} ({r['ht_score']})"
                        if pd.notna(r["final_score"]) and pd.notna(r["ht_score"])
                        else (str(r["final_score"]) if pd.notna(r["final_score"]) else "-"),
                        axis=1,
                    ),
                    "预测类别": filtered_ldg_df["market"].map(
                        lambda m: f"{MARKET_DISPLAY_META.get(str(m).lower(), (str(m).upper(), '📊'))[1]} {get_market_cn_name(str(m))}"
                    ),
                    "买点方向": filtered_ldg_df["selection_label"],
                    "原始模型概率": (
                        filtered_ldg_df["raw_model_prob"].map(lambda v: f"{float(v) * 100.0:.1f}%" if pd.notna(v) else "-")
                        if "raw_model_prob" in filtered_ldg_df.columns
                        else "-"
                    ),
                    "市场去水概率": (
                        filtered_ldg_df["market_fair_prob"].map(lambda v: f"{float(v) * 100.0:.1f}%" if pd.notna(v) else "-")
                        if "market_fair_prob" in filtered_ldg_df.columns
                        else "-"
                    ),
                    "决策概率": (filtered_ldg_df["model_prob"] * 100.0).map("{:.1f}%".format),
                    "模型公平赔率": filtered_ldg_df["fair_odds"].map("{:.2f}".format),
                    "入手赔率": filtered_ldg_df["taken_odds"].map("{:.2f}".format),
                    "下单EV": (filtered_ldg_df["ev_at_placement"] * 100.0).map("{:+.1f}%".format),
                    "临场收盘赔率": filtered_ldg_df["closing_odds"].map(lambda v: f"{v:.2f}" if pd.notna(v) else "-"),
                    "收盘公平概率": (
                        filtered_ldg_df["closing_fair_prob"].map(lambda v: f"{float(v) * 100.0:.1f}%" if pd.notna(v) else "-")
                        if "closing_fair_prob" in filtered_ldg_df.columns
                        else "-"
                    ),
                    "CLV%": filtered_ldg_df.apply(_format_detail_clv_cell, axis=1),
                    "注额": filtered_ldg_df["stake"].map("{:.0f}".format),
                    "净盈亏": filtered_ldg_df["pnl"].map(lambda v: f"{v:+.1f}" if pd.notna(v) else "-"),
                    "备注": filtered_ldg_df["notes"].fillna(""),
                }
            )
            with st.container(border=True):
                st.dataframe(disp_ldg, width="stretch", hide_index=True, alt="实盘追踪账本明细全表", key="tab_ledger_main_table")

            with st.expander("手动录比分结算（支持全场 + 半场比分结算半全场/波胆/总进球）/ 补录 CLV / 删除注单", expanded=False):
                id_options = [int(x) for x in ldg_df["bet_id"].tolist()]
                ms_c1, ms_c2, ms_c3, ms_c4, ms_c5 = st.columns([1.15, 0.7, 0.7, 0.9, 1.15], vertical_alignment="bottom")
                with ms_c1:
                    sel_bid = st.selectbox("选择注单号 (#ID)", options=id_options, key="ldg_edit_id")
                with ms_c2:
                    man_hg = st.number_input("全场主队进球", min_value=0, max_value=20, value=1, step=1, key="ldg_man_hg")
                with ms_c3:
                    man_ag = st.number_input("全场客队进球", min_value=0, max_value=20, value=0, step=1, key="ldg_man_ag")
                with ms_c4:
                    inc_ht = st.checkbox("同时录半场比分", value=False, key="ldg_inc_ht")
                ht_hg_v: int | None = None
                ht_ag_v: int | None = None
                if inc_ht:
                    ht_c1, ht_c2 = st.columns(2)
                    with ht_c1:
                        ht_hg_v = int(st.number_input("半场主队进球", min_value=0, max_value=int(man_hg), value=0, step=1, key="ldg_man_ht_hg"))
                    with ht_c2:
                        ht_ag_v = int(st.number_input("半场客队进球", min_value=0, max_value=int(man_ag), value=0, step=1, key="ldg_man_ht_ag"))
                with ms_c5:
                    if st.button("✅ 按录入比分立即结算红黑", type="primary", width="stretch", key="ldg_man_settle_btn"):
                        if ledger_ui.settle_bet_by_score(sel_bid, int(man_hg), int(man_ag), ht_hg_v, ht_ag_v):
                            st.rerun()
                        else:
                            st.warning("半全场注单请勾选左侧『同时录半场比分』后再点击结算！")

                m_c1, m_c2, m_c3, m_c4 = st.columns([0.95, 1.35, 1.0, 0.9], vertical_alignment="bottom")
                with m_c1:
                    man_close = st.number_input("所选方向收盘赔率", min_value=1.01, value=1.90, step=0.02, format="%.2f", key="ldg_man_close")
                with m_c2:
                    man_opp_raw = st.text_input(
                        "其余方向收盘赔率（选填用于Shin去水，留空记为未去水参考）",
                        value="",
                        placeholder="如双向填 1.96；1X2填 3.60,4.20",
                        key="ldg_man_close_opps",
                    )
                with m_c3:
                    if st.button("更新该单收盘赔率与 CLV%", width="stretch"):
                        opp_vals: list[float] = []
                        if man_opp_raw.strip():
                            for tok in man_opp_raw.replace("，", ",").replace("/", ",").split(","):
                                tok_s = tok.strip()
                                if tok_s:
                                    try:
                                        v_opp = float(tok_s)
                                        if v_opp > 1.0:
                                            opp_vals.append(v_opp)
                                    except ValueError:
                                        pass
                        ledger_ui.update_closing_odds(sel_bid, float(man_close), opponent_odds=opp_vals or None)
                        st.rerun()
                with m_c4:
                    if st.button(":material/delete: 删除该笔注单", width="stretch"):
                        ledger_ui.delete_bet(sel_bid)
                        st.rerun()

        with st.expander(":material/upload_file: 导入 / 恢复账本备份 (CSV)", expanded=False):
            ldg_up = st.file_uploader("上传此前导出的 `fair_odds_bet_ledger.csv`", type=["csv"], key="ldg_csv_restore")
            if ldg_up is not None and st.button("执行账本无损恢复（自动去重）", key="ldg_csv_restore_btn"):
                try:
                    df_rest = pd.read_csv(ldg_up)
                    res_imp = ledger_ui.import_from_dataframe(df_rest)
                    st.success(f"账本恢复完成：新导入 {res_imp['inserted']} 笔，跳过重复/无效 {res_imp['skipped']} 笔！")
                    st.rerun()
                except Exception as exc:
                    st.error(f"账本 CSV 解析失败：{exc}")

# ==================== Tab 5: 批量盘口导入扫描 ====================
with tab_batch:
    st.subheader("自定义批量盘口导入扫描器（支持外围初终盘亚盘与大小球 CSV）")
    batch_teams = bundle.get("teams") or ["阿森纳", "切尔西", "利物浦", "曼彻斯特城"]
    t0 = batch_teams[0]
    t1 = batch_teams[min(1, len(batch_teams) - 1)]
    t2 = batch_teams[min(2, len(batch_teams) - 1)]
    t3 = batch_teams[min(3, len(batch_teams) - 1)]
    sample_csv = (
        "home_team,away_team,open_h,open_d,open_a,live_h,live_d,live_a,open_ah_line,live_ah_line,ah_h,ah_a,ou_line,ou_over,ou_under\n"
        f"{t0},{t1},1.80,3.80,4.50,1.85,3.75,4.30,-0.75,-0.75,2.02,1.88,2.75,1.95,1.95\n"
        f"{t2},{t3},2.20,3.50,3.30,2.45,3.40,2.95,-0.25,0.25,1.85,2.05,2.50,1.92,1.98\n"
    )
    st.download_button("下载批量导入 CSV 标准模板", data=sample_csv.encode("utf-8-sig"), file_name="matchday_template.csv", mime="text/csv")
    uploaded = st.file_uploader("上传今日外围/必发待赛 CSV（未上传时默认演示上方样例）", type=["csv"])

    df_in: pd.DataFrame | None = None
    if uploaded is not None:
        try:
            df_in = pd.read_csv(uploaded)
        except Exception as exc:
            st.error(f"CSV 文件读取失败，请检查编码与格式：{exc}")
    else:
        df_in = pd.read_csv(io.StringIO(sample_csv))

    required_batch_cols = {"home_team", "away_team", "open_h", "open_d", "open_a", "live_h", "live_d", "live_a", "open_ah_line", "live_ah_line", "ah_h", "ah_a", "ou_line", "ou_over", "ou_under"}
    if df_in is not None and not required_batch_cols.issubset(df_in.columns):
        missing_cols = sorted(required_batch_cols - set(df_in.columns))
        st.warning(f"上传的 CSV 缺少必要列：{', '.join(missing_cols)}，请先下载上方标准模板核对列名。")
        df_in = None

    if st.button("执行批量精算定价与异动扫描", type="primary", disabled=(df_in is None or df_in.empty)):
        batch_rows = []
        for _, r in df_in.iterrows():  # type: ignore[union-attr]
            try:
                out = service.price_match(
                    league=league_code,
                    home_team=str(r["home_team"]),
                    away_team=str(r["away_team"]),
                    open_1x2=(float(r["open_h"]), float(r["open_d"]), float(r["open_a"])),
                    live_1x2=(float(r["live_h"]), float(r["live_d"]), float(r["live_a"])),
                    open_ah_line=float(r["open_ah_line"]),
                    live_ah_line=float(r["live_ah_line"]),
                    live_ah_odds=(float(r["ah_h"]), float(r["ah_a"])),
                    live_ou_line=float(r["ou_line"]),
                    live_ou_odds=(float(r["ou_over"]), float(r["ou_under"])),
                    devig_method=devig_method,  # type: ignore[arg-type]
                    kelly_fraction=kelly_frac,
                    bankroll=bankroll,
                )
                bo = out.best_opportunity or {}
                top2_scores = " / ".join(f"{s['score']}({float(s['prob'])*100:.1f}%)" for s in out.top5_scores[:2])
                batch_rows.append(
                    {
                        "对阵": f"{out.home_team} vs {out.away_team}",
                        "期望进球": f"{out.lambda_home:.2f}-{out.lambda_away:.2f}",
                        "公平欧赔 (1/X/2)": f"{out.fair_odds_1x2[0]:.2f}/{out.fair_odds_1x2[1]:.2f}/{out.fair_odds_1x2[2]:.2f}",
                        "最优价值方向": bo.get("方向", "-"),
                        "市场赔率": bo.get("当前市场赔率", 0.0),
                        "最高 EV": f"{bo.get('预期收益率 EV', 0.0)*100:+.2f}%",
                        "建议注额": bo.get("建议注额", 0.0),
                        "风控评级": out.anomaly_report.rating,
                        "异动预警": "；".join(out.anomaly_report.warnings) if out.anomaly_report.warnings else "正常",
                        "Top-2 波胆": top2_scores,
                    }
                )
            except Exception as exc:
                batch_rows.append({"对阵": f"{r.get('home_team')} vs {r.get('away_team')}", "异动预警": f"解析失败: {exc}"})
        st.dataframe(pd.DataFrame(batch_rows), width="stretch", hide_index=True, alt="批量盘口扫描结果表")

# ==================== Tab 4: 球队实力榜 ====================
with tab_rank:
    st.subheader(f"{SUPPORTED_LEAGUES[league_code]} — 攻防实力与终结运气回归榜")
    comp_filter_opts = ["全部赛事"] + list((bundle.get("competitions_map") or {}).keys())
    chosen_comp = st.selectbox("按子赛事筛选榜单（如：欧冠 / 亚冠精英 / 日职 / 韩职 / 巴甲 / 英超）", options=comp_filter_opts)
    rank_df = service.get_power_rankings(league_code, competition_filter=chosen_comp)
    if rank_df.empty:
        st.info("当前筛选赛事下暂无满足最低样本量要求的球队实力排名数据。")
    else:
        st.dataframe(rank_df, width="stretch", alt="球队攻防实力排行榜")

# ==================== Tab 5: 历史回测审计 ====================
with tab_audit:
    st.subheader("Walk-Forward 零穿越历史回测档案（英超 5 赛季 vs Pinnacle）")
    reports_root = ENGINE_ROOT / "data" / "reports"
    for phase_key, title in [
        ("phase3", "Phase 3：混合 NPxG + Elo + LightGBM 残差校准报告"),
        ("phase2", "Phase 2：全盘口衍生定价（含四分之一亚盘）与 CLV 实战报告"),
        ("phase1", "Phase 1：纯比分 Time-Decayed Dixon-Coles 基准报告"),
    ]:
        md_file = reports_root / phase_key / f"{phase_key}_report.md"
        if md_file.exists():
            with st.expander(title, expanded=(phase_key == "phase3")):
                st.markdown(md_file.read_text(encoding="utf-8"))
                for img in sorted((reports_root / phase_key).glob("*.png")):
                    st.image(str(img), width="stretch", alt=title)
