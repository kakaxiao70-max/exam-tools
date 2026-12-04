"""轻量可插拔外挂情报解析器（External Intelligence Parser）。

严格架构边界：
1. 本模块 **绝不参与任何历史回测**，也 **绝不直接篡改纯本地精算引擎输出的公平概率与比分矩阵**；
2. 无 API Key 时默认使用纯本地正则规则解析器提取伤停/轮换关键词，零报错离线运行；
3. 配置 OpenAI 兼容接口（DeepSeek / Qwen / GPT 等）后，可将粘贴的雷速/外媒/发布会非结构化赛前文本解析为
   结构化风险标签与风控刹车建议（仅在重大伤停/轮换风险时下调凯利敞口系数 `1.0 / 0.5 / 0.0`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
import urllib.request
from typing import Any


@dataclass
class IntelParseResult:
    mode: str  # 'local_rules' | 'llm_api'
    risk_level: str = "LOW"  # 'LOW' | 'MEDIUM' | 'HIGH'
    kelly_brake_factor: float = 1.0
    tags: list[str] = field(default_factory=list)
    summary_cn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "risk_level": self.risk_level,
            "kelly_brake_factor": self.kelly_brake_factor,
            "tags": self.tags,
            "summary_cn": self.summary_cn,
        }


SYSTEM_PROMPT = """你是资深足球精算风控情报解析器。请阅读用户提供的赛前非结构化情报（伤停、发布会轮换、必发异常成交或天气等），
注意：禁止修改量化模型的数学概率，你只负责输出结构化风控 JSON：
{
  "risk_level": "LOW" | "MEDIUM" | "HIGH",
  "kelly_brake_factor": 1.0 | 0.5 | 0.0,
  "tags": ["核心射手缺阵", "欧冠前夕轮换" 等简短标签],
  "summary_cn": "100字以内的客观赛前基本面与风险提示摘要（不编造未提及的球员名单）"
}
只输出合法 JSON。"""


class ExternalIntelParser:
    """支持纯本地规则兜底 + OpenAI 兼容 API 的轻量赛前情报解析器。"""

    HIGH_RISK_PATTERNS = [
        (r"(头号射手|核心|队长|主力门将|多名主力).{0,8}(伤缺|停赛|缺阵|无缘)", "核心主力伤停"),
        (r"(大幅轮换|替补出战|战意存疑|无欲无求|留力欧冠|留力杯赛)", "轮换/战意风险"),
        (r"(欠薪|罢训|内讧|换帅动荡)", "更衣室/俱乐部动荡"),
        (r"(暴雨|积水|大雪|极端天气)", "极端场地天气"),
    ]
    MEDIUM_RISK_PATTERNS = [
        (r"(伤疑|出战成疑|体能受限|一周双赛|周中欧战)", "体能/出战成疑"),
        (r"(德比|保级生死战|争冠关键战)", "高强度战意博弈"),
        (r"(必发大额|异常成交|临场急跌)", "市场资金异动关注"),
    ]

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: int = 20,
    ):
        self.api_key = (
            api_key
            or os.environ.get("FQ_LLM_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("DASHSCOPE_API_KEY")
            or ""
        ).strip()
        self.base_url = (
            base_url or os.environ.get("FQ_LLM_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self.model = (model or os.environ.get("FQ_LLM_MODEL") or "gpt-4o-mini").strip()
        self.timeout_sec = timeout_sec

    def parse(
        self,
        raw_intel_text: str,
        home_team: str = "",
        away_team: str = "",
        recommended_direction: str = "",
    ) -> IntelParseResult:
        text = (raw_intel_text or "").strip()
        if not text:
            return IntelParseResult(
                mode="local_rules",
                risk_level="LOW",
                kelly_brake_factor=1.0,
                tags=[],
                summary_cn="未输入额外非结构化赛前情报，维持纯本地量化精算定价与标准凯利仓位。",
            )

        if self.api_key:
            api_res = self._call_openai_compatible(text, home_team, away_team, recommended_direction)
            if api_res is not None:
                return api_res

        return self._parse_local_rules(text)

    def _parse_local_rules(self, text: str) -> IntelParseResult:
        tags: list[str] = []
        high_hit = False
        med_hit = False

        for pat, label in self.HIGH_RISK_PATTERNS:
            if re.search(pat, text):
                high_hit = True
                if label not in tags:
                    tags.append(label)

        for pat, label in self.MEDIUM_RISK_PATTERNS:
            if re.search(pat, text):
                med_hit = True
                if label not in tags:
                    tags.append(label)

        if high_hit:
            return IntelParseResult(
                mode="local_rules",
                risk_level="HIGH",
                kelly_brake_factor=0.5,
                tags=tags,
                summary_cn=f"本地情报规则检出高风险信号（{', '.join(tags)}），建议将凯利敞口折半或转为观望，防范统计模型未覆盖的突发阵容折损。",
            )
        if med_hit:
            return IntelParseResult(
                mode="local_rules",
                risk_level="MEDIUM",
                kelly_brake_factor=0.8,
                tags=tags,
                summary_cn=f"本地情报规则检出中度关注信号（{', '.join(tags)}），建议结合临场首发名单确认后再执行入场。",
            )
        return IntelParseResult(
            mode="local_rules",
            risk_level="LOW",
            kelly_brake_factor=1.0,
            tags=["常规基本面"],
            summary_cn="已扫描输入文本，未发现核心停赛或极端轮换关键词，可按纯本地精算模型信号执行。",
        )

    def _call_openai_compatible(
        self,
        text: str,
        home_team: str,
        away_team: str,
        recommended_direction: str,
    ) -> IntelParseResult | None:
        user_msg = (
            f"对阵：{home_team} vs {away_team}\n"
            f"本地量化模型当前倾向方向：{recommended_direction or '未指定'}\n"
            f"赛前非结构化情报原文：\n{text[:2000]}"
        )
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            raw_content = body["choices"][0]["message"]["content"].strip()
            s_idx, e_idx = raw_content.find("{"), raw_content.rfind("}")
            parsed = json.loads(raw_content[s_idx : e_idx + 1]) if (s_idx >= 0 and e_idx > s_idx) else {}
            lvl = str(parsed.get("risk_level", "LOW")).upper()
            if lvl not in ("LOW", "MEDIUM", "HIGH"):
                lvl = "LOW"
            brake = float(parsed.get("kelly_brake_factor", 1.0))
            brake = max(0.0, min(1.0, brake))
            return IntelParseResult(
                mode="llm_api",
                risk_level=lvl,
                kelly_brake_factor=brake,
                tags=[str(t) for t in (parsed.get("tags") or [])][:6],
                summary_cn=str(parsed.get("summary_cn") or "")[:300],
            )
        except Exception:
            return None
