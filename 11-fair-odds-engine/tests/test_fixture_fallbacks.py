"""双层云端兜底赛程链路离线单元测试（Gist 快照 + 海外公开赛程源 + 直连失败自动切换）。

覆盖：
1. 赛程快照序列化/反序列化的安全空值与未来场次过滤；
2. Gist 独立快照文件 `live_fixtures_snapshot.json` 的上行/下行，且绝不改动账本 JSON；
3. 未配置 Gist 凭据时静默跳过（零网络请求）；
4. 海外 ESPN scoreboard 解析（联赛代码映射、队名中英对齐、无盘口安全空值）；
5. mock 体彩 567 / 雷速 405 失败后的『直连 -> Gist -> 海外源』自动切换；
6. 引擎服务 `fetch_today_upcoming()` 在直连全挂时仍返回未来未开球赛事且不抛错。
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from typing import Any

import pytest

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from src.data import fixture_fallbacks as ffb  # noqa: E402
from src.data.schema import bjt_now_naive  # noqa: E402
from src.data.sporttery_realtime import UpcomingFixture  # noqa: E402

NOW = datetime(2026, 12, 8, 20, 0, 0)


def _fixture(
    home: str = "阿森纳",
    away: str = "切尔西",
    hours_ahead: float = 6.0,
    competition: str = "英超",
    source_tag: str = "体彩",
    with_odds: bool = True,
    ref: datetime = NOW,
) -> UpcomingFixture:
    return UpcomingFixture(
        match_id=f"JC_{home}_{away}",
        match_num_str="周二001",
        competition=competition,
        pool_code="GLOBAL_CLUB",
        kickoff_time=ref + timedelta(hours=hours_ahead),
        home_team=home,
        away_team=away,
        home_rank="[英超1]",
        away_rank="[英超3]",
        had_odds=(1.85, 3.60, 4.20) if with_odds else None,
        hhad_line=-0.5 if with_odds else None,
        hhad_odds=(1.95, 3.40, 3.80) if with_odds else None,
        ou25_implied_odds=(1.90, 1.95) if with_odds else None,
        is_neutral_default=False,
        source_tag=source_tag,
        leisu_intel="主队核心中场伤停" if with_odds else "",
        hafu_odds=None,
        ttg_odds=None,
    )


# --------------------------------------------------------------------------------------
# 1. 序列化 / 反序列化 / 未来场次过滤
# --------------------------------------------------------------------------------------
def test_fixture_dict_roundtrip_preserves_odds_and_intel() -> None:
    fx = _fixture()
    row = ffb.fixture_to_dict(fx)
    restored = ffb.fixture_from_dict(row)

    assert restored is not None
    assert restored.home_team == fx.home_team
    assert restored.away_team == fx.away_team
    assert restored.kickoff_time == fx.kickoff_time
    assert restored.had_odds == (1.85, 3.60, 4.20)
    assert restored.hhad_line == -0.5
    assert restored.hhad_odds == (1.95, 3.40, 3.80)
    assert restored.ou25_implied_odds == (1.90, 1.95)
    assert restored.leisu_intel == fx.leisu_intel
    assert restored.pool_code == "GLOBAL_CLUB"


def test_fixture_from_dict_tolerates_missing_odds_and_bad_kickoff() -> None:
    # 无盘口字段（海外兜底源形态）：赔率必须为安全 None，绝不抛 KeyError / TypeError
    minimal = ffb.fixture_from_dict(
        {
            "match_id": "ESPN_eng.1_401",
            "match_num_str": "海外#0401",
            "competition": "英超",
            "kickoff_time": "2026-12-09T12:00:00",
            "home_team": "阿森纳",
            "away_team": "切尔西",
            "source_tag": "海外兜底",
        }
    )
    assert minimal is not None
    assert minimal.had_odds is None
    assert minimal.hhad_odds is None
    assert minimal.hhad_line is None
    assert minimal.ou25_implied_odds is None
    assert minimal.hafu_odds is None
    assert minimal.ttg_odds is None
    assert minimal.pool_code == "GLOBAL_CLUB"

    # 非法开球时间 / 缺队名：直接丢弃而不是抛异常
    assert ffb.fixture_from_dict({"kickoff_time": "not-a-date", "home_team": "A", "away_team": "B"}) is None
    assert ffb.fixture_from_dict({"kickoff_time": "2026-12-09T12:00:00", "home_team": "", "away_team": "B"}) is None
    assert ffb.fixture_from_dict(None) is None  # type: ignore[arg-type]


def test_filter_future_fixtures_excludes_finished_and_out_of_horizon() -> None:
    past = _fixture(hours_ahead=-3.0)
    soon = _fixture(hours_ahead=2.0)
    too_far = _fixture(hours_ahead=24 * 10)

    kept = ffb.filter_future_fixtures([past, soon, too_far], now=NOW, horizon_days=5)
    assert kept == [soon]
    assert ffb.has_future_fixtures([past], now=NOW) is False
    assert ffb.has_future_fixtures([past, soon], now=NOW) is True


def test_build_snapshot_payload_only_contains_future_fixtures() -> None:
    payload = ffb.build_snapshot_payload([_fixture(hours_ahead=-5), _fixture(hours_ahead=4)], now=NOW)
    assert payload["version"] == ffb.SNAPSHOT_VERSION
    assert payload["count"] == 1
    assert len(payload["fixtures"]) == 1
    assert payload["fixtures"][0]["home_team"] == "阿森纳"

    restored = ffb.parse_snapshot_payload(json.dumps(payload, ensure_ascii=False), now=NOW)
    assert len(restored) == 1 and restored[0].home_team == "阿森纳"

    # 兼容裸数组格式
    bare = ffb.parse_snapshot_payload([ffb.fixture_to_dict(_fixture())], now=NOW)
    assert len(bare) == 1
    # 脏数据安全降级
    assert ffb.parse_snapshot_payload("not-json", now=NOW) == []
    assert ffb.parse_snapshot_payload(None, now=NOW) == []


# --------------------------------------------------------------------------------------
# 2. Gist 快照（独立文件，账本零改动）
# --------------------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, status_code: int, payload: Any):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload


class _FakeGistServer:
    """最小可用的 GitHub Gist API 内存 Mock（get / patch）。"""

    def __init__(self) -> None:
        self.gists: dict[str, dict[str, Any]] = {}
        self.patch_calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_get(url: str, headers=None, timeout=10, **kwargs):
            gid = url.rsplit("/", 1)[-1]
            if gid not in self.gists:
                return _FakeResponse(404, {"message": "Not Found"})
            return _FakeResponse(200, self.gists[gid])

        def fake_patch(url: str, headers=None, json=None, timeout=10, **kwargs):
            gid = url.rsplit("/", 1)[-1]
            if gid not in self.gists:
                return _FakeResponse(404, {"message": "Not Found"})
            payload = (json or {}).get("files") or {}
            self.patch_calls.append(payload)
            for k, v in payload.items():
                self.gists[gid]["files"][k] = {"content": v["content"]}
            return _FakeResponse(200, self.gists[gid])

        monkeypatch.setattr("requests.get", fake_get)
        monkeypatch.setattr("requests.patch", fake_patch)

    def add_gist(self, gid: str, files: dict[str, str]) -> None:
        self.gists[gid] = {
            "id": gid,
            "description": "fair-odds-engine-cloud-sync",
            "files": {k: {"content": v} for k, v in files.items()},
        }


def _enable_gist(monkeypatch: pytest.MonkeyPatch, gist_id: str = "gid_test") -> None:
    for key in ("FAIR_ODDS_GIST_TOKEN", "GITHUB_GIST_TOKEN", "FAIR_ODDS_GIST_ID", "GITHUB_GIST_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token_123456")
    monkeypatch.setenv("GITHUB_GIST_ID", gist_id)


LEDGER_CONTENT = json.dumps(
    {"version": 1, "updated_at": "2026-12-01T10:00:00", "bets": [{"match_key": "abc"}], "deleted_keys": {}},
    ensure_ascii=False,
    indent=2,
)


def test_push_snapshot_writes_separate_file_and_never_touches_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _FakeGistServer()
    server.install(monkeypatch)
    _enable_gist(monkeypatch, "gid_test")
    server.add_gist("gid_test", {"fair_odds_bet_ledger.json": LEDGER_CONTENT})

    pushed = ffb.push_live_fixtures_snapshot(tmp_path, [_fixture(hours_ahead=5)], force=True, now=NOW)

    assert pushed is True
    files = server.gists["gid_test"]["files"]
    # 账本文件字节级未变
    assert files["fair_odds_bet_ledger.json"]["content"] == LEDGER_CONTENT
    # 快照写入独立文件
    assert ffb.SNAPSHOT_FILENAME in files
    snap_obj = json.loads(files[ffb.SNAPSHOT_FILENAME]["content"])
    assert snap_obj["count"] == 1 and snap_obj["fixtures"][0]["home_team"] == "阿森纳"
    # 只 PATCH 了快照文件本身
    assert server.patch_calls and all(list(call.keys()) == [ffb.SNAPSHOT_FILENAME] for call in server.patch_calls)


def test_push_snapshot_skips_silently_without_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("FAIR_ODDS_GIST_TOKEN", "GITHUB_GIST_TOKEN", "GITHUB_TOKEN", "FAIR_ODDS_GIST_ID", "GITHUB_GIST_ID"):
        monkeypatch.delenv(key, raising=False)

    def _no_network(*args, **kwargs):  # pragma: no cover - 触发即失败
        raise AssertionError("未配置 Gist 凭据时严禁发起任何网络请求")

    monkeypatch.setattr("requests.get", _no_network)
    monkeypatch.setattr("requests.patch", _no_network)

    assert ffb.push_live_fixtures_snapshot(tmp_path, [_fixture()], force=True, now=NOW) is False
    assert ffb.pull_live_fixtures_snapshot(tmp_path, now=NOW) == []


def test_push_snapshot_skips_when_no_future_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeGistServer()
    server.install(monkeypatch)
    _enable_gist(monkeypatch, "gid_test")
    server.add_gist("gid_test", {"fair_odds_bet_ledger.json": LEDGER_CONTENT})

    assert ffb.push_live_fixtures_snapshot(tmp_path, [_fixture(hours_ahead=-4)], force=True, now=NOW) is False
    assert server.patch_calls == []


def test_pull_snapshot_returns_only_future_fixtures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeGistServer()
    server.install(monkeypatch)
    _enable_gist(monkeypatch, "gid_test")
    payload = ffb.build_snapshot_payload(
        [_fixture(hours_ahead=8, home="利物浦"), _fixture(hours_ahead=-8, home="罗马")], now=NOW
    )
    server.add_gist(
        "gid_test",
        {
            "fair_odds_bet_ledger.json": LEDGER_CONTENT,
            ffb.SNAPSHOT_FILENAME: json.dumps(payload, ensure_ascii=False),
        },
    )

    got = ffb.pull_live_fixtures_snapshot(tmp_path, now=NOW)
    assert [f.home_team for f in got] == ["利物浦"]
    assert got[0].had_odds == (1.85, 3.60, 4.20)


def test_pull_snapshot_returns_empty_on_http_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_gist(monkeypatch, "gid_missing")

    def fake_get(url: str, headers=None, timeout=10, **kwargs):
        return _FakeResponse(500, {"message": "boom"})

    monkeypatch.setattr("requests.get", fake_get)
    assert ffb.pull_live_fixtures_snapshot(tmp_path, now=NOW) == []


# --------------------------------------------------------------------------------------
# 3. 海外 ESPN 公开赛程源解析
# --------------------------------------------------------------------------------------
def _espn_payload(ref: datetime = NOW) -> dict[str, Any]:
    from datetime import timezone
    from src.data.schema import to_bjt_aware

    def _utc_z(hours_offset: float) -> str:
        return (to_bjt_aware(ref) + timedelta(hours=hours_offset)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")

    def _event(ev_id: str, date: str, state: str, home: str, away: str, completed: bool = False) -> dict[str, Any]:
        return {
            "id": ev_id,
            "date": date,
            "status": {"type": {"state": state, "completed": completed}},
            "competitions": [
                {
                    "competitors": [
                        {"homeAway": "home", "team": {"displayName": home}},
                        {"homeAway": "away", "team": {"displayName": away}},
                    ]
                }
            ],
        }

    # 当 ref == NOW (2026-12-08 20:00 BJT): +32h -> 2026-12-10 04:00 BJT (2026-12-09T20:00Z)
    return {
        "events": [
            _event("401", _utc_z(32.0), "pre", "Arsenal", "Chelsea"),
            _event("402", _utc_z(55.5), "pre", "Real Madrid", "Barcelona"),
            _event("403", _utc_z(-1.0), "post", "Liverpool", "Everton", completed=True),
            _event("404", _utc_z(24.0 * 22), "pre", "Bayern Munich", "Dortmund"),
        ]
    }


def test_parse_espn_scoreboard_maps_pool_code_and_keeps_safe_empty_odds() -> None:
    got = ffb.parse_espn_scoreboard(
        _espn_payload(), competition="英超", league_slug="eng.1", now=NOW, horizon_days=3
    )

    # 只保留未来 3 天未开球赛事（已完场 403 与超窗 404 均被剔除）
    assert [f.match_id for f in got] == ["ESPN_eng.1_401", "ESPN_eng.1_402"]
    first = got[0]
    assert first.competition == "英超"
    assert first.pool_code == "GLOBAL_CLUB"
    assert first.home_team == "阿森纳"  # 英文队名自动对齐体彩/库内中文名
    assert first.away_team == "切尔西"
    assert first.kickoff_time == datetime(2026, 12, 10, 4, 0, 0)  # UTC 20:00 -> 北京 04:00
    assert first.had_odds is None and first.hhad_odds is None and first.ou25_implied_odds is None
    assert first.source_tag == "海外兜底"
    assert first.hafu_odds is None and first.ttg_odds is None

    # 欧冠：pool_code 依旧按统一路由规则
    ucl = ffb.parse_espn_scoreboard(
        _espn_payload(), competition="欧冠", league_slug="uefa.champions", now=NOW, horizon_days=3
    )
    assert ucl and all(f.pool_code == "GLOBAL_CLUB" for f in ucl)


def test_parse_espn_scoreboard_tolerates_garbage() -> None:
    assert ffb.parse_espn_scoreboard({}, "英超", "eng.1", now=NOW) == []
    assert ffb.parse_espn_scoreboard({"events": [None, 1, "x", {}]}, "英超", "eng.1", now=NOW) == []
    bad = {"events": [{"id": "9", "date": "bad-date", "status": {"type": {"state": "pre"}}, "competitions": [{"competitors": [{"homeAway": "home", "team": {"displayName": "A"}}, {"homeAway": "away", "team": {"displayName": "B"}}]}]}]}
    assert ffb.parse_espn_scoreboard(bad, "英超", "eng.1", now=NOW) == []


def test_align_team_name_to_cn_falls_back_to_original_english() -> None:
    assert ffb.align_team_name_to_cn("Arsenal") == "阿森纳"
    assert ffb.align_team_name_to_cn("曼彻斯特城") == "曼彻斯特城"  # 已是中文原样返回
    assert ffb.align_team_name_to_cn("Some Unknown Village FC") == "Some Unknown Village FC"


def test_fetch_espn_upcoming_fixtures_survives_all_request_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*args, **kwargs):
        raise RuntimeError("567 Server Error")

    monkeypatch.setattr("requests.get", _boom)
    assert ffb.fetch_espn_upcoming_fixtures(now=NOW, league_slugs={"eng.1": "英超"}) == []


def test_fetch_espn_upcoming_fixtures_parses_mocked_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Ok:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> Any:
            return _espn_payload()

    monkeypatch.setattr("requests.get", lambda *a, **k: _Ok())
    got = ffb.fetch_espn_upcoming_fixtures(now=NOW, league_slugs={"eng.1": "英超"})
    assert {f.home_team for f in got} == {"阿森纳", "皇家马德里"}


# --------------------------------------------------------------------------------------
# 4. 兜底调度：直连 567/405 失败后自动切换
# --------------------------------------------------------------------------------------
def test_resolve_prefers_direct_and_pushes_snapshot(tmp_path: Path) -> None:
    pushed: list[int] = []
    calls: list[str] = []

    def _pusher(_data_dir, fixtures, **kwargs):
        pushed.append(len(list(fixtures)))
        return True

    def _puller(*args, **kwargs):  # pragma: no cover - 不应被调用
        calls.append("gist")
        return []

    def _espn(**kwargs):  # pragma: no cover - 不应被调用
        calls.append("espn")
        return []

    direct = [_fixture(hours_ahead=6), _fixture(hours_ahead=-2, home="罗马")]
    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        lambda: direct,
        now=NOW,
        snapshot_pusher=_pusher,
        snapshot_puller=_puller,
        espn_fetcher=_espn,
    )

    assert res.source == ffb.SOURCE_DIRECT
    assert res.future_count == 1
    assert res.use_rolling_archive is True
    assert pushed == [1]  # 只把未来场次写入快照
    assert calls == []  # 直连成功时绝不触发任何兜底源


def test_resolve_switches_to_gist_snapshot_on_567_405(tmp_path: Path) -> None:
    def _blocked_direct():
        raise RuntimeError("567 Server Error: https://webapi.sporttery.cn/... ; 405 Client Error: Not Allowed https://www.leisu.com/guide")

    espn_calls: list[str] = []

    def _espn(**kwargs):  # pragma: no cover - 不应被调用
        espn_calls.append("espn")
        return []

    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        _blocked_direct,
        now=NOW,
        snapshot_puller=lambda *a, **k: [_fixture(hours_ahead=7)],
        espn_fetcher=_espn,
    )

    assert res.source == ffb.SOURCE_GIST
    assert res.snapshot_used is True and res.espn_used is False
    assert res.future_count == 1
    assert len(res.fixtures) == 1 and res.fixtures[0].home_team == "阿森纳"
    assert "567" in res.note
    assert espn_calls == []


def test_resolve_switches_to_espn_when_direct_and_gist_both_empty(tmp_path: Path) -> None:
    def _blocked_direct():
        raise RuntimeError("405 Client Error: Not Allowed for url: https://www.leisu.com/guide")

    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        _blocked_direct,
        now=NOW,
        snapshot_puller=lambda *a, **k: [],
        espn_fetcher=lambda **k: [
            ffb.parse_espn_scoreboard(_espn_payload(), "英超", "eng.1", now=NOW, horizon_days=3)[0]
        ],
    )

    assert res.source == ffb.SOURCE_ESPN
    assert res.espn_used is True
    assert res.use_rolling_archive is False  # 海外源不读写本地国内滚动归档
    assert res.future_count == 1
    assert res.fixtures[0].had_odds is None


def test_resolve_never_raises_when_all_sources_fail(tmp_path: Path) -> None:
    def _boom(*args, **kwargs):
        raise RuntimeError("network down")

    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        _boom,
        now=NOW,
        snapshot_puller=_boom,
        espn_fetcher=_boom,
        odds_api_fetcher=_boom,
    )

    assert res.source == ffb.SOURCE_ARCHIVE
    assert res.fixtures == []
    assert res.future_count == 0
    assert "network down" in res.note


# --------------------------------------------------------------------------------------
# 5. 引擎服务集成：直连全挂时仍返回未来未开球赛事
# --------------------------------------------------------------------------------------
def test_engine_service_falls_back_to_espn_and_reports_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import engine_service as es

    svc = es.FairOddsPricingService(tmp_path)

    def _blocked(*args, **kwargs):
        raise RuntimeError("567 Server Error")

    live_now = bjt_now_naive()
    monkeypatch.setattr(svc._rt_collector, "fetch_today_upcoming", _blocked)
    monkeypatch.setattr(es, "fetch_leisu_guide_fixtures", _blocked)
    monkeypatch.setattr(ffb, "pull_live_fixtures_snapshot", lambda *a, **k: [])
    monkeypatch.setattr(
        svc,
        "_fetch_espn_fallback_fixtures",
        lambda: [ffb.parse_espn_scoreboard(_espn_payload(ref=live_now), "英超", "eng.1", now=live_now, horizon_days=3)[0]],
    )

    got = svc.fetch_today_upcoming(use_cache_first=True, include_leisu=True)

    assert got, "直连被 567/405 拦截时仍必须返回海外兜底赛程"
    assert svc.last_fixture_source == ffb.SOURCE_ESPN
    assert all(f.kickoff_time > bjt_now_naive() for f in got)
    assert not (tmp_path / "raw_live" / "rolling_fixtures_archive.json").exists()  # 海外源不污染归档


def test_espn_fixture_prices_safely_without_sporttery_odds() -> None:
    """海外兜底赛程无任何体彩盘口时，`price_match()` 必须正常运行（绝不 TypeError / KeyError）。"""
    from src.engine_service import FairOddsPricingService

    engine_root = Path(__file__).resolve().parents[1]
    if not (engine_root / "data" / "fair_odds.db").exists():
        pytest.skip("缺少本地 fair_odds.db 底库")

    svc = FairOddsPricingService(engine_root / "data")
    live_now = bjt_now_naive()
    fx = ffb.parse_espn_scoreboard(
        _espn_payload(ref=live_now), competition="英超", league_slug="eng.1", now=live_now, horizon_days=3
    )[0]

    # 完全复刻 app.py 大厅的调用方式（无盘口时所有赔率参数均为 None）
    out = svc.price_match(
        league=fx.pool_code,
        home_team=fx.home_team,
        away_team=fx.away_team,
        neutral_venue=fx.is_neutral_default,
        home_rank_tag=fx.home_rank,
        away_rank_tag=fx.away_rank,
        hhad_line=fx.hhad_line,
        hhad_odds=fx.hhad_odds,
        hafu_odds=fx.hafu_odds,
        ttg_odds=fx.ttg_odds,
        kickoff_time=fx.kickoff_time,
        open_1x2=fx.had_odds,
        live_1x2=fx.had_odds,
        open_ah_line=None,
        live_ah_line=None,
        live_ah_odds=None,
        live_ou_line=None,
        live_ou_odds=None,
    )

    assert len(out.fair_odds_1x2) == 3
    assert all(o > 1.0 for o in out.fair_odds_1x2)
    assert abs(sum(out.final_probs_1x2) - 1.0) < 1e-9


def test_engine_service_uses_gist_snapshot_when_direct_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import engine_service as es

    svc = es.FairOddsPricingService(tmp_path)

    def _blocked(*args, **kwargs):
        raise RuntimeError("405 Client Error: Not Allowed")

    monkeypatch.setattr(svc._rt_collector, "fetch_today_upcoming", _blocked)
    monkeypatch.setattr(es, "fetch_leisu_guide_fixtures", _blocked)
    live_now = bjt_now_naive()
    monkeypatch.setattr(
        ffb,
        "pull_live_fixtures_snapshot",
        lambda *a, **k: [_fixture(hours_ahead=9, home="利物浦", away="埃弗顿", ref=live_now)],
    )
    monkeypatch.setattr(svc, "_fetch_espn_fallback_fixtures", lambda: [])

    got = svc.fetch_today_upcoming(use_cache_first=True, include_leisu=True)

    assert [f.home_team for f in got] == ["利物浦"]
    assert svc.last_fixture_source == ffb.SOURCE_GIST
    assert got[0].had_odds == (1.85, 3.60, 4.20)


# --------------------------------------------------------------------------------------
# 6. 海外平博 The Odds API 兜底源 + 降级链路诊断
# --------------------------------------------------------------------------------------
def _odds_api_event(
    home: str = "Arsenal",
    away: str = "Chelsea",
    hours_ahead: float = 10.0,
    with_pinnacle: bool = True,
    ref: datetime = NOW,
) -> dict[str, Any]:
    """构造一个 The Odds API `/sports/{key}/odds` 风格的事件。"""
    from datetime import timezone
    from src.data.schema import to_bjt_aware

    ct = (to_bjt_aware(ref) + timedelta(hours=hours_ahead)).astimezone(timezone.utc)
    ev: dict[str, Any] = {
        "id": "ev_001",
        "home_team": home,
        "away_team": away,
        "commence_time": ct.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if with_pinnacle:
        ev["bookmakers"] = [
            {
                "key": "pinnacle",
                "title": "Pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": home, "price": 2.15},
                            {"name": "Draw", "price": 3.40},
                            {"name": away, "price": 3.25},
                        ],
                    },
                    {
                        "key": "spreads",
                        "outcomes": [
                            {"name": home, "price": 1.95, "point": -0.5},
                            {"name": away, "price": 1.90, "point": 0.5},
                        ],
                    },
                    {
                        "key": "totals",
                        "outcomes": [
                            {"name": "Over", "price": 1.88, "point": 2.5},
                            {"name": "Under", "price": 1.92, "point": 2.5},
                        ],
                    },
                ],
            }
        ]
    else:
        ev["bookmakers"] = []
    return ev


def test_parse_odds_api_events_maps_pinnacle_odds_to_cn() -> None:
    got = ffb.parse_odds_api_events([_odds_api_event()], "英超", now=NOW, horizon_days=3)

    assert len(got) == 1
    fx = got[0]
    assert fx.home_team == "阿森纳"  # 英文队名自动对齐中文
    assert fx.away_team == "切尔西"
    assert fx.competition == "英超"
    assert fx.pool_code == "GLOBAL_CLUB"
    assert fx.source_tag == "海外兜底"
    # h2h（3 项 1X2）仅当 3 个赔率均 > 1.0 才赋值
    assert fx.had_odds == (2.15, 3.40, 3.25)
    # spreads 是 2 项亚盘让球，不是体彩 3 项 HHAD，必须保持 None，防止 devig_1x2(*hhad_odds) TypeError
    assert fx.hhad_line is None
    assert fx.hhad_odds is None
    # totals（2 项大小球）
    assert fx.ou25_implied_odds == (1.88, 1.92)


def test_parse_odds_api_events_tolerates_missing_bookmakers() -> None:
    got = ffb.parse_odds_api_events([_odds_api_event(with_pinnacle=False)], "英超", now=NOW, horizon_days=3)
    assert len(got) == 1
    assert got[0].had_odds is None
    assert got[0].hhad_line is None


def test_fetch_odds_api_skips_silently_without_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_network(*args, **kwargs):  # pragma: no cover - 触发即失败
        raise AssertionError("未配置 API Key 时严禁发起任何网络请求")

    monkeypatch.setattr("requests.get", _no_network)
    # tmp_path 下无 odds_api_key.json
    assert ffb.fetch_odds_api_upcoming_fixtures(tmp_path, now=NOW) == []


# --------------------------------------------------------------------------------------
# 7b. 额度止血：大厅兜底必须用 0 额度 /events 接口，严禁 /odds
# --------------------------------------------------------------------------------------
def _events_endpoint_payload(ref: datetime = NOW) -> list[dict[str, Any]]:
    """The Odds API `/sports/{key}/events` 精简结构（无 bookmakers 字段）。"""
    from datetime import timezone
    from src.data.schema import to_bjt_aware

    ct = (to_bjt_aware(ref) + timedelta(hours=10)).astimezone(timezone.utc)
    return [
        {
            "id": "ev_events_001",
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "commence_time": ct.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sport_key": "soccer_epl",
        },
        {
            "id": "ev_events_002",
            "home_team": "Real Madrid",
            "away_team": "Barcelona",
            # 超出 3 天窗口（ref + 100h），应被过滤
            "commence_time": (to_bjt_aware(ref) + timedelta(hours=100)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    ]


class _CapturingResponse:
    def __init__(self, status_code: int, payload: Any, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> Any:
        return self._payload


def test_fetch_odds_api_uses_events_endpoint_not_odds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """额度止血核心断言：fetch_odds_api_upcoming_fixtures 必须请求 /events（0 额度），严禁 /odds（收费）。"""
    # 写入一个假的 API Key（与 load_saved_odds_api_key 的读取路径/字段一致）
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    cfg_path = tmp_path / "raw_live" / "odds_api_config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    import json as _json

    cfg_path.write_text(_json.dumps({"the_odds_api_key": "fake_key_for_test"}), encoding="utf-8")

    requested_urls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None, **kwargs):
        requested_urls.append(url)
        return _CapturingResponse(200, _events_endpoint_payload(), {"x-requests-remaining": "146", "x-requests-used": "0"})

    monkeypatch.setattr("requests.get", fake_get)

    got = ffb.fetch_odds_api_upcoming_fixtures(tmp_path, now=NOW, sport_keys=["soccer_epl"])

    assert len(requested_urls) == 1
    assert "/events" in requested_urls[0]
    assert "/odds" not in requested_urls[0], "严禁请求收费的 /odds 接口！"
    assert len(got) == 1  # 只有 1 场在 3 天窗口内


def test_parse_odds_api_events_events_endpoint_no_bookmakers() -> None:
    """/events 精简结构（无 bookmakers）解析后盘口必须全 None。"""
    got = ffb.parse_odds_api_events(_events_endpoint_payload(), "英超", now=NOW, horizon_days=3)

    assert len(got) == 1  # ev_events_002 超 3 天窗口被滤
    fx = got[0]
    assert fx.home_team == "阿森纳"
    assert fx.away_team == "切尔西"
    assert fx.had_odds is None
    assert fx.hhad_line is None
    assert fx.hhad_odds is None
    assert fx.ou25_implied_odds is None


def test_events_endpoint_fixture_prices_safely_via_price_match() -> None:
    """/events 无盘口赛程直接喂 price_match() 必须零 TypeError/KeyError。"""
    engine_root = Path(__file__).resolve().parents[1]
    if not (engine_root / "data" / "fair_odds.db").exists():
        pytest.skip("缺少本地 fair_odds.db 底库")

    from src.engine_service import FairOddsPricingService

    svc = FairOddsPricingService(engine_root / "data")
    live_now = bjt_now_naive()
    fx = ffb.parse_odds_api_events(_events_endpoint_payload(ref=live_now), "英超", now=live_now, horizon_days=3)[0]

    out = svc.price_match(
        league=fx.pool_code,
        home_team=fx.home_team,
        away_team=fx.away_team,
        kickoff_time=fx.kickoff_time,
        open_1x2=fx.had_odds,   # None
        live_1x2=fx.had_odds,   # None
        open_ah_line=None,
        live_ah_line=None,
        live_ah_odds=None,
        hhad_line=fx.hhad_line,   # None
        hhad_odds=fx.hhad_odds,   # None
        hafu_odds=fx.hafu_odds,
        ttg_odds=fx.ttg_odds,
    )
    assert len(out.fair_odds_1x2) == 3
    assert all(o > 1.0 for o in out.fair_odds_1x2)


def test_resolve_switches_to_odds_api_when_direct_gist_espn_all_empty(tmp_path: Path) -> None:
    def _blocked_direct():
        raise RuntimeError("567 Server Error")

    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        _blocked_direct,
        now=NOW,
        snapshot_puller=lambda *a, **k: [],
        espn_fetcher=lambda **k: [],
        odds_api_fetcher=lambda *a, **k: ffb.parse_odds_api_events([_odds_api_event()], "英超", now=NOW, horizon_days=3),
    )

    assert res.source == ffb.SOURCE_ODDS_API
    assert res.odds_api_used is True
    assert res.espn_used is False
    assert res.use_rolling_archive is False  # 海外平博源也不读写本地国内滚动归档
    assert res.future_count == 1
    assert res.fixtures[0].had_odds == (2.15, 3.40, 3.25)  # 自带平博盘口


def test_resolve_tier_diagnostic_records_full_degradation_chain(tmp_path: Path) -> None:
    """无论最终是否 0 场，tier_diagnostic 都必须记录完整降级链路。"""
    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        lambda: [_fixture(hours_ahead=-5)],  # 直连全完场
        now=NOW,
        snapshot_puller=lambda *a, **k: [],  # Gist 无快照
        espn_fetcher=lambda **k: [],  # ESPN 无赛事
        odds_api_fetcher=lambda *a, **k: [],  # Odds API 无赛事
    )

    assert res.source == ffb.SOURCE_ARCHIVE
    assert res.future_count == 0
    diag = res.tier_diagnostic
    # 必须按顺序记录每一层
    assert "直连(总1/未来0场)" in diag
    assert "Gist快照(未来0场)" in diag
    assert "ESPN(未来0场)" in diag
    assert "OddsAPI(未来0场)" in diag


def test_resolve_direct_success_also_records_tier_diagnostic(tmp_path: Path) -> None:
    res = ffb.resolve_upcoming_fixtures(
        tmp_path,
        lambda: [_fixture(hours_ahead=6), _fixture(hours_ahead=-2)],
        now=NOW,
        snapshot_puller=lambda *a, **k: [],
        espn_fetcher=lambda **k: [],
        odds_api_fetcher=lambda *a, **k: [],
    )
    assert res.source == ffb.SOURCE_DIRECT
    assert "直连(总2/未来1场)" in res.tier_diagnostic


# --------------------------------------------------------------------------------------
# 7. 端到端回归：OddsAPI 赛程直接喂给 price_match() 零报错 + 防呆
# --------------------------------------------------------------------------------------
def test_odds_api_fixture_prices_safely_via_price_match() -> None:
    """OddsAPI 解析出的赛程（h2h+spreads+totals）直接喂给 app.py 同款 price_match()，必须零 TypeError/KeyError。

    这是线上崩溃的精确复现：parse_odds_api_events 曾把 2 项 spreads 塞进 hhad_odds，
    导致 devig_1x2(*hhad_odds) 解包 2 个参数给需要 3 个参数的函数而 TypeError。
    """
    engine_root = Path(__file__).resolve().parents[1]
    if not (engine_root / "data" / "fair_odds.db").exists():
        pytest.skip("缺少本地 fair_odds.db 底库")

    from src.engine_service import FairOddsPricingService

    svc = FairOddsPricingService(engine_root / "data")
    live_now = bjt_now_naive()
    fx = ffb.parse_odds_api_events([_odds_api_event(ref=live_now)], "英超", now=live_now, horizon_days=3)[0]

    # 完全复刻 app.py 大厅的调用方式（had_odds 传给 open_1x2/live_1x2，hhad 保持 None）
    out = svc.price_match(
        league=fx.pool_code,
        home_team=fx.home_team,
        away_team=fx.away_team,
        neutral_venue=fx.is_neutral_default,
        home_rank_tag=fx.home_rank,
        away_rank_tag=fx.away_rank,
        hhad_line=fx.hhad_line,
        hhad_odds=fx.hhad_odds,
        hafu_odds=fx.hafu_odds,
        ttg_odds=fx.ttg_odds,
        kickoff_time=fx.kickoff_time,
        open_1x2=fx.had_odds,
        live_1x2=fx.had_odds,
        open_ah_line=None,
        live_ah_line=None,
        live_ah_odds=None,
        live_ou_line=None,
        live_ou_odds=None,
    )

    assert len(out.fair_odds_1x2) == 3
    assert all(o > 1.0 for o in out.fair_odds_1x2)
    assert abs(sum(out.final_probs_1x2) - 1.0) < 1e-9


def test_price_match_survives_hhad_line_without_hhad_odds() -> None:
    """防呆：hhad_line=-1 但 hhad_odds=None 时绝不崩溃（残缺让球线安全跳过）。"""
    engine_root = Path(__file__).resolve().parents[1]
    if not (engine_root / "data" / "fair_odds.db").exists():
        pytest.skip("缺少本地 fair_odds.db 底库")

    from src.engine_service import FairOddsPricingService

    svc = FairOddsPricingService(engine_root / "data")
    out = svc.price_match(
        league="GLOBAL_CLUB",
        home_team="阿森纳",
        away_team="切尔西",
        kickoff_time=bjt_now_naive() + timedelta(hours=6),
        open_1x2=None,
        live_1x2=None,
        open_ah_line=None,
        live_ah_line=None,
        live_ah_odds=None,
        hhad_line=-1,          # 有让球线
        hhad_odds=None,         # 但无让球赔率 → 必须安全跳过
        hafu_odds=None,
        ttg_odds=None,
    )
    assert len(out.fair_odds_1x2) == 3


def test_price_match_survives_two_element_hhad_odds() -> None:
    """防呆：2 元素 hhad_odds（错误塞入的 spreads）绝不触发 devig_1x2 TypeError。

    这是线上 49 场崩溃的精确根因：parse_odds_api_events 曾把 2 项 spreads 赋值给 hhad_odds，
    price_match 守卫 all(x > 1.0 for x in hhad_odds) 对 2 元素也通过，
    但 devig_1x2(*hhad_odds) 解包 2 个参数 → TypeError。
    """
    engine_root = Path(__file__).resolve().parents[1]
    if not (engine_root / "data" / "fair_odds.db").exists():
        pytest.skip("缺少本地 fair_odds.db 底库")

    from src.engine_service import FairOddsPricingService

    svc = FairOddsPricingService(engine_root / "data")
    # 直接模拟残缺的 2 元素 hhad_odds（修复前的错误数据形态）
    out = svc.price_match(
        league="GLOBAL_CLUB",
        home_team="阿森纳",
        away_team="切尔西",
        kickoff_time=bjt_now_naive() + timedelta(hours=6),
        open_1x2=None,
        live_1x2=None,
        open_ah_line=None,
        live_ah_line=None,
        live_ah_odds=None,
        hhad_line=-0.5,
        hhad_odds=(1.95, 1.90),   # 2 元素 → 必须 len 校验拦截，安全跳过
        hafu_odds=None,
        ttg_odds=None,
    )
    assert len(out.fair_odds_1x2) == 3
    assert all(o > 1.0 for o in out.fair_odds_1x2)


# --------------------------------------------------------------------------------------
# 8. 专项回归：时区 UTC 转换 / Gist 文件名统一 / ESPN 403 短路 / 队名防误匹配
# --------------------------------------------------------------------------------------
def test_fetch_odds_api_converts_bjt_to_utc_for_commence_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：北京时间 NOW (20:00 BJT) 必须转换为 UTC (12:00Z) 发送给 The Odds API，绝不能错位 8 小时。"""
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    cfg_path = tmp_path / "raw_live" / "odds_api_config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"the_odds_api_key": "fake_key_tz"}), encoding="utf-8")

    captured_params: list[dict[str, Any]] = []

    def fake_get(url, params=None, headers=None, timeout=None, **kwargs):
        captured_params.append(dict(params or {}))
        return _CapturingResponse(200, _events_endpoint_payload(ref=NOW))

    monkeypatch.setattr("requests.get", fake_get)
    got = ffb.fetch_odds_api_upcoming_fixtures(tmp_path, now=NOW, days_ahead=3, sport_keys=["soccer_epl"])

    assert len(captured_params) == 1
    assert captured_params[0]["commenceTimeFrom"] == "2026-12-08T12:00:00Z"
    assert captured_params[0]["commenceTimeTo"] == "2026-12-11T12:00:00Z"
    assert len(got) == 1


def test_pull_snapshot_reads_unified_cloud_sync_filename_and_legacy_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：pull_live_fixtures_snapshot 必须读取 cloud_sync 写入的 fair_odds_live_fixtures.json，并兼容旧文件名。"""
    from src.backtest import cloud_sync as cs

    assert ffb.SNAPSHOT_FILENAME == cs.FIXTURES_FILENAME == "fair_odds_live_fixtures.json"

    server = _FakeGistServer()
    server.install(monkeypatch)
    _enable_gist(monkeypatch, "gid_unified")

    primary_payload = ffb.build_snapshot_payload([_fixture(hours_ahead=5, home="阿森纳", away="切尔西")], now=NOW)
    legacy_payload = ffb.build_snapshot_payload([_fixture(hours_ahead=7, home="利物浦", away="埃弗顿")], now=NOW)
    server.add_gist(
        "gid_unified",
        {
            cs.LEDGER_FILENAME: LEDGER_CONTENT,
            cs.FIXTURES_FILENAME: json.dumps(primary_payload, ensure_ascii=False),
            ffb.LEGACY_SNAPSHOT_FILENAME: json.dumps(legacy_payload, ensure_ascii=False),
        },
    )

    got = ffb.pull_live_fixtures_snapshot(tmp_path, now=NOW)
    assert {f.home_team for f in got} == {"阿森纳", "利物浦"}


def test_fetch_espn_short_circuits_extra_slugs_on_403(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归：ESPN 主力联赛全部 403 被 WAF 拦截时，必须立即短路，不再浪费请求打补充联赛。"""
    requested_urls: list[str] = []

    def fake_get(url, headers=None, timeout=None, **kwargs):
        requested_urls.append(url)
        return _CapturingResponse(403, {})

    monkeypatch.setattr("requests.get", fake_get)
    got = ffb.fetch_espn_upcoming_fixtures(now=NOW, days_ahead=3)

    assert got == []
    assert len(requested_urls) == len(ffb.ESPN_LEAGUE_SLUGS)


def test_align_team_name_to_cn_avoids_ambiguous_token_collisions() -> None:
    """回归：禁止用泛化短词（inter/paris/real）把无关球队误映射为国米/大巴黎/皇马。"""
    assert ffb.align_team_name_to_cn("Inter Miami") == "Inter Miami"
    assert ffb.align_team_name_to_cn("Inter Miami CF") == "Inter Miami CF"
    assert ffb.align_team_name_to_cn("Real Salt Lake") == "Real Salt Lake"
    assert ffb.align_team_name_to_cn("Paris FC") != "巴黎圣日耳曼"
    assert ffb.align_team_name_to_cn("Liverpool FC") == "利物浦"
    assert ffb.align_team_name_to_cn("Arsenal") == "阿森纳"


def test_align_team_name_handles_latin_diacritics_and_quota_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：带重音符号的欧洲队名（如 Atlético Madrid）必须正确对齐中文，且额度预估/海外比分防偷跑生效。"""
    from src.data.odds_autofill import TheOddsAPIClient
    from src.data import overseas_scores as osc
    from src.pricing.risk_policy import log_linear_blend_probs

    assert ffb.align_team_name_to_cn("Atlético Madrid") in ("马德里竞技", "马竞")
    assert ffb.align_team_name_to_cn("Bayern München") in ("拜仁慕尼黑", "拜仁")
    assert ffb.align_team_name_to_cn("1. FC Köln") == "科隆"

    # 额度预估：未缓存按 3 额度/联赛计费；命中缓存 0 额度
    client = TheOddsAPIClient(tmp_path, api_key="fake_key")
    fx_epl = _fixture(competition="英超")
    fx_jpn = _fixture(competition="日职")
    est = client.estimate_targeted_sync_cost([fx_epl, fx_jpn], force_refresh=False)
    assert est["leagues_total"] == 2
    assert est["estimated_credits"] == 6

    # 模拟写入 1 个联赛的本地缓存后，仅剩 1 个联赛需要请求（3 额度）
    import time as _time

    client._save_cache({"soccer_epl": {"ts": _time.time(), "events": [], "remaining": "412"}})
    est2 = client.estimate_targeted_sync_cost([fx_epl, fx_jpn], force_refresh=False)
    assert est2["leagues_cached"] == 1
    assert est2["estimated_credits"] == 3
    assert est2["cached_remaining"] == "412"

    # 海外比分兜底默认严禁调用收费 /scores 接口
    called_urls: list[str] = []

    def fake_get(url, *args, **kwargs):
        called_urls.append(str(url))
        return _CapturingResponse(200, [])

    monkeypatch.setattr("requests.get", fake_get)
    osc.fetch_overseas_finished_scores_for_bets(
        [
            {
                "bet_id": 1,
                "kickoff_time": (bjt_now_naive() - timedelta(hours=5)).isoformat(),
                "home_team": "阿森纳",
                "away_team": "切尔西",
                "competition": "英超",
            }
        ],
        odds_api_key="fake_key_should_not_spend",
    )
    assert all("the-odds-api.com" not in u for u in called_urls)

    # 对数线性意见池严格归一化且介于模型与市场之间
    post = log_linear_blend_probs((0.60, 0.25, 0.15), (0.45, 0.30, 0.25), model_weight=0.45)
    assert abs(sum(post) - 1.0) < 1e-9
    assert 0.45 < post[0] < 0.60
