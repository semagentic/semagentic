"""Anthropic wire requests and streamed agent/tool follow-ups, without network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.agent import Agent, TextChunk, TurnDone  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402
from semagentic.runtime.providers import MessageStop, ProviderKind, StreamRequest  # noqa: E402
from semagentic.runtime.providers import anthropic as anthropic_mod  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.types import Message  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from support import request_with_model_capabilities  # noqa: E402

MODEL = "claude-opus-5-5"


def test_anthropic_default_is_opus_55():
    assert ProviderKind.ANTHROPIC.default_model() == MODEL


def _stream(monkeypatch, frames, captured=None):
    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        if captured is not None:
            captured.update(url=url, headers=headers, body=body, rid=rid,
                            chunk_timeout=chunk_timeout)
        for frame in frames:
            yield "data: " + json.dumps(frame)

    monkeypatch.setattr(anthropic_mod._requester, "post_stream", fake_post_stream)


def _request(model, **options):
    return request_with_model_capabilities(StreamRequest(model=model, messages=[], **options))


def test_request_has_version_but_no_credential(monkeypatch):
    captured = {}
    _stream(monkeypatch, [{"type": "message_stop"}], captured)
    req = StreamRequest(model=MODEL, messages=[Message.user("hello")],
                        system="test", chunk_timeout=12)
    list(anthropic_mod.AnthropicProvider().stream(req, rid=7))

    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert "x-api-key" not in captured["headers"]
    assert captured["body"]["model"] == MODEL
    assert captured["body"]["system"] == "test"
    assert captured["rid"] == 7
    assert captured["chunk_timeout"] == 12
    assert "thinking" not in captured["body"]
    assert captured["body"]["cache_control"] == {"type": "ephemeral"}


def test_usage_is_cumulative_not_added(monkeypatch):
    _stream(monkeypatch, [
        {"type": "message_start", "message": {"model": MODEL, "usage": {
            "input_tokens": 10, "output_tokens": 1,
            "cache_read_input_tokens": 4, "cache_creation_input_tokens": 2,
        }}},
        {"type": "message_delta", "usage": {"output_tokens": 3}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 7}},
        {"type": "message_stop"},
    ])
    events = list(anthropic_mod.AnthropicProvider().stream(
        StreamRequest(model=MODEL, messages=[]), rid=1))
    stop = next(ev for ev in events if isinstance(ev, MessageStop))
    assert stop.stop_reason == "end_turn"
    assert stop.usage.input_tokens == 10
    assert stop.usage.output_tokens == 7
    assert stop.usage.cache_read_input_tokens == 4
    assert stop.usage.cache_creation_input_tokens == 2


@pytest.mark.parametrize("frames", [
    [],
    [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": "partial"}}],
    [{"type": "message_delta", "delta": {"stop_reason": "end_turn"}}],
])
def test_truncated_stream_fails(monkeypatch, frames):
    _stream(monkeypatch, frames)
    with pytest.raises(ProviderError) as raised:
        list(anthropic_mod.AnthropicProvider().stream(
            StreamRequest(model=MODEL, messages=[]), rid=1))
    assert raised.value.code == "providers.anthropic.anthropic_stream_ended_before"


def test_stream_error_is_not_success(monkeypatch):
    _stream(monkeypatch, [{"type": "error", "error": {
        "type": "overloaded_error", "message": "Overloaded",
    }}])
    with pytest.raises(ProviderError, match="Overloaded"):
        list(anthropic_mod.AnthropicProvider().stream(
            StreamRequest(model=MODEL, messages=[]), rid=1))


@pytest.mark.parametrize("budget", [0, 1024])
def test_opus_55_rejects_unsupported_thinking_settings(monkeypatch, budget):
    _stream(monkeypatch, [{"type": "message_stop"}])
    with pytest.raises(ProviderError) as raised:
        list(anthropic_mod.AnthropicProvider().stream(
            _request(MODEL, thinking_budget=budget), rid=1))
    assert raised.value.code == ("providers.thinking.always_on" if budget == 0 else "providers.thinking.no_numeric_budget")


def test_a_thinking_level_is_refused_by_a_claude_model_that_takes_none(monkeypatch):
    _stream(monkeypatch, [{"type": "message_stop"}])
    with pytest.raises(ProviderError):
        list(anthropic_mod.AnthropicProvider().stream(
            _request("claude-haiku-4-5-20251001", thinking_level="high"), rid=1))


def test_a_claude_thinking_level_is_sent_as_output_effort(monkeypatch):
    captured = {}
    _stream(monkeypatch, [{"type": "message_stop"}], captured)
    list(anthropic_mod.AnthropicProvider().stream(_request(MODEL, thinking_level="xhigh"), rid=1))
    assert captured["body"]["output_config"] == {"effort": "xhigh"}
    assert "thinking" not in captured["body"]


@pytest.mark.parametrize("model", [MODEL, "claude-fable-5-2"])
def test_models_without_sampling_settings_reject_custom_temperature(monkeypatch, model):
    _stream(monkeypatch, [{"type": "message_stop"}])
    with pytest.raises(ProviderError) as raised:
        list(anthropic_mod.AnthropicProvider().stream(
            _request(model, temperature=0.3), rid=1))
    assert raised.value.code == "providers.anthropic.does_not_support_custom"


@pytest.mark.parametrize("model,budget", [
    ("claude-fable-5", 0),
    ("claude-fable-5", 1024),
    ("claude-fable-5-1", 0),
    ("claude-fable-5-1", 1024),
    ("claude-fable-5-2", 0),
    ("claude-fable-5-2", 1024),
    ("claude-sonnet-5", 1024),
    ("claude-sonnet-5-5", 1024),
    ("claude-haiku-5-5", 1024),
])
def test_curated_adaptive_models_reject_incompatible_budgets(monkeypatch, model, budget):
    _stream(monkeypatch, [{"type": "message_stop"}])
    with pytest.raises(ProviderError) as raised:
        list(anthropic_mod.AnthropicProvider().stream(
            _request(model, thinking_budget=budget), rid=1))
    assert raised.value.code == ("providers.thinking.always_on" if budget == 0 else "providers.thinking.no_numeric_budget")


@pytest.mark.parametrize("model", ["claude-sonnet-5", "claude-haiku-5-5"])
def test_adaptive_models_allow_thinking_off(monkeypatch, model):
    captured = {}
    _stream(monkeypatch, [{"type": "message_stop"}], captured)
    list(anthropic_mod.AnthropicProvider().stream(
        _request(model, thinking_budget=0), rid=1))
    assert captured["body"]["thinking"] == {"type": "disabled"}


def test_sonnet_55_uses_between_tools_instead_of_disabled(monkeypatch):
    captured = {}
    _stream(monkeypatch, [{"type": "message_stop"}], captured)
    list(anthropic_mod.AnthropicProvider().stream(
        _request("claude-sonnet-5-5", thinking_budget=0), rid=1))
    assert captured["body"]["thinking"] == {"type": "between_tools"}


def test_model_listing_has_version_but_no_credential(monkeypatch):
    def fake_post_json(url, headers, *, method, rid):
        assert url == "https://api.anthropic.com/v1/models"
        assert method == "GET"
        assert rid == 3
        assert headers["anthropic-version"] == "2023-06-01"
        assert "x-api-key" not in headers
        return {"data": [{"id": MODEL}]}

    monkeypatch.setattr(anthropic_mod._requester, "post_json", fake_post_json)
    assert anthropic_mod.AnthropicProvider().list_models(rid=3) == [MODEL]


def test_legacy_thinking_budget_and_disabled_mode(monkeypatch):
    captured = {}
    _stream(monkeypatch, [{"type": "message_stop"}], captured)
    provider = anthropic_mod.AnthropicProvider()
    req = StreamRequest(model="claude-haiku-4-5-20251001", messages=[],
                        thinking_budget=1024, temperature=0.3)
    list(provider.stream(req, rid=1))
    assert captured["body"]["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert "temperature" not in captured["body"]
    req.thinking_budget = 0
    list(provider.stream(req, rid=2))
    assert captured["body"]["thinking"] == {"type": "disabled"}
    assert captured["body"]["temperature"] == 0.3


@pytest.mark.parametrize("thinking_text", ["Checking the file.", ""])
def test_agent_preserves_signed_thinking_for_tool_followup(monkeypatch, tmp_path, thinking_text):
    monkeypatch.setattr(WorkspacePath, "root", tmp_path)
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    requests = []

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        requests.append(body)
        if len(requests) == 1:
            frames = [
                {"type": "message_start", "message": {"model": MODEL}},
                {"type": "content_block_start", "index": 0,
                 "content_block": {"type": "thinking", "thinking": ""}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "thinking_delta", "thinking": thinking_text}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "signature_delta", "signature": "signed-"}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "signature_delta", "signature": "thinking"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "content_block_start", "index": 1,
                 "content_block": {"type": "tool_use", "id": "read-1", "name": "ReadFiles", "input": {}}},
                {"type": "content_block_delta", "index": 1,
                 "delta": {"type": "input_json_delta", "partial_json": '{"path":"note.txt"}'}},
                {"type": "content_block_stop", "index": 1},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
                {"type": "message_stop"},
            ]
        else:
            frames = [
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hello"}},
                {"type": "content_block_stop"},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                {"type": "message_stop"},
            ]
        for frame in frames:
            yield "data: " + json.dumps(frame)

    monkeypatch.setattr(anthropic_mod._requester, "post_stream", fake_post_stream)
    agent = Agent(provider=anthropic_mod.AnthropicProvider(),
                  registry=ToolRegistry.default(), system="test", model=MODEL,
                  allowed_tools=["ReadFiles"])
    events = list(agent.run(1, "Read note.txt"))

    assert len(requests) == 2
    assistant = requests[1]["messages"][1]
    assert assistant["content"][0] == {
        "type": "thinking", "thinking": thinking_text, "signature": "signed-thinking",
    }
    assert assistant["content"][1]["type"] == "tool_use"
    result = requests[1]["messages"][2]["content"][0]
    assert result["type"] == "tool_result"
    assert result["tool_use_id"] == "read-1"
    assert "hello" in result["content"]
    assert "".join(ev.text for ev in events if isinstance(ev, TextChunk)) == "hello"
    assert next(ev for ev in events if isinstance(ev, TurnDone)).stop_reason == "end_turn"


def test_agent_preserves_interleaved_and_redacted_thinking(monkeypatch):
    frames = []
    blocks = [
        {"type": "thinking", "thinking": "first", "signature": "signature-1"},
        {"type": "text", "text": "before"},
        {"type": "redacted_thinking", "data": "opaque-data"},
        {"type": "thinking", "thinking": "", "signature": "signature-2"},
        {"type": "text", "text": "after"},
    ]
    for index, block in enumerate(blocks):
        frames.append({"type": "content_block_start", "index": index,
                       "content_block": {"type": block["type"],
                                         **({"data": block["data"]}
                                            if block["type"] == "redacted_thinking" else {})}})
        if block["type"] == "thinking":
            if block["thinking"]:
                frames.append({"type": "content_block_delta", "index": index,
                               "delta": {"type": "thinking_delta", "thinking": block["thinking"]}})
            frames.append({"type": "content_block_delta", "index": index,
                           "delta": {"type": "signature_delta", "signature": block["signature"]}})
        elif block["type"] == "text":
            frames.append({"type": "content_block_delta", "index": index,
                           "delta": {"type": "text_delta", "text": block["text"]}})
        frames.append({"type": "content_block_stop", "index": index})
    frames.extend([
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
        {"type": "message_stop"},
    ])
    _stream(monkeypatch, frames)
    provider = anthropic_mod.AnthropicProvider()
    agent = Agent(provider=provider, registry=ToolRegistry(), system="test", model=MODEL)
    list(agent.run(1, "test"))

    assistant = Message.from_wire(agent.history[-1].to_wire())
    assert provider._messages_to_wire([assistant])[0]["content"] == blocks
