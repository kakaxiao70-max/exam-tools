from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.bet_ledger import BetLedgerStore
from src.backtest import cloud_sync
from src.data.odds_autofill import load_saved_odds_api_key, save_odds_api_key


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload


class _FakeGistServer:
    """In-memory mock of GitHub Gist API for testing bidirectional cloud sync."""

    def __init__(self) -> None:
        self.gists: dict[str, dict[str, Any]] = {}
        self.seq = 0

    def install(self, monkeypatch) -> None:
        def fake_get(url: str, headers=None, timeout=10):
            if url.startswith(f"{cloud_sync.GIST_API_BASE}?"):
                return _FakeResponse(200, list(self.gists.values()))
            gid = url.rsplit("/", 1)[-1]
            if gid not in self.gists:
                return _FakeResponse(404, {"message": "Not Found"})
            return _FakeResponse(200, self.gists[gid])

        def fake_post(url: str, headers=None, json=None, timeout=10):
            self.seq += 1
            gid = f"mock_gist_{self.seq}"
            obj = {
                "id": gid,
                "description": (json or {}).get("description", ""),
                "public": (json or {}).get("public", False),
                "files": {
                    k: {"content": v["content"]}
                    for k, v in ((json or {}).get("files") or {}).items()
                },
            }
            self.gists[gid] = obj
            return _FakeResponse(201, obj)

        def fake_patch(url: str, headers=None, json=None, timeout=10):
            gid = url.rsplit("/", 1)[-1]
            if gid not in self.gists:
                return _FakeResponse(404, {"message": "Not Found"})
            for k, v in ((json or {}).get("files") or {}).items():
                self.gists[gid]["files"][k] = {"content": v["content"]}
            return _FakeResponse(200, self.gists[gid])

        monkeypatch.setattr(cloud_sync.requests, "get", fake_get)
        monkeypatch.setattr(cloud_sync.requests, "post", fake_post)
        monkeypatch.setattr(cloud_sync.requests, "patch", fake_patch)


def test_cloud_sync_creates_gist_and_restores_after_container_reset(tmp_path, monkeypatch) -> None:
    server = _FakeGistServer()
    server.install(monkeypatch)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token_123")
    monkeypatch.delenv("GITHUB_GIST_ID", raising=False)

    # Container 1: record bets + save API key + push to cloud
    c1_data = tmp_path / "c1" / "data"
    c1_db = c1_data / "fair_odds.db"
    save_odds_api_key(c1_data, "odds_secret_xyz")
    with BetLedgerStore(c1_db, cloud_sync=True) as store:
        bid = store.record_bet(
            kickoff_time=datetime(2026, 12, 5, 20, 0),
            league_pool="E0",
            competition="英超",
            home_team="阿森纳",
            away_team="切尔西",
            market="ah",
            selection_code="home",
            selection_label="主队 -0.5",
            line=-0.5,
            model_prob=0.58,
            fair_odds=1.72,
            taken_odds=1.92,
            stake=250.0,
            notes="云端测试单",
        )
        store.settle_bet_by_score(bid, 2, 0)
        store.update_closing_odds(bid, 1.85)
    assert cloud_sync.push_api_key_to_cloud(c1_data, "odds_secret_xyz") is True

    # Verify private gist was auto-created
    assert len(server.gists) == 1
    gist_obj = next(iter(server.gists.values()))
    assert gist_obj["public"] is False

    # Container 2 (simulates Streamlit Cloud wipe/redeploy): empty DB, no local config
    c2_data = tmp_path / "c2" / "data"
    c2_db = c2_data / "fair_odds.db"
    res = cloud_sync.pull_and_merge_from_cloud(c2_db, c2_data)
    assert res["ok"] is True
    assert res["inserted_from_cloud"] == 1
    assert res["api_key_restored"] is True
    assert load_saved_odds_api_key(c2_data) == "odds_secret_xyz"

    with BetLedgerStore(c2_db) as store2:
        df = store2.list_dataframe()
        assert len(df) == 1
        row = df.iloc[0]
        assert row["home_team"] == "阿森纳"
        assert row["status"] == "WIN"
        assert float(row["pnl"]) == 230.0
        assert float(row["closing_odds"]) == 1.85


def test_cloud_sync_delete_tombstone_and_readd(tmp_path, monkeypatch) -> None:
    server = _FakeGistServer()
    server.install(monkeypatch)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token_456")

    c1_data = tmp_path / "c1" / "data"
    c1_db = c1_data / "fair_odds.db"
    with BetLedgerStore(c1_db, cloud_sync=True) as store:
        bid = store.record_bet(
            kickoff_time=datetime(2026, 12, 6, 18, 0),
            league_pool="D1",
            competition="德甲",
            home_team="拜仁慕尼黑",
            away_team="多特蒙德",
            market="1x2",
            selection_code="H",
            selection_label="主胜",
            line=None,
            model_prob=0.62,
            fair_odds=1.61,
            taken_odds=1.75,
            stake=100.0,
        )
        # Delete bet in C1
        store.delete_bet(bid)

    # Container 2 starts with an older local DB that still had the deleted bet
    c2_data = tmp_path / "c2" / "data"
    c2_db = c2_data / "fair_odds.db"
    with BetLedgerStore(c2_db, cloud_sync=False) as old_store:
        old_store.record_bet(
            kickoff_time=datetime(2026, 12, 6, 18, 0),
            league_pool="D1",
            competition="德甲",
            home_team="拜仁慕尼黑",
            away_team="多特蒙德",
            market="1x2",
            selection_code="H",
            selection_label="主胜",
            line=None,
            model_prob=0.62,
            fair_odds=1.61,
            taken_odds=1.75,
            stake=100.0,
        )

    res = cloud_sync.pull_and_merge_from_cloud(c2_db, c2_data)
    assert res["ok"] is True
    assert res["deleted_from_cloud"] == 1
    with BetLedgerStore(c2_db) as s2:
        assert s2.list_dataframe().empty

    # Re-adding the same bet later clears tombstone and persists
    with BetLedgerStore(c2_db, cloud_sync=True) as s2:
        s2.record_bet(
            kickoff_time=datetime(2026, 12, 6, 18, 0),
            league_pool="D1",
            competition="德甲",
            home_team="拜仁慕尼黑",
            away_team="多特蒙德",
            market="1x2",
            selection_code="H",
            selection_label="主胜",
            line=None,
            model_prob=0.62,
            fair_odds=1.61,
            taken_odds=1.80,
            stake=150.0,
        )

    c3_data = tmp_path / "c3" / "data"
    c3_db = c3_data / "fair_odds.db"
    res3 = cloud_sync.pull_and_merge_from_cloud(c3_db, c3_data)
    assert res3["inserted_from_cloud"] == 1


def test_placeholder_rejection_and_local_override(monkeypatch, tmp_path: Path) -> None:
    """防止中文模板占位符误亮绿灯，且当 env:GITHUB_TOKEN 报 401 时侧边栏填入的新 Token 可直接覆盖生效。"""
    data_dir = tmp_path / "data"
    monkeypatch.setenv("GITHUB_TOKEN", "你的GitHub_PAT(勾选gist权限)")
    cfg_placeholder = cloud_sync.resolve_cloud_sync_config(data_dir)
    assert cfg_placeholder.is_enabled is False

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_expired_broken_token")
    cfg_env = cloud_sync.resolve_cloud_sync_config(data_dir)
    assert cfg_env.is_enabled is True
    assert cfg_env.source == "env:GITHUB_TOKEN"

    cloud_sync.save_cloud_sync_credentials(data_dir, '"Bearer ghp_ghp_fresh_valid_token"', override=True)
    cfg_override = cloud_sync.resolve_cloud_sync_config(data_dir)
    assert cfg_override.token == "ghp_fresh_valid_token"
    assert cfg_override.source == "local_override"


def test_live_fixtures_bidirectional_gist_sync(monkeypatch, tmp_path: Path) -> None:
    """国内本机待赛盘口写入私有 Gist 后，海外新容器启动拉取自动还原到 rolling_fixtures_archive.json。"""
    from src.data.schema import bjt_now_naive

    server = _FakeGistServer()
    server.install(monkeypatch)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token_123")
    monkeypatch.delenv("GITHUB_GIST_ID", raising=False)

    ko_iso = (bjt_now_naive()).strftime("%Y-%m-%dT22:00:00")
    pc_data = tmp_path / "pc" / "data"
    pc_db = pc_data / "fair_odds.db"
    arch = pc_data / "raw_live" / "rolling_fixtures_archive.json"
    arch.parent.mkdir(parents=True, exist_ok=True)
    arch.write_text(
        json.dumps(
            [
                {
                    "match_id": "JC_999001",
                    "match_num_str": "周日001",
                    "competition": "英超",
                    "pool_code": "GLOBAL_CLUB",
                    "kickoff_time": ko_iso,
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "had_odds": [1.75, 3.50, 4.20],
                    "source_tag": "体彩+雷速",
                    "leisu_intel": "主队伤员复出",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res_pc = cloud_sync.pull_and_merge_from_cloud(pc_db, pc_data)
    assert res_pc["fixtures_synced"] == 1

    cloud_data = tmp_path / "cloud" / "data"
    cloud_db = cloud_data / "fair_odds.db"
    res_cloud = cloud_sync.pull_and_merge_from_cloud(cloud_db, cloud_data)
    assert res_cloud["fixtures_synced"] == 1
    assert res_cloud["fixtures_updated_local"] is True
    cloud_arch = json.loads((cloud_data / "raw_live" / "rolling_fixtures_archive.json").read_text(encoding="utf-8"))
    assert len(cloud_arch) == 1
    assert cloud_arch[0]["home_team"] == "阿森纳"
    assert cloud_arch[0]["leisu_intel"] == "主队伤员复出"


def test_cloud_sync_legacy_remote_payload_without_closing_fair_prob(monkeypatch, tmp_path: Path) -> None:
    """验证远端 Gist 为不含 closing_fair_prob 字段的旧版 JSON 时，拉取合并向后兼容且不抹除本地已回填的去水概率。"""
    server = _FakeGistServer()
    server.install(monkeypatch)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_legacy_token")
    monkeypatch.delenv("GITHUB_GIST_ID", raising=False)

    # 预先在假 Gist 服务器放入一份不含 closing_fair_prob 键的旧版远端账本
    legacy_bets = [
        {
            "match_key": "2026-12-04::东京FC::川崎前锋::ah::home::-0.75",
            "created_at": "2026-12-04T15:00:00",
            "kickoff_time": "2026-12-04T17:30:00",
            "league_pool": "GLOBAL_CLUB",
            "competition": "日职",
            "home_team": "东京FC",
            "away_team": "川崎前锋",
            "market": "ah",
            "selection_code": "home",
            "selection_label": "主 -0.75",
            "line": -0.75,
            "model_prob": 0.62,
            "fair_odds": 1.61,
            "taken_odds": 1.88,
            "ev_at_placement": 0.1656,
            "closing_odds": 1.88,
            "clv_pct": 0.0,
            "stake": 250.0,
            "status": "HALF_WIN",
            "pnl": 110.0,
            "final_score": "1:0",
            "ht_score": None,
            "settled_at": "2026-12-04T20:00:00",
            "notes": "旧版远端单边记录",
        },
        {
            "match_key": "2026-12-05::阿森纳::切尔西::1x2::H::none",
            "created_at": "2026-12-05T18:00:00",
            "kickoff_time": "2026-12-05T23:00:00",
            "league_pool": "E0",
            "competition": "英超",
            "home_team": "阿森纳",
            "away_team": "切尔西",
            "market": "1x2",
            "selection_code": "H",
            "selection_label": "主胜",
            "line": None,
            "model_prob": 0.58,
            "fair_odds": 1.72,
            "taken_odds": 1.98,
            "ev_at_placement": 0.1484,
            "closing_odds": 1.80,
            "clv_pct": 10.0,
            "stake": 100.0,
            "status": "WIN",
            "pnl": 98.0,
            "final_score": "2:0",
            "ht_score": "1:0",
            "settled_at": "2026-12-06T01:00:00",
            "notes": "旧版远端未去水记录",
        },
    ]
    server.gists["legacy_gist_1"] = {
        "id": "legacy_gist_1",
        "description": cloud_sync.GIST_DESCRIPTION,
        "public": False,
        "files": {
            cloud_sync.LEDGER_FILENAME: {
                "content": json.dumps(
                    {"version": 1, "updated_at": "2026-12-06T01:05:00", "bets": legacy_bets, "deleted_keys": {}},
                    ensure_ascii=False,
                )
            }
        },
    }

    # 本地库已对第 2 单完成了 Shin 去水回填
    local_data = tmp_path / "local" / "data"
    local_db = local_data / "fair_odds.db"
    with BetLedgerStore(local_db, cloud_sync=False) as store:
        b2 = store.record_bet(
            datetime(2026, 12, 5, 23, 0), "E0", "英超", "阿森纳", "切尔西",
            "1x2", "H", "主胜", None, 0.58, 1.72, 1.98, 100.0, sync_cloud=False,
        )
        store.settle_bet_by_score(b2, 2, 0, 1, 0)
        store.update_closing_odds(b2, 1.80, opponent_odds=[3.80, 4.60])

    res = cloud_sync.pull_and_merge_from_cloud(local_db, local_data)
    assert res["ok"] is True
    assert res["inserted_from_cloud"] == 1

    with BetLedgerStore(local_db, cloud_sync=False) as store_after:
        df = store_after.list_dataframe()
        assert len(df) == 2
        r_tokyo = df[df["home_team"] == "东京FC"].iloc[0]
        r_ars = df[df["home_team"] == "阿森纳"].iloc[0]
        # 旧版缺列记录默认补 None，不报错不丢单
        assert r_tokyo["closing_fair_prob"] is None or str(r_tokyo["closing_fair_prob"]) == "nan"
        # 本地已去水的记录绝不被旧版远端 None 覆盖
        assert float(r_ars["closing_fair_prob"]) > 0.50
        # 旧版缺 execution_tier / raw_model_prob / market_fair_prob 列时向后兼容，自动回填分层且不抹掉本地已有校准埋点
        assert r_tokyo["execution_tier"] == "LIVE_CORE"
        assert r_ars["execution_tier"] == "LIVE_CORE"
        assert float(r_ars["raw_model_prob"]) == 0.58
        summary = store_after.get_summary()
        assert summary.clv_tracked_count == 1
        assert summary.raw_clv_only_count == 1
