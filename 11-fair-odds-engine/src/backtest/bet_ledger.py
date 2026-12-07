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
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from typing import Any

import pandas as pd

from ..data.schema import bjt_now_naive
from ..data.understat_xg import SPORTTERY_CN_TO_FD_EN
from ..pricing.asian_handicap import settle_asian_handicap, settle_totals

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
    model_prob REAL NOT NULL,
    fair_odds REAL NOT NULL,
    taken_odds REAL NOT NULL,
    ev_at_placement REAL NOT NULL,
    closing_odds REAL,
    clv_pct REAL,
    stake REAL NOT NULL,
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

FD_EN_TO_SPORTTERY_CN: dict[str, str] = {en: cn for cn, en in reversed(list(SPORTTERY_CN_TO_FD_EN.items()))}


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
    """实盘账本核心统计指标汇总。"""

    total_bets: int
    settled_bets: int
    pending_bets: int
    win_count: float       # 全赢计 1.0，赢半计 0.5
    loss_count: float      # 全输计 1.0，输半计 0.5
    push_count: int
    hit_rate_pct: float
    total_staked: float
    settled_staked: float
    net_pnl: float
    roi_pct: float
    avg_ev_pct: float
    clv_tracked_count: int
    avg_clv_pct: float
    positive_clv_rate_pct: float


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
        self._conn.executescript(LEDGER_SCHEMA_SQL)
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
    ) -> int:
        """记录单笔实盘/模拟注单，返回 `bet_id`。同场同玩法同盘口若仍未结算则平滑更新赔率与注额。"""
        ln_val = _parse_line_value(line)
        m_key = build_bet_match_key(kickoff_time, home_team, away_team, market, selection_code, ln_val)
        now_str = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
        ko_str = kickoff_time.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
        ev_val = float(model_prob) * float(taken_odds) - 1.0
        eff_stake = max(10.0, round(float(stake), 1)) if float(stake) > 0 else 100.0

        existing = self._conn.execute(
            "SELECT bet_id, status FROM bet_ledger WHERE match_key = ?",
            (m_key,),
        ).fetchone()

        if existing is not None:
            if overwrite_if_pending and existing["status"] == "PENDING":
                self._conn.execute(
                    """
                    UPDATE bet_ledger
                    SET model_prob = ?, fair_odds = ?, taken_odds = ?, ev_at_placement = ?,
                        stake = ?, notes = COALESCE(NULLIF(?, ''), notes)
                    WHERE bet_id = ?
                    """,
                    (
                        round(float(model_prob), 4),
                        round(float(fair_odds), 3),
                        round(float(taken_odds), 3),
                        round(ev_val, 4),
                        eff_stake,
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
                model_prob, fair_odds, taken_odds, ev_at_placement, stake, status, notes
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'PENDING',?)
            """,
            (
                m_key,
                now_str,
                ko_str,
                league_pool,
                competition,
                home_team.strip(),
                away_team.strip(),
                market.lower(),
                selection_code,
                selection_label,
                ln_val,
                round(float(model_prob), 4),
                round(float(fair_odds), 3),
                round(float(taken_odds), 3),
                round(ev_val, 4),
                eff_stake,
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
        """批量高速写入多条高信心预测/注单，最后统一触发一次云端 Gist 同步，避免逐条网络往返卡顿。"""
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
                sync_cloud=False,
            )
            count += 1
        if self.cloud_sync and count > 0:
            self.sync_to_cloud()
        return count

    def get_category_accuracy_stats(self) -> list[dict[str, Any]]:
        """按玩法类别（胜平负/亚盘/让球/大小球/总进球/半全场/精确比分）统计预测准确率、理论期望对比与 ROI。"""
        df = self.list_dataframe()
        if df.empty:
            return []

        order_keys = list(MARKET_DISPLAY_META.keys())
        present = [m for m in order_keys if m in set(df["market"].str.lower())]
        for extra_m in sorted(set(df["market"].str.lower()) - set(order_keys)):
            present.append(extra_m)

        stats: list[dict[str, Any]] = []
        for mkt in present:
            sub = df[df["market"].str.lower() == mkt]
            tot = len(sub)
            pend = int((sub["status"] == "PENDING").sum())
            settled = sub[sub["status"].isin(["WIN", "HALF_WIN", "PUSH", "HALF_LOSS", "LOSS"])]
            n_set = len(settled)
            win_c = float((settled["status"] == "WIN").sum() + 0.5 * (settled["status"] == "HALF_WIN").sum())
            loss_c = float((settled["status"] == "LOSS").sum() + 0.5 * (settled["status"] == "HALF_LOSS").sum())
            push_c = int((settled["status"] == "PUSH").sum())
            denom = win_c + loss_c
            hit_pct = round(win_c / denom * 100.0, 1) if denom > 0 else None
            exp_pct = round(float(settled["model_prob"].mean()) * 100.0, 1) if n_set > 0 else round(float(sub["model_prob"].mean()) * 100.0, 1)
            diff_pct = round(hit_pct - exp_pct, 1) if hit_pct is not None else None
            staked_s = float(settled["stake"].sum()) if n_set > 0 else 0.0
            pnl_s = float(settled["pnl"].fillna(0.0).sum()) if n_set > 0 else 0.0
            roi_pct = round(pnl_s / staked_s * 100.0, 1) if staked_s > 0 else 0.0
            cn_name, icon = MARKET_DISPLAY_META.get(mkt, (mkt.upper(), "📊"))
            stats.append(
                {
                    "market": mkt,
                    "name": cn_name,
                    "icon": icon,
                    "total": tot,
                    "settled": n_set,
                    "pending": pend,
                    "wins": win_c,
                    "pushes": push_c,
                    "losses": loss_c,
                    "hit_rate_pct": hit_pct,
                    "expected_pct": exp_pct,
                    "edge_vs_expected_pct": diff_pct,
                    "net_pnl": round(pnl_s, 1),
                    "roi_pct": roi_pct,
                }
            )
        return stats

    def update_closing_odds(self, bet_id: int, closing_odds: float) -> None:
        """更新指定注单的临场收盘赔率并重算 CLV% (`taken_odds / closing_odds - 1`)。"""
        if closing_odds <= 1.0:
            return
        row = self._conn.execute("SELECT taken_odds FROM bet_ledger WHERE bet_id = ?", (bet_id,)).fetchone()
        if row is None:
            return
        taken = float(row["taken_odds"])
        clv_pct = round((taken / float(closing_odds) - 1.0) * 100.0, 2)
        self._conn.execute(
            "UPDATE bet_ledger SET closing_odds = ?, clv_pct = ? WHERE bet_id = ?",
            (round(float(closing_odds), 3), clv_pct, bet_id),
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
            clv_p = b["clv_pct"]

            # 若该完场比赛自带 Pinnacle / 体彩收盘欧赔且账本尚未填入收盘线，自动补齐 1X2 收盘 CLV！
            if close_o is None and b["market"] == "1x2":
                pin_1x2 = mc.get("pinnacle_1x2") or mc.get("sporttery_1x2")
                if isinstance(pin_1x2, dict):
                    key_map = {"H": "h", "D": "d", "A": "a"}
                    co_cand = pin_1x2.get(key_map.get(str(b["selection_code"]).upper(), ""))
                    if co_cand and float(co_cand) > 1.0:
                        close_o = round(float(co_cand), 3)
                        clv_p = round((float(b["taken_odds"]) / close_o - 1.0) * 100.0, 2)

            ft_str = f"{hg}:{ag}"
            ht_str = f"{hth}:{hta}" if (hth is not None and hta is not None) else None
            self._conn.execute(
                """
                UPDATE bet_ledger
                SET status = ?, pnl = ?, final_score = ?, ht_score = ?,
                    closing_odds = ?, clv_pct = ?, settled_at = ?
                WHERE bet_id = ?
                """,
                (status_str, pnl, ft_str, ht_str, close_o, clv_p, now_str, int(b["bet_id"])),
            )
            settled_cnt += 1

        if settled_cnt > 0:
            self._conn.commit()
            self.sync_to_cloud()
        return {"checked": len(pendings), "settled": settled_cnt}

    def refresh_closing_odds_from_live_cache(self, data_dir: str | Path) -> int:
        """利用本地缓存的最新 Pinnacle 盘口 (`the_odds_api_cache.json`) 自动刷新待赛及近期注单的临场收盘赔率与 CLV%。"""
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
            mkt = str(r["market"]).lower()
            code = str(r["selection_code"])
            ln = r["line"]
            co: float | None = None

            if mkt == "1x2" and bundle.live_1x2:
                idx = {"H": 0, "D": 1, "A": 2}.get(code.upper())
                if idx is not None:
                    co = bundle.live_1x2[idx]
            elif mkt == "ah" and bundle.live_ah_line is not None and bundle.live_ah_odds and ln is not None:
                # 仅当收盘亚盘线与下注亚盘线一致时才可直接计算同盘口水位 CLV
                side_ln = bundle.live_ah_line if code.lower() == "home" else -bundle.live_ah_line
                if abs(float(ln) - float(side_ln)) < 1e-6:
                    co = bundle.live_ah_odds[0 if code.lower() == "home" else 1]
            elif mkt == "ou" and bundle.live_ou_line is not None and bundle.live_ou_odds and ln is not None:
                if abs(float(ln) - float(bundle.live_ou_line)) < 1e-6:
                    co = bundle.live_ou_odds[0 if code.lower() == "over" else 1]

            if co is not None and co > 1.0:
                clv_pct = round((float(r["taken_odds"]) / float(co) - 1.0) * 100.0, 2)
                self._conn.execute(
                    "UPDATE bet_ledger SET closing_odds = ?, clv_pct = ? WHERE bet_id = ?",
                    (round(float(co), 3), clv_pct, int(r["bet_id"])),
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
            fair = float(row["fair_odds"]) if pd.notna(row.get("fair_odds")) else round(taken, 3)
            ev_p = float(row["ev_at_placement"]) if pd.notna(row.get("ev_at_placement")) else round(prob * taken - 1.0, 4)
            co = float(row["closing_odds"]) if pd.notna(row.get("closing_odds")) else None
            clv = float(row["clv_pct"]) if pd.notna(row.get("clv_pct")) else None
            stk = float(row["stake"]) if pd.notna(row.get("stake")) else 100.0
            status = str(row.get("status") or "PENDING").strip() or "PENDING"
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
                    market, selection_code, selection_label, line, model_prob, fair_odds,
                    taken_odds, ev_at_placement, closing_odds, clv_pct, stake, status,
                    pnl, final_score, ht_score, settled_at, notes
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
                    prob,
                    fair,
                    taken,
                    ev_p,
                    co,
                    clv,
                    stk,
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

    def get_summary(self) -> LedgerSummary:
        df = self.list_dataframe()
        if df.empty:
            return LedgerSummary(0, 0, 0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0)

        total_bets = len(df)
        pending_df = df[df["status"] == "PENDING"]
        settled_df = df[df["status"].isin(["WIN", "HALF_WIN", "PUSH", "HALF_LOSS", "LOSS"])]
        settled_bets = len(settled_df)
        pending_bets = len(pending_df)

        win_c = float((settled_df["status"] == "WIN").sum() + 0.5 * (settled_df["status"] == "HALF_WIN").sum())
        loss_c = float((settled_df["status"] == "LOSS").sum() + 0.5 * (settled_df["status"] == "HALF_LOSS").sum())
        push_c = int((settled_df["status"] == "PUSH").sum())
        denom_wl = win_c + loss_c
        hit_rate = (win_c / denom_wl * 100.0) if denom_wl > 0 else 0.0

        tot_staked = float(df["stake"].sum())
        set_staked = float(settled_df["stake"].sum()) if settled_bets > 0 else 0.0
        net_pnl = float(settled_df["pnl"].fillna(0.0).sum()) if settled_bets > 0 else 0.0
        roi = (net_pnl / set_staked * 100.0) if set_staked > 0 else 0.0
        avg_ev = float(df["ev_at_placement"].mean() * 100.0)

        clv_valid = df[df["clv_pct"].notna()]
        clv_n = len(clv_valid)
        avg_clv = float(clv_valid["clv_pct"].mean()) if clv_n > 0 else 0.0
        pos_clv_rate = float((clv_valid["clv_pct"] > 0).mean() * 100.0) if clv_n > 0 else 0.0

        return LedgerSummary(
            total_bets=total_bets,
            settled_bets=settled_bets,
            pending_bets=pending_bets,
            win_count=win_c,
            loss_count=loss_c,
            push_count=push_c,
            hit_rate_pct=round(hit_rate, 1),
            total_staked=round(tot_staked, 1),
            settled_staked=round(set_staked, 1),
            net_pnl=round(net_pnl, 2),
            roi_pct=round(roi, 2),
            avg_ev_pct=round(avg_ev, 2),
            clv_tracked_count=clv_n,
            avg_clv_pct=round(avg_clv, 2),
            positive_clv_rate_pct=round(pos_clv_rate, 1),
        )
