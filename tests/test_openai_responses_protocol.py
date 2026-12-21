"""Tests for OpenAI provider Responses-first behavior."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStop,
    ProviderError,
    StreamRequest,
    ToolDef,
    ToolUseDelta,
    ToolUseStart,
    build_provider,
)
import semagentic.runtime.providers.openai as openai_mod  # noqa: E402
from support import request_with_model_capabilities  # noqa: E402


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
    model = "gpt-5.6-luna"
    provider = build_provider(model)
    provider.api_key = "test-key"

    captured = {}

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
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

    events = list(provider.stream(_mk_req(model, with_tools=True), rid=7))
    assert any(isinstance(ev, MessageStop) for ev in events)
    assert captured["url"] == "https://api.openai.com/v1/responses"
    assert captured["rid"] == 7
    assert "input" in captured["body"]
    assert "tools" in captured["body"]
    assert "max_output_tokens" in captured["body"]
    assert "reasoning_effort" not in captured["body"]


def test_cached_tokens_are_reported_apart_from_input(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        yield (
            'data: {"type":"response.completed","response":{"status":"completed",'
            '"usage":{"input_tokens":100,"output_tokens":5,'
            '"input_tokens_details":{"cached_tokens":80}}}}'
        )

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    stop = next(ev for ev in provider.stream(_mk_req("gpt-5.6-luna", with_tools=False), rid=1)
                if isinstance(ev, MessageStop))
    assert stop.usage.input_tokens == 20
    assert stop.usage.cache_read_input_tokens == 80
    assert stop.usage.output_tokens == 5


@pytest.mark.parametrize("base_url, expected_url", [
    (None, "http://localhost:8000/v1/responses"),
    ("  ", "http://localhost:8000/v1/responses"),
    (" http://gpu-box.lan:9000/v1/ ", "http://gpu-box.lan:9000/v1/responses"),
])
def test_vllm_model_uses_local_responses_api(monkeypatch, base_url, expected_url):
    model = "vllm/Qwen3.6-35B"
    provider = build_provider(model, AgentConfig(model=model, base_url=base_url))

    captured = {}

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        captured["url"] = url
        captured["body"] = body
        captured["rid"] = rid
        yield (
            'data: {"type":"response.completed","response":{"status":"completed",'
            '"usage":{"input_tokens":1,"output_tokens":1}}}'
        )
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)

    events = list(provider.stream(_mk_req(model, with_tools=False), rid=11))
    assert any(isinstance(ev, MessageStop) for ev in events)
    assert captured["url"] == expected_url
    assert captured["body"]["model"] == "Qwen3.6-35B"
    assert captured["rid"] == 11
    assert "input" in captured["body"]


def test_responses_stream_function_call_becomes_tool_use(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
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

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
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


def _capture_body(provider, req, monkeypatch) -> dict:
    captured = {}

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        captured["body"] = body
        yield 'data: {"type":"response.completed","response":{"status":"completed"}}'
        yield "data: [DONE]"

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)
    list(provider.stream(req, rid=1))
    return captured["body"]


def test_a_budget_of_none_is_said_rather_than_left_unsaid(monkeypatch):
    """A node asking for no thinking must not get the model's own default.

    Saying nothing leaves the provider to decide, which for a reasoning model
    means it thinks anyway — so zero is sent as an effort of none. That is the
    whole difference between "no budget" and "no thinking", and why one field
    carries both.
    """
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"
    req = _mk_req("gpt-5.6-luna", with_tools=False)
    req.thinking_budget = 0

    assert _capture_body(provider, req, monkeypatch)["reasoning"] == {"effort": "none"}


def test_a_budget_asks_for_reasoning(monkeypatch):
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"
    req = _mk_req("gpt-5.6-luna", with_tools=False)
    req.thinking_budget = 4096

    assert _capture_body(provider, req, monkeypatch)["reasoning"] == {"effort": "low"}


def test_sol_sends_xhigh_and_refuses_off(monkeypatch):
    provider = openai_mod.OpenAIProvider()
    req = request_with_model_capabilities(_mk_req("gpt-6.2-sol", with_tools=False))
    req.thinking_level = "xhigh"
    assert _capture_body(provider, req, monkeypatch)["reasoning"] == {"effort": "xhigh"}

    req.thinking_level = None
    req.thinking_budget = 0
    with pytest.raises(ProviderError) as raised:
        _capture_body(provider, req, monkeypatch)
    assert raised.value.code == "providers.thinking.always_on"


def test_no_budget_leaves_the_choice_to_the_model(monkeypatch):
    """The default, and on its own it asks for nothing in particular."""
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"

    assert "reasoning" not in _capture_body(
        provider, _mk_req("gpt-5.6-luna", with_tools=False), monkeypatch
    )


def test_the_cap_on_a_response_is_the_one_the_node_asked_for(monkeypatch):
    """`AgentConfig.max_tokens` is the user's cap, so it reaches the request."""
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    provider.api_key = "test-key"
    req = _mk_req("gpt-5.6-luna", with_tools=False)
    req.max_tokens = 2048

    assert _capture_body(provider, req, monkeypatch)["max_output_tokens"] == 2048


def _failing_stream(monkeypatch, lines):
    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        yield from lines

    monkeypatch.setattr(openai_mod._requester, "post_stream", fake_post_stream)
    provider = openai_mod.OpenAIProvider(base_url="https://api.openai.com/v1")
    return lambda: list(provider.stream(_mk_req("gpt-5.6-sol", with_tools=True), rid=1))


def _provider_error(run) -> ProviderError:
    try:
        run()
    except ProviderError as error:
        return error
    raise AssertionError("the stream ended as an answer")


def test_a_failed_response_is_a_provider_error_not_an_empty_answer(monkeypatch):
    """Exhausted credits arrive as HTTP 200 with ``error`` then ``response.failed``."""
    run = _failing_stream(monkeypatch, [
        'data: {"type":"response.created","response":{"status":"in_progress"}}',
        'data: {"type":"error","error":{"type":"insufficient_quota","code":"credit_balance_exhausted",'
        '"message":"You have no credits remaining."}}',
        'data: {"type":"response.failed","response":{"status":"failed",'
        '"error":{"code":"credit_balance_exhausted","message":"You have no credits remaining."}}}',
    ])

    error = _provider_error(run)
    assert "You have no credits remaining." in str(error)
    assert "credit_balance_exhausted" in str(error)


def test_response_failed_alone_is_a_provider_error(monkeypatch):
    run = _failing_stream(monkeypatch, [
        'data: {"type":"response.failed","response":{"status":"failed",'
        '"error":{"code":"server_error","message":"The server had an error."}}}',
    ])

    assert "The server had an error." in str(_provider_error(run))


def test_a_stream_that_never_finishes_is_a_provider_error(monkeypatch):
    run = _failing_stream(monkeypatch, [
        'data: {"type":"response.created","response":{"status":"in_progress"}}',
        'data: {"type":"response.output_text.delta","delta":"partial"}',
    ])

    _provider_error(run)
