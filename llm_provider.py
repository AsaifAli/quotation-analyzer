"""Backward-compatible import path for the canonical QuoteSense LLM adapter.

Runtime application code imports `modules.llm_provider`. Keep this root-level
module as a compatibility facade for older scripts and external callers so
provider behavior (including Gateway BYOK) has one implementation.
"""
from modules.llm_provider import (
    LLMProvider,
    _gemini_compatible_schema,
    extract_json,
)

__all__ = ["LLMProvider", "extract_json", "_gemini_compatible_schema"]
