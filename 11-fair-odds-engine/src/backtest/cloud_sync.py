"""GitHub 私有 Gist 云端双向持久化同步模块（零额外依赖）。

解决 Streamlit Community Cloud 容器休眠重启或代码推送重新部署时，
临时容器磁盘被清空导致 `bet_ledger` 实盘注单与 `the_odds_api_key` 丢失的问题。

支持凭证来源（按优先级）：
1. 环境变量：`FAIR_ODDS_GIST_TOKEN` / `GITHUB_GIST_TOKEN` / `GITHUB_TOKEN`
2. Streamlit Secrets：`st.secrets["FAIR_ODDS_GIST_TOKEN"]` / `GITHUB_GIST_TOKEN` / `GITHUB_TOKEN`
3. 本地运行期配置：`data/raw_live/cloud_sync_config.json`

Gist ID（可选）：
- 可通过 `FAIR_ODDS_GIST_ID` / `GITHUB_GIST_ID` 显式指定；
- 若未指定，将自动查找或创建一个名为 `fair-odds-engine-cloud-sync` 的私有（Secret）Gist 并缓存其 ID。
"""


from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import requests

from ..data.schema import bjt_now_naive

GIST_API_BASE = "https://api.github.com/gists"
GIST_DESCRIPTION = "fair-odds-engine-cloud-sync"
LEDGER_FILENAME = "fair_odds_bet_ledger.json"
CONFIG_FILENAME = "fair_odds_config.json"
FIXTURES_FILENAME = "fair_odds_live_fixtures.json"


@dataclass(frozen=True)
class CloudSyncConfig:
    """云端同步配置。"""

    token: str
    gist_id: str = ""
    source: str = ""

    @property
    def is_enabled(self) -> bool:
        return bool(self.token.strip())


def _get_sync_state_path(data_dir: str | Path) -> Path:
    p = Path(data_dir) / "raw_live"
    p.mkdir(parents=True, exist_ok=True)
    return p / "cloud_sync_config.json"


def _read_local_sync_state(data_dir: str | Path) -> dict[str, Any]:
    cfg_p = _get_sync_state_path(data_dir)
    if not cfg_p.exists():
        return {}
    try:
        obj = json.loads(cfg_p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _write_local_sync_state(data_dir: str | Path, state: dict[str, Any]) -> None:
    cfg_p = _get_sync_state_path(data_dir)
    tmp = cfg_p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_p)


def _clean_github_token(raw: Any) -> str:
    """清洗并校验 GitHub PAT，剔除误带的引号/Bearer前缀，并自动拦截中文占位模板。"""
    s = str(raw or "").strip().strip('"').strip("'").strip()
    for prefix in ("Bearer ", "bearer ", "token ", "Token "):
        if s.startswith(prefix):
            s = s[len(prefix) :].strip()
    while s.startswith("ghp_ghp_"):
        s = "ghp_" + s[len("ghp_ghp_") :]
    while s.startswith("github_pat_github_pat_"):
        s = "github_pat_" + s[len("github_pat_github_pat_") :]
    if not s:
        return ""
    if not s.isascii() or " " in s:
        return ""
    low = s.lower()
    if low in {"your_token", "your_github_token", "ghp_xxx", "github_pat_xxx", "xxx", "none", "null"}:
        return ""
    return s


def _read_secret_or_env(keys: tuple[str, ...], is_token: bool = False) -> tuple[str, str]:
    for k in keys:
        raw_val = os.environ.get(k, "").strip()
        val = _clean_github_token(raw_val) if is_token else raw_val.strip('"').strip("'").strip()
        if val:
            return val, f"env:{k}"
    try:
        import streamlit as st

        for k in keys:
            raw_val = str(st.secrets.get(k, "")).strip()
            val = _clean_github_token(raw_val) if is_token else raw_val.strip('"').strip("'").strip()
            if val:
                return val, f"secrets:{k}"
    except Exception:
        pass
    return "", ""


def resolve_cloud_sync_config(data_dir: str | Path) -> CloudSyncConfig:
    """解析 GitHub Gist 同步凭证；若用户在侧边栏主动覆盖过 Token，优先使用覆盖值以便即时排障。"""
    token_keys = ("FAIR_ODDS_GIST_TOKEN", "GITHUB_GIST_TOKEN", "GITHUB_TOKEN")
    gist_keys = ("FAIR_ODDS_GIST_ID", "GITHUB_GIST_ID")

    local_st = _read_local_sync_state(data_dir)
    local_tok = _clean_github_token(local_st.get("github_token", ""))
    local_gid = str(local_st.get("gist_id", "")).strip()

    if local_st.get("override_token") and local_tok:
        token, src = local_tok, "local_override"
    else:
        token, src = _read_secret_or_env(token_keys, is_token=True)
        if not token and local_tok:
            token, src = local_tok, "local_file"

    gist_id, _ = _read_secret_or_env(gist_keys, is_token=False)
    if not gist_id:
        gist_id = local_gid

    return CloudSyncConfig(token=token, gist_id=gist_id, source=src)


def save_cloud_sync_credentials(data_dir: str | Path, token: str, gist_id: str = "", override: bool = True) -> None:
    """在本地运行目录保存 Gist 同步凭证（并保留已有的删除记录等状态）。"""
    st_obj = _read_local_sync_state(data_dir)
    cleaned = _clean_github_token(token)
    st_obj["github_token"] = cleaned
    st_obj["override_token"] = bool(override and cleaned)
    if gist_id.strip():
        st_obj["gist_id"] = gist_id.strip()
    _write_local_sync_state(data_dir, st_obj)


def get_last_sync_error(data_dir: str | Path) -> str:
    """读取最近一次云同步错误信息（空串代表正常或未触发错误）。"""
    return str(_read_local_sync_state(data_dir).get("last_error", "") or "").strip()


def _record_sync_outcome(data_dir: str | Path, error_msg: str = "") -> None:
    st_obj = _read_local_sync_state(data_dir)
    st_obj["last_error"] = error_msg
    if not error_msg:
        st_obj["last_sync_at"] = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
    _write_local_sync_state(data_dir, st_obj)


def format_github_sync_error(exc: Exception) -> str:
    """将 GitHub API 401/403 等异常转换为清晰可操作的中文排障说明。"""
    msg = str(exc)
    if "401" in msg:
        return (
            "401 认证失败：当前 GITHUB_TOKEN 无效、已过期、或误填了非 GitHub Key "
            "（正确格式应以 ghp_ 或 github_pat_ 开头，请重新生成并在 Secrets 更新）"
        )
    if "403" in msg or "Resource not accessible by personal access token" in msg:
        return (
            "403 权限不足：该 GitHub Token 未开通 Gist 读写权限 "
            "（Classic Token 请勾选 gist；Fine-grained Token 请在 Account permissions 将 Gists 设为 Read and write）"
        )
    return msg


def record_local_deleted_key(data_dir: str | Path, match_key: str) -> None:
    """记录被用户主动删除的注单 match_key，防止重连云端后被旧快照复活。"""
    if not match_key:
        return
    st_obj = _read_local_sync_state(data_dir)
    del_map = st_obj.get("deleted_keys")
    if not isinstance(del_map, dict):
        del_map = {}
    del_map[match_key] = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
    st_obj["deleted_keys"] = del_map
    _write_local_sync_state(data_dir, st_obj)


def clear_local_deleted_key(data_dir: str | Path, match_key: str) -> None:
    """当用户重新录入同一 match_key 时移除其删除墓碑标记。"""
    if not match_key:
        return
    st_obj = _read_local_sync_state(data_dir)
    del_map = st_obj.get("deleted_keys")
    if isinstance(del_map, dict) and match_key in del_map:
        del_map.pop(match_key, None)
        st_obj["deleted_keys"] = del_map
        _write_local_sync_state(data_dir, st_obj)


def _get_local_deleted_keys(data_dir: str | Path) -> dict[str, str]:
    st_obj = _read_local_sync_state(data_dir)
    del_map = st_obj.get("deleted_keys")
    return {str(k): str(v) for k, v in del_map.items()} if isinstance(del_map, dict) else {}


def _gist_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _ensure_gist_id(cfg: CloudSyncConfig, data_dir: str | Path) -> str:
    """若未指定 Gist ID，则自动查找或新建私有 Gist 并缓存 ID。"""
    if cfg.gist_id:
        return cfg.gist_id

    headers = _gist_headers(cfg.token)
    resp = requests.get(f"{GIST_API_BASE}?per_page=100", headers=headers, timeout=10)
    resp.raise_for_status()
    for g in resp.json():
        files = g.get("files") or {}
        if g.get("description") == GIST_DESCRIPTION or LEDGER_FILENAME in files:
            gid = str(g["id"])
            st_obj = _read_local_sync_state(data_dir)
            st_obj["gist_id"] = gid
            _write_local_sync_state(data_dir, st_obj)
            return gid

    init_payload = {
        "description": GIST_DESCRIPTION,
        "public": False,
        "files": {
            LEDGER_FILENAME: {
                "content": json.dumps(
                    {
                        "version": 1,
                        "updated_at": bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        "bets": [],
                        "deleted_keys": {},
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            },
            CONFIG_FILENAME: {
                "content": json.dumps({"the_odds_api_key": ""}, ensure_ascii=False, indent=2)
            },
        },
    }
    create_resp = requests.post(GIST_API_BASE, headers=headers, json=init_payload, timeout=10)
    create_resp.raise_for_status()
    gid = str(create_resp.json()["id"])
    st_obj = _read_local_sync_state(data_dir)
    st_obj["gist_id"] = gid
    _write_local_sync_state(data_dir, st_obj)
    return gid


def _fetch_remote_gist_payload(
    cfg: CloudSyncConfig, data_dir: str | Path
) -> tuple[str, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    gid = _ensure_gist_id(cfg, data_dir)
    resp = requests.get(f"{GIST_API_BASE}/{gid}", headers=_gist_headers(cfg.token), timeout=10)
    if resp.status_code == 404 and not cfg.gist_id:
        # 缓存的 Gist ID 已失效，清除后重新定位/创建
        st_obj = _read_local_sync_state(data_dir)
        st_obj.pop("gist_id", None)
        _write_local_sync_state(data_dir, st_obj)
        gid = _ensure_gist_id(cfg, data_dir)
        resp = requests.get(f"{GIST_API_BASE}/{gid}", headers=_gist_headers(cfg.token), timeout=10)
    resp.raise_for_status()
    files = resp.json().get("files") or {}

    ledger_obj: dict[str, Any] = {"version": 1, "bets": [], "deleted_keys": {}}
    if LEDGER_FILENAME in files and files[LEDGER_FILENAME].get("content"):
        try:
            parsed = json.loads(files[LEDGER_FILENAME]["content"])
            if isinstance(parsed, dict):
                ledger_obj = parsed
        except Exception:
            pass

    cfg_obj: dict[str, Any] = {}
    if CONFIG_FILENAME in files and files[CONFIG_FILENAME].get("content"):
        try:
            parsed_cfg = json.loads(files[CONFIG_FILENAME]["content"])
            if isinstance(parsed_cfg, dict):
                cfg_obj = parsed_cfg
        except Exception:
            pass

    fixtures_list: list[dict[str, Any]] = []
    if FIXTURES_FILENAME in files:
        fx_entry = files[FIXTURES_FILENAME] or {}
        fx_raw = fx_entry.get("content") or ""
        if fx_entry.get("truncated") and fx_entry.get("raw_url"):
            try:
                fx_raw = requests.get(str(fx_entry["raw_url"]), headers=_gist_headers(cfg.token), timeout=10).text
            except Exception:
                pass
        if fx_raw:
            try:
                parsed_fx = json.loads(fx_raw)
                if isinstance(parsed_fx, list):
                    fixtures_list = [x for x in parsed_fx if isinstance(x, dict)]
                elif isinstance(parsed_fx, dict) and isinstance(parsed_fx.get("fixtures"), list):
                    fixtures_list = [x for x in parsed_fx["fixtures"] if isinstance(x, dict)]
            except Exception:
                pass

    return gid, ledger_obj, cfg_obj, fixtures_list


def _merge_fixture_dicts(
    local_fxs: list[dict[str, Any]],
    remote_fxs: list[dict[str, Any]],
    retention_hours: float = 48.0,
) -> list[dict[str, Any]]:
    """无损合并本机与云端 Gist 的国内体彩+雷速待赛盘口快照（自动剔除超过 48h 的过期场次）。"""
    cutoff_iso = (bjt_now_naive() - timedelta(hours=retention_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    merged_by_key: dict[str, dict[str, Any]] = {}

    # 云端先进，本机在后；非空赔率与雷速情报字段双向互补
    for item in list(remote_fxs) + list(local_fxs):
        if not isinstance(item, dict):
            continue
        ko = str(item.get("kickoff_time") or "").strip()
        if not ko or ko < cutoff_iso:
            continue
        h = str(item.get("home_team") or "").strip()
        a = str(item.get("away_team") or "").strip()
        if not h or not a:
            continue
        k = f"{ko[:16]}|{h}|{a}"
        if k not in merged_by_key:
            merged_by_key[k] = dict(item)
        else:
            cur = merged_by_key[k]
            for fld in ("had_odds", "hhad_line", "hhad_odds", "ou25_implied_odds", "hafu_odds", "ttg_odds", "leisu_intel", "home_rank", "away_rank"):
                val = item.get(fld)
                if val not in (None, "", [], {}):
                    cur[fld] = val
            if str(item.get("match_id", "")).startswith("JC_"):
                cur["match_id"] = item["match_id"]
                cur["match_num_str"] = item.get("match_num_str") or cur.get("match_num_str", "")
            if "体彩" in str(cur.get("source_tag", "")) and ("雷速" in str(item.get("source_tag", "")) or cur.get("leisu_intel")):
                cur["source_tag"] = "体彩+雷速"

    return sorted(merged_by_key.values(), key=lambda x: (str(x.get("kickoff_time", "")), str(x.get("match_id", ""))))


def _read_all_local_bets(db_path: str | Path) -> list[dict[str, Any]]:
    from .bet_ledger import ensure_ledger_schema

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        ensure_ledger_schema(conn)
        rows = conn.execute("SELECT * FROM bet_ledger ORDER BY kickoff_time ASC, bet_id ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("bet_id", None)
            out.append(d)
        return out
    finally:
        conn.close()


def _bets_signature(bets: list[dict[str, Any]]) -> dict[str, tuple[Any, ...]]:
    from ..pricing.risk_policy import classify_execution_tier

    return {
        str(b.get("match_key", "")): (
            b.get("status"),
            b.get("pnl"),
            b.get("final_score"),
            b.get("ht_score"),
            b.get("closing_odds"),
            b.get("closing_fair_prob"),
            b.get("clv_pct"),
            b.get("raw_model_prob"),
            b.get("market_fair_prob"),
            b.get("execution_tier") or classify_execution_tier(str(b.get("market") or "")),
            b.get("stake"),
            b.get("taken_odds"),
            b.get("notes"),
        )
        for b in bets
        if b.get("match_key")
    }


def _patch_gist(cfg: CloudSyncConfig, gid: str, files_payload: dict[str, dict[str, str]]) -> None:
    resp = requests.patch(
        f"{GIST_API_BASE}/{gid}",
        headers=_gist_headers(cfg.token),
        json={"files": files_payload},
        timeout=10,
    )
    resp.raise_for_status()


def _parse_ts(ts: Any) -> str:
    return str(ts or "").strip()


def pull_and_merge_from_cloud(db_path: str | Path, data_dir: str | Path) -> dict[str, Any]:
    """启动或手动同步时：拉取云端私有 Gist，与本地 SQLite 账本及 API Key 双向无损合并。"""
    cfg = resolve_cloud_sync_config(data_dir)
    if not cfg.is_enabled:
        return {"ok": False, "enabled": False, "reason": "未配置 GITHUB_TOKEN"}

    from ..data.odds_autofill import get_config_file_path, load_saved_odds_api_key, save_odds_api_key
    from ..pricing.risk_policy import VALID_EXECUTION_TIERS, classify_execution_tier
    from .bet_ledger import ensure_ledger_schema

    try:
        gid, remote_ledger, remote_cfg, remote_fixtures = _fetch_remote_gist_payload(cfg, data_dir)
    except Exception as exc:
        _record_sync_outcome(data_dir, format_github_sync_error(exc))
        raise

    # 1. 双向同步 The Odds API Key
    remote_api_key = str(remote_cfg.get("the_odds_api_key") or "").strip()
    local_cfg_file = get_config_file_path(data_dir)
    local_file_key = ""
    if local_cfg_file.exists():
        try:
            local_file_key = str(json.loads(local_cfg_file.read_text(encoding="utf-8")).get("the_odds_api_key", "")).strip()
        except Exception:
            local_file_key = ""
    effective_local_key = load_saved_odds_api_key(data_dir)
    api_key_restored = False
    need_push_cfg = False
    if remote_api_key and not local_file_key:
        save_odds_api_key(data_dir, remote_api_key)
        api_key_restored = True
    elif effective_local_key and effective_local_key != remote_api_key:
        need_push_cfg = True

    # 2. 合并删除墓碑与注单列表
    remote_deleted = remote_ledger.get("deleted_keys")
    remote_del_map = {str(k): str(v) for k, v in remote_deleted.items()} if isinstance(remote_deleted, dict) else {}
    local_del_map = _get_local_deleted_keys(data_dir)

    merged_del_map: dict[str, str] = {}
    for k in set(remote_del_map) | set(local_del_map):
        merged_del_map[k] = max(_parse_ts(remote_del_map.get(k)), _parse_ts(local_del_map.get(k)))

    remote_bets = remote_ledger.get("bets") if isinstance(remote_ledger.get("bets"), list) else []
    remote_by_key = {str(b.get("match_key", "")): b for b in remote_bets if b.get("match_key")}

    inserted = 0
    updated_local = 0
    deleted_local = 0

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        ensure_ledger_schema(conn)
        local_rows = conn.execute("SELECT * FROM bet_ledger").fetchall()
        local_by_key = {str(r["match_key"]): dict(r) for r in local_rows}

        # 应用云端删除墓碑到本地（仅当墓碑时间晚于注单创建时间）
        for mk, del_ts in merged_del_map.items():
            lb = local_by_key.get(mk)
            if lb is not None and _parse_ts(lb.get("created_at")) <= del_ts:
                conn.execute("DELETE FROM bet_ledger WHERE match_key = ?", (mk,))
                local_by_key.pop(mk, None)
                deleted_local += 1

        # 将云端新增或更新的结算/收盘/校准字段合并进本地（兼容旧版远端缺少新列的情形，默认补 None 且不覆盖本地非空值）
        for mk, rb in remote_by_key.items():
            del_ts = merged_del_map.get(mk, "")
            if del_ts and _parse_ts(rb.get("created_at")) <= del_ts:
                continue

            r_tier_raw = str(rb.get("execution_tier") or "").strip().upper()
            r_tier = r_tier_raw if r_tier_raw in VALID_EXECUTION_TIERS else classify_execution_tier(str(rb.get("market") or ""))

            lb = local_by_key.get(mk)
            if lb is None:
                conn.execute(
                    """
                    INSERT INTO bet_ledger (
                        match_key, created_at, kickoff_time, league_pool, competition,
                        home_team, away_team, market, selection_code, selection_label, line,
                        raw_model_prob, market_fair_prob, model_prob, fair_odds, taken_odds,
                        ev_at_placement, closing_odds, closing_fair_prob, clv_pct, stake,
                        execution_tier, status, pnl, final_score, ht_score, settled_at, notes
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        mk,
                        rb.get("created_at") or bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        rb["kickoff_time"],
                        rb.get("league_pool") or "GLOBAL_CLUB",
                        rb.get("competition") or "足彩",
                        rb["home_team"],
                        rb["away_team"],
                        rb["market"],
                        rb["selection_code"],
                        rb.get("selection_label") or rb["selection_code"],
                        rb.get("line"),
                        rb.get("raw_model_prob"),
                        rb.get("market_fair_prob"),
                        float(rb.get("model_prob") or 0.5),
                        float(rb.get("fair_odds") or rb["taken_odds"]),
                        float(rb["taken_odds"]),
                        float(rb.get("ev_at_placement") or 0.0),
                        rb.get("closing_odds"),
                        rb.get("closing_fair_prob"),
                        rb.get("clv_pct"),
                        float(rb.get("stake") or 100.0),
                        r_tier,
                        rb.get("status") or "PENDING",
                        rb.get("pnl"),
                        rb.get("final_score"),
                        rb.get("ht_score"),
                        rb.get("settled_at"),
                        rb.get("notes") or "",
                    ),
                )
                inserted += 1
            else:
                # 若云端已结算而本地仍是 PENDING，或云端已有去水收盘公平概率/校准埋点而本地缺失，更新本地（绝不用旧版 None 覆盖本地已有值）
                l_status = str(lb.get("status") or "PENDING")
                r_status = str(rb.get("status") or "PENDING")
                new_status, new_pnl, new_fs, new_hs, new_sat = (
                    lb.get("status"),
                    lb.get("pnl"),
                    lb.get("final_score"),
                    lb.get("ht_score"),
                    lb.get("settled_at"),
                )
                changed = False
                if l_status == "PENDING" and r_status != "PENDING":
                    new_status = r_status
                    new_pnl = rb.get("pnl")
                    new_fs = rb.get("final_score")
                    new_hs = rb.get("ht_score")
                    new_sat = rb.get("settled_at")
                    changed = True

                new_co = lb.get("closing_odds")
                new_cfp = lb.get("closing_fair_prob")
                new_clv = lb.get("clv_pct")
                r_co = rb.get("closing_odds")
                r_cfp = rb.get("closing_fair_prob")
                if new_cfp is None and r_cfp is not None:
                    if r_co is not None:
                        new_co = r_co
                    new_cfp = r_cfp
                    new_clv = rb.get("clv_pct")
                    changed = True
                elif new_co is None and r_co is not None:
                    new_co = r_co
                    new_cfp = r_cfp
                    new_clv = rb.get("clv_pct")
                    changed = True

                new_raw_mp = lb.get("raw_model_prob")
                if new_raw_mp is None and rb.get("raw_model_prob") is not None:
                    new_raw_mp = rb.get("raw_model_prob")
                    changed = True

                new_mkt_fp = lb.get("market_fair_prob")
                if new_mkt_fp is None and rb.get("market_fair_prob") is not None:
                    new_mkt_fp = rb.get("market_fair_prob")
                    changed = True

                l_tier_raw = str(lb.get("execution_tier") or "").strip().upper()
                new_tier = l_tier_raw if l_tier_raw in VALID_EXECUTION_TIERS else r_tier
                if l_tier_raw not in VALID_EXECUTION_TIERS:
                    changed = True

                if changed:
                    conn.execute(
                        """
                        UPDATE bet_ledger
                        SET status = ?, pnl = ?, final_score = ?, ht_score = ?,
                            closing_odds = ?, closing_fair_prob = ?, clv_pct = ?,
                            raw_model_prob = ?, market_fair_prob = ?, execution_tier = ?,
                            settled_at = ?
                        WHERE match_key = ?
                        """,
                        (
                            new_status,
                            new_pnl,
                            new_fs,
                            new_hs,
                            new_co,
                            new_cfp,
                            new_clv,
                            new_raw_mp,
                            new_mkt_fp,
                            new_tier,
                            new_sat,
                            mk,
                        ),
                    )
                    updated_local += 1

        if inserted or updated_local or deleted_local:
            conn.commit()
    finally:
        conn.close()

    # 持久化合并后的墓碑列表到本地
    st_obj = _read_local_sync_state(data_dir)
    st_obj["deleted_keys"] = merged_del_map
    st_obj["last_sync_at"] = bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S")
    _write_local_sync_state(data_dir, st_obj)

    # 3. 双向无损合并国内体彩 + 雷速实时待赛盘口快照（解决海外云容器无法直连体彩/雷速问题）
    archive_path = Path(data_dir) / "raw_live" / "rolling_fixtures_archive.json"
    local_fixtures: list[dict[str, Any]] = []
    if archive_path.exists():
        try:
            parsed_loc = json.loads(archive_path.read_text(encoding="utf-8"))
            if isinstance(parsed_loc, list):
                local_fixtures = [x for x in parsed_loc if isinstance(x, dict)]
        except Exception:
            local_fixtures = []

    merged_fixtures = _merge_fixture_dicts(local_fixtures, remote_fixtures)
    fixtures_updated_local = False
    need_push_fixtures = False
    if merged_fixtures and merged_fixtures != local_fixtures:
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_fx = archive_path.with_suffix(".tmp")
        tmp_fx.write_text(json.dumps(merged_fixtures, ensure_ascii=False), encoding="utf-8")
        tmp_fx.replace(archive_path)
        fixtures_updated_local = True
    if merged_fixtures and merged_fixtures != _merge_fixture_dicts([], remote_fixtures):
        need_push_fixtures = True

    # 若合并后的本地状态比云端多或有更新，回写到云端 Gist
    final_local_bets = _read_all_local_bets(db_path)
    need_push_ledger = (
        _bets_signature(final_local_bets) != _bets_signature(remote_bets)
        or merged_del_map != remote_del_map
    )

    pushed = False
    if need_push_ledger or need_push_cfg or need_push_fixtures:
        files_payload: dict[str, dict[str, str]] = {}
        if need_push_ledger:
            files_payload[LEDGER_FILENAME] = {
                "content": json.dumps(
                    {
                        "version": 1,
                        "updated_at": bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        "bets": final_local_bets,
                        "deleted_keys": merged_del_map,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            }
        if need_push_cfg:
            files_payload[CONFIG_FILENAME] = {
                "content": json.dumps({"the_odds_api_key": effective_local_key}, ensure_ascii=False, indent=2)
            }
        if need_push_fixtures:
            files_payload[FIXTURES_FILENAME] = {
                "content": json.dumps(
                    {
                        "updated_at": bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        "fixtures": merged_fixtures,
                    },
                    ensure_ascii=False,
                )
            }
        _patch_gist(cfg, gid, files_payload)
        pushed = True

    _record_sync_outcome(data_dir, "")
    return {
        "ok": True,
        "enabled": True,
        "gist_id": gid,
        "inserted_from_cloud": inserted,
        "updated_from_cloud": updated_local,
        "deleted_from_cloud": deleted_local,
        "api_key_restored": api_key_restored,
        "fixtures_synced": len(merged_fixtures),
        "fixtures_updated_local": fixtures_updated_local,
        "pushed_to_cloud": pushed,
        "total_bets": len(final_local_bets),
    }


def push_ledger_to_cloud(db_path: str | Path, data_dir: str | Path) -> bool:
    """将当前本地 SQLite 账本快照（含删除墓碑）写入云端私有 Gist。"""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    cfg = resolve_cloud_sync_config(data_dir)
    if not cfg.is_enabled:
        return False
    try:
        gid = _ensure_gist_id(cfg, data_dir)
        bets = _read_all_local_bets(db_path)
        del_map = _get_local_deleted_keys(data_dir)
        payload = {
            LEDGER_FILENAME: {
                "content": json.dumps(
                    {
                        "version": 1,
                        "updated_at": bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        "bets": bets,
                        "deleted_keys": del_map,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            }
        }
        _patch_gist(cfg, gid, payload)
        _record_sync_outcome(data_dir, "")
        return True
    except Exception as exc:
        _record_sync_outcome(data_dir, format_github_sync_error(exc))
        return False


def push_api_key_to_cloud(data_dir: str | Path, api_key: str) -> bool:
    """将 The Odds API Key 同步到云端私有 Gist。"""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    cfg = resolve_cloud_sync_config(data_dir)
    if not cfg.is_enabled:
        return False
    try:
        gid = _ensure_gist_id(cfg, data_dir)
        payload = {
            CONFIG_FILENAME: {
                "content": json.dumps({"the_odds_api_key": (api_key or "").strip()}, ensure_ascii=False, indent=2)
            }
        }
        _patch_gist(cfg, gid, payload)
        _record_sync_outcome(data_dir, "")
        return True
    except Exception as exc:
        _record_sync_outcome(data_dir, format_github_sync_error(exc))
        return False


def push_live_fixtures_to_cloud(data_dir: str | Path) -> bool:
    """将本机拉取到的最新体彩+雷速滚动待赛池推送到云端私有 Gist，供海外云容器免 git push 实时读取。"""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    cfg = resolve_cloud_sync_config(data_dir)
    if not cfg.is_enabled:
        return False
    archive_path = Path(data_dir) / "raw_live" / "rolling_fixtures_archive.json"
    if not archive_path.exists():
        return False
    try:
        raw_list = json.loads(archive_path.read_text(encoding="utf-8"))
        if not isinstance(raw_list, list) or not raw_list:
            return False
        cleaned = _merge_fixture_dicts(raw_list, [])
        gid = _ensure_gist_id(cfg, data_dir)
        payload = {
            FIXTURES_FILENAME: {
                "content": json.dumps(
                    {
                        "updated_at": bjt_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
                        "fixtures": cleaned,
                    },
                    ensure_ascii=False,
                )
            }
        }
        _patch_gist(cfg, gid, payload)
        _record_sync_outcome(data_dir, "")
        return True
    except Exception as exc:
        _record_sync_outcome(data_dir, format_github_sync_error(exc))
        return False
