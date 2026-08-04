"""Tests for OpenAI provider Responses-first behavior."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStop,
    ProviderError,
    StreamRequest,
    ToolDef,
    ToolUseDelta,
    ToolUseStart,
)
import semagentic.runtime.providers.openai as openai_mod  # noqa: E402


def _mk_req(model: str, with_tools: bool) -> StreamRequest:
    tools = []
    if with_tools:
        tools = [
            ToolDef(
                name="WebSearch",
                description="search the web",
                input_schema={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            )
        ]
    return StreamRequest(model=model, messages=[], tools=tools, system="test")


def test_provider_headers_do_not_resolve_secrets_directly():
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    headers = provider._headers()
    assert headers["Accept"] == "text/event-stream"
    assert "Authorization" not in headers


def test_openai_defaults_to_responses_api(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"

    captured = {}

    def fake_post_stream(url, headers, body, *, rid):
        captured["url"] = url
        captured["body"] = body
        captured["rid"] = rid
        yield (
            'data: {"type":"response.completed","response":{"status":"completed",'
            '"usage":{"input_tokens":3,"output_tokens":5,'
            '"output_tokens_details":{"reasoning_tokens":2}}}}'
        )
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    events = list(provider.stream(_mk_req("gpt-5.6-luna", with_tools=True), rid=7))
    assert any(isinstance(ev, MessageStop) for ev in events)
    assert captured["url"].endswith("/responses")
    assert captured["rid"] == 7
    assert "input" in captured["body"]
    assert "tools" in captured["body"]
    assert "max_output_tokens" in captured["body"]
    assert "reasoning_effort" not in captured["body"]


def test_vllm_model_defaults_to_responses_api(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="http://localhost:8000/v1")
    provider.api_key = "test-key"

    captured = {}

    def fake_post_stream(url, headers, body, *, rid):
        captured["url"] = url
        captured["body"] = body
        captured["rid"] = rid
        yield (
            'data: {"type":"response.completed","response":{"status":"completed",'
            '"usage":{"input_tokens":1,"output_tokens":1}}}'
        )
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    events = list(provider.stream(_mk_req("vllm/Qwen3.6-35B", with_tools=False), rid=11))
    assert any(isinstance(ev, MessageStop) for ev in events)
    assert captured["url"].endswith("/responses")
    assert captured["rid"] == 11
    assert "input" in captured["body"]


def test_responses_stream_function_call_becomes_tool_use(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"

    def fake_post_stream(url, headers, body, *, rid):
        yield (
            'data: {"type":"response.output_item.added","item":{'
            '"type":"function_call","id":"fc_1","call_id":"call_1",'
            '"name":"WebSearch","arguments":""}}'
        )
        yield (
            'data: {"type":"response.function_call_arguments.delta",'
            '"item_id":"fc_1","delta":"{\\"query\\":\\"news\\"}"}'
        )
        yield (
            'data: {"type":"response.function_call_arguments.done",'
            '"item_id":"fc_1","arguments":"{\\"query\\":\\"news\\"}"}'
        )
        yield (
            'data: {"type":"response.completed","response":{"status":"completed",'
            '"usage":{"input_tokens":2,"output_tokens":2}}}'
        )
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    events = list(provider.stream(_mk_req("gpt-5.6-luna", with_tools=True), rid=3))

    assert any(isinstance(ev, ToolUseStart) and ev.id == "call_1" and ev.name == "WebSearch" for ev in events)
    assert any(isinstance(ev, ToolUseDelta) and "news" in ev.partial_json for ev in events)
    assert any(isinstance(ev, ContentBlockStop) for ev in events)
    assert any(isinstance(ev, MessageStop) and ev.stop_reason == "tool_use" for ev in events)


def test_responses_stream_dedupes_same_call_id_across_done_and_completed(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"

    def fake_post_stream(url, headers, body, *, rid):
        yield (
            'data: {"type":"response.output_item.added","item":{'
            '"type":"function_call","id":"fc_1","call_id":"call_1",'
            '"name":"Bash","arguments":""}}'
        )
        yield (
            'data: {"type":"response.function_call_arguments.done",'
            '"item_id":"fc_1","arguments":"{\\"command\\":\\"pwd\\"}"}'
        )
        yield (
            'data: {"type":"response.output_item.done","item":{'
            '"type":"function_call","id":"fc_1","call_id":"call_1",'
            '"name":"Bash","arguments":"{\\"command\\":\\"pwd\\"}"}}'
        )
        yield (
            'data: {"type":"response.completed","response":{'
            '"status":"completed",'
            '"output":[{"type":"function_call","id":"chatcmpl-tool-abc",'
            '"call_id":"chatcmpl-tool-abc","name":"Bash","arguments":"{\\"command\\":\\"pwd\\"}"}],'
            '"usage":{"input_tokens":2,"output_tokens":2}}}'
        )
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    events = list(provider.stream(_mk_req("gpt-5.6-luna", with_tools=True), rid=5))

    starts = [ev for ev in events if isinstance(ev, ToolUseStart)]
    deltas = [ev for ev in events if isinstance(ev, ToolUseDelta)]
    stops = [ev for ev in events if isinstance(ev, ContentBlockStop)]

    assert len(starts) == 1
    assert starts[0].id == "call_1"
    assert starts[0].name == "Bash"
    assert len(deltas) == 1
    assert "pwd" in deltas[0].partial_json
    assert len(stops) == 1
    assert any(isinstance(ev, MessageStop) and ev.stop_reason == "tool_use" for ev in events)


if __name__ == "__main__":
    print("Run with pytest")
