from llm_provider import LLMProvider as LegacyLLMProvider
from llm_provider import extract_json as legacy_extract_json
from modules.llm_provider import LLMProvider, extract_json


def test_root_provider_import_reexports_the_canonical_gateway_aware_adapter():
    assert LegacyLLMProvider is LLMProvider


def test_root_json_parser_reexports_the_canonical_parser():
    assert legacy_extract_json is extract_json
    assert legacy_extract_json('{"supplier":"Example"}') == {"supplier": "Example"}
