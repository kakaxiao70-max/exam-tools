"""可选外挂情报层（严格与纯本地定价及回测核心解耦）。"""

from .llm_parser import ExternalIntelParser, IntelParseResult

__all__ = ["ExternalIntelParser", "IntelParseResult"]
