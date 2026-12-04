#!/usr/bin/env python3
"""黄金时间窗一次性全量补齐脚本（并发 Keep-Alive 高速拉取 + 本地持久化）：
1. 国际国家队实时库 (`GLOBAL_INTL`)：2018-06-01 至今（覆盖 2018/2022/2026 世界杯周期、欧洲杯、美洲杯、亚洲杯、欧国联、世预赛）；
2. 全球俱乐部实时通库 (`GLOBAL_CLUB`)：2024-05-01 至今（近 2.5 年黄金期：欧冠、欧罗巴、亚冠、五大联赛、日韩巴甲等全部主流赛事）；
3. Pinnacle 历史精算库：同步五大联赛（英超 `E0` 补齐至本周 `2627` 赛季）及日职联 `JPN`、巴甲 `BRA`。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import logging
from pathlib import Path
import sys
import time
import requests

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from src.data.football_data_uk import FootballDataUKLoader  # noqa: E402
from src.data.schema import bjt_today  # noqa: E402
from src.data.sporttery_realtime import (  # noqa: E402
    HEADERS_SPORTTERY,
    INTERNATIONAL_LEAGUE_IDS,
    RESULT_API,
    SportteryRealtimeCollector,
)
from src.data.storage import FairOddsStore  # noqa: E402
from src.data.xg_provider import SoccerDataXGProvider, enrich_records_with_npxg  # noqa: E402


def _fetch_task(begin: date, end: date, lid: int | str) -> list[dict]:
    sess = requests.Session()
    sess.headers.update(HEADERS_SPORTTERY)
    sess.headers.pop("Connection", None)
    rows: list[dict] = []
    for page in range(1, 18):
        url = (
            f"{RESULT_API}?matchBeginDate={begin.isoformat()}&matchEndDate={end.isoformat()}"
            f"&leagueId={lid}&pageSize=100&pageNo={page}&isFix=0&matchPage=1&pcOrWap=1"
        )
        try:
            resp = sess.get(url, timeout=12)
            data = resp.json()
        except Exception:
            break
        val = data.get("value") or {}
        batch = val.get("matchResult") or []
        rows.extend(batch)
        total = int(val.get("total") or 0)
        if page * 100 >= total or not batch:
            break
    sess.close()
    return rows


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    t0 = time.time()
    data_dir = ENGINE_ROOT / "data"
    db_path = data_dir / "fair_odds.db"

    tasks: list[tuple[date, date, int | str]] = []
    intl_start = date(2018, 6, 1)
    club_start = date(2024, 5, 1)
    today = bjt_today()

    # 1) 2018-06 .. 2024-04 国家队两届世界杯周期任务列表
    intl_end = club_start - timedelta(days=1)
    for lid in INTERNATIONAL_LEAGUE_IDS:
        cur = intl_start
        while cur <= intl_end:
            c_end = min(intl_end, cur + timedelta(days=54))
            tasks.append((cur, c_end, lid))
            cur = c_end + timedelta(days=1)

    # 2) 2024-05 .. today 近 2.5 年全球主流俱乐部 + 国家队全量任务列表
    cur = club_start
    while cur <= today:
        c_end = min(today, cur + timedelta(days=44))
        tasks.append((cur, c_end, ""))
        cur = c_end + timedelta(days=1)

    logging.info("共生成 %d 个时间分片任务，启动 6 线程 Keep-Alive 并发拉取...", len(tasks))
    by_id = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_fetch_task, b, e, lid) for b, e, lid in tasks]
        for idx, fut in enumerate(as_completed(futs), 1):
            for row in fut.result():
                rec = SportteryRealtimeCollector._result_row_to_record(row)
                if rec is not None:
                    by_id[rec.match_id] = rec
            if idx % 25 == 0 or idx == len(tasks):
                logging.info("进度 %d / %d 分片，已收集有效主流完场 %d 场", idx, len(tasks), len(by_id))

    # 3) 补齐今日即时完场与在售缓存
    rt = SportteryRealtimeCollector(timeout_sec=8, cache_dir=data_dir)
    for row in rt._fetch_live_feed():
        rec = rt._live_row_to_record(row)
        if rec is not None and rec.is_finished:
            by_id[rec.match_id] = rec
    rt.fetch_today_upcoming(use_cache_first=False)

    # 4) 补齐英超 E0 最新 2627 赛季及日职 JPN、巴甲 BRA、意甲 I1、法甲 F1
    loader = FootballDataUKLoader(raw_cache_dir=data_dir / "raw_csv")
    xg_prov = SoccerDataXGProvider(data_dir / "raw_xg")
    fd_records = []
    for lg in ("E0", "I1", "F1"):
        for s in ("2122", "2223", "2324", "2425", "2526", "2627"):
            try:
                fd_records.extend(loader.fetch_and_parse(league=lg, seasons=[s]))
            except Exception:
                continue
    for extra_lg in ("JPN", "BRA"):
        try:
            fd_records.extend(loader.fetch_and_parse(league=extra_lg))
        except Exception:
            continue
    enrich_records_with_npxg(fd_records, external_provider=xg_prov)

    with FairOddsStore(db_path) as store:
        n_global = store.upsert_matches(sorted(by_id.values(), key=lambda r: r.kickoff_time))
        n_fd = store.upsert_matches(fd_records)

    logging.info("全部黄金窗口入库完成（总耗时 %.1fs）：全球池写入 %d 场，Pinnacle 长库写入 %d 场", time.time() - t0, n_global, n_fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
