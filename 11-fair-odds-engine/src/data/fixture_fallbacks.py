"""双层云端兜底赛程链路（Gist 新鲜快照 + 海外免封公开赛程源）。

故障背景：
Streamlit Community Cloud 部署在海外机房，中国体彩 `webapi.sporttery.cn` 常被风控拦截返回 567，
雷速推荐页 `leisu.com/guide` 常被 WAF 拦截返回 405；两者同时失败时旧逻辑会回退到仓库内置的
`data/raw_live/rolling_fixtures_archive.json`（全部为已完场比赛），导致线上大厅看不到任何未来未开球赛事。

本模块按以下优先级构建赛程池（绝不改变原有国内直连优先级）：
1. **直连实时源（体彩 + 雷速）**：本地国内网络成功且含未来未开球场次时，顺手把最新快照写入 Gist
   独立文件 `live_fixtures_snapshot.json`（绝不触碰账本 JSON）；未配置 Gist 凭据则静默跳过；
2. **第一层云端兜底（Gist 新鲜快照）**：直连被 567/405 拦截时，读取最近一次同步的快照；
3. **第二层云端兜底（海外免封公开赛程源）**：ESPN 公开 scoreboard JSON API（免 Key、海外机房不被拦截），
   覆盖英超/西甲/德甲/意甲/法甲/欧冠/欧联/亚冠等主流联赛未来 3 天未开球赛程。

所有网络请求均设置 8–10 秒超时并 `try/except` 优雅降级，任何单源失败都不会让页面崩溃。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Iterable

import requests

from .schema import bjt_now_naive, to_bjt_aware
from .sporttery_realtime import DEFAULT_NEUTRAL_COMPETITIONS, UpcomingFixture, pool_for_competition

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Gist 中的独立赛程快照文件名（与 cloud_sync.FIXTURES_FILENAME 统一，严禁触碰账本 JSON）
SNAPSHOT_FILENAME = "fair_odds_live_fixtures.json"
LEGACY_SNAPSHOT_FILENAME = "live_fixtures_snapshot.json"
SNAPSHOT_VERSION = 1

DEFAULT_TIMEOUT_SEC = 9
ESPN_SCOREBOARD_API = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"

# 赛程来源标签（供 app.py 大厅顶部状态提示展示）
SOURCE_DIRECT = "直连实时源"
SOURCE_GIST = "Gist 云端快照"
SOURCE_ESPN = "海外兜底赛程源"
SOURCE_ODDS_API = "海外平博兜底源"
SOURCE_ARCHIVE = "本地归档兜底"


def _log(msg: str) -> None:
    """同时输出到 stdout（Streamlit Cloud 控制台可见）与 logging（本机文件日志可见）。

    Streamlit Community Cloud 默认只捕获 stdout/stderr，Python `logging` 不配 handler 时静默，
    这是上次线上「没有任何兜底日志输出」的根因——这里强制 print 确保每一层都能在控制台看到。
    """
    print(f"[fixture_fallback] {msg}", flush=True)
    try:
        logger.info(msg)
    except Exception:
        pass

# ESPN 公开赛程源覆盖的主流联赛（slug -> 项目统一赛事代码）
ESPN_LEAGUE_SLUGS: dict[str, str] = {
    "eng.1": "英超",
    "esp.1": "西甲",
    "ger.1": "德甲",
    "ita.1": "意甲",
    "fra.1": "法甲",
    "uefa.champions": "欧冠",
    "uefa.europa": "欧罗巴",
    "afc.champions": "亚冠精英",
}

# 体彩未开售但仍有价值的补充联赛（仅在前述主力联赛全部为空时才作为额外批次尝试）
ESPN_EXTRA_SLUGS: dict[str, str] = {
    "ned.1": "荷甲",
    "por.1": "葡超",
    "eng.2": "英冠",
    "uefa.europa.conf": "欧协联",
}

# 快照推送节流（同一进程内避免每 3 分钟缓存刷新都 PATCH 一次 Gist）
_SNAPSHOT_PUSH_MIN_INTERVAL_SEC = 120.0
_LAST_SNAPSHOT_PUSH_TS: float = 0.0

# 容忍刚开球不足 N 分钟的场次仍视作“未开球”（体彩页面偶有 1~2 分钟延迟）
FUTURE_GRACE_MINUTES = 0.0


# --------------------------------------------------------------------------------------
# 基础工具：未来场次过滤 / 序列化 / 反序列化
# --------------------------------------------------------------------------------------
def _naive_bjt(dt: datetime) -> datetime:
    """将任意 datetime 归一化为不带 tzinfo 的北京时间。"""
    return to_bjt_aware(dt).replace(tzinfo=None)


def is_future_fixture(fx: UpcomingFixture, now: datetime | None = None, grace_minutes: float = FUTURE_GRACE_MINUTES) -> bool:
    """判断是否为“未来未开球”场次（默认严格以当前北京时间为界）。"""
    ref = now or bjt_now_naive()
    try:
        kickoff = _naive_bjt(fx.kickoff_time)
    except Exception:
        return False
    return kickoff >= ref - timedelta(minutes=grace_minutes)


def filter_future_fixtures(
    fixtures: Iterable[UpcomingFixture],
    now: datetime | None = None,
    horizon_days: float = 5.0,
    grace_minutes: float = FUTURE_GRACE_MINUTES,
) -> list[UpcomingFixture]:
    """过滤出 [now, now + horizon_days] 区间内的未开球场次（异常对象自动丢弃，绝不抛错）。"""
    ref = now or bjt_now_naive()
    deadline = ref + timedelta(days=horizon_days)
    out: list[UpcomingFixture] = []
    for fx in fixtures or []:
        if not isinstance(fx, UpcomingFixture):
            continue
        try:
            kickoff = _naive_bjt(fx.kickoff_time)
        except Exception:
            continue
        if kickoff < ref - timedelta(minutes=grace_minutes) or kickoff > deadline:
            continue
        out.append(fx)
    out.sort(key=lambda f: (f.kickoff_time, f.match_num_str))
    return out


def has_future_fixtures(fixtures: Iterable[UpcomingFixture], now: datetime | None = None) -> bool:
    """是否存在至少一场未来未开球赛事。"""
    return bool(filter_future_fixtures(fixtures, now=now, horizon_days=30.0))


def _float_tuple(raw: Any, min_len: int = 2, max_len: int = 3) -> tuple[float, ...] | None:
    """把 JSON 中的赔率数组安全还原为 float 元组（长度/取值不合法一律返回 None）。"""
    if not raw or isinstance(raw, (str, bytes, dict)):
        return None
    try:
        vals = [float(x) for x in list(raw)]
    except (TypeError, ValueError):
        return None
    if len(vals) < min_len or len(vals) > max_len:
        return None
    if any(v <= 1.0 for v in vals):
        return None
    return tuple(vals)


def _parse_kickoff(raw: Any) -> datetime | None:
    """解析 ISO 开球时间并统一转换为北京时间（naive）。"""
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return _naive_bjt(datetime.fromisoformat(s.replace("Z", "+00:00")))
    except (ValueError, TypeError):
        return None


def fixture_to_dict(fx: UpcomingFixture) -> dict[str, Any]:
    """把统一赛程对象序列化为可写入 Gist 的基础字典。"""
    return {
        "match_id": fx.match_id,
        "match_num_str": fx.match_num_str,
        "competition": fx.competition,
        "pool_code": fx.pool_code,
        "kickoff_time": _naive_bjt(fx.kickoff_time).isoformat(timespec="seconds"),
        "home_team": fx.home_team,
        "away_team": fx.away_team,
        "home_rank": fx.home_rank,
        "away_rank": fx.away_rank,
        "had_odds": list(fx.had_odds) if fx.had_odds else None,
        "hhad_line": fx.hhad_line,
        "hhad_odds": list(fx.hhad_odds) if fx.hhad_odds else None,
        "ou25_implied_odds": list(fx.ou25_implied_odds) if fx.ou25_implied_odds else None,
        "is_neutral_default": bool(fx.is_neutral_default),
        "source_tag": fx.source_tag,
        "leisu_intel": fx.leisu_intel,
        "hafu_odds": fx.hafu_odds,
        "ttg_odds": fx.ttg_odds,
    }


def fixture_from_dict(item: dict[str, Any]) -> UpcomingFixture | None:
    """从快照字典安全还原统一赛程对象（缺字段自动补安全空值，绝不抛 KeyError/TypeError）。"""
    if not isinstance(item, dict):
        return None
    home = str(item.get("home_team") or "").strip()
    away = str(item.get("away_team") or "").strip()
    kickoff = _parse_kickoff(item.get("kickoff_time"))
    if not home or not away or kickoff is None:
        return None

    comp = str(item.get("competition") or "国际赛事").strip() or "国际赛事"
    pool_code = str(item.get("pool_code") or "").strip() or pool_for_competition(comp)
    had = _float_tuple(item.get("had_odds"), min_len=3, max_len=3)
    hhad = _float_tuple(item.get("hhad_odds"), min_len=3, max_len=3)
    ou25 = _float_tuple(item.get("ou25_implied_odds"), min_len=2, max_len=3)
    hhad_line_raw = item.get("hhad_line")
    try:
        hhad_line = float(hhad_line_raw) if hhad_line_raw not in (None, "") else None
    except (TypeError, ValueError):
        hhad_line = None

    hafu_raw = item.get("hafu_odds")
    hafu: dict[str, float] | None = None
    if isinstance(hafu_raw, dict):
        cleaned_hafu = {}
        for k, v in hafu_raw.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv > 1.0:
                cleaned_hafu[str(k)] = fv
        hafu = cleaned_hafu or None

    ttg_raw = item.get("ttg_odds")
    ttg: dict[str, float] | None = None
    if isinstance(ttg_raw, dict):
        cleaned_ttg = {}
        for k, v in ttg_raw.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv > 1.0:
                cleaned_ttg[str(k)] = fv
        ttg = cleaned_ttg or None

    mid = str(item.get("match_id") or "").strip() or f"FX_{kickoff:%Y%m%d%H%M}_{home}_{away}"
    return UpcomingFixture(
        match_id=mid,
        match_num_str=str(item.get("match_num_str") or mid[-6:]),
        competition=comp,
        pool_code=pool_code,
        kickoff_time=kickoff,
        home_team=home,
        away_team=away,
        home_rank=str(item.get("home_rank") or ""),
        away_rank=str(item.get("away_rank") or ""),
        had_odds=had,  # type: ignore[arg-type]
        hhad_line=hhad_line,
        hhad_odds=hhad,  # type: ignore[arg-type]
        ou25_implied_odds=ou25,  # type: ignore[arg-type]
        is_neutral_default=bool(item.get("is_neutral_default", comp in DEFAULT_NEUTRAL_COMPETITIONS)),
        source_tag=str(item.get("source_tag") or "体彩"),
        leisu_intel=str(item.get("leisu_intel") or ""),
        hafu_odds=hafu,
        ttg_odds=ttg,
    )


def build_snapshot_payload(
    fixtures: Iterable[UpcomingFixture],
    now: datetime | None = None,
    horizon_days: float = 5.0,
    source_tag: str = "体彩+雷速直连",
) -> dict[str, Any]:
    """构造写入 Gist 的赛程快照载荷（只含未来未开球场次）。"""
    ref = now or bjt_now_naive()
    future = filter_future_fixtures(fixtures, now=ref, horizon_days=horizon_days)
    return {
        "version": SNAPSHOT_VERSION,
        "updated_at": ref.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": source_tag,
        "count": len(future),
        "fixtures": [fixture_to_dict(f) for f in future],
    }


def parse_snapshot_payload(
    raw: str | bytes | dict[str, Any] | list[Any] | None,
    now: datetime | None = None,
    horizon_days: float = 5.0,
) -> list[UpcomingFixture]:
    """解析 Gist 快照（兼容裸数组与 `{fixtures: [...]}` 两种格式），只返回未来未开球场次。"""
    if raw is None:
        return []
    obj: Any = raw
    if isinstance(raw, (str, bytes)):
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        if not text.strip():
            return []
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return []

    if isinstance(obj, dict):
        items = obj.get("fixtures") if isinstance(obj.get("fixtures"), list) else []
    elif isinstance(obj, list):
        items = obj
    else:
        return []

    fixtures = [fx for fx in (fixture_from_dict(x) for x in items) if fx is not None]
    return filter_future_fixtures(fixtures, now=now, horizon_days=horizon_days)


# --------------------------------------------------------------------------------------
# 赛程去重合并（直连 + 快照 + 海外源之间互补赔率/情报）
# --------------------------------------------------------------------------------------
def _fixture_key(fx: UpcomingFixture) -> str:
    return f"{_naive_bjt(fx.kickoff_time):%Y-%m-%dT%H:%M}|{fx.home_team}|{fx.away_team}"


def _absorb_fixture(primary: UpcomingFixture, secondary: UpcomingFixture) -> UpcomingFixture:
    """保留 primary 的身份与编号，用 secondary 补齐赔率/排名/情报等缺失字段。"""
    if primary.had_odds is None and secondary.had_odds is not None:
        primary.had_odds = secondary.had_odds
    if primary.hhad_odds is None and secondary.hhad_odds is not None:
        primary.hhad_line = secondary.hhad_line
        primary.hhad_odds = secondary.hhad_odds
    if primary.ou25_implied_odds is None and secondary.ou25_implied_odds is not None:
        primary.ou25_implied_odds = secondary.ou25_implied_odds
    if primary.hafu_odds is None and secondary.hafu_odds is not None:
        primary.hafu_odds = secondary.hafu_odds
    if primary.ttg_odds is None and secondary.ttg_odds is not None:
        primary.ttg_odds = secondary.ttg_odds
    if not primary.home_rank and secondary.home_rank:
        primary.home_rank = secondary.home_rank
    if not primary.away_rank and secondary.away_rank:
        primary.away_rank = secondary.away_rank
    if not primary.leisu_intel and secondary.leisu_intel:
        primary.leisu_intel = secondary.leisu_intel
    return primary


def merge_fixture_lists(*groups: Iterable[UpcomingFixture]) -> list[UpcomingFixture]:
    """按开球时间+主客队去重合并多个赛程池（先出现者优先，后续仅补齐缺失字段）。"""
    by_key: dict[str, UpcomingFixture] = {}
    for group in groups:
        for fx in group or []:
            if not isinstance(fx, UpcomingFixture):
                continue
            k = _fixture_key(fx)
            if k not in by_key:
                by_key[k] = fx
            else:
                by_key[k] = _absorb_fixture(by_key[k], fx)
    return sorted(by_key.values(), key=lambda f: (f.kickoff_time, f.match_num_str))


# --------------------------------------------------------------------------------------
# Gist 赛程快照（独立文件，绝不触碰账本 JSON）
# --------------------------------------------------------------------------------------
def _resolve_sync_cfg(data_dir: str | Path):
    from ..backtest.cloud_sync import resolve_cloud_sync_config

    return resolve_cloud_sync_config(data_dir)


def _locate_gist_id(cfg: Any, data_dir: str | Path, timeout_sec: float = DEFAULT_TIMEOUT_SEC) -> str:
    """定位 Gist ID（只读定位，绝不新建 Gist，避免意外创建/改动账本文件）。"""
    from ..backtest import cloud_sync as cs

    if str(getattr(cfg, "gist_id", "") or "").strip():
        return str(cfg.gist_id).strip()

    try:
        cached = str(cs._read_local_sync_state(data_dir).get("gist_id") or "").strip()
    except Exception:
        cached = ""
    if cached:
        return cached

    resp = requests.get(
        f"{cs.GIST_API_BASE}?per_page=100",
        headers=cs._gist_headers(cfg.token),
        timeout=timeout_sec,
    )
    resp.raise_for_status()
    for g in resp.json() or []:
        if not isinstance(g, dict):
            continue
        files = g.get("files") or {}
        if (
            g.get("description") == cs.GIST_DESCRIPTION
            or cs.LEDGER_FILENAME in files
            or cs.FIXTURES_FILENAME in files
            or SNAPSHOT_FILENAME in files
            or LEGACY_SNAPSHOT_FILENAME in files
        ):
            gid = str(g.get("id") or "").strip()
            if not gid:
                continue
            try:
                state = cs._read_local_sync_state(data_dir)
                state["gist_id"] = gid
                cs._write_local_sync_state(data_dir, state)
            except Exception:
                pass
            return gid
    return ""


def push_live_fixtures_snapshot(
    data_dir: str | Path,
    fixtures: Iterable[UpcomingFixture],
    *,
    force: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    now: datetime | None = None,
    horizon_days: float = 5.0,
) -> bool:
    """把最新直连赛程快照写入 Gist 独立文件 `live_fixtures_snapshot.json`。

    红线：
    - 只 PATCH 这一个快照文件，绝不覆盖/改动 `fair_odds_bet_ledger.json` 等账本文件；
    - 未配置 Gist 凭据、或没有未来未开球场次时静默跳过（返回 False，不抛错）；
    - `PYTEST_CURRENT_TEST` 环境下默认不联网（单元测试可传 `force=True`）。
    """
    global _LAST_SNAPSHOT_PUSH_TS

    if os.environ.get("PYTEST_CURRENT_TEST") and not force:
        return False

    future = filter_future_fixtures(fixtures, now=now, horizon_days=horizon_days)
    if not future:
        return False

    if not force and (time.time() - _LAST_SNAPSHOT_PUSH_TS) < _SNAPSHOT_PUSH_MIN_INTERVAL_SEC:
        return False

    try:
        cfg = _resolve_sync_cfg(data_dir)
        if not getattr(cfg, "is_enabled", False):
            return False
        from ..backtest import cloud_sync as cs

        gid = _locate_gist_id(cfg, data_dir, timeout_sec)
        if not gid:
            return False
        payload = {
            SNAPSHOT_FILENAME: {
                "content": json.dumps(
                    build_snapshot_payload(future, now=now, horizon_days=horizon_days),
                    ensure_ascii=False,
                )
            }
        }
        cs._patch_gist(cfg, gid, payload)
        _LAST_SNAPSHOT_PUSH_TS = time.time()
        logger.info("赛程快照已同步至 Gist 独立文件 %s（%d 场未来未开球）", SNAPSHOT_FILENAME, len(future))
        return True
    except Exception as exc:
        logger.info("赛程快照同步 Gist 失败（已静默跳过，不影响页面）: %s", exc)
        return False


def pull_live_fixtures_snapshot(
    data_dir: str | Path,
    *,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    now: datetime | None = None,
    horizon_days: float = 5.0,
) -> list[UpcomingFixture]:
    """从 Gist 独立文件读取最近一次同步的赛程快照（统一读取 fair_odds_live_fixtures.json 并向后兼容旧文件名）。"""
    try:
        cfg = _resolve_sync_cfg(data_dir)
        if not getattr(cfg, "is_enabled", False):
            return []
        from ..backtest import cloud_sync as cs

        gid = _locate_gist_id(cfg, data_dir, timeout_sec)
        if not gid:
            return []
        resp = requests.get(
            f"{cs.GIST_API_BASE}/{gid}",
            headers=cs._gist_headers(cfg.token),
            timeout=timeout_sec,
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        files = (resp.json() or {}).get("files") or {}

        candidate_names = list(dict.fromkeys([cs.FIXTURES_FILENAME, SNAPSHOT_FILENAME, LEGACY_SNAPSHOT_FILENAME]))
        parsed_groups: list[list[UpcomingFixture]] = []
        for fname in candidate_names:
            entry = files.get(fname)
            if not isinstance(entry, dict):
                continue
            raw: Any = entry.get("content") or ""
            if entry.get("truncated") and entry.get("raw_url"):
                try:
                    raw = requests.get(
                        str(entry["raw_url"]),
                        headers=cs._gist_headers(cfg.token),
                        timeout=timeout_sec,
                    ).text
                except Exception:
                    pass
            parsed = parse_snapshot_payload(raw, now=now, horizon_days=horizon_days)
            if parsed:
                parsed_groups.append(parsed)
        if not parsed_groups:
            return []
        return merge_fixture_lists(*parsed_groups)
    except Exception as exc:
        logger.info("读取 Gist 赛程快照失败（已优雅降级）: %s", exc)
        return []


# --------------------------------------------------------------------------------------
# 海外免封公开赛程源（ESPN scoreboard）
# --------------------------------------------------------------------------------------
_CN_EN_INDEX: dict[str, list[str]] | None = None


def _get_cn_en_index() -> dict[str, list[str]]:
    """构建『英文队名归一化 -> 中文标准队名列表』反查索引（复用项目既有双语别名表）。"""
    global _CN_EN_INDEX
    if _CN_EN_INDEX is not None:
        return _CN_EN_INDEX
    index: dict[str, list[str]] = {}
    try:
        from .odds_autofill import CN_TO_EN_TEAM_ALIASES, _norm_en_name

        for cn, en_list in CN_TO_EN_TEAM_ALIASES.items():
            cn_name = str(cn or "").strip()
            if not cn_name:
                continue
            for en in en_list or []:
                key = _norm_en_name(str(en))
                if not key:
                    continue
                bucket = index.setdefault(key, [])
                if cn_name not in bucket:
                    bucket.append(cn_name)
    except Exception as exc:  # pragma: no cover - 极端环境缺少别名表时安全降级
        logger.info("构建中英队名索引失败（将保留英文原名）: %s", exc)
        index = {}
    _CN_EN_INDEX = index
    return index


def _pick_cn_candidate(candidates: list[str], known_cn_teams: set[str] | None = None) -> str:
    """多候选中文队名时：优先命中当前库内已有球队，其次取信息量最大的全称。"""
    if not candidates:
        return ""
    if known_cn_teams:
        hit = [c for c in candidates if c in known_cn_teams]
        if hit:
            return max(hit, key=len)
    return max(candidates, key=len)


_TEAM_STOP_TOKENS: frozenset[str] = frozenset(
    {
        "fc",
        "cf",
        "sc",
        "ac",
        "afc",
        "fk",
        "sk",
        "cd",
        "ud",
        "sd",
        "rc",
        "as",
        "ss",
        "sv",
        "vfb",
        "vfl",
        "tsv",
        "tsg",
        "rb",
        "fsv",
        "1",
        "04",
        "05",
        "club",
        "de",
        "la",
        "el",
        "the",
    }
)

_AMBIGUOUS_SINGLE_TOKENS: frozenset[str] = frozenset(
    {
        "inter",
        "paris",
        "milan",
        "real",
        "united",
        "city",
        "sporting",
        "atletico",
        "athletic",
        "olympique",
        "racing",
        "union",
        "dynamo",
        "sparta",
        "rapid",
        "royal",
        "central",
        "nacional",
        "america",
        "rovers",
        "wanderers",
        "albion",
        "town",
        "county",
        "forest",
        "villa",
        "palace",
        "red",
        "blue",
        "saint",
        "san",
        "santa",
        "new",
        "west",
        "east",
        "north",
        "south",
    }
)


def _meaningful_tokens(norm_name: str) -> tuple[str, ...]:
    tokens = [t for t in norm_name.split() if t and t not in _TEAM_STOP_TOKENS]
    return tuple(tokens)


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def align_team_name_to_cn(raw_name: str, known_cn_teams: set[str] | None = None) -> str:
    """把英文/拉丁语队名（含重音符号如 Atlético Madrid / 1. FC Köln）对齐到项目/体彩统一中文队名；无法对齐时保留原名。"""
    name = str(raw_name or "").strip()
    if not name:
        return ""
    if _contains_cjk(name):
        return name

    try:
        from .odds_autofill import _norm_en_name

        norm = _norm_en_name(name)
    except Exception:
        return name
    if not norm:
        return name

    index = _get_cn_en_index()
    exact = index.get(norm)
    if exact:
        return _pick_cn_candidate(exact, known_cn_teams)

    # 词边界匹配：仅允许完整词集包含（避免 "Inter Miami" 误匹配 "inter" -> 国际米兰，或 "Paris FC" 误匹配巴黎圣日耳曼）
    norm_tokens = _meaningful_tokens(norm)
    if not norm_tokens:
        return name
    norm_set = set(norm_tokens)

    best_score: tuple[int, int] | None = None
    best_hits: list[str] = []
    for key, cns in index.items():
        key_tokens = _meaningful_tokens(key)
        if not key_tokens:
            continue
        key_set = set(key_tokens)
        if norm_set == key_set:
            score = (len(key_set), 0)
        elif key_set.issubset(norm_set) or norm_set.issubset(key_set):
            smaller = key_set if len(key_set) <= len(norm_set) else norm_set
            if len(smaller) == 1:
                only_tok = next(iter(smaller))
                if len(only_tok) < 5 or only_tok in _AMBIGUOUS_SINGLE_TOKENS:
                    continue
            diff = abs(len(norm_set) - len(key_set))
            score = (len(smaller), -diff)
        else:
            continue

        if best_score is None or score > best_score:
            best_score = score
            best_hits = list(cns)
        elif score == best_score:
            best_hits.extend(cns)

    if best_hits:
        return _pick_cn_candidate(list(dict.fromkeys(best_hits)), known_cn_teams)
    return name


def _parse_espn_datetime(raw: Any) -> datetime | None:
    """解析 ESPN 的 UTC ISO 时间（如 `2026-12-09T20:00Z`）为北京时间 naive。"""
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return _naive_bjt(datetime.fromisoformat(s.replace("Z", "+00:00")))
    except (ValueError, TypeError):
        return None


def parse_espn_scoreboard(
    payload: dict[str, Any],
    competition: str,
    league_slug: str,
    *,
    now: datetime | None = None,
    horizon_days: float = 3.0,
    known_cn_teams: set[str] | None = None,
) -> list[UpcomingFixture]:
    """把 ESPN scoreboard JSON 中的未来未开球场次严格映射为项目统一赛程对象。

    映射规则：
    - 只保留 `status.type.state == "pre"` 且未完成、开球时间落在 [now, now + horizon_days] 的事件；
    - `pool_code` 由 `pool_for_competition(competition)` 决定，与体彩/雷速完全一致；
    - 无体彩盘口字段时一律保持安全空值（`had_odds=None` 等），确保 `service.price_match()` 与
      「定向刷新平博」在缺赔率时依然正常运行，绝不抛 `TypeError` / `KeyError`。
    """
    ref = now or bjt_now_naive()
    deadline = ref + timedelta(days=horizon_days)
    out: list[UpcomingFixture] = []

    events = payload.get("events") if isinstance(payload, dict) else None
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        status_type = ((ev.get("status") or {}).get("type") or {}) if isinstance(ev.get("status"), dict) else {}
        if status_type.get("completed"):
            continue
        if str(status_type.get("state") or "").strip().lower() in {"in", "post"}:
            continue

        comps = ev.get("competitions") or []
        if not comps or not isinstance(comps[0], dict):
            continue
        comp0 = comps[0]

        home = away = ""
        for c in comp0.get("competitors") or []:
            if not isinstance(c, dict):
                continue
            team = c.get("team") or {}
            tname = str(team.get("displayName") or team.get("shortDisplayName") or team.get("name") or "").strip()
            if not tname:
                continue
            side = str(c.get("homeAway") or "").strip().lower()
            if side == "home":
                home = tname
            elif side == "away":
                away = tname
        if not home or not away:
            continue

        kickoff = _parse_espn_datetime(ev.get("date") or comp0.get("date"))
        if kickoff is None or kickoff < ref or kickoff > deadline:
            continue

        home_cn = align_team_name_to_cn(home, known_cn_teams)
        away_cn = align_team_name_to_cn(away, known_cn_teams)
        ev_id = str(ev.get("id") or "").strip() or f"{kickoff:%Y%m%d%H%M}_{home_cn}_{away_cn}"

        out.append(
            UpcomingFixture(
                match_id=f"ESPN_{league_slug}_{ev_id}",
                match_num_str=f"海外#{ev_id[-4:]}",
                competition=competition,
                pool_code=pool_for_competition(competition),
                kickoff_time=kickoff,
                home_team=home_cn,
                away_team=away_cn,
                home_rank="",
                away_rank="",
                had_odds=None,
                hhad_line=None,
                hhad_odds=None,
                ou25_implied_odds=None,
                is_neutral_default=(competition in DEFAULT_NEUTRAL_COMPETITIONS),
                source_tag="海外兜底",
                leisu_intel="",
                hafu_odds=None,
                ttg_odds=None,
            )
        )

    out.sort(key=lambda f: (f.kickoff_time, f.match_num_str))
    return out


def fetch_espn_upcoming_fixtures(
    *,
    days_ahead: int = 3,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    now: datetime | None = None,
    known_cn_teams: set[str] | None = None,
    league_slugs: dict[str, str] | None = None,
) -> list[UpcomingFixture]:
    """并行拉取 ESPN 公开 scoreboard 的未来未开球赛程（单联赛失败自动跳过，永不抛错）。"""
    ref = now or bjt_now_naive()
    slugs = dict(league_slugs or ESPN_LEAGUE_SLUGS)
    if not slugs:
        return []

    date_range = f"{ref:%Y%m%d}-{(ref + timedelta(days=max(1, days_ahead))):%Y%m%d}"

    def _fetch_one(item: tuple[str, str]) -> tuple[list[UpcomingFixture], int]:
        slug, comp_name = item
        url = f"{ESPN_SCOREBOARD_API.format(slug=slug)}?dates={date_range}"
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=timeout_sec,
            )
            if resp.status_code != 200:
                return [], int(resp.status_code)
            payload = resp.json()
        except Exception:
            return [], -1
        try:
            parsed = parse_espn_scoreboard(
                payload,
                competition=comp_name,
                league_slug=slug,
                now=ref,
                horizon_days=float(days_ahead),
                known_cn_teams=known_cn_teams,
            )
            return parsed, 200
        except Exception:
            return [], -2

    def _run_batch(batch_items: list[tuple[str, str]], workers: int) -> tuple[list[UpcomingFixture], int, int]:
        batch_fixtures: list[UpcomingFixture] = []
        ok_cnt = 0
        forbidden_cnt = 0
        try:
            with ThreadPoolExecutor(max_workers=min(workers, len(batch_items))) as pool:
                results = list(pool.map(_fetch_one, batch_items))
        except Exception:
            results = [_fetch_one(it) for it in batch_items]
        for fx_list, code in results:
            if code == 200:
                ok_cnt += 1
                batch_fixtures.extend(fx_list)
            elif code == 403:
                forbidden_cnt += 1
        return batch_fixtures, ok_cnt, forbidden_cnt

    items = list(slugs.items())
    collected, ok_cnt, forbidden_cnt = _run_batch(items, workers=8)
    if forbidden_cnt > 0 and ok_cnt == 0:
        _log(f"Tier3a ESPN 主力 {len(items)} 联赛全部被拦截（HTTP 403={forbidden_cnt}），已短路跳过补充联赛")
    else:
        _log(f"Tier3a ESPN 主力 {len(items)} 联赛：成功 {ok_cnt} 个，命中未来未开球 {len(collected)} 场")
        if not collected and league_slugs is None:
            # 仅在主力联赛未被 403 拦截但确无赛程时，再尝试补充联赛批次
            extras = list(ESPN_EXTRA_SLUGS.items())
            if extras:
                extra_fx, extra_ok, extra_403 = _run_batch(extras, workers=6)
                collected.extend(extra_fx)
                _log(
                    f"Tier3a ESPN 补充 {len(extras)} 联赛：成功 {extra_ok} 个"
                    + (f"，HTTP 403={extra_403}" if extra_403 else "")
                    + f"，命中未来未开球 {len(extra_fx)} 场"
                )

    return merge_fixture_lists(filter_future_fixtures(collected, now=ref, horizon_days=float(days_ahead)))


# --------------------------------------------------------------------------------------
# 海外平博兜底源（The Odds API：与 ESPN 互为补充，且自带平博盘口）
# --------------------------------------------------------------------------------------
# 主力联赛 sport_key 列表（与 odds_autofill SPORT_KEY_MAP 对齐，/events 接口 0 额度，覆盖欧战/五大联赛/次级/亚太/美洲主流联赛）
ODDS_API_FALLBACK_SPORT_KEYS: list[str] = [
    "soccer_uefa_champs_league",
    "soccer_uefa_europa_league",
    "soccer_uefa_europa_conference_league",
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_germany_bundesliga",
    "soccer_italy_serie_a",
    "soccer_france_ligue_one",
    "soccer_efl_champ",
    "soccer_germany_bundesliga2",
    "soccer_netherlands_eredivisie",
    "soccer_portugal_primeira_liga",
    "soccer_japan_j_league",
    "soccer_australia_aleague",
    "soccer_korea_kleague1",
    "soccer_saudi_arabia_pro_league",
    "soccer_brazil_campeonato",
    "soccer_argentina_primera_division",
    "soccer_usa_mls",
]

# sport_key -> 项目统一赛事代码（与 odds_autofill.SPORT_KEY_MAP 严格对齐，便于「定向刷新平博」自动命中）
ODDS_API_SPORT_KEY_TO_COMP: dict[str, str] = {
    "soccer_uefa_champs_league": "欧冠",
    "soccer_uefa_europa_league": "欧罗巴",
    "soccer_uefa_europa_conference_league": "欧协联",
    "soccer_epl": "英超",
    "soccer_spain_la_liga": "西甲",
    "soccer_germany_bundesliga": "德甲",
    "soccer_italy_serie_a": "意甲",
    "soccer_france_ligue_one": "法甲",
    "soccer_efl_champ": "英冠",
    "soccer_germany_bundesliga2": "德乙",
    "soccer_netherlands_eredivisie": "荷甲",
    "soccer_portugal_primeira_liga": "葡超",
    "soccer_japan_j_league": "日职",
    "soccer_australia_aleague": "澳超",
    "soccer_korea_kleague1": "韩职",
    "soccer_saudi_arabia_pro_league": "沙职",
    "soccer_brazil_campeonato": "巴甲",
    "soccer_argentina_primera_division": "阿甲",
    "soccer_usa_mls": "美职",
}


def parse_odds_api_events(
    events: list[dict[str, Any]],
    competition: str,
    *,
    now: datetime | None = None,
    horizon_days: float = 3.0,
    known_cn_teams: set[str] | None = None,
) -> list[UpcomingFixture]:
    """把 The Odds API 返回的事件列表映射为 UpcomingFixture。

    兼容两种结构：
    - **`/sports/{key}/events`（0 额度免费赛程接口）**：仅含 `id`/`home_team`/`away_team`/`commence_time`，
      无 `bookmakers` 字段 → 所有盘口保持安全 `None`，由「定向刷新平博」按需补全。
    - **`/sports/{key}/odds`（付费盘口接口）**：含 `bookmakers`，若存在则提取平博 1X2/大小球（仅当赔率 > 1.0）。
    队名同样经中英对齐。
    """
    ref = now or bjt_now_naive()
    deadline = ref + timedelta(days=horizon_days)
    out: list[UpcomingFixture] = []

    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        home_en = str(ev.get("home_team") or "").strip()
        away_en = str(ev.get("away_team") or "").strip()
        if not home_en or not away_en:
            continue
        raw_ct = str(ev.get("commence_time") or "").strip()
        if not raw_ct:
            continue
        try:
            kickoff = to_bjt_aware(datetime.fromisoformat(raw_ct.replace("Z", "+00:00"))).replace(tzinfo=None)
        except (ValueError, TypeError):
            continue
        if kickoff < ref or kickoff > deadline:
            continue

        home_cn = align_team_name_to_cn(home_en, known_cn_teams)
        away_cn = align_team_name_to_cn(away_en, known_cn_teams)
        ev_id = str(ev.get("id") or "").strip() or f"{kickoff:%Y%m%d%H%M}_{home_cn}_{away_cn}"

        # 盘口提取：/events 接口无 bookmakers → 全 None；/odds 接口有则提取（仅当赔率 > 1.0）
        # 严格区分：
        #   - h2h（3 项 1X2）→ had_odds（仅当 3 个赔率均 > 1.0 才赋值）
        #   - spreads（2 项亚盘让球）→ 不是体彩 3 项 HHAD，hhad_line/hhad_odds 必须保持 None
        #   - totals（2 项大小球）→ ou25_implied_odds（2 项，仅当 2 个赔率均 > 1.0 才赋值）
        had_odds = hhad_line = hhad_odds = ou25_implied = None
        bms_by_key = {str(b.get("key", "")): b for b in (ev.get("bookmakers") or [])}
        chosen_bm = None
        for bk in ("pinnacle", "onexbet", "betfair_ex_eu", "marathonbet", "williamhill", "unibet_eu"):
            if bk in bms_by_key:
                chosen_bm = bms_by_key[bk]
                break
        if chosen_bm is None and bms_by_key:
            chosen_bm = next(iter(bms_by_key.values()))
        if chosen_bm:
            for mkt in chosen_bm.get("markets") or []:
                m_key = mkt.get("key")
                outcomes = mkt.get("outcomes") or []
                if m_key == "h2h":
                    oh = next((float(o["price"]) for o in outcomes if o.get("name") == home_en and o.get("price")), None)
                    oa = next((float(o["price"]) for o in outcomes if o.get("name") == away_en and o.get("price")), None)
                    od = next((float(o["price"]) for o in outcomes if str(o.get("name", "")).lower() == "draw" and o.get("price")), None)
                    # 仅当 3 个赔率全部为有效正数 > 1.0 时才赋值，否则置 None
                    if oh and od and oa and oh > 1.0 and od > 1.0 and oa > 1.0:
                        had_odds = (round(oh, 2), round(od, 2), round(oa, 2))
                elif m_key == "spreads":
                    # The Odds API spreads 是 2 项亚盘让球（主/客），不是体彩 3 项让球胜平负 (HHAD)。
                    # 严禁塞进 hhad_line/hhad_odds（3 项），否则 price_match 中 devig_1x2(*hhad_odds) 会 TypeError。
                    # 亚盘让球信息由「定向刷新平博」按需补全到 price_match 的 live_ah_line/live_ah_odds 参数。
                    pass
                elif m_key == "totals":
                    o_out = next((o for o in outcomes if str(o.get("name", "")).lower() == "over"), None)
                    u_out = next((o for o in outcomes if str(o.get("name", "")).lower() == "under"), None)
                    if o_out and u_out and "point" in o_out:
                        try:
                            op = float(o_out["price"])
                            up = float(u_out["price"])
                            if op > 1.0 and up > 1.0:
                                ou25_implied = (round(op, 2), round(up, 2))
                        except (ValueError, KeyError, TypeError):
                            pass

        out.append(
            UpcomingFixture(
                match_id=f"ODDSAPI_{ev_id}",
                match_num_str=f"平博#{ev_id[-4:]}",
                competition=competition,
                pool_code=pool_for_competition(competition),
                kickoff_time=kickoff,
                home_team=home_cn,
                away_team=away_cn,
                home_rank="",
                away_rank="",
                had_odds=had_odds,
                hhad_line=hhad_line,
                hhad_odds=hhad_odds,
                ou25_implied_odds=ou25_implied,
                is_neutral_default=(competition in DEFAULT_NEUTRAL_COMPETITIONS),
                source_tag="海外兜底",
                leisu_intel="",
                hafu_odds=None,
                ttg_odds=None,
            )
        )

    out.sort(key=lambda f: (f.kickoff_time, f.match_num_str))
    return out


def fetch_odds_api_upcoming_fixtures(
    data_dir: str | Path,
    *,
    days_ahead: int = 3,
    timeout_sec: float = 12.0,
    now: datetime | None = None,
    known_cn_teams: set[str] | None = None,
    sport_keys: list[str] | None = None,
) -> list[UpcomingFixture]:
    """海外平博兜底源：调用 The Odds API **0 额度免费赛程接口** `/sports/{key}/events` 拉取未来未开球赛事。

    ⚠️ 额度止血：严禁请求收费的 `/sports/{key}/odds` 接口（每次扣 1 次 monthly quota）！
    `/events` 接口不消耗任何 quota，仅返回赛程（队名/开球时间/联赛），盘口字段保持安全 `None`，
    由用户手动点击「定向刷新平博」时才调用付费 `/odds` 补全盘口。

    - 复用 `odds_autofill.load_saved_odds_api_key` 读取已保存的 API Key（未配置则静默返回空，不抛错）；
    - 海外机房可直连 `api.the-odds-api.com`，与 ESPN 互为补充；
    - 11 个联赛全部 0 额度消耗。
    """
    ref = now or bjt_now_naive()
    data_dir = Path(data_dir)
    try:
        from .odds_autofill import load_saved_odds_api_key

        api_key = (load_saved_odds_api_key(data_dir) or "").strip()
    except Exception as exc:
        _log(f"海外平博OddsAPI：读取 API Key 失败: {_short_err(f'{type(exc).__name__}: {exc}')}")
        return []
    if not api_key:
        _log("海外平博OddsAPI：未检测到已保存的 The Odds API Key，静默跳过")
        return []

    keys = list(sport_keys or ODDS_API_FALLBACK_SPORT_KEYS)
    if not keys:
        return []

    # ref 为北京时间 naive，The Odds API 的 commenceTimeFrom/To 要求 UTC ISO8601（必须减 8 小时转 UTC）
    ref_utc = to_bjt_aware(ref).astimezone(timezone.utc)
    commence_from = ref_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    commence_to = (ref_utc + timedelta(days=max(1, days_ahead))).strftime("%Y-%m-%dT%H:%M:%SZ")
    base_url = "https://api.the-odds-api.com/v4/sports"

    def _fetch_one(sk: str) -> list[UpcomingFixture]:
        comp = ODDS_API_SPORT_KEY_TO_COMP.get(sk, "海外赛事")
        # ⚠️ 0 额度免费赛程接口：/events（不是 /odds！）
        url = f"{base_url}/{sk}/events"
        try:
            resp = requests.get(
                url,
                params={
                    "apiKey": api_key,
                    "commenceTimeFrom": commence_from,
                    "commenceTimeTo": commence_to,
                },
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=timeout_sec,
            )
            if resp.status_code == 401:
                _log(f"海外平博OddsAPI {sk}：HTTP 401（Key 无效），跳过")
                return []
            if resp.status_code == 429:
                _log(f"海外平博OddsAPI {sk}：HTTP 429（额度用尽），跳过")
                return []
            if resp.status_code != 200:
                _log(f"海外平博OddsAPI {sk}：HTTP {resp.status_code}，跳过")
                return []
            events = resp.json()
            n_events = len(events) if isinstance(events, list) else 0
            # /events 接口不消耗 quota，x-requests-remaining 不变；但仍记录用于诊断
            remaining = resp.headers.get("x-requests-remaining")
            used = resp.headers.get("x-requests-used")
            quota_note = f"，剩余额度 {remaining}（本次消耗 {used}）" if remaining is not None else ""
            _log(f"海外平博OddsAPI {sk}(/events 0额度)：HTTP 200，事件 {n_events} 个{quota_note}")
            if not isinstance(events, list):
                return []
            return parse_odds_api_events(events, comp, now=ref, horizon_days=float(days_ahead), known_cn_teams=known_cn_teams)
        except Exception as exc:
            _log(f"海外平博OddsAPI {sk}：拉取失败: {_short_err(f'{type(exc).__name__}: {exc}')}")
            return []

    collected: list[UpcomingFixture] = []
    try:
        with ThreadPoolExecutor(max_workers=min(8, len(keys))) as pool:
            for batch in pool.map(_fetch_one, keys):
                collected.extend(batch)
    except Exception as exc:
        _log(f"海外平博OddsAPI：并行拉取异常（降级串行）: {_short_err(f'{type(exc).__name__}: {exc}')}")
        for sk in keys:
            collected.extend(_fetch_one(sk))

    return merge_fixture_lists(filter_future_fixtures(collected, now=ref, horizon_days=float(days_ahead)))


# --------------------------------------------------------------------------------------
# 双层兜底调度器（直连 -> Gist 快照 -> 海外 ESPN -> 海外平博 Odds API）
# --------------------------------------------------------------------------------------
def _short_err(msg: str, limit: int = 110) -> str:
    """截断异常文案，保证大厅顶部状态提示始终只有一行。"""
    text = " ".join(str(msg or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class FixtureResolution:
    """赛程解析结果：赛程池 + 本次生效的数据来源标签（供大厅顶部状态提示展示）。"""

    fixtures: list[UpcomingFixture] = field(default_factory=list)
    source: str = SOURCE_DIRECT
    note: str = ""
    use_rolling_archive: bool = True
    direct_error: str = ""
    snapshot_used: bool = False
    espn_used: bool = False
    odds_api_used: bool = False
    future_count: int = 0
    tier_diagnostic: str = ""
    """完整降级链路诊断（无论最终是否 0 场都强制展示给用户，杜绝黑箱失败）。"""


def resolve_upcoming_fixtures(
    data_dir: str | Path,
    direct_fetcher: Callable[[], Iterable[UpcomingFixture]],
    *,
    now: datetime | None = None,
    include_snapshot: bool = True,
    include_espn: bool = True,
    include_odds_api: bool = True,
    snapshot_pusher: Callable[..., bool] | None = None,
    snapshot_puller: Callable[..., list[UpcomingFixture]] | None = None,
    espn_fetcher: Callable[..., list[UpcomingFixture]] | None = None,
    odds_api_fetcher: Callable[..., list[UpcomingFixture]] | None = None,
    snapshot_horizon_days: float = 5.0,
    espn_horizon_days: float = 3.0,
) -> FixtureResolution:
    """按『直连实时源 -> Gist 云端快照 -> 海外 ESPN -> 海外平博 Odds API』优先级构建赛程池。

    任一环节异常均被捕获并降级到下一层，绝不让页面崩溃。
    每一层均打印一行中文诊断日志到 stdout，确保 Streamlit Cloud 控制台一眼看清断在哪一层。
    """
    ref = now or bjt_now_naive()
    diag_parts: list[str] = []

    # -------- Tier 1：直连实时源（体彩 + 雷速）--------
    direct: list[UpcomingFixture] = []
    direct_error = ""
    try:
        direct = [f for f in (direct_fetcher() or []) if isinstance(f, UpcomingFixture)]
    except Exception as exc:
        direct_error = f"{type(exc).__name__}: {exc}"
        _log(f"Tier1 直连实时源：拉取异常（将启用云端兜底）: {_short_err(direct_error)}")
        direct = []

    direct_future = filter_future_fixtures(direct, now=ref, horizon_days=30.0)
    diag_parts.append(f"直连(总{len(direct)}/未来{len(direct_future)}场)")
    _log(f"Tier1 直连实时源：总场次 {len(direct)}，未来未开球 {len(direct_future)} 场"
         + (f"，异常={_short_err(direct_error)}" if direct_error else ""))

    if direct_future:
        # 直连成功：顺手把最新赛程快照同步到 Gist 独立文件（未配置凭据则静默跳过）
        try:
            (snapshot_pusher or push_live_fixtures_snapshot)(data_dir, direct_future)
        except Exception:
            pass
        return FixtureResolution(
            fixtures=direct,
            source=SOURCE_DIRECT,
            note=f"体彩 + 雷速实时直连成功，未来未开球 {len(direct_future)} 场",
            use_rolling_archive=True,
            direct_error=direct_error,
            future_count=len(direct_future),
            tier_diagnostic=" -> ".join(diag_parts),
        )

    # -------- Tier 2：Gist 新鲜快照 --------
    snapshot_future: list[UpcomingFixture] = []
    if include_snapshot:
        try:
            snapshot = list((snapshot_puller or pull_live_fixtures_snapshot)(data_dir) or [])
        except Exception as exc:
            _log(f"Tier2 Gist 云端快照：拉取失败（继续降级）: {_short_err(f'{type(exc).__name__}: {exc}')}")
            snapshot = []
        snapshot_future = filter_future_fixtures(snapshot, now=ref, horizon_days=snapshot_horizon_days)
        diag_parts.append(f"Gist快照(未来{len(snapshot_future)}场)")
        _log(f"Tier2 Gist 云端快照：未来未开球 {len(snapshot_future)} 场")
        if snapshot_future:
            merged = merge_fixture_lists(direct, snapshot_future)
            n_future = len(filter_future_fixtures(merged, now=ref, horizon_days=snapshot_horizon_days))
            return FixtureResolution(
                fixtures=merged,
                source=SOURCE_GIST,
                note=(
                    f"国内直连被拦截（{_short_err(direct_error) or '未返回未来场次'}），已切换 Gist 云端快照："
                    f"未来未开球 {n_future} 场"
                ),
                use_rolling_archive=True,
                direct_error=direct_error,
                snapshot_used=True,
                future_count=n_future,
                tier_diagnostic=" -> ".join(diag_parts),
            )

    # -------- Tier 3a：海外 ESPN 公开赛程源 --------
    espn_future: list[UpcomingFixture] = []
    if include_espn:
        try:
            espn = list((espn_fetcher or fetch_espn_upcoming_fixtures)() or [])
        except Exception as exc:
            _log(f"Tier3a 海外ESPN赛程源：拉取失败（继续降级）: {_short_err(f'{type(exc).__name__}: {exc}')}")
            espn = []
        espn_future = filter_future_fixtures(espn, now=ref, horizon_days=espn_horizon_days)
        diag_parts.append(f"ESPN(未来{len(espn_future)}场)")
        _log(f"Tier3a 海外ESPN赛程源：未来未开球 {len(espn_future)} 场")
        if espn_future:
            merged = merge_fixture_lists(direct, espn_future)
            n_future = len(filter_future_fixtures(merged, now=ref, horizon_days=espn_horizon_days))
            return FixtureResolution(
                fixtures=merged,
                source=SOURCE_ESPN,
                note=(
                    f"国内直连与云端快照均无未来场次，已启用海外兜底赛程源：{n_future} 场"
                    "（暂无体彩盘口，可点『定向刷新平博』补全实时盘口）"
                ),
                use_rolling_archive=False,
                direct_error=direct_error,
                espn_used=True,
                future_count=n_future,
                tier_diagnostic=" -> ".join(diag_parts),
            )

    # -------- Tier 3b：海外平博 The Odds API（与 ESPN 互为补充，且自带平博盘口）--------
    odds_api_future: list[UpcomingFixture] = []
    if include_odds_api:
        try:
            if odds_api_fetcher is not None:
                odds_api = list(odds_api_fetcher() or [])  # engine_service 已持有 data_dir，无需传参
            else:
                odds_api = list(fetch_odds_api_upcoming_fixtures(data_dir) or [])
        except Exception as exc:
            _log(f"Tier3b 海外平博OddsAPI赛程源：拉取失败（继续降级）: {_short_err(f'{type(exc).__name__}: {exc}')}")
            odds_api = []
        odds_api_future = filter_future_fixtures(odds_api, now=ref, horizon_days=espn_horizon_days)
        diag_parts.append(f"OddsAPI(未来{len(odds_api_future)}场)")
        _log(f"Tier3b 海外平博OddsAPI赛程源：未来未开球 {len(odds_api_future)} 场")
        if odds_api_future:
            # ESPN 与 Odds API 合并去重（Odds API 优先级更高）
            merged = merge_fixture_lists(odds_api_future, merge_fixture_lists(direct, espn_future))
            n_future = len(filter_future_fixtures(merged, now=ref, horizon_days=espn_horizon_days))
            has_any_odds = any(f.had_odds is not None for f in odds_api_future)
            odds_hint = (
                "（已附带平博参考盘口，可点『定向刷新平博』补充亚盘/大小球）"
                if has_any_odds
                else "（0 额度免费赛程，暂无盘口，可点『定向刷新平博』按需拉取实时盘口）"
            )
            return FixtureResolution(
                fixtures=merged,
                source=SOURCE_ODDS_API,
                note=f"国内直连与云端快照均无未来场次，已启用海外平博兜底源：{n_future} 场{odds_hint}",
                use_rolling_archive=False,
                direct_error=direct_error,
                espn_used=bool(espn_future),
                odds_api_used=True,
                future_count=n_future,
                tier_diagnostic=" -> ".join(diag_parts),
            )

    # -------- 全部兜底失败：保留直连结果（可能为空），由上层回退本地归档历史场次 --------
    _log(f"全部赛程兜底源均无未来未开球场次，降级为本地归档。链路: {' -> '.join(diag_parts)}")
    return FixtureResolution(
        fixtures=direct,
        source=SOURCE_ARCHIVE,
        note=f"全部实时赛程源暂不可用（{_short_err(direct_error) or '未返回未来场次'}），当前仅展示本地归档历史场次",
        use_rolling_archive=True,
        direct_error=direct_error,
        future_count=0,
        tier_diagnostic=" -> ".join(diag_parts),
    )
