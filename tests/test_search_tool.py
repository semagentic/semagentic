"""Offline tests for the WebSearch tool backend-resolution behavior."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.tools.search import WebSearchTool  # noqa: E402


def _set_or_clear(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


def test_candidates_auto_with_keys_and_ddg_floor():
    _set_or_clear("TAVILY_API_KEY", "t")
    _set_or_clear("BRAVE_SEARCH_API_KEY", "b")
    _set_or_clear("SERPAPI_API_KEY", "s")

    tool = WebSearchTool()
    chain = [b.name for b in tool._resolve_candidates("auto")]
    assert chain == ["tavily", "brave", "serpapi", "duckduckgo"]


def test_candidates_auto_without_keys_uses_ddg_only():
    _set_or_clear("TAVILY_API_KEY", None)
    _set_or_clear("BRAVE_SEARCH_API_KEY", None)
    _set_or_clear("SERPAPI_API_KEY", None)

    tool = WebSearchTool()
    chain = [b.name for b in tool._resolve_candidates("auto")]
    assert chain == ["duckduckgo"]


def test_candidates_pinned_engine_still_falls_back_to_ddg():
    _set_or_clear("TAVILY_API_KEY", "t")
    _set_or_clear("BRAVE_SEARCH_API_KEY", None)
    _set_or_clear("SERPAPI_API_KEY", None)

    tool = WebSearchTool()
    chain = [b.name for b in tool._resolve_candidates("tavily")]
    assert chain == ["tavily", "duckduckgo"]


def test_candidates_pinned_ddg_has_no_extra_fallback():
    _set_or_clear("TAVILY_API_KEY", "t")
    _set_or_clear("BRAVE_SEARCH_API_KEY", "b")
    _set_or_clear("SERPAPI_API_KEY", "s")

    tool = WebSearchTool()
    chain = [b.name for b in tool._resolve_candidates("ddg")]
    assert chain == ["duckduckgo"]


def test_source_header_includes_backend_name():
    tool = WebSearchTool()

    # Monkeypatch backend resolution and fetch to keep this test offline.
    tool._resolve_candidates = lambda engine: [
        type("B", (), {"name": "duckduckgo", "display_name": "DuckDuckGo", "key": None})()
    ]
    tool._search_backend = lambda backend, query, max_results: "1. Example (https://example.com)\n   Snippet"

    out = tool.call({"query": "example"})
    assert out.startswith("Source: DuckDuckGo (web search)")


def test_parse_ddg_lite_single_quote_markup():
    tool = WebSearchTool()
    sample = """
    <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com&amp;rut=abc" class='result-link'>Example Title</a>
    <td class='result-snippet'>Example <b>snippet</b> text.</td>
    """
    links, snippets = tool._parse_ddg_results(sample, 5)
    assert links == [("Example Title", "https://example.com")]
    assert snippets == ["Example snippet text."]


if __name__ == "__main__":
    test_candidates_auto_with_keys_and_ddg_floor()
    test_candidates_auto_without_keys_uses_ddg_only()
    test_candidates_pinned_engine_still_falls_back_to_ddg()
    test_candidates_pinned_ddg_has_no_extra_fallback()
    test_source_header_includes_backend_name()
    test_parse_ddg_lite_single_quote_markup()
    print("all tests passed")
