#!/usr/bin/env python3
"""Phase 1 一键执行入口：拉取英超 5 赛季数据 -> 写入防穿越 SQLite -> 滚动拟合与 Pinnacle 基准评估。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.phase1_benchmark import run_phase1_walk_forward  # noqa: E402
from src.data.football_data_uk import EPL_DEFAULT_SEASONS, FootballDataUKLoader  # noqa: E402
from src.data.storage import FairOddsStore  # noqa: E402


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    data_dir = ENGINE_ROOT / "data"
    raw_dir = data_dir / "raw_csv"
    db_path = data_dir / "fair_odds.db"
    out_dir = data_dir / "reports" / "phase1"

    loader = FootballDataUKLoader(raw_cache_dir=raw_dir)
    records = loader.fetch_and_parse(league="E0", seasons=EPL_DEFAULT_SEASONS)

    with FairOddsStore(db_path) as store:
        upserted = store.upsert_matches(records)
        logging.info("已入库标准化英超比赛: %d 场 (DB=%s)", upserted, db_path)
        report, _ = run_phase1_walk_forward(
            store=store,
            league="E0",
            warmup_seasons=1,
            refit_days=14,
            xi=None,
            devig_method="shin",
            output_dir=out_dir,
        )

    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    print(f"\n[OK] Phase 1 报告与图表已输出至: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
