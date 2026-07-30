"""Focused tests for OpenAI provider tool-call recovery from plain JSON text."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.providers.tool_recovery import recover_tool_from_text  # noqa: E402
from semagentic.runtime.types import ToolDef  # noqa: E402


def _tools():
    return [
        ToolDef(
            name="WebSearch",
            description="search",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer"},
                    "engine": {"type": "string"},
                },
                "required": ["query"],
            },
        ),
        ToolDef(
            name="WebFetch",
            description="fetch",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "max_chars": {"type": "integer"},
                },
                "required": ["url"],
            },
        ),
    ]


def test_recover_named_tool_json():
    text = '{"name":"WebSearch","arguments":{"query":"Super Bowl 60 winner"}}'
    got = recover_tool_from_text(text, _tools())
    assert got == ("WebSearch", {"query": "Super Bowl 60 winner"})


def test_recover_unnamed_query_json_infers_websearch():
    text = '{"query":"Super Bowl 60 winner"}'
    got = recover_tool_from_text(text, _tools())
    assert got == ("WebSearch", {"query": "Super Bowl 60 winner"})


if __name__ == "__main__":
    test_recover_named_tool_json()
    test_recover_unnamed_query_json_infers_websearch()
    print("all tests passed")
