#!/usr/bin/env python3
"""Phase 3 一键执行入口：补充完场 NPxG -> 执行逐组特征消融与自动防过拟合回滚 -> 输出校准对比报告。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.phase3_ablation import run_phase3_ablation_suite  # noqa: E402
from src.data.football_data_uk import EPL_DEFAULT_SEASONS, FootballDataUKLoader  # noqa: E402
from src.data.storage import FairOddsStore  # noqa: E402
from src.data.xg_provider import SoccerDataXGProvider, enrich_records_with_npxg  # noqa: E402


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    data_dir = ENGINE_ROOT / "data"
    db_path = data_dir / "fair_odds.db"
    out_dir = data_dir / "reports" / "phase3"

    loader = FootballDataUKLoader(raw_cache_dir=data_dir / "raw_csv")
    records = loader.fetch_and_parse(league="E0", seasons=EPL_DEFAULT_SEASONS)
    ext_xg = SoccerDataXGProvider(xg_cache_dir=data_dir / "raw_xg")
    n_xg = enrich_records_with_npxg(records, external_provider=ext_xg)
    logging.info("已完成 NPxG 降噪特征注入: %d / %d 场", n_xg, len(records))

    with FairOddsStore(db_path) as store:
        store.upsert_matches(records)
        summary = run_phase3_ablation_suite(
            store=store,
            league="E0",
            xi=0.0045,
            output_dir=out_dir,
        )

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n[OK] Phase 3 消融验证与校准报告已输出至: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
