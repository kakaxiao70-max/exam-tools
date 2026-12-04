#!/usr/bin/env python3
"""Phase 2 一键执行入口：运行多玩法衍生定价 Walk-Forward 实战回测并输出资金曲线与 CLV 报告。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from src.backtest.walk_forward import run_phase2_walk_forward  # noqa: E402
from src.data.football_data_uk import EPL_DEFAULT_SEASONS, FootballDataUKLoader  # noqa: E402
from src.data.storage import FairOddsStore  # noqa: E402


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    data_dir = ENGINE_ROOT / "data"
    db_path = data_dir / "fair_odds.db"
    out_dir = data_dir / "reports" / "phase2"

    with FairOddsStore(db_path) as store:
        if store.count(league="E0") == 0:
            loader = FootballDataUKLoader(raw_cache_dir=data_dir / "raw_csv")
            store.upsert_matches(loader.fetch_and_parse(league="E0", seasons=EPL_DEFAULT_SEASONS))

        report = run_phase2_walk_forward(
            store=store,
            league="E0",
            warmup_seasons=1,
            refit_days=14,
            xi=0.0045,
            kelly_fraction=0.25,
            max_odds_cap=6.50,
            ev_thresholds=(0.01, 0.03, 0.05),
            output_dir=out_dir,
        )

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[OK] Phase 2 资金曲线与 CLV 报告已输出至: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
