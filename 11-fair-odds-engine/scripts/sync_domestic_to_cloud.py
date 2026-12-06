#!/usr/bin/env python3
"""国内本机一键同步脚本：拉取最新体彩 + 雷速在售盘口与完场比分，并推送到私有 GitHub Gist。

海外 Streamlit Cloud 容器无需重新部署或 git push，刷新页面即可秒级获取最新国内体彩与雷速情报。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.cloud_sync import (  # noqa: E402
    pull_and_merge_from_cloud,
    push_live_fixtures_to_cloud,
    resolve_cloud_sync_config,
)
from src.engine_service import FairOddsPricingService  # noqa: E402


def main() -> int:
    data_dir = ENGINE_ROOT / "data"
    svc = FairOddsPricingService(data_dir)
    sync_stats = svc.sync_realtime_global(days_back=7)
    upcoming = svc.fetch_today_upcoming(use_cache_first=False, include_leisu=True, hide_finished=True)

    cfg = resolve_cloud_sync_config(data_dir)
    cloud_res: dict = {"enabled": cfg.is_enabled}
    if cfg.is_enabled:
        pushed_fx = push_live_fixtures_to_cloud(data_dir)
        merged = pull_and_merge_from_cloud(svc.db_path, data_dir)
        cloud_res = {"pushed_fixtures": pushed_fx, **merged}

    print(
        json.dumps(
            {
                "domestic_upcoming": len(upcoming),
                "finished_synced": sync_stats.get("fetched_fresh", 0),
                "ledger_settled": sync_stats.get("ledger_settled", 0),
                "cloud_gist": cloud_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
