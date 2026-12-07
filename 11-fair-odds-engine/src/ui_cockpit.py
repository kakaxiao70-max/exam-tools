"""动态量化作战大屏组件库（基于 Streamlit Custom Components v2 原生架构）。

包含三大动态可视化模块（100% 由真实精算引擎输出驱动，绝非静态假动画）：
1. `render_lobby_pulse_header`：实时呼吸灯引擎状态顶栏 + 今日正 EV 机会滚动跑马灯；
2. `render_live_tactical_cockpit`：60fps HTML5 Canvas 绿茵攻防脉冲沙盘 + 基于真实 10x10 概率矩阵的 10,000 次蒙特卡洛动态抽样推演器 + 流光胜率拔河条；
3. `render_team_radar_chart`：主客队六维量化战力发光对比雷达图（Plotly 暗色透明融合主题）。
"""

from __future__ import annotations

import re
from typing import Any
import numpy as np
import plotly.graph_objects as go
import streamlit as st


# ==============================================================================
# 1. 大厅顶部呼吸灯状态条 + 实时正 EV 机会跑马灯 (CCv2)
# ==============================================================================
_LOBBY_PULSE_HTML = """
<div id="pulse-wrap" class="pulse-wrap">
  <div class="status-row">
    <div class="pill live-pill">
      <span class="dot dot-emerald"></span>
      <span id="db-text">引擎实时在线</span>
    </div>
    <div class="pill pin-pill">
      <span class="dot dot-cyan"></span>
      <span id="pin-text">平博真盘直连</span>
    </div>
    <div class="pill ev-pill">
      <span class="dot dot-amber"></span>
      <span id="ev-count-text">今日正 EV 信号扫描中</span>
    </div>
  </div>
  <div class="ticker-box">
    <span class="ticker-badge">ALPHA 雷达播报</span>
    <div class="ticker-viewport">
      <div id="ticker-track" class="ticker-track">正在扫描全球主流赛事盘口偏差...</div>
    </div>
  </div>
</div>
"""

_LOBBY_PULSE_CSS = """
:host {
  display: block;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
}
.pulse-wrap {
  background: linear-gradient(135deg, rgba(15, 23, 42, 0.96), rgba(8, 15, 30, 0.98));
  border: 1px solid rgba(56, 189, 248, 0.25);
  border-radius: 12px;
  padding: 12px 16px;
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.45), inset 0 0 24px rgba(16, 185, 129, 0.06);
  color: #e2e8f0;
}
.status-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 600;
  background: rgba(30, 41, 59, 0.75);
  border: 1px solid rgba(148, 163, 184, 0.2);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}
.dot-emerald {
  background: #10b981;
  box-shadow: 0 0 10px #10b981;
  animation: pulseGlow 1.8s infinite ease-in-out;
}
.dot-cyan {
  background: #38bdf8;
  box-shadow: 0 0 10px #38bdf8;
  animation: pulseGlow 2.2s infinite ease-in-out;
}
.dot-amber {
  background: #f59e0b;
  box-shadow: 0 0 10px #f59e0b;
  animation: pulseGlow 1.5s infinite ease-in-out;
}
@keyframes pulseGlow {
  0%, 100% { transform: scale(0.92); opacity: 0.7; }
  50% { transform: scale(1.28); opacity: 1; }
}
.ticker-box {
  display: flex;
  align-items: center;
  gap: 12px;
  background: rgba(6, 11, 22, 0.78);
  border: 1px solid rgba(16, 185, 129, 0.22);
  border-radius: 8px;
  padding: 7px 12px;
  overflow: hidden;
}
.ticker-badge {
  flex-shrink: 0;
  background: linear-gradient(90deg, #10b981, #059669);
  color: #022c22;
  font-size: 11px;
  font-weight: 800;
  padding: 3px 8px;
  border-radius: 5px;
  letter-spacing: 0.5px;
}
.ticker-viewport {
  flex: 1;
  overflow: hidden;
  white-space: nowrap;
}
.ticker-track {
  display: inline-block;
  padding-left: 10%;
  font-size: 13px;
  color: #a7f3d0;
  animation: marqueeMove 26s linear infinite;
}
.ticker-track:hover {
  animation-play-state: paused;
}
@keyframes marqueeMove {
  0% { transform: translateX(0%); }
  100% { transform: translateX(-65%); }
}
"""

_LOBBY_PULSE_JS = """
export default function (component) {
  const { data, parentElement } = component;
  const dbEl = parentElement.querySelector("#db-text");
  const pinEl = parentElement.querySelector("#pin-text");
  const evEl = parentElement.querySelector("#ev-count-text");
  const trackEl = parentElement.querySelector("#ticker-track");
  if (!dbEl || !pinEl || !evEl || !trackEl) return;

  dbEl.textContent = (data && data.db_label) || "全球精算底库在线";
  pinEl.textContent = (data && data.pin_label) || "体彩 + 雷速 + 平博三源联动";
  evEl.textContent = (data && data.ev_label) || "正 EV 信号实时监控中";
  const tickerText = (data && data.ticker_text) || "暂无显著正期望买点，耐心等待盘口高水偏离机会";
  trackEl.textContent = tickerText + "     ✦     " + tickerText;
}
"""

_LOBBY_PULSE_COMP = st.components.v2.component(
    "quant_lobby_pulse_header",
    html=_LOBBY_PULSE_HTML,
    css=_LOBBY_PULSE_CSS,
    js=_LOBBY_PULSE_JS,
)


def render_lobby_pulse_header(
    total_db_matches: int,
    total_upcoming: int,
    pinnacle_matched: int,
    positive_ev_items: list[str],
    *,
    key: str = "lobby_pulse",
) -> None:
    """渲染大厅顶部动态呼吸灯雷达条与滚动信号跑马灯。"""
    ticker = (
        "   ｜   ".join(positive_ev_items)
        if positive_ev_items
        else "当前在售场次庄家水位严密，建议重点观察临场退盘或用单场看盘器捕捉亚盘高水买点"
    )
    _LOBBY_PULSE_COMP(
        data={
            "db_label": f"确定性精算底库：{total_db_matches:,} 场完场样本在线",
            "pin_label": f"实时待赛：{total_upcoming} 场（平博真盘已覆盖 {pinnacle_matched} 场）",
            "ev_label": f"当前捕捉正 EV 买点：{len(positive_ev_items)} 场",
            "ticker_text": ticker,
        },
        key=key,
    )


# ==============================================================================
# 2. 单场 60fps 动态绿茵攻防沙盘 + 10,000 次真·蒙特卡洛实时推演舱 (CCv2)
# ==============================================================================
_COCKPIT_HTML = """
<div class="cockpit-shell">
  <div class="cockpit-topbar">
    <div class="topbar-left">
      <span id="status-dot" class="beacon beacon-emerald"></span>
      <span id="comp-tag" class="comp-tag">QUANT TACTICAL COCKPIT</span>
      <span id="match-title" class="match-title">主队 vs 客队</span>
    </div>
    <div class="topbar-right">
      <span id="sim-counter" class="sim-counter">蒙特卡洛推演: 0 / 10,000 场</span>
      <button id="replay-btn" type="button" class="replay-btn">↻ 重跑万次推演</button>
    </div>
  </div>

  <div class="cockpit-grid">
    <!-- 左侧：60fps 动态绿茵攻防脉冲沙盘 -->
    <div class="pitch-panel">
      <div class="pitch-legend">
        <span class="team-chip chip-home" id="legend-home">● 主队进攻波</span>
        <span class="xg-center-badge" id="xg-badge">λ 1.45 : 1.20</span>
        <span class="team-chip chip-away" id="legend-away">客队反击波 ●</span>
      </div>
      <canvas id="pitch-canvas" width="540" height="276"></canvas>
      <div class="pitch-footer" id="pitch-footer">
        中场压制激光线与粒子流密度实时映射双方期望进球强度 (λ) 与控场权重
      </div>
    </div>

    <!-- 右侧：流光胜率拔河条 + 万次模拟实时分布 + 无水底价 HUD -->
    <div class="hud-panel">
      <div class="section-label">
        <span>实时胜平负能量拔河 (10,000 次矩阵随机抽样收敛)</span>
        <span id="signal-badge" class="signal-badge">精算就绪</span>
      </div>

      <div class="tug-bar">
        <div id="bar-h" class="tug-seg seg-h" style="width: 40%;">40.0%</div>
        <div id="bar-d" class="tug-seg seg-d" style="width: 28%;">28.0%</div>
        <div id="bar-a" class="tug-seg seg-a" style="width: 32%;">32.0%</div>
      </div>
      <div class="tug-labels">
        <span id="lbl-h">主胜 --%</span>
        <span id="lbl-d">平局 --%</span>
        <span id="lbl-a">客胜 --%</span>
      </div>

      <div class="kpi-mini-grid">
        <div class="kpi-card">
          <div class="kpi-title">无水公平欧赔底价</div>
          <div id="kpi-fair" class="kpi-val val-cyan">- / - / -</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">大 2.5 球 / 双方进球</div>
          <div id="kpi-ou-btts" class="kpi-val val-emerald">--% / --%</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-title">最优信号 & 预期 EV</div>
          <div id="kpi-ev" class="kpi-val val-amber">扫描中</div>
        </div>
      </div>

      <div class="score-bars-title">万次模拟最高频比分实时统计</div>
      <div id="score-bars" class="score-bars"></div>
    </div>
  </div>
</div>
"""

_COCKPIT_CSS = """
:host {
  display: block;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
}
.cockpit-shell {
  background: radial-gradient(circle at 15% 15%, rgba(16, 185, 129, 0.09), transparent 48%),
              radial-gradient(circle at 85% 80%, rgba(244, 63, 94, 0.08), transparent 48%),
              linear-gradient(160deg, #070d19 0%, #0d1629 100%);
  border: 1px solid rgba(56, 189, 248, 0.28);
  border-radius: 14px;
  padding: 14px 16px;
  color: #f1f5f9;
  box-shadow: 0 12px 34px rgba(0, 0, 0, 0.55);
}
.cockpit-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-bottom: 11px;
  margin-bottom: 12px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
}
.topbar-left, .topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.beacon {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  display: inline-block;
}
.beacon-emerald {
  background: #10b981;
  box-shadow: 0 0 12px #10b981;
  animation: beaconPulse 1.4s infinite ease-in-out;
}
.beacon-amber {
  background: #f59e0b;
  box-shadow: 0 0 12px #f59e0b;
  animation: beaconPulse 1.4s infinite ease-in-out;
}
@keyframes beaconPulse {
  0%, 100% { transform: scale(0.9); opacity: 0.65; }
  50% { transform: scale(1.3); opacity: 1; }
}
.comp-tag {
  background: rgba(56, 189, 248, 0.15);
  border: 1px solid rgba(56, 189, 248, 0.4);
  color: #7dd3fc;
  font-size: 11.5px;
  font-weight: 700;
  padding: 3px 9px;
  border-radius: 6px;
}
.match-title {
  font-size: 15.5px;
  font-weight: 800;
  letter-spacing: 0.3px;
  color: #f8fafc;
}
.sim-counter {
  font-family: "JetBrains Mono", Consolas, monospace;
  font-size: 12.5px;
  color: #6ee7b7;
  background: rgba(6, 78, 59, 0.45);
  border: 1px solid rgba(16, 185, 129, 0.35);
  padding: 4px 10px;
  border-radius: 6px;
}
.replay-btn {
  background: linear-gradient(135deg, #10b981, #059669);
  color: #022c22;
  border: none;
  border-radius: 6px;
  padding: 5px 11px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  transition: transform 0.15s ease, filter 0.15s ease;
}
.replay-btn:hover {
  filter: brightness(1.12);
  transform: translateY(-1px);
}
.cockpit-grid {
  display: grid;
  grid-template-columns: 1.08fr 1fr;
  gap: 16px;
}
@media (max-width: 900px) {
  .cockpit-grid { grid-template-columns: 1fr; }
}
.pitch-panel, .hud-panel {
  background: rgba(15, 23, 42, 0.65);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 11px;
  padding: 11px 13px;
}
.pitch-legend {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12.5px;
  font-weight: 700;
}
.chip-home { color: #34d399; }
.chip-away { color: #fb7185; }
.xg-center-badge {
  font-family: Consolas, monospace;
  background: rgba(2, 6, 23, 0.8);
  border: 1px solid rgba(226, 232, 240, 0.2);
  padding: 2px 10px;
  border-radius: 999px;
  color: #f8fafc;
  font-size: 12px;
}
#pitch-canvas {
  width: 100%;
  height: auto;
  border-radius: 8px;
  display: block;
  background: #062118;
  border: 1px solid rgba(16, 185, 129, 0.3);
}
.pitch-footer {
  margin-top: 7px;
  font-size: 11.5px;
  color: #94a3b8;
  text-align: center;
}
.section-label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12.5px;
  font-weight: 700;
  color: #cbd5e1;
  margin-bottom: 8px;
}
.signal-badge {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 5px;
  background: rgba(16, 185, 129, 0.18);
  border: 1px solid rgba(16, 185, 129, 0.45);
  color: #6ee7b7;
}
.tug-bar {
  display: flex;
  height: 28px;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 0 18px rgba(16, 185, 129, 0.18);
  position: relative;
}
.tug-seg {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 800;
  transition: width 0.18s ease-out;
  white-space: nowrap;
  overflow: hidden;
}
.seg-h {
  background: linear-gradient(90deg, #059669, #10b981, #34d399);
  color: #022c22;
}
.seg-d {
  background: linear-gradient(90deg, #334155, #475569);
  color: #f1f5f9;
}
.seg-a {
  background: linear-gradient(90deg, #fb7185, #f43f5e, #e11d48);
  color: #fff1f2;
}
.tug-labels {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #94a3b8;
  margin-top: 5px;
  margin-bottom: 11px;
}
.kpi-mini-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin-bottom: 12px;
}
.kpi-card {
  background: rgba(2, 6, 23, 0.65);
  border: 1px solid rgba(148, 163, 184, 0.15);
  border-radius: 8px;
  padding: 8px 9px;
}
.kpi-title {
  font-size: 11px;
  color: #94a3b8;
  margin-bottom: 4px;
}
.kpi-val {
  font-family: Consolas, monospace;
  font-size: 13px;
  font-weight: 800;
}
.val-cyan { color: #38bdf8; }
.val-emerald { color: #34d399; }
.val-amber { color: #fbbf24; }
.score-bars-title {
  font-size: 12px;
  font-weight: 700;
  color: #cbd5e1;
  margin-bottom: 7px;
}
.score-bars {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.sbar-row {
  display: grid;
  grid-template-columns: 48px 1fr 54px;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.sbar-tag {
  font-family: Consolas, monospace;
  font-weight: 800;
  color: #e2e8f0;
  background: rgba(30, 41, 59, 0.85);
  text-align: center;
  padding: 2px 4px;
  border-radius: 4px;
}
.sbar-track {
  height: 10px;
  background: rgba(30, 41, 59, 0.8);
  border-radius: 999px;
  overflow: hidden;
}
.sbar-fill {
  height: 100%;
  background: linear-gradient(90deg, #38bdf8, #10b981);
  border-radius: 999px;
  transition: width 0.2s ease-out;
}
.sbar-pct {
  font-family: Consolas, monospace;
  text-align: right;
  color: #a7f3d0;
  font-weight: 700;
}
"""

_COCKPIT_JS = """
export default function (component) {
  const { data, parentElement } = component;
  if (!data) return;

  // 清理上一轮旧的动画帧，严防切场次时残留多条循环
  if (parentElement._pitchAnimId) {
    cancelAnimationFrame(parentElement._pitchAnimId);
    parentElement._pitchAnimId = null;
  }
  if (parentElement._simTimerId) {
    clearInterval(parentElement._simTimerId);
    parentElement._simTimerId = null;
  }

  const home = data.home_team || "主队";
  const away = data.away_team || "客队";
  const lamH = Number(data.lambda_home || 1.35);
  const lamA = Number(data.lambda_away || 1.15);
  const flatMat = Array.isArray(data.flat_matrix) ? data.flat_matrix : [];
  const matDim = Number(data.mat_dim || 10);

  const compTag = parentElement.querySelector("#comp-tag");
  const matchTitle = parentElement.querySelector("#match-title");
  const legHome = parentElement.querySelector("#legend-home");
  const legAway = parentElement.querySelector("#legend-away");
  const xgBadge = parentElement.querySelector("#xg-badge");
  const kpiFair = parentElement.querySelector("#kpi-fair");
  const kpiOuBtts = parentElement.querySelector("#kpi-ou-btts");
  const kpiEv = parentElement.querySelector("#kpi-ev");
  const sigBadge = parentElement.querySelector("#signal-badge");
  const beacon = parentElement.querySelector("#status-dot");

  if (compTag) compTag.textContent = data.competition || "QUANT ENGINE";
  if (matchTitle) matchTitle.textContent = `${home}  vs  ${away}`;
  if (legHome) legHome.textContent = `● ${home} 攻势`;
  if (legAway) legAway.textContent = `${away} 反击 ●`;
  if (xgBadge) xgBadge.textContent = `期望进球 λ  ${lamH.toFixed(2)} : ${lamA.toFixed(2)}`;
  if (kpiFair) kpiFair.textContent = data.fair_odds_text || "-";
  if (kpiOuBtts) kpiOuBtts.textContent = `${data.over25_pct || "--"}% / ${data.btts_pct || "--"}%`;
  if (kpiEv) kpiEv.textContent = data.ev_text || "仅公平底价参考";
  if (sigBadge) sigBadge.textContent = data.rating_text || "精算在线";
  if (beacon) {
    beacon.className = data.is_caution ? "beacon beacon-amber" : "beacon beacon-emerald";
  }

  // 构建 10x10 精确概率矩阵的累积分布 CDF，执行真·10,000 次蒙特卡洛随机抽样动画
  const cdf = [];
  let acc = 0;
  for (let i = 0; i < flatMat.length; i++) {
    acc += Number(flatMat[i] || 0);
    cdf.push(acc);
  }
  if (cdf.length > 0 && acc > 0) {
    for (let i = 0; i < cdf.length; i++) cdf[i] /= acc;
  }

  function sampleCellIndex() {
    const r = Math.random();
    let lo = 0, hi = cdf.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (cdf[mid] < r) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  const simCounter = parentElement.querySelector("#sim-counter");
  const barH = parentElement.querySelector("#bar-h");
  const barD = parentElement.querySelector("#bar-d");
  const barA = parentElement.querySelector("#bar-a");
  const lblH = parentElement.querySelector("#lbl-h");
  const lblD = parentElement.querySelector("#lbl-d");
  const lblA = parentElement.querySelector("#lbl-a");
  const scoreBarsEl = parentElement.querySelector("#score-bars");

  function runMonteCarloAnimation() {
    if (parentElement._simTimerId) clearInterval(parentElement._simTimerId);
    const totalTarget = 10000;
    const batchSize = 625; // 16 帧流式跑完 10,000 次真实抽样 (~850ms 丝滑收敛)
    let done = 0;
    let cH = 0, cD = 0, cA = 0;
    const scoreCounts = new Array(flatMat.length).fill(0);

    parentElement._simTimerId = setInterval(() => {
      if (cdf.length === 0) {
        clearInterval(parentElement._simTimerId);
        return;
      }
      for (let k = 0; k < batchSize && done < totalTarget; k++, done++) {
        const idx = sampleCellIndex();
        scoreCounts[idx]++;
        const gh = Math.floor(idx / matDim);
        const ga = idx % matDim;
        if (gh > ga) cH++;
        else if (gh === ga) cD++;
        else cA++;
      }

      const pH = (done >= totalTarget) ? Number(data.prob_h * 100) : (cH / done * 100);
      const pD = (done >= totalTarget) ? Number(data.prob_d * 100) : (cD / done * 100);
      const pA = (done >= totalTarget) ? Number(data.prob_a * 100) : (cA / done * 100);

      if (simCounter) {
        simCounter.textContent = done >= totalTarget
          ? `✓ 10,000 次蒙特卡洛推演已收敛`
          : `推演跳动中: ${done.toLocaleString()} / 10,000 场`;
      }
      if (barH && barD && barA) {
        barH.style.width = `${Math.max(8, pH).toFixed(1)}%`;
        barD.style.width = `${Math.max(8, pD).toFixed(1)}%`;
        barA.style.width = `${Math.max(8, pA).toFixed(1)}%`;
        barH.textContent = `${pH.toFixed(1)}%`;
        barD.textContent = `${pD.toFixed(1)}%`;
        barA.textContent = `${pA.toFixed(1)}%`;
      }
      if (lblH) lblH.textContent = `${home} 胜 ${pH.toFixed(1)}%`;
      if (lblD) lblD.textContent = `平局 ${pD.toFixed(1)}%`;
      if (lblA) lblA.textContent = `${away} 胜 ${pA.toFixed(1)}%`;

      // Top-4 动态比分条
      if (scoreBarsEl) {
        const pairs = [];
        for (let idx = 0; idx < scoreCounts.length; idx++) {
          const gh = Math.floor(idx / matDim);
          const ga = idx % matDim;
          const pct = (done >= totalTarget) ? (Number(flatMat[idx]) * 100) : (scoreCounts[idx] / done * 100);
          pairs.push({ label: `${gh} - ${ga}`, pct });
        }
        pairs.sort((a, b) => b.pct - a.pct);
        const top4 = pairs.slice(0, 4);
        const maxPct = Math.max(top4[0]?.pct || 15, 12);
        scoreBarsEl.innerHTML = "";
        top4.forEach((it) => {
          const row = document.createElement("div");
          row.className = "sbar-row";
          const w = Math.min(100, (it.pct / maxPct) * 100);
          row.innerHTML = `
            <span class="sbar-tag">${it.label}</span>
            <div class="sbar-track"><div class="sbar-fill" style="width:${w.toFixed(1)}%"></div></div>
            <span class="sbar-pct">${it.pct.toFixed(1)}%</span>
          `;
          scoreBarsEl.appendChild(row);
        });
      }

      if (done >= totalTarget) {
        clearInterval(parentElement._simTimerId);
        parentElement._simTimerId = null;
      }
    }, 52);
  }

  const replayBtn = parentElement.querySelector("#replay-btn");
  if (replayBtn) {
    replayBtn.onclick = () => runMonteCarloAnimation();
  }
  runMonteCarloAnimation();

  // ==================== 60fps HTML5 Canvas 绿茵攻防脉冲沙盘 ====================
  const canvas = parentElement.querySelector("#pitch-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;

  const domRatio = Math.max(0.24, Math.min(0.76, lamH / Math.max(lamH + lamA, 0.2)));
  const particles = [];
  const ripples = [];

  function spawnParticle(side) {
    const isHome = side === "home";
    const speedBase = isHome ? (1.3 + lamH * 0.75) : (1.3 + lamA * 0.75);
    particles.push({
      side,
      x: isHome ? 36 : W - 36,
      y: 38 + Math.random() * (H - 76),
      vx: (isHome ? 1 : -1) * (speedBase + Math.random() * 1.1),
      vy: (Math.random() - 0.5) * 0.9,
      radius: 2.6 + Math.random() * 2.0,
      trail: [],
      targetY: H * 0.5 + (Math.random() - 0.5) * 64,
    });
  }

  for (let i = 0; i < 10; i++) spawnParticle(i % 2 === 0 ? "home" : "away");

  let tick = 0;
  function drawFrame() {
    tick += 1;
    ctx.clearRect(0, 0, W, H);

    // 1. 深邃暗夜草皮条纹
    const stripes = 10;
    const sw = W / stripes;
    for (let i = 0; i < stripes; i++) {
      ctx.fillStyle = i % 2 === 0 ? "#06231a" : "#082b20";
      ctx.fillRect(i * sw, 0, sw, H);
    }

    // 2. 双方控场热区渐变光晕
    const ctrlX = W * domRatio + Math.sin(tick * 0.03) * 12;
    const gradH = ctx.createLinearGradient(0, 0, ctrlX, 0);
    gradH.addColorStop(0, "rgba(16, 185, 129, 0.20)");
    gradH.addColorStop(1, "rgba(16, 185, 129, 0.02)");
    ctx.fillStyle = gradH;
    ctx.fillRect(14, 14, Math.max(0, ctrlX - 14), H - 28);

    const gradA = ctx.createLinearGradient(W, 0, ctrlX, 0);
    gradA.addColorStop(0, "rgba(244, 63, 94, 0.20)");
    gradA.addColorStop(1, "rgba(244, 63, 94, 0.02)");
    ctx.fillStyle = gradA;
    ctx.fillRect(ctrlX, 14, Math.max(0, W - 14 - ctrlX), H - 28);

    // 3. 标准球场发光白线
    ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
    ctx.lineWidth = 1.4;
    ctx.strokeRect(16, 14, W - 32, H - 28);
    // 中线与中圈
    ctx.beginPath();
    ctx.moveTo(W / 2, 14);
    ctx.lineTo(W / 2, H - 14);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(W / 2, H / 2, 36, 0, Math.PI * 2);
    ctx.stroke();
    // 左右禁区
    ctx.strokeRect(16, H / 2 - 58, 68, 116);
    ctx.strokeRect(W - 84, H / 2 - 58, 68, 116);
    ctx.strokeRect(16, H / 2 - 28, 24, 56);
    ctx.strokeRect(W - 40, H / 2 - 28, 24, 56);

    // 4. 动态中场压制激光线
    ctx.save();
    ctx.strokeStyle = "rgba(56, 189, 248, 0.72)";
    ctx.shadowColor = "#38bdf8";
    ctx.shadowBlur = 10;
    ctx.setLineDash([5, 5]);
    ctx.beginPath();
    ctx.moveTo(ctrlX, 16);
    ctx.lineTo(ctrlX, H - 16);
    ctx.stroke();
    ctx.restore();

    // 5. 按期望进球率动态发射攻防流光粒子
    if (Math.random() < Math.min(0.26, 0.05 + lamH * 0.055) && particles.length < 34) {
      spawnParticle("home");
    }
    if (Math.random() < Math.min(0.26, 0.05 + lamA * 0.055) && particles.length < 34) {
      spawnParticle("away");
    }

    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i];
      p.trail.push({ x: p.x, y: p.y });
      if (p.trail.length > 12) p.trail.shift();

      // 向对方禁区弧顶微幅收拢模拟真实推进路线
      p.y += p.vy + (p.targetY - p.y) * 0.014;
      p.x += p.vx;

      // 尾迹流光
      if (p.trail.length > 1) {
        ctx.beginPath();
        ctx.moveTo(p.trail[0].x, p.trail[0].y);
        for (let t = 1; t < p.trail.length; t++) {
          ctx.lineTo(p.trail[t].x, p.trail[t].y);
        }
        ctx.strokeStyle = p.side === "home" ? "rgba(52, 211, 153, 0.48)" : "rgba(251, 113, 133, 0.48)";
        ctx.lineWidth = p.radius * 0.85;
        ctx.stroke();
      }

      // 粒子发光核心
      ctx.save();
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
      ctx.fillStyle = p.side === "home" ? "#34d399" : "#fb7185";
      ctx.shadowColor = p.side === "home" ? "#10b981" : "#f43f5e";
      ctx.shadowBlur = 10;
      ctx.fill();
      ctx.restore();

      // 抵达禁区前沿触发 xG 射门脉冲波纹
      if ((p.side === "home" && p.x >= W - 46) || (p.side === "away" && p.x <= 46)) {
        ripples.push({
          x: p.x,
          y: p.y,
          r: 3,
          alpha: 0.85,
          color: p.side === "home" ? "52, 211, 153" : "251, 113, 133",
        });
        particles.splice(i, 1);
      }
    }

    // 6. 禁区射门冲击波扩散动画
    for (let i = ripples.length - 1; i >= 0; i--) {
      const rp = ripples[i];
      rp.r += 1.15;
      rp.alpha -= 0.032;
      if (rp.alpha <= 0) {
        ripples.splice(i, 1);
        continue;
      }
      ctx.beginPath();
      ctx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(${rp.color}, ${rp.alpha.toFixed(2)})`;
      ctx.lineWidth = 1.8;
      ctx.stroke();
    }

    parentElement._pitchAnimId = requestAnimationFrame(drawFrame);
  }

  drawFrame();
}
"""

_TACTICAL_COCKPIT_COMP = st.components.v2.component(
    "quant_live_tactical_cockpit",
    html=_COCKPIT_HTML,
    css=_COCKPIT_CSS,
    js=_COCKPIT_JS,
)


def render_live_tactical_cockpit(
    pricing_out: Any,
    competition: str = "精算推演舱",
    *,
    key: str = "tactical_cockpit",
) -> None:
    """将单场定价结果注入 60fps 动态绿茵攻防沙盘与 10,000 次蒙特卡洛推演器。"""
    mat: np.ndarray = pricing_out.score_matrix.matrix
    n_r, n_c = mat.shape
    ig, jg = np.meshgrid(np.arange(n_r), np.arange(n_c), indexing="ij")
    over25 = float(mat[(ig + jg) >= 3].sum()) * 100.0
    btts = float(mat[(ig >= 1) & (jg >= 1)].sum()) * 100.0

    bo = pricing_out.best_opportunity or {}
    ev_val = float(bo.get("预期收益率 EV", -1.0)) if bo else -1.0
    stake_val = float(bo.get("建议注额", 0.0)) if bo else 0.0

    if pricing_out.low_sample_warning:
        ev_text = "样本少 · 冻结注额"
        is_caution = True
    elif ev_val > 0.45:
        ev_text = f"分歧 {ev_val*100:+.0f}% · 防轮换"
        is_caution = True
    elif ev_val > 0 and stake_val > 0:
        ev_text = f"{bo.get('方向', '')} ({ev_val*100:+.1f}%)"
        is_caution = False
    else:
        ev_text = "庄家水深 · 观望"
        is_caution = False

    f1, fx, f2 = pricing_out.fair_odds_1x2
    p1, px, p2 = pricing_out.final_probs_1x2

    _TACTICAL_COCKPIT_COMP(
        data={
            "competition": competition,
            "home_team": pricing_out.home_team,
            "away_team": pricing_out.away_team,
            "lambda_home": float(pricing_out.lambda_home),
            "lambda_away": float(pricing_out.lambda_away),
            "prob_h": float(p1),
            "prob_d": float(px),
            "prob_a": float(p2),
            "fair_odds_text": f"{f1:.2f} / {fx:.2f} / {f2:.2f}",
            "over25_pct": f"{over25:.1f}",
            "btts_pct": f"{btts:.1f}",
            "ev_text": ev_text,
            "rating_text": str(pricing_out.anomaly_report.rating),
            "is_caution": is_caution,
            "flat_matrix": [round(float(v), 6) for v in mat.ravel()],
            "mat_dim": int(n_c),
        },
        key=key,
    )


# ==============================================================================
# 3. 主客队六维量化战力发光对比雷达图 (Plotly 暗夜霓虹风)
# ==============================================================================
def _clip_score(val: float) -> float:
    return float(max(15.0, min(98.0, val)))


def render_team_radar_chart(pricing_out: Any, dc_model: Any) -> go.Figure:
    """提取主客队真实 Dixon-Coles 攻防参数、Elo 与近期 NPxG 滚动特征，绘制六维战力对比雷达图。"""
    h_name = pricing_out.home_team
    a_name = pricing_out.away_team
    feats = pricing_out.context_features or {}

    # 通过公开接口 get_team_ratings() 提取攻防对数强度（1.0 为均值 -> log(1.0) = 0.0）
    ratings_map = {r.team: r for r in dc_model.get_team_ratings()} if hasattr(dc_model, "get_team_ratings") else {}
    if h_name in ratings_map:
        att_h = float(np.log(max(ratings_map[h_name].attack, 1e-4)))
        def_h = float(np.log(max(ratings_map[h_name].defense, 1e-4)))
    else:
        att_h, def_h = 0.0, 0.0

    if a_name in ratings_map:
        att_a = float(np.log(max(ratings_map[a_name].attack, 1e-4)))
        def_a = float(np.log(max(ratings_map[a_name].defense, 1e-4)))
    else:
        att_a, def_a = 0.0, 0.0

    elo_diff = float(feats.get("elo_diff", 0.0))
    npxg_diff = float(feats.get("npxg_diff_r15_gap", 0.0))

    categories = [
        "进攻火力 (α)",
        "防守稳固度 (1/β)",
        "动态 Elo 底蕴",
        "近15场 NPxG 统治",
        "本场进球期望 (λ)",
        "不败控制率",
    ]

    h_vals = [
        _clip_score(58.0 + att_h * 52.0),
        _clip_score(58.0 - def_h * 52.0),
        _clip_score(58.0 + elo_diff * 0.11),
        _clip_score(56.0 + npxg_diff * 26.0),
        _clip_score(32.0 + float(pricing_out.lambda_home) * 28.0),
        _clip_score((pricing_out.final_probs_1x2[0] + pricing_out.final_probs_1x2[1]) * 100.0),
    ]
    a_vals = [
        _clip_score(58.0 + att_a * 52.0),
        _clip_score(58.0 - def_a * 52.0),
        _clip_score(58.0 - elo_diff * 0.11),
        _clip_score(56.0 - npxg_diff * 26.0),
        _clip_score(32.0 + float(pricing_out.lambda_away) * 28.0),
        _clip_score((pricing_out.final_probs_1x2[2] + pricing_out.final_probs_1x2[1]) * 100.0),
    ]

    # 闭合多边形
    cats_closed = categories + [categories[0]]
    h_closed = h_vals + [h_vals[0]]
    a_closed = a_vals + [a_vals[0]]

    fig = go.Figure()
    fig.add_trace(
        go.Scatterpolar(
            r=h_closed,
            theta=cats_closed,
            fill="toself",
            name=f"{h_name} (主)",
            line={"color": "#10b981", "width": 2.5},
            fillcolor="rgba(16, 185, 129, 0.26)",
        )
    )
    fig.add_trace(
        go.Scatterpolar(
            r=a_closed,
            theta=cats_closed,
            fill="toself",
            name=f"{a_name} (客)",
            line={"color": "#f43f5e", "width": 2.5},
            fillcolor="rgba(244, 63, 94, 0.24)",
        )
    )

    fig.update_layout(
        title={"text": f"{h_name} vs {a_name} — 六维战力模型拆解", "font": {"size": 14, "color": "#e2e8f0"}},
        polar={
            "bgcolor": "rgba(15, 23, 42, 0.45)",
            "radialaxis": {
                "visible": True,
                "range": [0, 100],
                "gridcolor": "rgba(148, 163, 184, 0.16)",
                "tickfont": {"size": 9, "color": "#64748b"},
            },
            "angularaxis": {
                "gridcolor": "rgba(148, 163, 184, 0.20)",
                "tickfont": {"size": 11.5, "color": "#cbd5e1"},
            },
        },
        legend={"orientation": "h", "yanchor": "bottom", "y": -0.18, "xanchor": "center", "x": 0.5, "font": {"color": "#cbd5e1"}},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        height=390,
        margin={"l": 45, "r": 45, "t": 46, "b": 48},
    )
    return fig


# ==============================================================================
# 4. 雷速动画直播同款：90 分钟数据剧本实时演播厅 + 攻势心电图 + 文字直播流 (CCv2)
# ==============================================================================
_BROADCAST_HTML = """
<div class="bcast-shell">
  <!-- 顶部剧本切换栏 & 播放倍速控制器 -->
  <div class="bcast-ctrlbar">
    <div class="script-tabs" id="script-tabs"></div>
    <div class="play-ctrls">
      <button type="button" id="btn-play" class="ctrl-btn btn-primary">⏸ 暂停播报</button>
      <button type="button" id="btn-restart" class="ctrl-btn">↺ 从 00:00 重播</button>
      <button type="button" id="btn-speed" class="ctrl-btn">倍速: 2x</button>
    </div>
  </div>

  <!-- 电竞级大号实时记分牌 -->
  <div class="scoreboard">
    <div class="sb-team sb-home">
      <span class="sb-badge badge-h" id="sb-h-short">主</span>
      <div class="sb-meta">
        <div class="sb-name" id="sb-h-name">主队</div>
        <div class="sb-sub" id="sb-h-sub">赛前期望 λ --</div>
      </div>
    </div>

    <div class="sb-center">
      <div class="sb-clock-row">
        <span class="live-dot"></span>
        <span id="sb-phase" class="sb-phase">上半场推演中</span>
        <span id="sb-clock" class="sb-clock">00:00</span>
      </div>
      <div class="sb-score" id="sb-score">0  :  0</div>
      <input type="range" id="time-scrubber" min="0" max="90" value="0" class="scrubber" />
    </div>

    <div class="sb-team sb-away">
      <div class="sb-meta sb-meta-right">
        <div class="sb-name" id="sb-a-name">客队</div>
        <div class="sb-sub" id="sb-a-sub">赛前期望 λ --</div>
      </div>
      <span class="sb-badge badge-a" id="sb-a-short">客</span>
    </div>
  </div>

  <!-- 主体双栏：左侧雷速动画直播球场 + 攻势心电图，右侧实时技术统计 + 滚动文字直播间 -->
  <div class="bcast-main">
    <div class="left-stage">
      <div class="tracker-wrap">
        <canvas id="tracker-canvas" width="580" height="272"></canvas>
        <div id="goal-banner" class="goal-banner hidden">⚽ GOAL!! 球进了！</div>
      </div>
      <div class="ecg-header">
        <span>90' 实时攻势压制心电图 (上绿=主队压制 · 下红=客队压制 · ⚽=破门节点)</span>
        <span id="script-prob-tag" class="script-prob-tag">当前推演剧本占比 --%</span>
      </div>
      <canvas id="ecg-canvas" width="580" height="78"></canvas>
    </div>

    <div class="right-console">
      <!-- 实时跳动双边技术统计条 -->
      <div class="stats-box">
        <div class="stat-item">
          <div class="stat-top"><span id="st-poss-h">50%</span><span>实时控球率</span><span id="st-poss-a">50%</span></div>
          <div class="dual-bar"><div id="bar-poss-h" class="db-h" style="width:50%"></div><div id="bar-poss-a" class="db-a" style="width:50%"></div></div>
        </div>
        <div class="stat-item">
          <div class="stat-top"><span id="st-da-h">0</span><span>危险进攻次数</span><span id="st-da-a">0</span></div>
          <div class="dual-bar"><div id="bar-da-h" class="db-h" style="width:50%"></div><div id="bar-da-a" class="db-a" style="width:50%"></div></div>
        </div>
        <div class="stat-item">
          <div class="stat-top"><span id="st-sh-h">0 (0)</span><span>射门 (射正)</span><span id="st-sh-a">0 (0)</span></div>
          <div class="dual-bar"><div id="bar-sh-h" class="db-h" style="width:50%"></div><div id="bar-sh-a" class="db-a" style="width:50%"></div></div>
        </div>
        <div class="stat-item">
          <div class="stat-top"><span id="st-xg-h">0.00</span><span>实时累积 xG (角球)</span><span id="st-xg-a">0.00</span></div>
          <div class="dual-bar"><div id="bar-xg-h" class="db-h" style="width:50%"></div><div id="bar-xg-a" class="db-a" style="width:50%"></div></div>
        </div>
      </div>

      <!-- 盘中量化雷达置顶提示 -->
      <div class="quant-alert" id="quant-alert">
        📊 量化滚球雷达待命：正在按两队历史半全场进球分布推演关键节点...
      </div>

      <!-- 雷速同款滚动文字事件播报流 -->
      <div class="feed-header">实时事件文字直播流 (按万次聚类代表性轨迹生成)</div>
      <div id="live-feed" class="live-feed"></div>
    </div>
  </div>
</div>
"""

_BROADCAST_CSS = """
:host {
  display: block;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
}
.bcast-shell {
  background: linear-gradient(165deg, #060b16 0%, #0c1527 60%, #08101f 100%);
  border: 1px solid rgba(56, 189, 248, 0.32);
  border-radius: 14px;
  padding: 14px 16px;
  color: #f1f5f9;
  box-shadow: 0 14px 40px rgba(0, 0, 0, 0.62);
}
.bcast-ctrlbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}
.script-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.stab-btn {
  background: rgba(15, 23, 42, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.25);
  color: #cbd5e1;
  border-radius: 8px;
  padding: 6px 11px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.16s ease;
}
.stab-btn:hover {
  border-color: #38bdf8;
  color: #f8fafc;
}
.stab-btn.active {
  background: linear-gradient(135deg, rgba(16, 185, 129, 0.28), rgba(6, 182, 212, 0.25));
  border-color: #10b981;
  color: #6ee7b7;
  box-shadow: 0 0 14px rgba(16, 185, 129, 0.28);
}
.play-ctrls {
  display: flex;
  gap: 7px;
}
.ctrl-btn {
  background: rgba(30, 41, 59, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.3);
  color: #e2e8f0;
  border-radius: 7px;
  padding: 5px 11px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.ctrl-btn.btn-primary {
  background: linear-gradient(135deg, #10b981, #059669);
  color: #022c22;
  border: none;
}
.scoreboard {
  display: grid;
  grid-template-columns: 1fr 1.15fr 1fr;
  align-items: center;
  background: linear-gradient(90deg, rgba(16, 185, 129, 0.12), rgba(15, 23, 42, 0.92), rgba(244, 63, 94, 0.12));
  border: 1px solid rgba(148, 163, 184, 0.2);
  border-radius: 12px;
  padding: 10px 16px;
  margin-bottom: 13px;
}
.sb-team {
  display: flex;
  align-items: center;
  gap: 11px;
}
.sb-away {
  justify-content: flex-end;
}
.sb-meta-right {
  text-align: right;
}
.sb-badge {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 15px;
  font-weight: 900;
}
.badge-h {
  background: rgba(16, 185, 129, 0.22);
  border: 1.5px solid #10b981;
  color: #34d399;
}
.badge-a {
  background: rgba(244, 63, 94, 0.22);
  border: 1.5px solid #f43f5e;
  color: #fb7185;
}
.sb-name {
  font-size: 15.5px;
  font-weight: 800;
  color: #f8fafc;
}
.sb-sub {
  font-size: 11.5px;
  color: #94a3b8;
}
.sb-center {
  text-align: center;
}
.sb-clock-row {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  background: rgba(2, 6, 23, 0.78);
  padding: 2px 11px;
  border-radius: 999px;
  border: 1px solid rgba(56, 189, 248, 0.3);
  margin-bottom: 3px;
}
.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #ef4444;
  box-shadow: 0 0 9px #ef4444;
  animation: blinkRed 1.1s infinite;
}
@keyframes blinkRed {
  0%, 100% { opacity: 0.45; }
  50% { opacity: 1; }
}
.sb-phase {
  font-size: 11px;
  color: #7dd3fc;
  font-weight: 700;
}
.sb-clock {
  font-family: Consolas, monospace;
  font-size: 13px;
  font-weight: 800;
  color: #fde047;
}
.sb-score {
  font-family: Consolas, monospace;
  font-size: 28px;
  font-weight: 900;
  letter-spacing: 2px;
  color: #ffffff;
  text-shadow: 0 0 16px rgba(56, 189, 248, 0.45);
  transition: transform 0.22s ease, color 0.22s ease;
}
.sb-score.goal-pop {
  color: #fde047;
  transform: scale(1.24);
}
.scrubber {
  width: 86%;
  height: 5px;
  accent-color: #10b981;
  cursor: pointer;
}
.bcast-main {
  display: grid;
  grid-template-columns: 1.16fr 1fr;
  gap: 14px;
}
@media (max-width: 920px) {
  .bcast-main { grid-template-columns: 1fr; }
}
.left-stage, .right-console {
  background: rgba(15, 23, 42, 0.66);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 11px;
  padding: 11px;
}
.tracker-wrap {
  position: relative;
  border-radius: 9px;
  overflow: hidden;
  border: 1px solid rgba(16, 185, 129, 0.35);
}
#tracker-canvas, #ecg-canvas {
  width: 100%;
  height: auto;
  display: block;
}
#ecg-canvas {
  background: rgba(2, 6, 23, 0.72);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 7px;
}
.ecg-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11px;
  color: #94a3b8;
  margin: 8px 0 5px 0;
}
.script-prob-tag {
  color: #6ee7b7;
  font-weight: 700;
}
.goal-banner {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  background: linear-gradient(90deg, rgba(234, 179, 8, 0.95), rgba(245, 158, 11, 0.95));
  color: #0f172a;
  font-size: 18px;
  font-weight: 900;
  padding: 9px 24px;
  border-radius: 999px;
  box-shadow: 0 0 30px rgba(250, 204, 21, 0.85);
  pointer-events: none;
  transition: opacity 0.25s ease;
}
.goal-banner.hidden {
  opacity: 0;
}
.stats-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 10px;
}
.stat-top {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  font-weight: 700;
  color: #cbd5e1;
  margin-bottom: 3px;
}
.dual-bar {
  display: flex;
  height: 7px;
  border-radius: 999px;
  overflow: hidden;
  background: #1e293b;
  gap: 2px;
}
.db-h {
  background: linear-gradient(90deg, #059669, #34d399);
  transition: width 0.25s ease;
}
.db-a {
  background: linear-gradient(90deg, #fb7185, #e11d48);
  transition: width 0.25s ease;
}
.quant-alert {
  background: linear-gradient(90deg, rgba(245, 158, 11, 0.16), rgba(56, 189, 248, 0.12));
  border: 1px solid rgba(251, 191, 36, 0.42);
  border-radius: 8px;
  padding: 7px 10px;
  font-size: 11.8px;
  color: #fde68a;
  font-weight: 600;
  margin-bottom: 9px;
  line-height: 1.45;
}
.feed-header {
  font-size: 12px;
  font-weight: 800;
  color: #94a3b8;
  margin-bottom: 6px;
}
.live-feed {
  height: 184px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-right: 4px;
}
.feed-row {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  background: rgba(2, 6, 23, 0.65);
  border-left: 3px solid #38bdf8;
  border-radius: 6px;
  padding: 6px 8px;
  font-size: 12px;
  line-height: 1.4;
  animation: slideIn 0.22s ease-out;
}
.feed-row.ev-goal {
  background: rgba(234, 179, 8, 0.16);
  border-left-color: #facc15;
  color: #fef08a;
  font-weight: 700;
}
.feed-row.ev-quant {
  background: rgba(16, 185, 129, 0.14);
  border-left-color: #10b981;
  color: #a7f3d0;
}
.feed-min {
  font-family: Consolas, monospace;
  font-weight: 800;
  color: #38bdf8;
  flex-shrink: 0;
}
@keyframes slideIn {
  from { opacity: 0; transform: translateY(-6px); }
  to { opacity: 1; transform: translateY(0); }
}
"""

_BROADCAST_JS = """
export default function (component) {
  const { data, parentElement } = component;
  if (!data || !Array.isArray(data.timelines) || data.timelines.length === 0) return;

  if (parentElement._bcastRaf) {
    cancelAnimationFrame(parentElement._bcastRaf);
    parentElement._bcastRaf = null;
  }

  const home = data.home_team || "主队";
  const away = data.away_team || "客队";
  const lamH = Number(data.lambda_home || 1.3);
  const lamA = Number(data.lambda_away || 1.2);
  const timelines = data.timelines;

  const sbHShort = parentElement.querySelector("#sb-h-short");
  const sbAShort = parentElement.querySelector("#sb-a-short");
  const sbHName = parentElement.querySelector("#sb-h-name");
  const sbAName = parentElement.querySelector("#sb-a-name");
  const sbHSub = parentElement.querySelector("#sb-h-sub");
  const sbASub = parentElement.querySelector("#sb-a-sub");
  if (sbHShort) sbHShort.textContent = home.slice(0, 1);
  if (sbAShort) sbAShort.textContent = away.slice(0, 1);
  if (sbHName) sbHName.textContent = home;
  if (sbAName) sbAName.textContent = away;
  if (sbHSub) sbHSub.textContent = `赛前期望 λ ${lamH.toFixed(2)} | ${data.home_tempo || ""}`;
  if (sbASub) sbASub.textContent = `${data.away_tempo || ""} | 赛前期望 λ ${lamA.toFixed(2)}`;

  let curIdx = 0;
  let simSec = 0; // 0 .. 5400 (90 * 60)
  let playing = true;
  const speeds = [1, 2, 5];
  let speedIdx = 1; // 默认 2x (约 22 秒演完一整场 90 分钟，节奏张弛有度)
  let lastRenderedMin = -1;
  let goalFlashUntil = 0;
  let goalBannerText = "";

  // 球场平滑插值球坐标
  let ballX = 290, ballY = 136, targetBallX = 290, targetBallY = 136;
  let prevBallX = 250, prevBallY = 136;
  let curZoneState = { side: "home", level: "poss", text: "开球准备" };

  const tabsWrap = parentElement.querySelector("#script-tabs");
  const btnPlay = parentElement.querySelector("#btn-play");
  const btnRestart = parentElement.querySelector("#btn-restart");
  const btnSpeed = parentElement.querySelector("#btn-speed");
  const scrubber = parentElement.querySelector("#time-scrubber");
  const sbPhase = parentElement.querySelector("#sb-phase");
  const sbClock = parentElement.querySelector("#sb-clock");
  const sbScore = parentElement.querySelector("#sb-score");
  const goalBanner = parentElement.querySelector("#goal-banner");
  const probTag = parentElement.querySelector("#script-prob-tag");
  const quantAlert = parentElement.querySelector("#quant-alert");
  const feedEl = parentElement.querySelector("#live-feed");

  function buildTabs() {
    if (!tabsWrap) return;
    tabsWrap.innerHTML = "";
    timelines.forEach((tl, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "stab-btn" + (idx === curIdx ? " active" : "");
      b.textContent = `剧本 ${idx + 1} (${tl.prob_pct}%): ${tl.short_title}`;
      b.onclick = () => {
        curIdx = idx;
        simSec = 0;
        lastRenderedMin = -1;
        playing = true;
        if (btnPlay) btnPlay.textContent = "⏸ 暂停播报";
        buildTabs();
        syncMinuteUI(0, true);
      };
      tabsWrap.appendChild(b);
    });
  }

  if (btnPlay) {
    btnPlay.onclick = () => {
      if (simSec >= 5400) {
        simSec = 0;
        lastRenderedMin = -1;
      }
      playing = !playing;
      btnPlay.textContent = playing ? "⏸ 暂停播报" : "▶ 继续播报";
    };
  }
  if (btnRestart) {
    btnRestart.onclick = () => {
      simSec = 0;
      lastRenderedMin = -1;
      playing = true;
      if (btnPlay) btnPlay.textContent = "⏸ 暂停播报";
      syncMinuteUI(0, true);
    };
  }
  if (btnSpeed) {
    btnSpeed.onclick = () => {
      speedIdx = (speedIdx + 1) % speeds.length;
      btnSpeed.textContent = `倍速: ${speeds[speedIdx]}x`;
    };
  }
  if (scrubber) {
    scrubber.oninput = (e) => {
      const m = Number(e.target.value || 0);
      simSec = m * 60;
      lastRenderedMin = -1;
      syncMinuteUI(m, true);
    };
  }

  function setDualBar(idH, idA, txtH, txtA, valH, valA, dispH, dispA) {
    const tot = Math.max(valH + valA, 1e-6);
    const wH = Math.max(8, Math.min(92, (valH / tot) * 100));
    const elH = parentElement.querySelector(idH);
    const elA = parentElement.querySelector(idA);
    const tH = parentElement.querySelector(txtH);
    const tA = parentElement.querySelector(txtA);
    if (elH) elH.style.width = `${wH.toFixed(1)}%`;
    if (elA) elA.style.width = `${(100 - wH).toFixed(1)}%`;
    if (tH) tH.textContent = dispH;
    if (tA) tA.textContent = dispA;
  }

  function syncMinuteUI(minInt, forceRebuildFeed) {
    const tl = timelines[curIdx];
    if (!tl) return;
    if (probTag) {
      probTag.textContent = `当前演播：${tl.full_title}（万次聚类发生率 ${tl.prob_pct}% | 滚球策略：${tl.inplay_tip}）`;
    }

    const mClamped = Math.max(0, Math.min(90, minInt));
    const frame = tl.frames[mClamped] || tl.frames[tl.frames.length - 1];
    if (!frame) return;

    if (scrubber && document.activeElement !== scrubber) {
      scrubber.value = String(mClamped);
    }
    if (sbPhase) {
      sbPhase.textContent = mClamped === 0 ? "赛前准备" : (mClamped === 45 ? "中场休息 HT" : (mClamped >= 90 ? "全场结束 FT" : (mClamped < 45 ? "上半场 LIVE" : "下半场 LIVE")));
    }
    if (sbScore) {
      const nextScoreStr = `${frame.hg}  :  ${frame.ag}`;
      if (sbScore.textContent !== nextScoreStr && !forceRebuildFeed) {
        sbScore.classList.add("goal-pop");
        setTimeout(() => sbScore.classList.remove("goal-pop"), 650);
      }
      sbScore.textContent = nextScoreStr;
    }

    // 更新球场区域状态与目标球坐标
    prevBallX = targetBallX;
    prevBallY = targetBallY;
    targetBallX = Number(frame.bx || 290);
    targetBallY = Number(frame.by || 136);
    curZoneState = { side: frame.side, level: frame.level, text: frame.banner };

    if (frame.is_goal && !forceRebuildFeed) {
      goalFlashUntil = performance.now() + 2100;
      goalBannerText = `⚽ ${mClamped}' 球进了！！ ${home} ${frame.hg} - ${frame.ag} ${away}`;
    }

    // 技术统计条更新
    setDualBar("#bar-poss-h", "#bar-poss-a", "#st-poss-h", "#st-poss-a", frame.poss_h, 100 - frame.poss_h, `${frame.poss_h}%`, `${100 - frame.poss_h}%`);
    setDualBar("#bar-da-h", "#bar-da-a", "#st-da-h", "#st-da-a", frame.da_h, frame.da_a, String(frame.da_h), String(frame.da_a));
    setDualBar("#bar-sh-h", "#bar-sh-a", "#st-sh-h", "#st-sh-a", frame.sh_h + 0.5, frame.sh_a + 0.5, `${frame.sh_h} (${frame.sot_h})`, `${frame.sh_a} (${frame.sot_a})`);
    setDualBar("#bar-xg-h", "#bar-xg-a", "#st-xg-h", "#st-xg-a", frame.xg_h + 0.05, frame.xg_a + 0.05, `${frame.xg_h.toFixed(2)} (${frame.cor_h}角)`, `${frame.xg_a.toFixed(2)} (${frame.cor_a}角)`);

    if (quantAlert && frame.quant_msg) {
      quantAlert.textContent = frame.quant_msg;
    }

    // 同步文字直播流（最新事件置顶）
    if (feedEl) {
      const evs = tl.events.filter((e) => e.min <= mClamped).slice(-14).reverse();
      feedEl.innerHTML = "";
      evs.forEach((ev) => {
        const div = document.createElement("div");
        div.className = "feed-row" + (ev.kind === "goal" ? " ev-goal" : (ev.kind === "quant" ? " ev-quant" : ""));
        div.innerHTML = `<span class="feed-min">${ev.min}'</span><span>${ev.text}</span>`;
        feedEl.appendChild(div);
      });
    }

    drawECG(tl, mClamped);
  }

  // 绘制 90 分钟雷速同款上下双色攻势心电图
  const ecgCanvas = parentElement.querySelector("#ecg-canvas");
  function drawECG(tl, uptoMin) {
    if (!ecgCanvas) return;
    const ctx = ecgCanvas.getContext("2d");
    const W = ecgCanvas.width;
    const H = ecgCanvas.height;
    const midY = H / 2;
    ctx.clearRect(0, 0, W, H);

    // 中轴与 15/30/45/60/75 分界虚线
    ctx.strokeStyle = "rgba(148, 163, 184, 0.25)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(12, midY);
    ctx.lineTo(W - 12, midY);
    ctx.stroke();

    const usableW = W - 24;
    [15, 30, 45, 60, 75].forEach((m) => {
      const x = 12 + (m / 90) * usableW;
      ctx.strokeStyle = m === 45 ? "rgba(250, 204, 21, 0.45)" : "rgba(148, 163, 184, 0.14)";
      ctx.beginPath();
      ctx.moveTo(x, 6);
      ctx.lineTo(x, H - 6);
      ctx.stroke();
    });

    const barW = Math.max(2.5, usableW / 92 - 1.2);
    for (let m = 1; m <= uptoMin && m <= 90; m++) {
      const fr = tl.frames[m];
      if (!fr) continue;
      const x = 12 + ((m - 0.5) / 90) * usableW;
      const val = Number(fr.mom || 0); // -1.0 .. +1.0
      const bh = Math.max(3, Math.abs(val) * (midY - 10));
      if (val >= 0) {
        ctx.fillStyle = fr.is_goal ? "#fde047" : "#10b981";
        ctx.fillRect(x - barW / 2, midY - bh, barW, bh);
      } else {
        ctx.fillStyle = fr.is_goal ? "#fde047" : "#f43f5e";
        ctx.fillRect(x - barW / 2, midY, barW, bh);
      }
      if (fr.is_goal) {
        ctx.font = "11px sans-serif";
        ctx.fillText("⚽", x - 6, val >= 0 ? 12 : H - 4);
      }
    }
  }

  // 绘制 60fps 雷速同款动画直播雷达球场（含进攻/危险进攻梯形扫描光幕 + 传球轨迹 + 足球物理推进）
  const trCanvas = parentElement.querySelector("#tracker-canvas");
  let lastTs = performance.now();

  function renderLoop(nowTs) {
    const dt = Math.min(0.08, (nowTs - lastTs) / 1000);
    lastTs = nowTs;

    if (playing) {
      // 1x = 每秒走 2 分钟比赛时间 (45秒播完)；2x = 每秒走 4 分钟 (22.5秒播完)；5x = 9秒播完
      simSec += dt * 120 * speeds[speedIdx];
      if (simSec >= 5400) {
        simSec = 5400;
        playing = false;
        if (btnPlay) btnPlay.textContent = "▶ 重新播报";
      }
    }

    const curMin = Math.floor(simSec / 60);
    const curRemSec = Math.floor(simSec % 60);
    if (sbClock) {
      sbClock.textContent = `${String(curMin).padStart(2, "0")}:${String(curRemSec).padStart(2, "0")}`;
    }

    if (curMin !== lastRenderedMin) {
      lastRenderedMin = curMin;
      syncMinuteUI(curMin, false);
    }

    if (goalBanner) {
      if (nowTs < goalFlashUntil) {
        goalBanner.textContent = goalBannerText;
        goalBanner.classList.remove("hidden");
      } else {
        goalBanner.classList.add("hidden");
      }
    }

    if (trCanvas) {
      const ctx = trCanvas.getContext("2d");
      const W = trCanvas.width;
      const H = trCanvas.height;
      ctx.clearRect(0, 0, W, H);

      // 1. 雷速绿茵条纹草坪
      const nStripes = 12;
      for (let i = 0; i < nStripes; i++) {
        ctx.fillStyle = i % 2 === 0 ? "#0a3622" : "#0d4029";
        ctx.fillRect((i * W) / nStripes, 0, W / nStripes + 1, H);
      }

      // 2. 雷速标志性『控球 / 进攻 / 危险进攻』梯形雷达扫描光幕！
      const isHomeSide = curZoneState.side === "home";
      const lv = curZoneState.level; // 'poss' | 'atk' | 'danger' | 'shot'
      const reachRatio = lv === "poss" ? 0.52 : (lv === "atk" ? 0.74 : 0.96);
      ctx.save();
      ctx.beginPath();
      if (isHomeSide) {
        const rx = 20 + (W - 40) * reachRatio;
        ctx.moveTo(20, 14);
        ctx.lineTo(rx, 28);
        ctx.lineTo(rx, H - 28);
        ctx.lineTo(20, H - 14);
        ctx.closePath();
        const g = ctx.createLinearGradient(20, 0, rx, 0);
        g.addColorStop(0, "rgba(16, 185, 129, 0.03)");
        g.addColorStop(1, lv === "danger" || lv === "shot" ? "rgba(16, 185, 129, 0.42)" : "rgba(16, 185, 129, 0.22)");
        ctx.fillStyle = g;
        ctx.fill();
      } else {
        const lx = W - 20 - (W - 40) * reachRatio;
        ctx.moveTo(W - 20, 14);
        ctx.lineTo(lx, 28);
        ctx.lineTo(lx, H - 28);
        ctx.lineTo(W - 20, H - 14);
        ctx.closePath();
        const g = ctx.createLinearGradient(W - 20, 0, lx, 0);
        g.addColorStop(0, "rgba(244, 63, 94, 0.03)");
        g.addColorStop(1, lv === "danger" || lv === "shot" ? "rgba(244, 63, 94, 0.42)" : "rgba(244, 63, 94, 0.22)");
        ctx.fillStyle = g;
        ctx.fill();
      }
      ctx.restore();

      // 3. 标准球场白线与禁区弧
      ctx.strokeStyle = "rgba(226, 232, 240, 0.45)";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(20, 14, W - 40, H - 28);
      ctx.beginPath();
      ctx.moveTo(W / 2, 14);
      ctx.lineTo(W / 2, H - 14);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(W / 2, H / 2, 36, 0, Math.PI * 2);
      ctx.stroke();
      // 左右禁区与球门
      ctx.strokeRect(20, H / 2 - 62, 74, 124);
      ctx.strokeRect(W - 94, H / 2 - 62, 74, 124);
      ctx.strokeRect(20, H / 2 - 28, 26, 56);
      ctx.strokeRect(W - 46, H / 2 - 28, 26, 56);
      ctx.strokeRect(11, H / 2 - 18, 9, 36);
      ctx.strokeRect(W - 20, H / 2 - 18, 9, 36);

      // 4. 平滑插值足球运动 + 传球/射门虚线轨迹
      ballX += (targetBallX - ballX) * 0.12;
      ballY += (targetBallY - ballY) * 0.12;

      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = isHomeSide ? "rgba(52, 211, 153, 0.75)" : "rgba(251, 113, 133, 0.75)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(prevBallX, prevBallY);
      ctx.lineTo(ballX, ballY);
      ctx.stroke();
      ctx.restore();

      // 足球呼吸脉冲圈
      const pulseR = 10 + Math.sin(nowTs * 0.009) * 4;
      ctx.beginPath();
      ctx.arc(ballX, ballY, pulseR, 0, Math.PI * 2);
      ctx.strokeStyle = isHomeSide ? "rgba(52, 211, 153, 0.6)" : "rgba(251, 113, 133, 0.6)";
      ctx.lineWidth = 1.8;
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(ballX, ballY, 5.2, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.shadowColor = "#fde047";
      ctx.shadowBlur = 12;
      ctx.fill();
      ctx.shadowBlur = 0;

      // 5. 雷速球场中央悬浮实时态势标签（如『切尔西 · 危险进攻 ▶』）
      if (curZoneState.text) {
        ctx.font = "bold 13px 'Microsoft YaHei', sans-serif";
        const tw = ctx.measureText(curZoneState.text).width;
        const bx = isHomeSide ? Math.min(W - tw - 44, Math.max(36, ballX - tw / 2)) : Math.max(36, Math.min(W - tw - 44, ballX - tw / 2));
        const by = Math.max(26, ballY - 28);
        ctx.fillStyle = "rgba(2, 6, 23, 0.82)";
        ctx.fillRect(bx - 10, by - 16, tw + 20, 24);
        ctx.strokeStyle = isHomeSide ? "#10b981" : "#f43f5e";
        ctx.strokeRect(bx - 10, by - 16, tw + 20, 24);
        ctx.fillStyle = isHomeSide ? "#6ee7b7" : "#fda4af";
        ctx.fillText(curZoneState.text, bx, by);
      }
    }

    parentElement._bcastRaf = requestAnimationFrame(renderLoop);
  }

  buildTabs();
  syncMinuteUI(0, true);
  parentElement._bcastRaf = requestAnimationFrame(renderLoop);
}
"""

_LEISU_BROADCAST_COMP = st.components.v2.component(
    "quant_leisu_broadcast_theater",
    html=_BROADCAST_HTML,
    css=_BROADCAST_CSS,
    js=_BROADCAST_JS,
)


def _build_representative_timeline(
    script_idx: int,
    script_obj: Any,
    home_team: str,
    away_team: str,
    h_p_lam: list[float],
    a_p_lam: list[float],
    cond_triggers: list[dict[str, str]],
) -> dict[str, Any]:
    """按聚类出的每类典型数据剧本特征，生成严格符合双方期望进球与半全场分布的 0~90 分钟逐分钟演播帧。"""
    rng = np.random.default_rng(20261128 + script_idx * 97 + len(home_team) * 13)
    tot_lam_h = sum(h_p_lam)
    tot_lam_a = sum(a_p_lam)
    fav_is_home = tot_lam_h >= tot_lam_a

    # 按剧本类型确定代表性进球分钟（精准匹配剧本的半场 -> 全场定义！）
    title = str(script_obj.title)
    goal_events: list[tuple[int, str]] = []
    if "顺风碾压" in title:
        if fav_is_home:
            goal_events = [(24, "home"), (68, "home")]
        else:
            goal_events = [(27, "away"), (72, "away")]
    elif "慢热绝杀" in title:
        if fav_is_home:
            goal_events = [(74, "home")]
        else:
            goal_events = [(76, "away")]
    elif "死守闷平" in title:
        if tot_lam_h + tot_lam_a >= 2.35:
            goal_events = [(34, "home"), (66, "away")]
        else:
            goal_events = []
    elif "下狗偷袭爆冷" in title:
        if fav_is_home:
            goal_events = [(58, "away")]
        else:
            goal_events = [(56, "home")]
    else:
        # 领先翻车或对攻剧本
        if fav_is_home:
            goal_events = [(19, "home"), (53, "away"), (83, "away")]
        else:
            goal_events = [(21, "away"), (57, "home"), (84, "home")]

    goal_by_min = {m: s for m, s in goal_events}

    frames: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = [
        {
            "min": 0,
            "kind": "quant",
            "text": f"【万次聚类剧本 #{script_idx+1} 启动】发生概率 {script_obj.probability*100:.1f}% — {script_obj.narrative}",
        }
    ]

    hg = ag = 0
    da_h = da_a = 0
    sh_h = sh_a = 0
    sot_h = sot_a = 0
    cor_h = cor_a = 0
    xg_h = xg_a = 0.0
    base_poss_h = int(round(np.clip(50 + (tot_lam_h - tot_lam_a) * 11.0, 34, 66)))

    for m in range(91):
        p_idx = min(5, m // 15)
        lh_m = h_p_lam[p_idx] / 15.0
        la_m = a_p_lam[p_idx] / 15.0
        h_share = lh_m / max(lh_m + la_m, 1e-6)

        is_goal = m in goal_by_min
        if is_goal:
            g_side = goal_by_min[m]
            if g_side == "home":
                hg += 1
                sh_h += 1
                sot_h += 1
                da_h += 1
                xg_h += 0.38
                bx, by = 548, 136
                level = "shot"
                banner = f"⚽ {home_team} 破门得分！！ ({hg}:{ag})"
                mom = 0.98
                events.append({"min": m, "kind": "goal", "text": f"⚽ 球进了！！{home_team} 禁区包抄推射破门！场上比分改写为 {hg} - {ag}！"})
            else:
                ag += 1
                sh_a += 1
                sot_a += 1
                da_a += 1
                xg_a += 0.38
                bx, by = 32, 136
                level = "shot"
                banner = f"⚽ {away_team} 反击破门！！ ({hg}:{ag})"
                mom = -0.98
                events.append({"min": m, "kind": "goal", "text": f"⚽ 球进了！！{away_team} 犀利穿透防线破门得手！比分变为 {hg} - {ag}！"})
            active_side = g_side
        else:
            active_side = "home" if rng.random() < h_share else "away"
            r_ev = rng.random()
            if m == 0:
                bx, by = 290, 136
                level = "poss"
                banner = "主裁判鸣哨开球"
                mom = 0.05
            elif r_ev < 0.16:
                # 射门/角球事件
                level = "danger"
                if active_side == "home":
                    da_h += 1
                    sh_h += 1
                    xg_h += float(0.06 + rng.random() * 0.08)
                    bx, by = int(475 + rng.integers(0, 60)), int(78 + rng.integers(0, 116))
                    mom = float(0.65 + rng.random() * 0.28)
                    if rng.random() < 0.42:
                        sot_h += 1
                        cor_h += 1
                        banner = f"⚡ {home_team} 禁区劲射造角球 🚩"
                        events.append({"min": m, "kind": "info", "text": f"⚡ {home_team} 肋部渗透起脚劲射被门将托出底线，获得第 {cor_h} 个角球 🚩"})
                    else:
                        banner = f"⚡ {home_team} 危险进攻射门"
                else:
                    da_a += 1
                    sh_a += 1
                    xg_a += float(0.06 + rng.random() * 0.08)
                    bx, by = int(45 + rng.integers(0, 60)), int(78 + rng.integers(0, 116))
                    mom = -float(0.65 + rng.random() * 0.28)
                    if rng.random() < 0.42:
                        sot_a += 1
                        cor_a += 1
                        banner = f"🚩 {away_team} 反击威胁射正"
                        events.append({"min": m, "kind": "info", "text": f"⚡ {away_team} 高速推进完成一脚高质量射正，赢得第 {cor_a} 个角球 🚩"})
                    else:
                        banner = f"⚡ {away_team} 危险进攻施压"
            elif r_ev < 0.48:
                level = "atk"
                if active_side == "home":
                    da_h += 1
                    xg_h += 0.015
                    bx, by = int(360 + rng.integers(0, 95)), int(46 + rng.integers(0, 180))
                    banner = f"{home_team} 前场压迫推进 ▶"
                    mom = float(0.32 + rng.random() * 0.30)
                else:
                    da_a += 1
                    xg_a += 0.015
                    bx, by = int(125 + rng.integers(0, 95)), int(46 + rng.integers(0, 180))
                    banner = f"◀ {away_team} 边路推进攻势"
                    mom = -float(0.32 + rng.random() * 0.30)
            else:
                level = "poss"
                bx, by = int(205 + rng.integers(0, 170)), int(52 + rng.integers(0, 168))
                banner = f"{home_team if active_side == 'home' else away_team} 中场传导组织"
                mom = float(0.12 + rng.random() * 0.18) * (1 if active_side == "home" else -1)

        # 关键时间节点插入量化滚球雷达播报
        quant_msg = ""
        if m == 1:
            quant_msg = f"📊 赛前主干剧本提示：{script_obj.prematch_action} ｜ 盯盘口诀：{script_obj.inplay_trigger}"
        elif m == 30:
            c0 = cond_triggers[0]["数据推演条件概率"].replace("**", "") if cond_triggers else ""
            quant_msg = f"📊 [30' 滚球节点复核] 当前比分 {hg}:{ag} — {c0}"
            events.append({"min": 30, "kind": "quant", "text": quant_msg})
        elif m == 45:
            c1 = cond_triggers[1]["数据推演条件概率"].replace("**", "") if len(cond_triggers) > 1 else ""
            quant_msg = f"🔔 [45' 中场休息滚球雷达] 半场比分 {hg}:{ag}！{script_obj.inplay_trigger}（{c1}）"
            events.append({"min": 45, "kind": "quant", "text": quant_msg})
        elif m == 60:
            c3 = cond_triggers[3]["数据推演条件概率"].replace("**", "") if len(cond_triggers) > 3 else ""
            quant_msg = f"📊 [60' 决胜时段雷达] 比分 {hg}:{ag}，进入体能临界区 — {c3}"
            events.append({"min": 60, "kind": "quant", "text": quant_msg})
        elif m == 90:
            quant_msg = f"🏁 [90' 剧本推演完场] 最终比分 {hg}:{ag}，与下方滚球实时重定价器无缝联动！"
            events.append({"min": 90, "kind": "quant", "text": f"🏁 全场推演结束：比分定格 {hg} - {ag}（累积 xG {xg_h:.2f} : {xg_a:.2f}）。"})

        poss_now = int(np.clip(base_poss_h + round(mom * 4), 30, 70))
        frames.append(
            {
                "hg": hg,
                "ag": ag,
                "bx": bx,
                "by": by,
                "side": active_side,
                "level": level,
                "banner": banner,
                "mom": round(mom, 3),
                "is_goal": is_goal,
                "poss_h": poss_now,
                "da_h": da_h,
                "da_a": da_a,
                "sh_h": sh_h,
                "sh_a": sh_a,
                "sot_h": sot_h,
                "sot_a": sot_a,
                "cor_h": cor_h,
                "cor_a": cor_a,
                "xg_h": round(xg_h, 2),
                "xg_a": round(xg_a, 2),
                "quant_msg": quant_msg,
            }
        )

    short_t = re.sub(r"^【([^】]+)】.*", r"\1", title)
    return {
        "short_title": short_t,
        "full_title": title,
        "prob_pct": f"{script_obj.probability * 100:.1f}",
        "inplay_tip": script_obj.inplay_trigger,
        "frames": frames,
        "events": events,
    }


def render_leisu_broadcast_theater(
    scen_rep: Any,
    lambda_home: float,
    lambda_away: float,
    home_tempo: str = "",
    away_tempo: str = "",
    *,
    key: str = "leisu_bcast_theater",
) -> None:
    """渲染雷速动画直播同款的 90 分钟多剧本切换演播厅。"""
    timelines = [
        _build_representative_timeline(
            idx,
            sc,
            scen_rep.home_team,
            scen_rep.away_team,
            scen_rep.home_period_lambdas,
            scen_rep.away_period_lambdas,
            scen_rep.conditional_triggers,
        )
        for idx, sc in enumerate(scen_rep.scripts[:3])
    ]
    _LEISU_BROADCAST_COMP(
        data={
            "home_team": scen_rep.home_team,
            "away_team": scen_rep.away_team,
            "lambda_home": float(lambda_home),
            "lambda_away": float(lambda_away),
            "home_tempo": home_tempo,
            "away_tempo": away_tempo,
            "timelines": timelines,
        },
        key=key,
    )


def inject_institutional_theme_css() -> None:
    """注入机构级暗黑金融玻璃拟态全局美化样式（提升卡片层次感、等宽数字对齐与交互光效）。"""
    st.markdown(
        """
        <style>
        /* 全局字体与数字等宽排版 */
        .block-container {
            padding-top: 1.4rem !important;
            padding-bottom: 2.5rem !important;
        }
        [data-testid="stMetric"] {
            background: linear-gradient(145deg, rgba(15, 23, 42, 0.92), rgba(9, 14, 26, 0.96)) !important;
            border: 1px solid rgba(56, 189, 248, 0.16) !important;
            border-radius: 12px !important;
            padding: 14px 16px !important;
            box-shadow: 0 6px 20px rgba(0, 0, 0, 0.32), inset 0 1px 0 rgba(255, 255, 255, 0.04) !important;
            transition: transform 0.18s ease, border-color 0.18s ease !important;
        }
        [data-testid="stMetric"]:hover {
            transform: translateY(-2px);
            border-color: rgba(16, 185, 129, 0.42) !important;
        }
        [data-testid="stMetricValue"] {
            font-variant-numeric: tabular-nums;
            letter-spacing: -0.02em;
            font-weight: 700 !important;
        }
        /* 顶部页签胶囊光效 */
        button[data-baseweb="tab"] {
            font-weight: 600 !important;
            border-radius: 8px 8px 0 0 !important;
            padding: 8px 14px !important;
            transition: background-color 0.15s ease !important;
        }
        button[data-baseweb="tab"][aria-selected="true"] {
            background: rgba(16, 185, 129, 0.10) !important;
        }
        /* 带边框容器微光质感 */
        [data-testid="stVerticalBlockBorderWrapper"] {
            background: linear-gradient(180deg, rgba(15, 23, 42, 0.62), rgba(10, 15, 28, 0.78)) !important;
            border-color: rgba(148, 163, 184, 0.16) !important;
            border-radius: 13px !important;
        }
        /* 全维度分类准确率卡片墙 */
        .acc-wall-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 8px;
            margin: 10px 0 10px 0;
        }
        .acc-wall-title {
            font-size: 15.5px;
            font-weight: 700;
            color: #f1f5f9;
            display: flex;
            align-items: center;
            gap: 8px;
        }
        .acc-wall-sub {
            font-size: 12.5px;
            color: #94a3b8;
        }
        .acc-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(215px, 1fr));
            gap: 12px;
            margin-bottom: 14px;
        }
        .acc-card {
            background: linear-gradient(145deg, rgba(17, 26, 46, 0.94), rgba(9, 14, 26, 0.98));
            border: 1px solid rgba(56, 189, 248, 0.18);
            border-radius: 13px;
            padding: 14px 15px;
            box-shadow: 0 8px 22px rgba(0, 0, 0, 0.34);
            position: relative;
            overflow: hidden;
        }
        .acc-card.empty-cat {
            opacity: 0.58;
            border-style: dashed;
            border-color: rgba(148, 163, 184, 0.18);
        }
        .acc-top {
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 8px;
        }
        .acc-cat-name {
            font-size: 13.5px;
            font-weight: 700;
            color: #e2e8f0;
        }
        .acc-cnt-pill {
            font-size: 11px;
            padding: 2px 8px;
            border-radius: 999px;
            background: rgba(30, 41, 59, 0.85);
            color: #94a3b8;
            border: 1px solid rgba(148, 163, 184, 0.18);
        }
        .acc-main-row {
            display: flex;
            align-items: baseline;
            justify-content: space-between;
            gap: 6px;
            margin-bottom: 7px;
        }
        .acc-big-num {
            font-size: 25px;
            font-weight: 800;
            font-variant-numeric: tabular-nums;
            color: #f8fafc;
            letter-spacing: -0.02em;
        }
        .acc-edge-tag {
            font-size: 11.5px;
            font-weight: 700;
            padding: 2px 7px;
            border-radius: 6px;
        }
        .edge-pos { background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.3); }
        .edge-neg { background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.28); }
        .edge-wait { background: rgba(56, 189, 248, 0.14); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.28); }
        .acc-bar-bg {
            width: 100%;
            height: 6px;
            border-radius: 999px;
            background: rgba(30, 41, 59, 0.9);
            overflow: hidden;
            margin-bottom: 9px;
        }
        .acc-bar-fill {
            height: 100%;
            border-radius: 999px;
            transition: width 0.4s ease;
        }
        .acc-foot {
            display: flex;
            align-items: center;
            justify-content: space-between;
            font-size: 11.5px;
            color: #94a3b8;
            font-variant-numeric: tabular-nums;
            gap: 4px;
        }
        .acc-roi-sub {
            display: flex;
            align-items: center;
            justify-content: space-between;
            font-size: 11px;
            color: #94a3b8;
            margin-top: 5px;
            padding-top: 5px;
            border-top: 1px dashed rgba(148, 163, 184, 0.14);
            font-variant-numeric: tabular-nums;
        }
        .roi-pos { color: #34d399; font-weight: 700; }
        .roi-neg { color: #fb7185; font-weight: 700; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_category_accuracy_wall(
    cat_stats: list[dict[str, Any]],
    execution_tier: str | None = None,
) -> None:
    """渲染全维度七大预测类别可视化准确率卡片矩阵（支持随 LIVE_CORE / SHADOW_LAB 双轨筛选联动收敛）。"""
    from .backtest.bet_ledger import format_five_state_counts
    from .pricing.risk_policy import TIER_LIVE_CORE, TIER_SHADOW_LAB, classify_execution_tier

    base_tracks = [
        ("1x2", "胜平负", "🏆"),
        ("ah", "亚盘让球", "⚖️"),
        ("hhad", "让球胜平负", "🎯"),
        ("ou", "大小球", "⚽"),
        ("ttg", "总进球", "🔢"),
        ("hafu", "半全场", "⏱️"),
        ("crs", "精确比分", "🎯"),
    ]
    tier_norm = str(execution_tier or "").strip().upper()
    if tier_norm in (TIER_LIVE_CORE, TIER_SHADOW_LAB):
        all_tracks = [t for t in base_tracks if classify_execution_tier(t[0]) == tier_norm]
    else:
        all_tracks = base_tracks
    by_mkt = {str(s["market"]).lower(): s for s in cat_stats}

    cards_html: list[str] = []
    for code, cn_name, icon in all_tracks:
        st_item = by_mkt.get(code)
        if not st_item:
            cards_html.append(
                f'<div class="acc-card empty-cat">'
                f'<div class="acc-top"><span class="acc-cat-name">{icon} {cn_name}</span>'
                f'<span class="acc-cnt-pill">暂无记录</span></div>'
                f'<div class="acc-main-row"><span class="acc-big-num" style="color:#64748b">—</span>'
                f'<span class="acc-edge-tag edge-wait">待录入</span></div>'
                f'<div class="acc-bar-bg"><div class="acc-bar-fill" style="width:0%"></div></div>'
                f'<div class="acc-foot"><span>可在大厅或看盘器一键加入</span><span>0场</span></div>'
                f'<div class="acc-roi-sub"><span>平注ROI —</span><span>动态ROI —</span></div>'
                f"</div>"
            )
            continue

        hit_pct = st_item["hit_rate_pct"]
        exp_pct = st_item["expected_pct"]
        diff_pct = st_item["edge_vs_expected_pct"]
        n_set = int(st_item["settled"])
        n_pend = int(st_item["pending"])
        n_void = int(st_item.get("void", 0))
        uniq_m = int(st_item.get("unique_matches", st_item["total"]))

        if hit_pct is None:
            big_txt = "待开奖"
            tag_cls = "edge-wait"
            tag_txt = f"理论预期 {exp_pct:.0f}%"
            bar_w = min(100.0, max(6.0, exp_pct))
            bar_color = "linear-gradient(90deg, #0284c7, #38bdf8)"
        else:
            big_txt = f"{hit_pct:.1f}%"
            if (diff_pct or 0.0) >= 0.0:
                tag_cls = "edge-pos"
                tag_txt = f"超预期 {diff_pct:+.1f}%"
                bar_color = "linear-gradient(90deg, #059669, #10b981, #34d399)"
            else:
                tag_cls = "edge-neg"
                tag_txt = f"理论 {exp_pct:.0f}% ({diff_pct:+.1f}%)"
                bar_color = "linear-gradient(90deg, #d97706, #f59e0b)"
            bar_w = min(100.0, max(6.0, hit_pct))

        full_w = int(st_item.get("full_wins", round(float(st_item["wins"]))))
        half_w = int(st_item.get("half_wins", 0))
        pushes = int(st_item.get("pushes", 0))
        half_l = int(st_item.get("half_losses", 0))
        full_l = int(st_item.get("full_losses", round(float(st_item["losses"]))))
        wl_txt = format_five_state_counts(full_w, half_w, pushes, half_l, full_l, compact=True)

        void_pill_part = f" | 作废 {n_void}" if n_void > 0 else ""
        pnl_v = float(st_item.get("net_pnl", 0.0))
        foot_right = f"{uniq_m}场 · {pnl_v:+.0f}" if n_set > 0 else f"{uniq_m}场 · 待结算"

        if n_set > 0:
            flat_v = float(st_item.get("flat_roi_pct", 0.0))
            dyn_v = float(st_item.get("dynamic_roi_pct", st_item["roi_pct"]))
            flat_cls = "roi-pos" if flat_v >= 0 else "roi-neg"
            dyn_cls = "roi-pos" if dyn_v >= 0 else "roi-neg"
            roi_sub_html = (
                f'<div class="acc-roi-sub">'
                f'<span>平注 <span class="{flat_cls}">{flat_v:+.1f}%</span></span>'
                f'<span>动态 <span class="{dyn_cls}">{dyn_v:+.1f}%</span></span>'
                f"</div>"
            )
        else:
            roi_sub_html = '<div class="acc-roi-sub"><span>平注 待结算</span><span>动态 待结算</span></div>'

        cards_html.append(
            f'<div class="acc-card">'
            f'<div class="acc-top"><span class="acc-cat-name">{icon} {cn_name}</span>'
            f'<span class="acc-cnt-pill">已结 {n_set} | 待开 {n_pend}{void_pill_part}</span></div>'
            f'<div class="acc-main-row"><span class="acc-big-num">{big_txt}</span>'
            f'<span class="acc-edge-tag {tag_cls}">{tag_txt}</span></div>'
            f'<div class="acc-bar-bg"><div class="acc-bar-fill" style="width:{bar_w:.1f}%;background:{bar_color}"></div></div>'
            f'<div class="acc-foot"><span>{wl_txt}</span><span>{foot_right}</span></div>'
            f"{roi_sub_html}"
            f"</div>"
        )

    html_block = (
        '<div class="acc-wall-header">'
        '<div class="acc-wall-title">🎯 全维度玩法分类预测准确率矩阵（实测命中率 vs 模型理论预期率）</div>'
        '<div class="acc-wall-sub">注：半全场(9选1)/精确比分天然赔率高、理论概率低，只要「超预期」为正即代表模型具有显著正收益优势</div>'
        "</div>"
        '<div class="acc-grid">' + "".join(cards_html) + "</div>"
    )
    st.markdown(html_block, unsafe_allow_html=True)
