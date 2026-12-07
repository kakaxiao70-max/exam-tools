"""实盘/模拟关注单自动账本、跨库赛果自动批改（含 0.25/0.75 半输半赢与半全场）及收盘线 CLV 审计引擎。

核心能力：
1. **防重一键记账 (`record_bet` / `record_batch_opportunities`)**：
   在『今日焦点大厅』或『单场深度看盘器』一键锁存赛前模型概率、无水公平赔率、入手市场赔率、盘口线与凯利注额；
2. **全市场五态精确结算 (`settle_single_bet` / `auto_settle_pending_bets`)**：
   完整支持 `1X2 胜平负`、`亚盘 AH`（含 `±0.25 / ±0.75` 赢半/输半与整数走水）、`大小球 OU`、`竞彩让球 HHAD`、`半全场 HAFU (9项)`，
   并支持中英文跨库比分匹配（即使在 `E0` 记单、只点了 `GLOBAL_CLUB` 实时同步也能自动批改红黑！）；
3. **机构核心指标 CLV 审计 (`update_closing_odds_from_caches` / `get_ledger_summary`)**：
   自动抓取临近开球的最新 Pinnacle / 归档收盘赔率，计算每一单的 **CLV% (`taken_odds / closing_odds - 1`)**、
   累计净盈亏曲线、ROI 收益率及分赛事/分玩法归因报表。
"""


from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any

import pandas as pd

from ..data.schema import bjt_now_naive
from ..data.understat_xg import SPORTTERY_CN_TO_FD_EN
from ..pricing.asian_handicap import settle_asian_handicap, settle_totals
from ..pricing.devig import devig_1x2, devig_shin
from ..pricing.risk_policy import (
    DEFAULT_REFERENCE_BANKROLL,
    RiskControlResult,
    VALID_EXECUTION_TIERS,
    apply_match_level_risk_controls,
    classify_execution_tier,
    get_correlation_group,
)

LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bet_ledger (
    bet_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    kickoff_time TEXT NOT NULL,
    league_pool TEXT NOT NULL,
    competition TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    market TEXT NOT NULL,
    selection_code TEXT NOT NULL,
    selection_label TEXT NOT NULL,
    line REAL,
    raw_model_prob REAL,
    market_fair_prob REAL,
    model_prob REAL NOT NULL,
    fair_odds REAL NOT NULL,
    taken_odds REAL NOT NULL,
    ev_at_placement REAL NOT NULL,
    closing_odds REAL,
    closing_fair_prob REAL,
    clv_pct REAL,
    stake REAL NOT NULL,
    execution_tier TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING',
    pnl REAL,
    final_score TEXT,
    ht_score TEXT,
    settled_at TEXT,
    notes TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_bet_ledger_status ON bet_ledger(status);
CREATE INDEX IF NOT EXISTS idx_bet_ledger_kickoff ON bet_ledger(kickoff_time);
"""

SETTLED_STATUSES: tuple[str, ...] = ("WIN", "HALF_WIN", "PUSH", "HALF_LOSS", "LOSS")
ALL_VALID_STATUSES: frozenset[str] = frozenset({"PENDING", "VOID", *SETTLED_STATUSES})

STATUS_ALIAS_MAP: dict[str, str] = {
    "PENDING": "PENDING",
    "OPEN": "PENDING",
    "UNSETTLED": "PENDING",
    "待开奖": "PENDING",
    "待定": "PENDING",
    "WIN": "WIN",
    "WON": "WIN",
    "FULL_WIN": "WIN",
    "全赢": "WIN",
    "全红": "WIN",
    "红": "WIN",
    "HALF_WIN": "HALF_WIN",
    "WIN_HALF": "HALF_WIN",
    "HALFWIN": "HALF_WIN",
    "赢半": "HALF_WIN",
    "半赢": "HALF_WIN",
    "半红": "HALF_WIN",
    "PUSH": "PUSH",
    "DRAW": "PUSH",
    "TIE": "PUSH",
    "走水": "PUSH",
    "走盘": "PUSH",
    "走": "PUSH",
    "HALF_LOSS": "HALF_LOSS",
    "LOSE_HALF": "HALF_LOSS",
    "LOSS_HALF": "HALF_LOSS",
    "HALFLOSS": "HALF_LOSS",
    "输半": "HALF_LOSS",
    "半输": "HALF_LOSS",
    "半黑": "HALF_LOSS",
    "LOSS": "LOSS",
    "LOSE": "LOSS",
    "LOST": "LOSS",
    "FULL_LOSS": "LOSS",
    "全输": "LOSS",
    "全黑": "LOSS",
    "黑": "LOSS",
    "VOID": "VOID",
    "CANCELLED": "VOID",
    "CANCELED": "VOID",
    "REFUND": "VOID",
    "作废": "VOID",
    "无效": "VOID",
}

FD_EN_TO_SPORTTERY_CN: dict[str, str] = {en: cn for cn, en in reversed(list(SPORTTERY_CN_TO_FD_EN.items()))}


def ensure_ledger_schema(conn: sqlite3.Connection) -> None:
    """幂等初始化账本表并无损补齐增量字段，同时对历史存量记录自动幂等回填 `execution_tier`。"""
    conn.executescript(LEDGER_SCHEMA_SQL)
    existing_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(bet_ledger)").fetchall()}
    for col_name, col_type in (
        ("closing_fair_prob", "REAL"),
        ("raw_model_prob", "REAL"),
        ("market_fair_prob", "REAL"),
        ("execution_tier", "TEXT"),
    ):
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE bet_ledger ADD COLUMN {col_name} {col_type}")

    # 历史存量记录幂等回填分层轨道：ah 与 1x2 -> LIVE_CORE，其余 -> SHADOW_LAB
    conn.execute(
        """
        UPDATE bet_ledger
        SET execution_tier = CASE
            WHEN LOWER(TRIM(market)) IN ('1x2', 'ah') THEN 'LIVE_CORE'
            ELSE 'SHADOW_LAB'
        END
        WHERE execution_tier IS NULL OR TRIM(execution_tier) = ''
        """
    )


def normalize_bet_status(raw: Any) -> str:
    """将数据库或外部导入的结算状态字符串规范化为标准枚举值；未知值保留大写原串以便触发闭合校验断言。"""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if s in STATUS_ALIAS_MAP:
        return STATUS_ALIAS_MAP[s]
    upper = s.upper().replace("-", "_").replace(" ", "_")
    return STATUS_ALIAS_MAP.get(upper, upper)


def format_five_state_counts(
    full_wins: int,
    half_wins: int,
    pushes: int,
    half_losses: int,
    full_losses: int,
    compact: bool = False,
) -> str:
    """格式化五态整数订单计数；保证所有展示数字相加恒等于 `settled_bets`。"""
    if compact and half_wins == 0 and half_losses == 0:
        return f"{full_wins}红·{pushes}走·{full_losses}黑"
    if compact:
        parts = [f"{full_wins}红"]
        if half_wins > 0:
            parts.append(f"{half_wins}赢半")
        parts.append(f"{pushes}走")
        if half_losses > 0:
            parts.append(f"{half_losses}输半")
        parts.append(f"{full_losses}黑")
        return "·".join(parts)
    return f"{full_wins}红·{half_wins}赢半·{pushes}走·{half_losses}输半·{full_losses}黑"


def calc_fair_clv_pct(taken_odds: float, closing_fair_prob: float) -> float:
    """按去水后的收盘公平概率计算真实 CLV%：`(taken_odds * closing_fair_prob - 1) * 100`。"""
    return round((float(taken_odds) * float(closing_fair_prob) - 1.0) * 100.0, 2)


def _compute_flat_unit_pnl(norm_status: str, taken_odds: float) -> float:
    """计算等额平注 1 单位本金下的单笔净收益（严格基于五态规则与下单赔率）。"""
    odds = float(taken_odds)
    if norm_status == "WIN":
        return odds - 1.0
    if norm_status == "HALF_WIN":
        return 0.5 * (odds - 1.0)
    if norm_status == "PUSH":
        return 0.0
    if norm_status == "HALF_LOSS":
        return -0.5
    if norm_status == "LOSS":
        return -1.0
    raise ValueError(f"非五态已结状态不可计入平注 ROI: {norm_status}")


def _extract_fixture_uid_from_row(row: Any) -> str:
    """按『开球日期 + 中英归一主队 + 中英归一客队』生成独立比赛唯一标识，用于跨多玩法去重统计覆盖场次。"""
    ko_str = str(row.get("kickoff_time") or "").strip()
    mk_str = str(row.get("match_key") or "").strip()
    date_part = ko_str[:10] if len(ko_str) >= 10 else (mk_str.split("::", 1)[0] if "::" in mk_str else ko_str)
    h_raw = str(row.get("home_team") or "").strip()
    a_raw = str(row.get("away_team") or "").strip()
    h_norm = FD_EN_TO_SPORTTERY_CN.get(h_raw, h_raw).lower()
    a_norm = FD_EN_TO_SPORTTERY_CN.get(a_raw, a_raw).lower()
    return f"{date_part}::{h_norm}::{a_norm}"


def _extract_closing_fair_from_mc_dict(
    market: str,
    selection_code: str,
    line: Any,
    mc: dict[str, Any],
) -> tuple[float, float] | None:
    """从 `matches.market_close_odds` 提取同盘口全向收盘赔率并执行 Shin 去水，返回 `(closing_odds, closing_fair_prob)`。"""
    if not isinstance(mc, dict) or not mc:
        return None
    mkt = (market or "").strip().lower()
    code = (selection_code or "").strip()

    try:
        if mkt == "1x2":
            for k in ("pinnacle_1x2", "sporttery_1x2", "avg_1x2", "b365_1x2"):
                d_1x2 = mc.get(k)
                if not isinstance(d_1x2, dict):
                    continue
                oh, od, oa = d_1x2.get("h"), d_1x2.get("d"), d_1x2.get("a")
                if oh and od and oa and float(oh) > 1.0 and float(od) > 1.0 and float(oa) > 1.0:
                    fh, fd, fa = devig_1x2(float(oh), float(od), float(oa), method="shin")
                    sel_u = code.upper()
                    if sel_u == "H":
                        return float(oh), fh
                    if sel_u == "D":
                        return float(od), fd
                    if sel_u == "A":
                        return float(oa), fa
            return None

        ln_val = _parse_line_value(line)
        if mkt == "ah" and ln_val is not None:
            d_ah = mc.get("pinnacle_ah")
            if isinstance(d_ah, dict) and d_ah.get("line") is not None and d_ah.get("home") and d_ah.get("away"):
                c_home_ln = float(d_ah["line"])
                oh, oa = float(d_ah["home"]), float(d_ah["away"])
                side = code.lower()
                if side in ("home", "away") and oh > 1.0 and oa > 1.0:
                    exp_ln = c_home_ln if side == "home" else -c_home_ln
                    if abs(ln_val - exp_ln) < 1e-6:
                        probs = devig_shin((oh, oa))
                        return (oh, float(probs[0])) if side == "home" else (oa, float(probs[1]))
            return None

        if mkt == "ou" and ln_val is not None:
            d_ou = mc.get("pinnacle_ou25") or mc.get("pinnacle_ou")
            if isinstance(d_ou, dict) and d_ou.get("over") and d_ou.get("under"):
                c_ou_ln = float(d_ou.get("line", 2.5))
                oo, ou = float(d_ou["over"]), float(d_ou["under"])
                side = code.lower()
                if side in ("over", "under") and oo > 1.0 and ou > 1.0 and abs(ln_val - c_ou_ln) < 1e-6:
                    probs = devig_shin((oo, ou))
                    return (oo, float(probs[0])) if side == "over" else (ou, float(probs[1]))
            return None
    except (ValueError, TypeError, ZeroDivisionError):
        return None

    return None


def _extract_closing_fair_from_live_bundle(
    market: str,
    selection_code: str,
    line: Any,
    bundle: Any,
) -> tuple[float, float] | None:
    """从实时缓存 `ParsedOddsBundle` 提取全向收盘赔率并执行 Shin 去水，返回 `(closing_odds, closing_fair_prob)`。"""
    mkt = (market or "").strip().lower()
    code = (selection_code or "").strip()
    ln_val = _parse_line_value(line)

    try:
        if mkt == "1x2" and getattr(bundle, "live_1x2", None):
            oh, od, oa = (float(x) for x in bundle.live_1x2)
            idx = {"H": 0, "D": 1, "A": 2}.get(code.upper())
            if idx is not None and oh > 1.0 and od > 1.0 and oa > 1.0:
                probs = devig_1x2(oh, od, oa, method="shin")
                return float(bundle.live_1x2[idx]), float(probs[idx])

        elif mkt == "ah" and getattr(bundle, "live_ah_line", None) is not None and getattr(bundle, "live_ah_odds", None) and ln_val is not None:
            side = code.lower()
            if side in ("home", "away"):
                side_ln = float(bundle.live_ah_line) if side == "home" else -float(bundle.live_ah_line)
                oh, oa = float(bundle.live_ah_odds[0]), float(bundle.live_ah_odds[1])
                if abs(ln_val - side_ln) < 1e-6 and oh > 1.0 and oa > 1.0:
                    probs = devig_shin((oh, oa))
                    idx = 0 if side == "home" else 1
                    return float(bundle.live_ah_odds[idx]), float(probs[idx])

        elif mkt == "ou" and getattr(bundle, "live_ou_line", None) is not None and getattr(bundle, "live_ou_odds", None) and ln_val is not None:
            side = code.lower()
            if side in ("over", "under"):
                oo, ou = float(bundle.live_ou_odds[0]), float(bundle.live_ou_odds[1])
                if abs(ln_val - float(bundle.live_ou_line)) < 1e-6 and oo > 1.0 and ou > 1.0:
                    probs = devig_shin((oo, ou))
                    idx = 0 if side == "over" else 1
                    return float(bundle.live_ou_odds[idx]), float(probs[idx])
    except (ValueError, TypeError, ZeroDivisionError):
        return None

    return None


MARKET_DISPLAY_META: dict[str, tuple[str, str]] = {
    "1x2": ("胜平负", "🏆"),
    "ah": ("亚盘让球", "⚖️"),
    "hhad": ("让球胜平负", "🎯"),
    "ou": ("大小球", "⚽"),
    "ttg": ("总进球", "🔢"),
    "hafu": ("半全场", "⏱️"),
    "crs": ("精确比分", "🎯"),
}


def get_market_cn_name(market: str) -> str:
    m = (market or "").strip().lower()
    return MARKET_DISPLAY_META.get(m, (m.upper(), "📊"))[0]


@dataclass
class LedgerSummary:
    """实盘账本核心统计指标汇总（含五态整数闭合计数、独立场次、平注/动态双 ROI 与纯去水 CLV%）。"""

    total_bets: int
    settled_bets: int
    pending_bets: int
    win_count: float       # 拆半等效胜场：全赢计 1.0，赢半计 0.5，输半计 0.0
    loss_count: float      # 拆半等效负场：全黑计 1.0，输半计 0.5，赢半计 0.0
    push_count: int        # 整数走水单数
    hit_rate_pct: float
    total_staked: float
    settled_staked: float
    net_pnl: float
    roi_pct: float         # 动态注码 ROI%（保持向后兼容）
    avg_ev_pct: float
    clv_tracked_count: int # 已完成去水（closing_fair_prob 非空）的注单数
    avg_clv_pct: float     # 仅基于已去水订单计算的真实公平 CLV%
    positive_clv_rate_pct: float
    void_bets: int = 0
    full_win_count: int = 0
    half_win_count: int = 0
    half_loss_count: int = 0
    full_loss_count: int = 0
    unique_matches_total: int = 0
    unique_matches_settled: int = 0
    unique_matches_pending: int = 0
    dynamic_roi_pct: float = 0.0
    flat_roi_pct: float = 0.0
    flat_net_units: float = 0.0
    raw_clv_only_count: int = 0  # 仅有单边收盘毛赔率、缺少对手盘无法去水的历史参考单数


def _parse_line_value(raw_line: Any) -> float | None:
    if raw_line is None:
        return None
    s = str(raw_line).strip()
    if not s or s == "-":
        return None
    try:
        return float(s.replace("+", ""))
    except ValueError:
        return None


def build_bet_match_key(
    kickoff_time: datetime,
    home_team: str,
    away_team: str,
    market: str,
    selection_code: str,
    line: float | None,
) -> str:
    d_str = kickoff_time.strftime("%Y-%m-%d")
    ln_str = "none" if line is None else f"{float(line):.2f}"
    return f"{d_str}::{home_team.strip()}::{away_team.strip()}::{market.lower()}::{selection_code}::{ln_str}"


def settle_single_bet(
    market: str,
    selection_code: str,
    line: float | None,
    taken_odds: float,
    stake: float,
    home_goals: int,
    away_goals: int,
    ht_home_goals: int | None = None,
    ht_away_goals: int | None = None,
) -> tuple[float, str] | None:
    """对单笔订单按完场（及半场）比分做精确五态结算。若半全场缺少半场比分则返回 `None` 保持待定。"""
    mkt = (market or "").strip().lower()
    code = (selection_code or "").strip()
    hg, ag = int(home_goals), int(away_goals)
    odds = float(taken_odds)
    st = float(stake)

    if odds <= 1.0 or st <= 0.0:
        return 0.0, "VOID"

    if mkt == "1x2":
        actual = "H" if hg > ag else ("D" if hg == ag else "A")
        if code.upper() == actual:
            return round(st * (odds - 1.0), 2), "WIN"
        return round(-st, 2), "LOSS"

    if mkt == "hhad":
        if line is None:
            return None
        adj_diff = (hg + float(line)) - ag
        actual_hh = "HH" if adj_diff > 1e-9 else ("HD" if abs(adj_diff) <= 1e-9 else "HA")
        if code.upper() == actual_hh:
            return round(st * (odds - 1.0), 2), "WIN"
        return round(-st, 2), "LOSS"

    if mkt == "ah":
        if line is None:
            return None
        side = "home" if code.lower() == "home" else "away"
        # 账本中 line 存的是所选方向自身的让球值（如主 -0.75 存 -0.75；客 +0.75 存 +0.75）
        # settle_asian_handicap 统一接收主队视角让球线 home_line
        home_line = float(line) if side == "home" else -float(line)
        pnl, label = settle_asian_handicap(hg, ag, home_line, side, odds, stake=st)
        return round(pnl, 2), label

    if mkt == "ou":
        if line is None:
            return None
        side_ou = "over" if code.lower() == "over" else "under"
        pnl, label = settle_totals(hg, ag, float(line), side_ou, odds, stake=st)
        return round(pnl, 2), label

    if mkt == "hafu":
        c_low = (
            code.strip()
            .lower()
            .replace("/", "")
            .replace("-", "")
            .replace("1", "h")
            .replace("x", "d")
            .replace("2", "a")
            .replace("胜", "h")
            .replace("平", "d")
            .replace("负", "a")
        )
        if len(c_low) != 2 or c_low[0] not in "hda" or c_low[1] not in "hda":
            return None
        ft_c = "h" if hg > ag else ("d" if hg == ag else "a")
        # 全场 0:0 时上半场必然是 0:0 (d)
        if hg == 0 and ag == 0:
            ht_home_goals, ht_away_goals = 0, 0
        # 数学短路规则：即便海外源暂缺半场比分，只要全场赛果与半全场第2位不符（如全场2:2平局但买了胜胜1/1），已 100% 确定全输！
        if c_low[1] != ft_c:
            return round(-st, 2), "LOSS"
        if ht_home_goals is None or ht_away_goals is None:
            return None
        ht_h, ht_a = int(ht_home_goals), int(ht_away_goals)
        ht_c = "h" if ht_h > ht_a else ("d" if ht_h == ht_a else "a")
        if c_low == f"{ht_c}{ft_c}":
            return round(st * (odds - 1.0), 2), "WIN"
        return round(-st, 2), "LOSS"

    if mkt == "ttg":
        tot_g = hg + ag
        norm_c = code.strip().lower().replace("球", "").replace("goals", "").strip()
        is_hit = False
        if norm_c in ("7+", ">=7", "7plus"):
            is_hit = tot_g >= 7
        elif norm_c in ("4+", ">=4"):
            is_hit = tot_g >= 4
        elif "-" in norm_c:
            parts = norm_c.split("-", 1)
            try:
                lo_g, hi_g = int(parts[0].strip()), int(parts[1].strip())
                is_hit = lo_g <= tot_g <= hi_g
            except ValueError:
                return None
        else:
            try:
                exact_g = int(norm_c)
                is_hit = (tot_g >= 7) if exact_g >= 7 else (tot_g == exact_g)
            except ValueError:
                return None
        if is_hit:
            return round(st * (odds - 1.0), 2), "WIN"
        return round(-st, 2), "LOSS"

    if mkt == "crs":
        norm_score = code.strip().replace(":", "-").replace(" ", "")
        if norm_score.lower() in ("other", "胜其它", "平其它", "负其它"):
            if norm_score == "胜其它":
                is_crs_hit = hg > ag and (hg > 5 or ag > 2)
            elif norm_score == "平其它":
                is_crs_hit = hg == ag and hg > 3
            elif norm_score == "负其它":
                is_crs_hit = hg < ag and (ag > 5 or hg > 2)
            else:
                is_crs_hit = max(hg, ag) >= 5
        else:
            is_crs_hit = norm_score == f"{hg}-{ag}"
        if is_crs_hit:
            return round(st * (odds - 1.0), 2), "WIN"
        return round(-st, 2), "LOSS"

    return None


class BetLedgerStore:
    """SQLite 实盘账本持久化与 CLV 审计仓储。"""

    def __init__(self, db_path: str | Path, cloud_sync: bool = False):
        self.db_path = Path(db_path)
        self.cloud_sync = cloud_sync
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 30000")
        ensure_ledger_schema(self._conn)
        self._conn.commit()

    def sync_to_cloud(self) -> bool:
        """显式将当前账本同步到云端私有 Gist（仅在启用云同步时生效）。"""
        if not self.cloud_sync:
            return False
        from .cloud_sync import push_ledger_to_cloud

        return push_ledger_to_cloud(self.db_path, self.db_path.parent)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "BetLedgerStore":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def record_bet(
        self,
        kickoff_time: datetime,
        league_pool: str,
        competition: str,
        home_team: str,
        away_team: str,
        market: str,
        selection_code: str,
        selection_label: str,
        line: float | str | None,
        model_prob: float,
        fair_odds: float,
        taken_odds: float,
        stake: float,
        notes: str = "",
        overwrite_if_pending: bool = True,
        sync_cloud: bool = True,
        raw_model_prob: float | None = None,
        market_fair_prob: float | None = None,
        execution_tier: str | None = None,
        min_stake_floor: float = 10.0,
    ) -> int:
        """记录单笔实盘/模拟注单，返回 `bet_id`。同场同玩法同盘口若仍未结算则按 `overwrite_if_pending` 决定是否更新。"""
        ln_val = _parse_line_value(line)
        mkt_low = market.strip().lower()
        m_key = build_bet_match_key(kickoff_time, home_team, away_team, mkt_low, selection_code, ln_val)
        now_str = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
        ko_str = kickoff_time.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
        ev_val = float(model_prob) * float(taken_odds) - 1.0
        eff_stake = max(float(min_stake_floor), round(float(stake), 1)) if float(stake) > 0 else 100.0

        raw_mp_v = round(float(raw_model_prob), 4) if raw_model_prob is not None else round(float(model_prob), 4)
        mkt_fp_v = round(float(market_fair_prob), 4) if market_fair_prob is not None else None
        tier_cand = str(execution_tier or "").strip().upper()
        eff_tier = tier_cand if tier_cand in VALID_EXECUTION_TIERS else classify_execution_tier(mkt_low)

        existing = self._conn.execute(
            "SELECT bet_id, status FROM bet_ledger WHERE match_key = ?",
            (m_key,),
        ).fetchone()

        if existing is not None:
            if overwrite_if_pending and existing["status"] == "PENDING":
                self._conn.execute(
                    """
                    UPDATE bet_ledger
                    SET raw_model_prob = COALESCE(?, raw_model_prob),
                        market_fair_prob = COALESCE(?, market_fair_prob),
                        model_prob = ?, fair_odds = ?, taken_odds = ?, ev_at_placement = ?,
                        stake = ?, execution_tier = ?, notes = COALESCE(NULLIF(?, ''), notes)
                    WHERE bet_id = ?
                    """,
                    (
                        raw_mp_v,
                        mkt_fp_v,
                        round(float(model_prob), 4),
                        round(float(fair_odds), 3),
                        round(float(taken_odds), 3),
                        round(ev_val, 4),
                        eff_stake,
                        eff_tier,
                        notes,
                        int(existing["bet_id"]),
                    ),
                )
                self._conn.commit()
                if sync_cloud:
                    self.sync_to_cloud()
            return int(existing["bet_id"])

        cur = self._conn.execute(
            """
            INSERT INTO bet_ledger (
                match_key, created_at, kickoff_time, league_pool, competition,
                home_team, away_team, market, selection_code, selection_label, line,
                raw_model_prob, market_fair_prob, model_prob, fair_odds, taken_odds,
                ev_at_placement, stake, execution_tier, status, notes
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'PENDING',?)
            """,
            (
                m_key,
                now_str,
                ko_str,
                league_pool,
                competition,
                home_team.strip(),
                away_team.strip(),
                mkt_low,
                selection_code,
                selection_label,
                ln_val,
                raw_mp_v,
                mkt_fp_v,
                round(float(model_prob), 4),
                round(float(fair_odds), 3),
                round(float(taken_odds), 3),
                round(ev_val, 4),
                eff_stake,
                eff_tier,
                notes,
            ),
        )
        self._conn.commit()
        if self.cloud_sync:
            from .cloud_sync import clear_local_deleted_key

            clear_local_deleted_key(self.db_path.parent, m_key)
            if sync_cloud:
                self.sync_to_cloud()
        return int(cur.lastrowid or 0)

    def record_many_bets(self, items: list[dict[str, Any]]) -> int:
        """批量高速写入多条预测/注单（底层直存接口），最后统一触发一次云端 Gist 同步。"""
        if not items:
            return 0
        count = 0
        for it in items:
            self.record_bet(
                kickoff_time=it["kickoff_time"],
                league_pool=str(it["league_pool"]),
                competition=str(it["competition"]),
                home_team=str(it["home_team"]),
                away_team=str(it["away_team"]),
                market=str(it["market"]),
                selection_code=str(it["selection_code"]),
                selection_label=str(it["selection_label"]),
                line=it.get("line"),
                model_prob=float(it["model_prob"]),
                fair_odds=float(it["fair_odds"]),
                taken_odds=float(it["taken_odds"]),
                stake=float(it.get("stake", 100.0)),
                notes=str(it.get("notes", "")),
                raw_model_prob=it.get("raw_model_prob"),
                market_fair_prob=it.get("market_fair_prob"),
                execution_tier=it.get("execution_tier"),
                sync_cloud=False,
            )
            count += 1
        if self.cloud_sync and count > 0:
            self.sync_to_cloud()
        return count

    def record_signals_with_risk_lock(
        self,
        items: list[dict[str, Any]],
        bankroll: float = DEFAULT_REFERENCE_BANKROLL,
        enforce_ev_gate: bool = True,
        sync_cloud: bool = True,
    ) -> RiskControlResult:
        """带同场相关性分组锁与 3.0% 敞口保护的信号入账接口（严禁静默篡改已入库历史 `PENDING` 单）：

        1. 读取账本中已存在的历史 `PENDING` 单，将其视为已锁定真实敞口（不删除、不替换、不改其 `stake`）：
           - 其所属相关性分组标记为已占用（新信号同组直接跳过并记日志）；
           - 从该场 `3.0% * bankroll` 总敞口上限中先扣除已有 `PENDING` 单注码总额；
        2. 对本次新入账信号执行动态 EV 门控、组内去重（取最高 EV 1 单）、高赔 `0.4x` 折扣、单注 `2.0%` 封顶，
           并在该场剩余可用额度内对新信号做等比缩放（若剩余额度 `<= 0` 则拦截新信号）；
        3. 以 `overwrite_if_pending=False` 写入通过风控的新信号，确保账本与真实已下注金额 100% 一致。
        """
        if not items:
            return RiskControlResult()

        existing_rows = self._conn.execute(
            "SELECT match_key, kickoff_time, home_team, away_team, market, stake, status FROM bet_ledger"
        ).fetchall()
        existing_keys: set[str] = set()
        locked_by_match: dict[str, dict[str, Any]] = {}
        for er in existing_rows:
            existing_keys.add(str(er["match_key"]))
            if normalize_bet_status(er["status"]) != "PENDING":
                continue
            r_dict = dict(er)
            f_uid = _extract_fixture_uid_from_row(r_dict)
            slot = locked_by_match.setdefault(f_uid, {"occupied_groups": set(), "locked_stake": 0.0})
            slot["occupied_groups"].add(get_correlation_group(str(er["market"])))
            slot["locked_stake"] = round(float(slot["locked_stake"]) + float(er["stake"] or 0.0), 2)

        fresh_candidates: list[dict[str, Any]] = []
        pre_logs: list[str] = []
        for it in items:
            ln_v = _parse_line_value(it.get("line"))
            mk_v = build_bet_match_key(
                it["kickoff_time"],
                str(it["home_team"]),
                str(it["away_team"]),
                str(it["market"]),
                str(it["selection_code"]),
                ln_v,
            )
            if mk_v in existing_keys:
                pre_logs.append(
                    f"[账本已存在跳过] {it.get('home_team')} vs {it.get('away_team')} | "
                    f"{str(it.get('market')).upper()}·{it.get('selection_label')} 已在账本中，保持原单不动"
                )
                continue
            fresh_candidates.append(it)

        risk_res = apply_match_level_risk_controls(
            fresh_candidates,
            fixture_uid_fn=_extract_fixture_uid_from_row,
            bankroll=float(bankroll),
            locked_pending_by_match=locked_by_match,
            enforce_ev_gate=enforce_ev_gate,
        )
        risk_res.logs = pre_logs + risk_res.logs

        written = 0
        for acc in risk_res.accepted_picks:
            self.record_bet(
                kickoff_time=acc["kickoff_time"],
                league_pool=str(acc["league_pool"]),
                competition=str(acc["competition"]),
                home_team=str(acc["home_team"]),
                away_team=str(acc["away_team"]),
                market=str(acc["market"]),
                selection_code=str(acc["selection_code"]),
                selection_label=str(acc["selection_label"]),
                line=acc.get("line"),
                model_prob=float(acc["model_prob"]),
                fair_odds=float(acc["fair_odds"]),
                taken_odds=float(acc["taken_odds"]),
                stake=float(acc["stake"]),
                notes=str(acc.get("notes", "")),
                raw_model_prob=acc.get("raw_model_prob"),
                market_fair_prob=acc.get("market_fair_prob"),
                execution_tier=acc.get("execution_tier"),
                overwrite_if_pending=False,
                min_stake_floor=0.1,
                sync_cloud=False,
            )
            written += 1

        if self.cloud_sync and sync_cloud and written > 0:
            self.sync_to_cloud()
        return risk_res

    @staticmethod
    def _prepare_and_filter_df(df: pd.DataFrame, execution_tier: str | None = None) -> pd.DataFrame:
        """统一执行全量状态合法性断言、场次去重键提取，并按 `execution_tier` (`ALL / LIVE_CORE / SHADOW_LAB`) 过滤。"""
        if df.empty:
            return df
        work = df.copy()
        work["_norm_status"] = work["status"].map(normalize_bet_status)
        unknown_statuses = sorted(set(work["_norm_status"]) - ALL_VALID_STATUSES)
        if unknown_statuses:
            raise ValueError(f"账本存在未映射的非法结算状态，拒绝静默丢单: {unknown_statuses}")

        work["_fixture_uid"] = [
            _extract_fixture_uid_from_row(r)
            for r in work[["kickoff_time", "match_key", "home_team", "away_team"]].to_dict("records")
        ]

        def _row_tier(r: dict[str, Any]) -> str:
            t_raw = str(r.get("execution_tier") or "").strip().upper()
            if t_raw in VALID_EXECUTION_TIERS:
                return t_raw
            return classify_execution_tier(str(r.get("market") or ""))

        tier_cols = ["market", "execution_tier"] if "execution_tier" in work.columns else ["market"]
        work["_norm_tier"] = [_row_tier(r) for r in work[tier_cols].to_dict("records")]

        tier_flt = str(execution_tier or "").strip().upper()
        if tier_flt in VALID_EXECUTION_TIERS:
            work = work[work["_norm_tier"] == tier_flt].copy()
        return work

    def get_category_accuracy_stats(self, execution_tier: str | None = None) -> list[dict[str, Any]]:
        """按玩法类别统计预测准确率、五态闭合计数与平注/动态双 ROI（支持按 `LIVE_CORE / SHADOW_LAB` 分轨筛选）。"""
        raw_df = self.list_dataframe()
        if raw_df.empty:
            return []

        df = self._prepare_and_filter_df(raw_df, execution_tier=execution_tier)
        if df.empty:
            return []

        order_keys = list(MARKET_DISPLAY_META.keys())
        mkt_series = df["market"].fillna("").astype(str).str.strip().str.lower()
        df["_norm_market"] = mkt_series
        present = [m for m in order_keys if m in set(mkt_series)]
        for extra_m in sorted(set(mkt_series) - set(order_keys)):
            present.append(extra_m)

        stats: list[dict[str, Any]] = []
        agg_total = 0
        for mkt in present:
            sub = df[df["_norm_market"] == mkt]
            tot = len(sub)
            pend = int((sub["_norm_status"] == "PENDING").sum())
            void_c = int((sub["_norm_status"] == "VOID").sum())
            settled = sub[sub["_norm_status"].isin(SETTLED_STATUSES)]
            n_set = len(settled)

            full_win_c = int((settled["_norm_status"] == "WIN").sum())
            half_win_c = int((settled["_norm_status"] == "HALF_WIN").sum())
            push_c = int((settled["_norm_status"] == "PUSH").sum())
            half_loss_c = int((settled["_norm_status"] == "HALF_LOSS").sum())
            full_loss_c = int((settled["_norm_status"] == "LOSS").sum())

            if full_win_c + half_win_c + push_c + half_loss_c + full_loss_c != n_set:
                raise AssertionError(
                    f"玩法[{mkt}]五态订单数不闭合: {full_win_c}+{half_win_c}+{push_c}+{half_loss_c}+{full_loss_c} != {n_set}"
                )
            if n_set + pend + void_c != tot:
                raise AssertionError(
                    f"玩法[{mkt}]总订单数不闭合: settled({n_set})+pending({pend})+void({void_c}) != total({tot})"
                )
            agg_total += tot

            # 拆半等效净胜率：赢半计 0.5 胜 / 0.5 有效场；输半计 0 胜 / 0.5 有效场；走水不计入有效分母
            eff_wins = float(full_win_c) + 0.5 * float(half_win_c)
            eff_losses = float(full_loss_c) + 0.5 * float(half_loss_c)
            denom = eff_wins + eff_losses
            hit_pct = round(eff_wins / denom * 100.0, 1) if denom > 0 else None

            active_sub = sub[sub["_norm_status"] != "VOID"]
            exp_base = settled if n_set > 0 else (active_sub if not active_sub.empty else sub)
            exp_pct = round(float(exp_base["model_prob"].mean()) * 100.0, 1)
            diff_pct = round(hit_pct - exp_pct, 1) if hit_pct is not None else None

            staked_s = float(settled["stake"].sum()) if n_set > 0 else 0.0
            pnl_s = float(settled["pnl"].fillna(0.0).sum()) if n_set > 0 else 0.0
            dyn_roi_pct = round(pnl_s / staked_s * 100.0, 1) if staked_s > 0 else 0.0

            if n_set > 0:
                flat_units = sum(
                    _compute_flat_unit_pnl(st_code, float(od_val))
                    for st_code, od_val in zip(settled["_norm_status"], settled["taken_odds"])
                )
                flat_roi_pct = round(flat_units / n_set * 100.0, 1)
            else:
                flat_units = 0.0
                flat_roi_pct = 0.0

            uniq_matches = int(active_sub["_fixture_uid"].nunique()) if not active_sub.empty else 0
            cn_name, icon = MARKET_DISPLAY_META.get(mkt, (mkt.upper(), "📊"))
            stats.append(
                {
                    "market": mkt,
                    "name": cn_name,
                    "icon": icon,
                    "total": tot,
                    "settled": n_set,
                    "pending": pend,
                    "void": void_c,
                    "unique_matches": uniq_matches,
                    "full_wins": full_win_c,
                    "half_wins": half_win_c,
                    "pushes": push_c,
                    "half_losses": half_loss_c,
                    "full_losses": full_loss_c,
                    "wins": eff_wins,
                    "losses": eff_losses,
                    "hit_rate_pct": hit_pct,
                    "expected_pct": exp_pct,
                    "edge_vs_expected_pct": diff_pct,
                    "net_pnl": round(pnl_s, 1),
                    "roi_pct": dyn_roi_pct,
                    "dynamic_roi_pct": dyn_roi_pct,
                    "flat_roi_pct": flat_roi_pct,
                    "flat_net_units": round(flat_units, 2),
                }
            )

        if agg_total != len(df):
            raise AssertionError(f"分玩法汇总总单数({agg_total})与账本总行数({len(df)})不一致")
        return stats

    def update_closing_odds(
        self,
        bet_id: int,
        closing_odds: float,
        opponent_odds: list[float] | tuple[float, ...] | None = None,
    ) -> None:
        """更新指定注单的临场收盘赔率。

        - 若同时传入同盘口其余方向的 `opponent_odds`（双向盘传 1 个对侧赔率，1X2 传其余 2 个方向赔率），
          自动按 Shin 辛氏法去水写入 `closing_fair_prob` 与真实公平 `clv_pct = (taken_odds * closing_fair_prob - 1) * 100`；
        - 若仅传入单边 `closing_odds`（缺少对手盘无法去水），`closing_fair_prob` 严格保持 `NULL`，
          不混入顶部『平均去水 CLV%』统计，仅记录单边未去水参考值。
        """
        if closing_odds <= 1.0:
            return
        row = self._conn.execute("SELECT taken_odds FROM bet_ledger WHERE bet_id = ?", (bet_id,)).fetchone()
        if row is None:
            return
        taken = float(row["taken_odds"])
        valid_opps = [float(x) for x in (opponent_odds or []) if x is not None and float(x) > 1.0]
        if valid_opps:
            probs = devig_shin((float(closing_odds), *valid_opps))
            fair_prob = round(float(probs[0]), 6)
            clv_pct = calc_fair_clv_pct(taken, fair_prob)
        else:
            fair_prob = None
            clv_pct = round((taken / float(closing_odds) - 1.0) * 100.0, 2)

        self._conn.execute(
            "UPDATE bet_ledger SET closing_odds = ?, closing_fair_prob = ?, clv_pct = ? WHERE bet_id = ?",
            (round(float(closing_odds), 3), fair_prob, clv_pct, int(bet_id)),
        )
        self._conn.commit()
        self.sync_to_cloud()

    def delete_bet(self, bet_id: int) -> None:
        row = self._conn.execute("SELECT match_key FROM bet_ledger WHERE bet_id = ?", (int(bet_id),)).fetchone()
        self._conn.execute("DELETE FROM bet_ledger WHERE bet_id = ?", (int(bet_id),))
        self._conn.commit()
        if self.cloud_sync and row is not None:
            from .cloud_sync import record_local_deleted_key

            record_local_deleted_key(self.db_path.parent, str(row["match_key"]))
            self.sync_to_cloud()

    def settle_bet_by_score(
        self,
        bet_id: int,
        home_goals: int,
        away_goals: int,
        ht_home_goals: int | None = None,
        ht_away_goals: int | None = None,
    ) -> bool:
        """按手动录入的完场比分直接计算红黑与盈亏并更新账本。"""
        row = self._conn.execute("SELECT * FROM bet_ledger WHERE bet_id = ?", (int(bet_id),)).fetchone()
        if row is None:
            return False
        res = settle_single_bet(
            market=row["market"],
            selection_code=row["selection_code"],
            line=row["line"],
            taken_odds=float(row["taken_odds"]),
            stake=float(row["stake"]),
            home_goals=int(home_goals),
            away_goals=int(away_goals),
            ht_home_goals=ht_home_goals,
            ht_away_goals=ht_away_goals,
        )
        if res is None:
            return False
        pnl, status_str = res
        ft_str = f"{int(home_goals)}:{int(away_goals)}"
        ht_str = f"{int(ht_home_goals)}:{int(ht_away_goals)}" if (ht_home_goals is not None and ht_away_goals is not None) else None
        now_str = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
        self._conn.execute(
            """
            UPDATE bet_ledger
            SET status = ?, pnl = ?, final_score = ?, ht_score = ?, settled_at = ?
            WHERE bet_id = ?
            """,
            (status_str, pnl, ft_str, ht_str, now_str, int(bet_id)),
        )
        self._conn.commit()
        self.sync_to_cloud()
        return True

    def auto_settle_pending_bets(self) -> dict[str, int]:
        """扫描所有 `PENDING` 待结算注单，跨库（含中英双语队名自动桥接）匹配完场比分并自动批改红黑！"""
        pendings = self._conn.execute("SELECT * FROM bet_ledger WHERE status = 'PENDING'").fetchall()
        if not pendings:
            return {"checked": 0, "settled": 0}

        # 读取近 60 天内或最早待结单前 3 天起的全部完场比赛
        min_ko = min(datetime.fromisoformat(r["kickoff_time"]) for r in pendings)
        cutoff_str = (min_ko.date().isoformat())[:8] + "01"
        fin_rows = self._conn.execute(
            """
            SELECT kickoff_time, home_team, away_team, home_goals, away_goals,
                   ht_home_goals, ht_away_goals, market_close_odds
            FROM matches
            WHERE kickoff_time >= ?
              AND home_goals IS NOT NULL AND away_goals IS NOT NULL
            """,
            (cutoff_str,),
        ).fetchall()

        # 建立多别名索引 {(team_h, team_a): [(date, hg, ag, hth, hta, mc), ...]}
        match_idx: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
        for fr in fin_rows:
            dt = datetime.fromisoformat(fr["kickoff_time"]).date()
            h_raw = str(fr["home_team"]).strip()
            a_raw = str(fr["away_team"]).strip()
            mc = json.loads(fr["market_close_odds"] or "{}")
            pack = (
                dt,
                int(fr["home_goals"]),
                int(fr["away_goals"]),
                fr["ht_home_goals"],
                fr["ht_away_goals"],
                mc,
            )
            h_variants = {h_raw}
            a_variants = {a_raw}
            if h_raw in SPORTTERY_CN_TO_FD_EN:
                h_variants.add(SPORTTERY_CN_TO_FD_EN[h_raw])
            if h_raw in FD_EN_TO_SPORTTERY_CN:
                h_variants.add(FD_EN_TO_SPORTTERY_CN[h_raw])
            if a_raw in SPORTTERY_CN_TO_FD_EN:
                a_variants.add(SPORTTERY_CN_TO_FD_EN[a_raw])
            if a_raw in FD_EN_TO_SPORTTERY_CN:
                a_variants.add(FD_EN_TO_SPORTTERY_CN[a_raw])

            for hv in h_variants:
                for av in a_variants:
                    match_idx.setdefault((hv, av), []).append(pack)

        # 同时从账本自身已结算同场兄弟注单继承完场/半场比分（避免同一场比赛一条已结、另一条因接口瞬时波动漏结）
        sib_rows = self._conn.execute(
            """
            SELECT kickoff_time, home_team, away_team, final_score, ht_score
            FROM bet_ledger
            WHERE kickoff_time >= ? AND final_score IS NOT NULL AND final_score LIKE '%:%'
            """,
            (cutoff_str,),
        ).fetchall()
        for sr in sib_rows:
            try:
                s_dt = datetime.fromisoformat(str(sr["kickoff_time"])).date()
                hg_s, ag_s = [int(x) for x in str(sr["final_score"]).split(":", 1)]
                hth_s = hta_s = None
                if sr["ht_score"] and ":" in str(sr["ht_score"]):
                    hth_s, hta_s = [int(x) for x in str(sr["ht_score"]).split(":", 1)]
                match_idx.setdefault((str(sr["home_team"]).strip(), str(sr["away_team"]).strip()), []).append(
                    (s_dt, hg_s, ag_s, hth_s, hta_s, {})
                )
            except Exception:
                continue

        settled_cnt = 0
        now_str = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")

        for b in pendings:
            b_date = datetime.fromisoformat(b["kickoff_time"]).date()
            cands = [
                c
                for c in match_idx.get((str(b["home_team"]).strip(), str(b["away_team"]).strip()), [])
                if abs((b_date - c[0]).days) <= 2
            ]
            # 优先选用带完整半场比分 (ht_home_goals IS NOT NULL) 的赛果记录，确保半全场注单顺利批改
            cands.sort(key=lambda c: (c[3] is None or c[4] is None, abs((b_date - c[0]).days)))
            hit = cands[0] if cands else None
            if hit is None:
                continue

            _, hg, ag, hth, hta, mc = hit
            res = settle_single_bet(
                market=b["market"],
                selection_code=b["selection_code"],
                line=b["line"],
                taken_odds=float(b["taken_odds"]),
                stake=float(b["stake"]),
                home_goals=hg,
                away_goals=ag,
                ht_home_goals=hth,
                ht_away_goals=hta,
            )
            if res is None:
                continue

            pnl, status_str = res
            close_o = b["closing_odds"]
            close_fp = b["closing_fair_prob"]
            clv_p = b["clv_pct"]

            # 若该完场比赛自带多向收盘赔率（1X2 / 同盘亚盘 / 同盘大小球）且账本尚未完成去水，按 Shin 去水自动补齐收盘公平 CLV！
            if close_fp is None:
                extracted = _extract_closing_fair_from_mc_dict(b["market"], b["selection_code"], b["line"], mc)
                if extracted is not None:
                    co_cand, fp_cand = extracted
                    close_o = round(co_cand, 3)
                    close_fp = round(fp_cand, 6)
                    clv_p = calc_fair_clv_pct(float(b["taken_odds"]), fp_cand)

            ft_str = f"{hg}:{ag}"
            ht_str = f"{hth}:{hta}" if (hth is not None and hta is not None) else None
            self._conn.execute(
                """
                UPDATE bet_ledger
                SET status = ?, pnl = ?, final_score = ?, ht_score = ?,
                    closing_odds = ?, closing_fair_prob = ?, clv_pct = ?, settled_at = ?
                WHERE bet_id = ?
                """,
                (status_str, pnl, ft_str, ht_str, close_o, close_fp, clv_p, now_str, int(b["bet_id"])),
            )
            settled_cnt += 1

        if settled_cnt > 0:
            self._conn.commit()
            self.sync_to_cloud()
        return {"checked": len(pendings), "settled": settled_cnt}

    def backfill_historical_fair_clv(self, sync_cloud: bool = True) -> int:
        """幂等回填历史已结订单的去水收盘公平概率 `closing_fair_prob` 并按 Shin 去水重算 `clv_pct`。

        仅当 `matches.market_close_odds` 存在完整多向收盘盘口时才写入去水公平概率；
        缺少对手盘的单边历史订单保持 `closing_fair_prob = NULL`，严禁混入未去水 `1 / closing_odds`。
        """
        targets = self._conn.execute(
            "SELECT * FROM bet_ledger WHERE status != 'PENDING' AND closing_fair_prob IS NULL"
        ).fetchall()
        if not targets:
            return 0

        has_matches = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='matches'"
        ).fetchone()
        if not has_matches:
            return 0

        valid_kos = []
        for r in targets:
            try:
                valid_kos.append(datetime.fromisoformat(str(r["kickoff_time"])))
            except Exception:
                continue
        if not valid_kos:
            return 0

        cutoff_str = (min(valid_kos).date() - timedelta(days=3)).isoformat()
        match_rows = self._conn.execute(
            """
            SELECT kickoff_time, home_team, away_team, market_close_odds
            FROM matches
            WHERE kickoff_time >= ?
              AND market_close_odds IS NOT NULL
              AND market_close_odds != '{}'
            """,
            (cutoff_str,),
        ).fetchall()
        if not match_rows:
            return 0

        mc_idx: dict[tuple[str, str], list[tuple[Any, dict[str, Any]]]] = {}
        for mr in match_rows:
            try:
                dt = datetime.fromisoformat(str(mr["kickoff_time"])).date()
                mc = json.loads(mr["market_close_odds"] or "{}")
            except Exception:
                continue
            if not isinstance(mc, dict) or not mc:
                continue
            h_raw = str(mr["home_team"]).strip()
            a_raw = str(mr["away_team"]).strip()
            h_variants = {h_raw}
            a_variants = {a_raw}
            if h_raw in SPORTTERY_CN_TO_FD_EN:
                h_variants.add(SPORTTERY_CN_TO_FD_EN[h_raw])
            if h_raw in FD_EN_TO_SPORTTERY_CN:
                h_variants.add(FD_EN_TO_SPORTTERY_CN[h_raw])
            if a_raw in SPORTTERY_CN_TO_FD_EN:
                a_variants.add(SPORTTERY_CN_TO_FD_EN[a_raw])
            if a_raw in FD_EN_TO_SPORTTERY_CN:
                a_variants.add(FD_EN_TO_SPORTTERY_CN[a_raw])

            for hv in h_variants:
                for av in a_variants:
                    mc_idx.setdefault((hv, av), []).append((dt, mc))

        updated = 0
        for b in targets:
            try:
                b_date = datetime.fromisoformat(str(b["kickoff_time"])).date()
            except Exception:
                continue
            cands = [
                item
                for item in mc_idx.get((str(b["home_team"]).strip(), str(b["away_team"]).strip()), [])
                if abs((b_date - item[0]).days) <= 2
            ]
            cands.sort(key=lambda item: abs((b_date - item[0]).days))
            for _, mc in cands:
                extracted = _extract_closing_fair_from_mc_dict(b["market"], b["selection_code"], b["line"], mc)
                if extracted is not None:
                    co_cand, fp_cand = extracted
                    new_clv = calc_fair_clv_pct(float(b["taken_odds"]), fp_cand)
                    self._conn.execute(
                        "UPDATE bet_ledger SET closing_odds = ?, closing_fair_prob = ?, clv_pct = ? WHERE bet_id = ?",
                        (round(co_cand, 3), round(fp_cand, 6), new_clv, int(b["bet_id"])),
                    )
                    updated += 1
                    break

        if updated > 0:
            self._conn.commit()
            if sync_cloud:
                self.sync_to_cloud()
        return updated

    def refresh_closing_odds_from_live_cache(self, data_dir: str | Path) -> int:
        """利用本地缓存的最新 Pinnacle 全向盘口 (`the_odds_api_cache.json`) 自动按 Shin 去水刷新临场收盘公平概率与 CLV%。"""
        from ..data.odds_autofill import TheOddsAPIClient

        rows = self._conn.execute(
            "SELECT bet_id, kickoff_time, home_team, away_team, market, selection_code, line, taken_odds "
            "FROM bet_ledger "
            "WHERE status = 'PENDING' OR closing_odds IS NULL "
            "ORDER BY kickoff_time DESC LIMIT 120"
        ).fetchall()
        if not rows:
            return 0

        client = TheOddsAPIClient(data_dir=data_dir)
        updated = 0
        for r in rows:
            try:
                bet_ko = datetime.fromisoformat(str(r["kickoff_time"]))
            except Exception:
                bet_ko = None
            bundle = client.lookup_cached_only(r["home_team"], r["away_team"], expected_kickoff=bet_ko)
            if bundle is None or not bundle.has_any:
                continue

            extracted = _extract_closing_fair_from_live_bundle(
                r["market"],
                r["selection_code"],
                r["line"],
                bundle,
            )
            if extracted is not None:
                co, fair_prob = extracted
                clv_pct = calc_fair_clv_pct(float(r["taken_odds"]), fair_prob)
                self._conn.execute(
                    "UPDATE bet_ledger SET closing_odds = ?, closing_fair_prob = ?, clv_pct = ? WHERE bet_id = ?",
                    (round(float(co), 3), round(float(fair_prob), 6), clv_pct, int(r["bet_id"])),
                )
                updated += 1

        if updated > 0:
            self._conn.commit()
            self.sync_to_cloud()
        return updated

    def list_pending_dicts(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM bet_ledger WHERE status = 'PENDING' ORDER BY kickoff_time DESC, bet_id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def import_from_dataframe(self, df: pd.DataFrame) -> dict[str, int]:
        """从导出的实盘账本 CSV 幂等恢复注单记录（自动按时间+对阵+玩法+方向+赔率去重）。"""
        req_cols = {"kickoff_time", "home_team", "away_team", "market", "selection_code", "taken_odds"}
        if df.empty or not req_cols.issubset(df.columns):
            return {"inserted": 0, "skipped": len(df)}

        existing = {
            (
                str(r["kickoff_time"])[:16],
                str(r["home_team"]).strip(),
                str(r["away_team"]).strip(),
                str(r["market"]).lower(),
                str(r["selection_code"]).strip(),
                round(float(r["taken_odds"]), 3),
            )
            for r in self._conn.execute(
                "SELECT kickoff_time, home_team, away_team, market, selection_code, taken_odds FROM bet_ledger"
            ).fetchall()
        }

        inserted = 0
        skipped = 0
        for _, row in df.iterrows():
            ko_raw = str(row.get("kickoff_time") or "").strip()
            h = str(row.get("home_team") or "").strip()
            a = str(row.get("away_team") or "").strip()
            mkt = str(row.get("market") or "").lower().strip()
            code = str(row.get("selection_code") or "").strip()
            try:
                taken = float(row.get("taken_odds"))
            except (TypeError, ValueError):
                skipped += 1
                continue
            if not (ko_raw and h and a and mkt and code) or taken <= 1.0:
                skipped += 1
                continue

            sig = (ko_raw[:16], h, a, mkt, code, round(taken, 3))
            if sig in existing:
                skipped += 1
                continue
            existing.add(sig)

            ln = _parse_line_value(row.get("line"))
            prob = float(row["model_prob"]) if pd.notna(row.get("model_prob")) else round(1.0 / taken, 4)
            raw_mp = float(row["raw_model_prob"]) if pd.notna(row.get("raw_model_prob")) else None
            mkt_fp = float(row["market_fair_prob"]) if pd.notna(row.get("market_fair_prob")) else None
            fair = float(row["fair_odds"]) if pd.notna(row.get("fair_odds")) else round(taken, 3)
            ev_p = float(row["ev_at_placement"]) if pd.notna(row.get("ev_at_placement")) else round(prob * taken - 1.0, 4)
            co = float(row["closing_odds"]) if pd.notna(row.get("closing_odds")) else None
            cfp = float(row["closing_fair_prob"]) if pd.notna(row.get("closing_fair_prob")) else None
            if cfp is not None:
                clv: float | None = calc_fair_clv_pct(taken, cfp)
            else:
                clv = float(row["clv_pct"]) if pd.notna(row.get("clv_pct")) else None
            stk = float(row["stake"]) if pd.notna(row.get("stake")) else 100.0
            tier_in = str(row.get("execution_tier") or "").strip().upper() if pd.notna(row.get("execution_tier")) else ""
            tier_v = tier_in if tier_in in VALID_EXECUTION_TIERS else classify_execution_tier(mkt)
            raw_status = str(row.get("status") or "PENDING").strip() or "PENDING"
            norm_st = normalize_bet_status(raw_status)
            status = norm_st if norm_st in ALL_VALID_STATUSES else raw_status
            pnl_v = float(row["pnl"]) if pd.notna(row.get("pnl")) else None
            fs_v = str(row["final_score"]).strip() if pd.notna(row.get("final_score")) else None
            hs_v = str(row["ht_score"]).strip() if pd.notna(row.get("ht_score")) else None
            set_at = str(row["settled_at"]).strip() if pd.notna(row.get("settled_at")) else None
            notes = str(row["notes"]) if pd.notna(row.get("notes")) else "账本备份恢复"
            m_key = str(row["match_key"]).strip() if pd.notna(row.get("match_key")) else ""
            if not m_key:
                try:
                    m_key = build_bet_match_key(datetime.fromisoformat(ko_raw), h, a, mkt, code, ln)
                except Exception:
                    m_key = f"{ko_raw[:10]}::{h}::{a}::{mkt}::{code}::none"

            self._conn.execute(
                """
                INSERT INTO bet_ledger (
                    created_at, match_key, kickoff_time, league_pool, competition, home_team, away_team,
                    market, selection_code, selection_label, line, raw_model_prob, market_fair_prob,
                    model_prob, fair_odds, taken_odds, ev_at_placement, closing_odds, closing_fair_prob,
                    clv_pct, stake, execution_tier, status, pnl, final_score, ht_score, settled_at, notes
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(row.get("created_at") or bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")),
                    m_key,
                    ko_raw,
                    str(row.get("league_pool") or "GLOBAL_CLUB"),
                    str(row.get("competition") or "足彩"),
                    h,
                    a,
                    mkt,
                    code,
                    str(row.get("selection_label") or code),
                    ln,
                    raw_mp,
                    mkt_fp,
                    prob,
                    fair,
                    taken,
                    ev_p,
                    co,
                    cfp,
                    clv,
                    stk,
                    tier_v,
                    status,
                    pnl_v,
                    fs_v,
                    hs_v,
                    set_at,
                    notes,
                ),
            )
            inserted += 1

        if inserted > 0:
            self._conn.commit()
            self.sync_to_cloud()
        return {"inserted": inserted, "skipped": skipped}

    def list_dataframe(self) -> pd.DataFrame:
        rows = self._conn.execute("SELECT * FROM bet_ledger ORDER BY kickoff_time DESC, bet_id DESC").fetchall()
        if not rows:
            return pd.DataFrame()
        return pd.DataFrame([dict(r) for r in rows])

    def get_summary(self, execution_tier: str | None = None) -> LedgerSummary:
        raw_df = self.list_dataframe()
        if raw_df.empty:
            return LedgerSummary(0, 0, 0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0)

        df = self._prepare_and_filter_df(raw_df, execution_tier=execution_tier)
        if df.empty:
            return LedgerSummary(0, 0, 0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0)

        total_bets = len(df)
        pending_df = df[df["_norm_status"] == "PENDING"]
        void_df = df[df["_norm_status"] == "VOID"]
        settled_df = df[df["_norm_status"].isin(SETTLED_STATUSES)]
        active_df = df[df["_norm_status"] != "VOID"]

        settled_bets = len(settled_df)
        pending_bets = len(pending_df)
        void_bets = len(void_df)

        full_win_c = int((settled_df["_norm_status"] == "WIN").sum())
        half_win_c = int((settled_df["_norm_status"] == "HALF_WIN").sum())
        push_c = int((settled_df["_norm_status"] == "PUSH").sum())
        half_loss_c = int((settled_df["_norm_status"] == "HALF_LOSS").sum())
        full_loss_c = int((settled_df["_norm_status"] == "LOSS").sum())

        if full_win_c + half_win_c + push_c + half_loss_c + full_loss_c != settled_bets:
            raise AssertionError(
                f"五态已结单数不闭合: WIN({full_win_c})+HALF_WIN({half_win_c})+PUSH({push_c})"
                f"+HALF_LOSS({half_loss_c})+LOSS({full_loss_c}) != settled_bets({settled_bets})"
            )
        if settled_bets + pending_bets + void_bets != total_bets:
            raise AssertionError(
                f"总注单数不闭合: settled({settled_bets})+pending({pending_bets})+void({void_bets}) != total({total_bets})"
            )

        # 拆半等效净胜率：赢半计 0.5 胜 / 0.5 有效场，输半计 0 胜 / 0.5 有效场，走水与 VOID 不计入有效分母
        eff_wins = float(full_win_c) + 0.5 * float(half_win_c)
        eff_losses = float(full_loss_c) + 0.5 * float(half_loss_c)
        denom_wl = eff_wins + eff_losses
        hit_rate = (eff_wins / denom_wl * 100.0) if denom_wl > 0 else 0.0

        # VOID 异常单严格排除在 settled_bets、流水、平注/动态 ROI 与场次统计之外
        tot_staked = float(active_df["stake"].sum()) if not active_df.empty else 0.0
        set_staked = float(settled_df["stake"].sum()) if settled_bets > 0 else 0.0
        net_pnl = float(settled_df["pnl"].fillna(0.0).sum()) if settled_bets > 0 else 0.0
        dyn_roi = (net_pnl / set_staked * 100.0) if set_staked > 0 else 0.0

        if settled_bets > 0:
            flat_units = sum(
                _compute_flat_unit_pnl(st_code, float(od_val))
                for st_code, od_val in zip(settled_df["_norm_status"], settled_df["taken_odds"])
            )
            flat_roi = flat_units / settled_bets * 100.0
        else:
            flat_units = 0.0
            flat_roi = 0.0

        avg_ev = float(active_df["ev_at_placement"].mean() * 100.0) if not active_df.empty else 0.0

        uniq_total = int(active_df["_fixture_uid"].nunique()) if not active_df.empty else 0
        uniq_settled = int(settled_df["_fixture_uid"].nunique()) if settled_bets > 0 else 0
        uniq_pending = int(pending_df["_fixture_uid"].nunique()) if pending_bets > 0 else 0

        # 严禁去水/未去水口径混算：顶部平均去水 CLV% 仅基于已完成去水（closing_fair_prob 非空）的订单计算
        fair_clv_df = active_df[active_df["closing_fair_prob"].notna()]
        clv_n = len(fair_clv_df)
        if clv_n > 0:
            fair_clv_vals = (
                fair_clv_df["taken_odds"].astype(float) * fair_clv_df["closing_fair_prob"].astype(float) - 1.0
            ) * 100.0
            avg_clv = float(fair_clv_vals.mean())
            pos_clv_rate = float((fair_clv_vals > 0).mean() * 100.0)
        else:
            avg_clv = 0.0
            pos_clv_rate = 0.0
        raw_clv_only_n = int((active_df["closing_fair_prob"].isna() & active_df["closing_odds"].notna()).sum())

        return LedgerSummary(
            total_bets=total_bets,
            settled_bets=settled_bets,
            pending_bets=pending_bets,
            win_count=eff_wins,
            loss_count=eff_losses,
            push_count=push_c,
            hit_rate_pct=round(hit_rate, 1),
            total_staked=round(tot_staked, 1),
            settled_staked=round(set_staked, 1),
            net_pnl=round(net_pnl, 2),
            roi_pct=round(dyn_roi, 2),
            avg_ev_pct=round(avg_ev, 2),
            clv_tracked_count=clv_n,
            avg_clv_pct=round(avg_clv, 2),
            positive_clv_rate_pct=round(pos_clv_rate, 1),
            void_bets=void_bets,
            full_win_count=full_win_c,
            half_win_count=half_win_c,
            half_loss_count=half_loss_c,
            full_loss_count=full_loss_c,
            unique_matches_total=uniq_total,
            unique_matches_settled=uniq_settled,
            unique_matches_pending=uniq_pending,
            dynamic_roi_pct=round(dyn_roi, 2),
            flat_roi_pct=round(flat_roi, 2),
            flat_net_units=round(flat_units, 2),
            raw_clv_only_count=raw_clv_only_n,
        )
