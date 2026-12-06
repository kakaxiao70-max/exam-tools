"""Phase 4 端到端测试：验证生产定价服务（全盘口输出、异动降仓）、外挂情报层隔离性及 Streamlit 看板无错渲染。"""

from __future__ import annotations

from pathlib import Path

from src.engine_service import FairOddsPricingService
from src.intel.llm_parser import ExternalIntelParser


def test_pricing_service_end_to_end():
    """验证 FairOddsPricingService 在真实英超库上输出严格归一的 10x10 矩阵、四分之一亚盘、大小球与异动预警。"""
    engine_root = Path(__file__).resolve().parents[1]
    service = FairOddsPricingService(engine_root / "data")

    res = service.price_match(
        league="E0",
        home_team="Arsenal",
        away_team="Chelsea",
        open_1x2=(1.75, 3.90, 4.80),
        live_1x2=(1.78, 3.85, 4.65),
        open_ah_line=-0.75,
        live_ah_line=-1.25,  # 跳变 2 档 -> 触发跨档暴变警告
        live_ah_odds=(2.04, 1.86),
        live_ou_line=3.00,
        live_ou_odds=(2.00, 1.90),
        devig_method="shin",
        kelly_fraction=0.25,
        bankroll=10000.0,
    )

    assert abs(sum(res.final_probs_1x2) - 1.0) < 1e-9
    assert abs(float(res.score_matrix.matrix.sum()) - 1.0) < 1e-10
    assert len(res.top5_scores) == 5
    assert len(res.opportunities) == 7  # 3 (1x2) + 2 (ah) + 2 (ou)
    assert res.anomaly_report.cross_tier_jump is True

    rankings = service.get_power_rankings("E0")
    assert len(rankings) >= 20
    assert "动态 Elo" in rankings.columns


def test_external_intel_parser_local_fallback():
    """验证无 API Key 时外挂情报解析器纯本地规则正常工作，高风险文本准确触发凯利安全折减。"""
    parser = ExternalIntelParser(api_key="")
    res_high = parser.parse("主队头号射手因伤缺阵，且下周留力欧冠将大幅轮换主力。")
    assert res_high.mode == "local_rules"
    assert res_high.risk_level == "HIGH"
    assert res_high.kelly_brake_factor == 0.5
    assert len(res_high.tags) >= 1

    res_empty = parser.parse("")
    assert res_empty.risk_level == "LOW"
    assert res_empty.kelly_brake_factor == 1.0


def test_streamlit_app_headless_render():
    """使用 Streamlit 官方 AppTest 无头引擎验证 app.py 全页面组件渲染及『送入 Tab 2』按钮交互零异常。"""
    from streamlit.testing.v1 import AppTest

    engine_root = Path(__file__).resolve().parents[1]
    app_path = engine_root / "app.py"
    # 快照并在测试后还原实时缓存文件，防止跑测试污染生产 data/ 目录与 git 状态
    cache_files = [
        engine_root / "data" / "leisu_guide_cache.html",
        engine_root / "data" / "today_upcoming_cache.json",
        engine_root / "data" / "raw_live" / "rolling_fixtures_archive.json",
    ]
    snapshots = {p: p.read_bytes() if p.exists() else None for p in cache_files}

    try:
        at = AppTest.from_file(str(app_path), default_timeout=45)
        at.run()
        assert not at.exception, f"Streamlit 看板渲染抛出异常: {at.exception}"
        assert len(at.metric) >= 4

        # 模拟点击『送入 Tab 2 单场看盘器』按钮，验证 on_click 回调无 StreamlitWidgetAlreadyInstantiatedError
        send_btns = [b for b in at.button if "送入" in b.label]
        if send_btns:
            send_btns[0].click().run()
            assert not at.exception, f"点击『送入 Tab 2』按钮抛出异常: {at.exception}"
    finally:
        for p, orig in snapshots.items():
            if orig is None:
                if p.exists():
                    p.unlink()
            else:
                p.write_bytes(orig)
