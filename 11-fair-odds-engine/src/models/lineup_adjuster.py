r"""首发阵容 / 核心球员缺阵与杯赛轮换定量 λ 折算引擎（机构级阵容修正层）。

设计原则：
1. **100% 确定性与可解释性**：所有攻防折算系数均在对数泊松空间（Log-Rate Space）线性叠加并做安全边界截断，
   绝不引入随机噪声，默认关闭时对历史回测保持 100% 零改动；
2. **攻防解耦**：
   - 锋线头号大腿缺阵主要削弱己方创造与终结（$\lambda_{\text{self}} \downarrow$）；
   - 主力门将/后防统帅缺阵主要放大对手期望进球（$\lambda_{\text{opp}} \uparrow$）；
   - 中场节拍器缺阵与杯赛轮换同时影响攻防两端；
3. **双通道输入**：既支持看盘工作台交互式勾选/滑块微调，也支持从雷速赛前情报或粘贴的伤停简报中自动提取建议值。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Literal
import numpy as np

RotationLevel = Literal["none", "partial", "heavy_b_team"]

ROTATION_LABELS: dict[RotationLevel, str] = {
    "none": "全主力正常出战 (0%)",
    "partial": "一周双赛部分轮换 (-11%攻 / +9%失球)",
    "heavy_b_team": "杯赛二队/提前出线大轮换 (-24%攻 / +20%失球)",
}


@dataclass
class TeamLineupImpact:
    """单支球队临场首发伤停与轮换结构化输入。"""

    missing_star_attacker: bool = False
    missing_key_playmaker: bool = False
    missing_core_defender_or_gk: bool = False
    rotation_level: RotationLevel = "none"
    custom_strength_pct: float = 100.0  # 65.0 ~ 108.0，100.0 表示无额外手动偏移

    @property
    def is_active(self) -> bool:
        return (
            self.missing_star_attacker
            or self.missing_key_playmaker
            or self.missing_core_defender_or_gk
            or self.rotation_level != "none"
            or abs(float(self.custom_strength_pct) - 100.0) >= 0.5
        )


@dataclass
class MatchLineupAdjustmentInput:
    """主客双方临场阵容折算总输入。"""

    home: TeamLineupImpact = field(default_factory=TeamLineupImpact)
    away: TeamLineupImpact = field(default_factory=TeamLineupImpact)

    @property
    def is_active(self) -> bool:
        return self.home.is_active or self.away.is_active


@dataclass
class LineupAdjustmentReport:
    """阵容折算前后期望进球对比与审计说明。"""

    raw_lambda_home: float
    raw_lambda_away: float
    adjusted_lambda_home: float
    adjusted_lambda_away: float
    home_multiplier: float
    away_multiplier: float
    summary_notes: list[str] = field(default_factory=list)

    @property
    def is_applied(self) -> bool:
        return abs(self.home_multiplier - 1.0) > 1e-4 or abs(self.away_multiplier - 1.0) > 1e-4


def _team_log_shifts(imp: TeamLineupImpact, team_label: str) -> tuple[float, float, list[str]]:
    """计算单队阵容变化带来的 `(self_attack_log_delta, opp_attack_log_delta, notes)`。"""
    d_self_att = 0.0
    d_opp_att = 0.0
    tags: list[str] = []

    if imp.missing_star_attacker:
        d_self_att -= 0.145  # 约 -13.5% 己方期望进球
        tags.append("头号射手/锋线核心缺阵")
    if imp.missing_key_playmaker:
        d_self_att -= 0.085  # 约 -8.1% 己方进攻组织
        d_opp_att += 0.045   # 约 +4.6% 中场屏障削弱
        tags.append("中场组织核心缺阵")
    if imp.missing_core_defender_or_gk:
        d_opp_att += 0.125   # 约 +13.3% 对手期望进球
        tags.append("主力门将/后防统帅缺阵")

    if imp.rotation_level == "partial":
        d_self_att -= 0.120
        d_opp_att += 0.088
        tags.append("半主力轮换留力")
    elif imp.rotation_level == "heavy_b_team":
        d_self_att -= 0.270
        d_opp_att += 0.180
        tags.append("杯赛二队大幅轮换")

    pct = float(np.clip(imp.custom_strength_pct, 65.0, 108.0))
    if abs(pct - 100.0) >= 0.5:
        ratio = pct / 100.0
        d_self_att += 0.75 * float(np.log(ratio))
        d_opp_att -= 0.45 * float(np.log(ratio))
        tags.append(f"首发战力系数 {pct:.0f}%")

    notes = [f"{team_label}：{' + '.join(tags)}"] if tags else []
    return d_self_att, d_opp_att, notes


def apply_lineup_adjustment(
    lam_home: float,
    lam_away: float,
    impact: MatchLineupAdjustmentInput | None,
    home_name: str = "主队",
    away_name: str = "客队",
) -> LineupAdjustmentReport:
    """将主客队伤停与轮换结构化冲击精确折算为修正后的 `(lambda_home, lambda_away)`。"""
    raw_h = float(max(0.05, lam_home))
    raw_a = float(max(0.05, lam_away))
    if impact is None or not impact.is_active:
        return LineupAdjustmentReport(
            raw_lambda_home=raw_h,
            raw_lambda_away=raw_a,
            adjusted_lambda_home=raw_h,
            adjusted_lambda_away=raw_a,
            home_multiplier=1.0,
            away_multiplier=1.0,
            summary_notes=[],
        )

    h_att_d, a_from_h_def_d, h_notes = _team_log_shifts(impact.home, f"主队『{home_name}』")
    a_att_d, h_from_a_def_d, a_notes = _team_log_shifts(impact.away, f"客队『{away_name}』")

    # 总对数偏移安全截断在 [-0.42, +0.28]（即单方期望进球折算倍率严格受控于 [0.66x, 1.32x]）
    tot_log_h = float(np.clip(h_att_d + h_from_a_def_d, -0.42, 0.28))
    tot_log_a = float(np.clip(a_att_d + a_from_h_def_d, -0.42, 0.28))

    mult_h = float(np.exp(tot_log_h))
    mult_a = float(np.exp(tot_log_a))
    adj_h = float(np.clip(raw_h * mult_h, 0.12, 4.80))
    adj_a = float(np.clip(raw_a * mult_a, 0.12, 4.80))

    summary = h_notes + a_notes
    if summary:
        summary.append(
            f"定量 λ 折算结果：主队 {raw_h:.2f} → {adj_h:.2f} ({(mult_h - 1)*100:+.1f}%) | "
            f"客队 {raw_a:.2f} → {adj_a:.2f} ({(mult_a - 1)*100:+.1f}%)"
        )

    return LineupAdjustmentReport(
        raw_lambda_home=raw_h,
        raw_lambda_away=raw_a,
        adjusted_lambda_home=adj_h,
        adjusted_lambda_away=adj_a,
        home_multiplier=round(mult_h, 4),
        away_multiplier=round(mult_a, 4),
        summary_notes=summary,
    )


_STAR_ATT_RE = re.compile(
    r"(头号射手|最佳射手|锋线核心|主力前锋|主力中锋|进攻核心|头号球星|当家射手)[^。；\n]{0,18}(伤缺|缺阵|停赛|无缘|缺席|伤停|报销)"
    r"|(伤缺|缺阵|停赛|无缘|缺席|伤停)[^。；\n]{0,14}(头号射手|最佳射手|锋线核心|主力前锋|主力中锋)"
)
_PLAYMAKER_RE = re.compile(
    r"(中场核心|组织核心|中场大脑|主力后腰|中场大将)[^。；\n]{0,18}(伤缺|缺阵|停赛|无缘|缺席|伤停)"
    r"|(伤缺|缺阵|停赛|无缘|缺席|伤停)[^。；\n]{0,14}(中场核心|组织核心|中场大脑|主力后腰)"
)
_DEF_GK_RE = re.compile(
    r"(主力门将|一号门将|一门|后防核心|主力中卫|后防大将|后防统帅|两名主力中卫)[^。；\n]{0,18}(伤缺|缺阵|停赛|无缘|缺席|伤停)"
    r"|(伤缺|缺阵|停赛|无缘|缺席|伤停)[^。；\n]{0,14}(主力门将|一号门将|后防核心|主力中卫)"
)
_HEAVY_ROT_RE = re.compile(r"(大幅轮换|大轮换|全替补|二队出战|青年军出战|提前锁定头名.{0,8}轮换|提前出线.{0,8}替补)")
_PARTIAL_ROT_RE = re.compile(r"(部分轮换|适度轮换|留力周末|留力联赛|分心欧冠|一周双赛.{0,8}轮换)")


def _scan_clause_into_impact(clause: str, target: TeamLineupImpact) -> None:
    if _STAR_ATT_RE.search(clause):
        target.missing_star_attacker = True
    if _PLAYMAKER_RE.search(clause):
        target.missing_key_playmaker = True
    if _DEF_GK_RE.search(clause):
        target.missing_core_defender_or_gk = True
    if _HEAVY_ROT_RE.search(clause):
        target.rotation_level = "heavy_b_team"
    elif _PARTIAL_ROT_RE.search(clause) and target.rotation_level == "none":
        target.rotation_level = "partial"


def infer_lineup_from_intel_text(
    intel_text: str,
    home_team: str,
    away_team: str,
) -> MatchLineupAdjustmentInput:
    """从雷速赛前优劣势情报或伤停快讯文本中，保守识别主客队核心伤停与杯赛轮换信号。"""
    res = MatchLineupAdjustmentInput()
    text = (intel_text or "").strip()
    if not text:
        return res

    h_clean = (home_team or "").strip()
    a_clean = (away_team or "").strip()
    clauses = [c.strip() for c in re.split(r"[。！？；\n|]+", text) if c.strip()]

    last_side: Literal["home", "away"] | None = None
    for cl in clauses:
        has_h = ("主队" in cl) or ("主场" in cl and a_clean not in cl) or (bool(h_clean) and h_clean in cl)
        has_a = ("客队" in cl) or (bool(a_clean) and a_clean in cl)

        if has_h and not has_a:
            last_side = "home"
            _scan_clause_into_impact(cl, res.home)
        elif has_a and not has_h:
            last_side = "away"
            _scan_clause_into_impact(cl, res.away)
        elif last_side == "home":
            _scan_clause_into_impact(cl, res.home)
        elif last_side == "away":
            _scan_clause_into_impact(cl, res.away)

    return res
