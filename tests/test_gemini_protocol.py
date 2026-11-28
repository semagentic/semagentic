"""Gemini wire requests and streamed agent/tool follow-ups, without network."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.egress import LIVE_HOSTS  # noqa: E402
from semagentic.runtime.agent import Agent, TextChunk, ThinkingChunk, TurnDone  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    MessageStop,
    ProviderKind,
    StreamRequest,
    TextDelta,
    ToolUseDelta,
    ToolUseStart,
    build_provider,
    kind_from_model,
)
from semagentic.runtime.providers import anthropic as anthropic_mod  # noqa: E402
from semagentic.runtime.providers import gemini as gemini_mod  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.types import (  # noqa: E402
    Image,
    ImageBlock,
    ImageSource,
    Message,
    Role,
    Text,
    TextBlock,
    Thinking,
    ToolDef,
    ToolResult,
    ToolResultContent,
    ToolUse,
)
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402

MODEL = "gemini-3.8-flash"
COMPLETED = {"event_type": "interaction.completed", "interaction": {"status": "completed"}}


def _script(monkeypatch, *replies):
    """Answer each request with the next list of frames, and return the bodies sent."""
    requests = []

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        requests.append({"url": url, "headers": headers, "body": body})
        for frame in replies[len(requests) - 1]:
            yield "event: " + str(frame.get("event_type"))
            yield "data: " + json.dumps(frame)
        yield "event: done"
        yield "data: [DONE]"

    monkeypatch.setattr(gemini_mod._requester, "post_stream", fake_post_stream)
    return requests


def _stream(req=None):
    from support import request_with_model_capabilities

    request = req or StreamRequest(model=MODEL, messages=[Message.user("hi")])
    return list(gemini_mod.GeminiProvider().stream(request_with_model_capabilities(request), rid=1))


def test_a_gemini_id_routes_here_and_a_local_one_does_not():
    assert kind_from_model(MODEL) is ProviderKind.GOOGLE
    assert kind_from_model(ProviderKind.GOOGLE.default_model()) is ProviderKind.GOOGLE
    assert kind_from_model("ollama/gemini-local") is ProviderKind.OLLAMA
    assert kind_from_model("gemma3") is ProviderKind.OLLAMA


def test_the_host_the_proxy_allows_is_the_one_the_key_goes_to():
    provider = build_provider(MODEL)
    assert isinstance(provider, gemini_mod.GeminiProvider)
    assert urlparse(provider.base_url).hostname == LIVE_HOSTS["gemini"]


def test_a_request_is_not_stored_and_carries_no_credential(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model=MODEL, messages=[Message.user("hi")], system="be brief",
                          max_tokens=100, temperature=0.3))

    sent = requests[0]
    assert sent["url"] == "https://generativelanguage.googleapis.com/v1/interactions"
    assert sent["headers"] == {"Accept": "text/event-stream"}
    assert sent["body"]["store"] is False
    assert sent["body"]["stream"] is True
    assert sent["body"]["model"] == MODEL
    assert sent["body"]["system_instruction"] == "be brief"
    assert sent["body"]["generation_config"]["max_output_tokens"] == 100
    assert sent["body"]["input"] == [{"type": "user_input", "content": [{"type": "text", "text": "hi"}]}]
    assert "temperature" not in json.dumps(sent["body"])


def test_tools_are_declared_in_the_schema_subset_the_api_takes(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    tools = [
        ToolDef("Search", "search", {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "additionalProperties": False,
            "properties": {"query": {"type": ["string", "null"], "title": "Query"}},
            "required": ["query"],
        }),
        ToolDef("Now", "the time", {"type": "object", "properties": {}}),
    ]
    _stream(StreamRequest(model=MODEL, messages=[Message.user("hi")], tools=tools))

    assert requests[0]["body"]["tools"] == [
        {"type": "function", "name": "Search", "description": "search", "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "nullable": True}},
            "required": ["query"],
        }},
        {"type": "function", "name": "Now", "description": "the time"},
    ]


def test_usage_keeps_cached_tokens_apart_and_counts_thoughts_as_output(monkeypatch):
    _script(monkeypatch, [{"event_type": "interaction.completed", "interaction": {"status": "completed", "usage": {
        "total_input_tokens": 100, "total_cached_tokens": 40,
        "total_output_tokens": 10, "total_thought_tokens": 5,
    }}}])
    usage = next(ev for ev in _stream() if isinstance(ev, MessageStop)).usage

    assert (usage.input_tokens, usage.cache_read_input_tokens) == (60, 40)
    assert (usage.output_tokens, usage.reasoning_output_tokens) == (15, 5)


@pytest.mark.parametrize("status,called,expected", [
    ("completed", False, "end_turn"),
    ("requires_action", True, "tool_use"),
    ("incomplete", False, "max_tokens"),
    ("requires_continuation", False, "max_tokens"),
])
def test_how_an_interaction_ended_is_the_stop_reason(monkeypatch, status, called, expected):
    frames = [{"event_type": "step.start", "index": 0,
               "step": {"type": "function_call", "id": "c", "name": "ReadFiles", "arguments": {}}},
              {"event_type": "step.stop", "index": 0}] if called else []
    _script(monkeypatch, [*frames, {"event_type": "interaction.completed", "interaction": {"status": status}}])

    assert next(ev for ev in _stream() if isinstance(ev, MessageStop)).stop_reason == expected


@pytest.mark.parametrize("frames", [
    [],
    [{"event_type": "step.start", "index": 0, "step": {"type": "model_output"}}],
    [{"event_type": "error", "error": {"message": "Deadline expired", "code": "gateway_timeout"}}],
    [{"event_type": "interaction.completed", "interaction": {"status": "failed"}}],
    [{"event_type": "interaction.completed", "interaction": {"status": "cancelled"}}],
])
def test_a_stream_that_does_not_finish_is_not_a_reply(monkeypatch, frames):
    _script(monkeypatch, frames)
    with pytest.raises(ProviderError):
        _stream()


def test_text_a_step_starts_with_is_not_lost(monkeypatch):
    _script(monkeypatch, [
        {"event_type": "step.start", "index": 0,
         "step": {"type": "model_output", "content": [{"type": "text", "text": "Based on "}]}},
        {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": "the clues"}},
        {"event_type": "step.stop", "index": 0},
        COMPLETED,
    ])
    assert [ev.text for ev in _stream() if isinstance(ev, TextDelta)] == ["Based on ", "the clues"]


@pytest.mark.parametrize("start,deltas", [
    ({}, [{"type": "arguments_delta", "arguments": '{"path":'}, {"type": "arguments_delta", "arguments": '"a"}'}]),
    ({}, [{"type": "arguments", "partial_arguments": '{"path":"a"}'}]),
    ({"path": "a"}, []),
    ({"path": "partial"}, [{"type": "arguments_delta", "arguments": '{"path":"a"}'}]),
])
def test_tool_arguments_arrive_once_however_they_are_sent(monkeypatch, start, deltas):
    _script(monkeypatch, [
        {"event_type": "step.start", "index": 0,
         "step": {"type": "function_call", "id": "call-1", "name": "ReadFiles", "arguments": start}},
        *[{"event_type": "step.delta", "index": 0, "delta": delta} for delta in deltas],
        {"event_type": "step.stop", "index": 0},
        {"event_type": "interaction.completed", "interaction": {"status": "requires_action"}},
    ])
    events = _stream()

    tool = next(ev for ev in events if isinstance(ev, ToolUseStart))
    assert (tool.id, tool.name) == ("call-1", "ReadFiles")
    assert json.loads("".join(ev.partial_json for ev in events if isinstance(ev, ToolUseDelta))) == {"path": "a"}


@pytest.mark.parametrize("model", [
    "gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-argon", "gemini-3.8-flash", "gemini-3.5-flash-lite",
])
@pytest.mark.parametrize("budget", [0, 2048])
def test_curated_models_reject_settings_they_cannot_honour(monkeypatch, model, budget):
    requests = _script(monkeypatch, [COMPLETED])
    with pytest.raises(ProviderError):
        _stream(StreamRequest(model=model, messages=[Message.user("hi")], thinking_budget=budget))
    assert requests == []


def test_a_level_the_model_lists_is_sent_as_chosen(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model="gemini-4-hydrogen", messages=[Message.user("hi")], thinking_level="xhigh"))

    assert requests[0]["body"]["generation_config"]["thinking_level"] == "xhigh"


@pytest.mark.parametrize("model,level,budget", [
    ("gemini-4-argon", "xhigh", None),
    ("gemini-4-hydrogen", "minimal", None),
    ("gemini-4-hydrogen", "high", 2048),
])
def test_a_level_the_model_lacks_or_a_level_with_a_budget_is_refused(monkeypatch, model, level, budget):
    requests = _script(monkeypatch, [COMPLETED])
    with pytest.raises(ProviderError):
        _stream(StreamRequest(model=model, messages=[Message.user("hi")], thinking_level=level, thinking_budget=budget))
    assert requests == []


def test_a_level_on_an_id_typed_by_hand_is_left_to_the_api(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model="gemini-next", messages=[Message.user("hi")], thinking_level="xhigh"))

    assert requests[0]["body"]["generation_config"]["thinking_level"] == "xhigh"


@pytest.mark.parametrize("budget,level", [(None, None), (0, "minimal"), (2048, "low")])
def test_an_id_typed_by_hand_maps_its_budget_to_a_level(monkeypatch, budget, level):
    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model="gemini-next", messages=[Message.user("hi")], thinking_budget=budget))

    assert requests[0]["body"]["generation_config"].get("thinking_level") == level


@pytest.mark.parametrize("summary", ["Checking the file.", ""])
def test_agent_replays_each_step_for_a_tool_followup(monkeypatch, tmp_path, summary):
    monkeypatch.setattr(WorkspacePath, "root", tmp_path)
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    thought = [{"event_type": "step.delta", "index": 0,
                "delta": {"type": "thought_summary", "content": {"type": "text", "text": summary}}}] if summary else []
    requests = _script(
        monkeypatch,
        [
            {"event_type": "interaction.created", "interaction": {"id": "v1_a", "status": "in_progress"}},
            {"event_type": "step.start", "index": 0, "step": {"type": "thought"}},
            *thought,
            {"event_type": "step.delta", "index": 0, "delta": {"type": "thought_signature", "signature": "EvEF"}},
            {"event_type": "step.stop", "index": 0},
            {"event_type": "step.start", "index": 1,
             "step": {"type": "function_call", "id": "read-1", "name": "ReadFiles", "arguments": {}}},
            {"event_type": "step.delta", "index": 1,
             "delta": {"type": "arguments_delta", "arguments": '{"path":"note.txt"}'}},
            {"event_type": "step.stop", "index": 1},
            {"event_type": "interaction.completed", "interaction": {"status": "requires_action"}},
        ],
        [
            {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
            {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": "hello"}},
            {"event_type": "step.stop", "index": 0},
            COMPLETED,
        ],
    )
    agent = Agent(provider=gemini_mod.GeminiProvider(), registry=ToolRegistry.default(), system="test",
                  model=MODEL, permissions="auto", allowed_tools=["ReadFiles"])
    events = list(agent.run(1, "Read note.txt"))

    assert len(requests) == 2
    assert all(request["body"]["store"] is False for request in requests)
    user, replayed_thought, call, result = requests[1]["body"]["input"]
    assert user["type"] == "user_input"
    expected_thought = {"type": "thought", "signature": "EvEF"}
    if summary:
        expected_thought["summary"] = [{"type": "text", "text": summary}]
    assert replayed_thought == expected_thought
    assert call == {"type": "function_call", "id": "read-1", "name": "ReadFiles", "arguments": {"path": "note.txt"}}
    assert (result["type"], result["name"], result["call_id"]) == ("function_result", "ReadFiles", "read-1")
    assert "hello" in result["result"][0]["text"]
    assert "".join(ev.text for ev in events if isinstance(ev, ThinkingChunk)) == summary
    assert "".join(ev.text for ev in events if isinstance(ev, TextChunk)) == "hello"
    assert next(ev for ev in events if isinstance(ev, TurnDone)).stop_reason == "end_turn"


def test_a_failed_tool_and_images_reach_the_model(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    picture = ImageSource(media_type="image/png", data="QUJD")
    history = [
        Message(role=Role.USER, content=[Text(text="look"), Image(source=picture)]),
        Message(role=Role.ASSISTANT, content=[
            Text(text="reading"),
            ToolUse(id="a", name="ReadFiles", input={}),
            ToolUse(id="b", name="Bash", input={}),
        ]),
        Message(role=Role.USER, content=[
            ToolResult(tool_use_id="a", content=ToolResultContent.blocks(
                [TextBlock(text="a.png"), ImageBlock(source=picture)])),
            ToolResult(tool_use_id="b", content=ToolResultContent.text("denied"), is_error=True),
        ]),
    ]
    _stream(StreamRequest(model=MODEL, messages=history))

    image = {"type": "image", "data": "QUJD", "mime_type": "image/png"}
    assert requests[0]["body"]["input"] == [
        {"type": "user_input", "content": [{"type": "text", "text": "look"}, image]},
        {"type": "model_output", "content": [{"type": "text", "text": "reading"}]},
        {"type": "function_call", "id": "a", "name": "ReadFiles", "arguments": {}},
        {"type": "function_call", "id": "b", "name": "Bash", "arguments": {}},
        {"type": "function_result", "name": "ReadFiles", "call_id": "a",
         "result": [{"type": "text", "text": "a.png"}, image]},
        {"type": "function_result", "name": "Bash", "call_id": "b",
         "result": [{"type": "text", "text": "denied"}], "is_error": True},
    ]


def _history_with(thinking):
    return [
        Message.user("hi"),
        Message(role=Role.ASSISTANT, content=[thinking, Text(text="hello")]),
        Message.user("again"),
    ]


def test_a_signature_from_another_provider_is_not_replayed_here(monkeypatch):
    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model=MODEL, messages=_history_with(Thinking(content="why", signature="from-claude"))))

    assert [step["type"] for step in requests[0]["body"]["input"]] == ["user_input", "model_output", "user_input"]


def test_a_gemini_signature_is_not_replayed_to_anthropic_after_a_saved_conversation(monkeypatch):
    frames = [
        {"event_type": "step.start", "index": 0, "step": {"type": "thought"}},
        {"event_type": "step.delta", "index": 0, "delta": {"type": "thought_signature", "signature": "EvEF"}},
        {"event_type": "step.stop", "index": 0},
        {"event_type": "step.start", "index": 1, "step": {"type": "model_output"}},
        {"event_type": "step.delta", "index": 1, "delta": {"type": "text", "text": "hello"}},
        {"event_type": "step.stop", "index": 1},
        COMPLETED,
    ]
    _script(monkeypatch, frames)
    agent = Agent(provider=gemini_mod.GeminiProvider(), registry=ToolRegistry.default(), system="test",
                  model=MODEL, permissions="auto")
    list(agent.run(1, "hi"))

    # The way a conversation is saved and read back between sessions.
    saved = [Message.from_wire(json.loads(json.dumps(message.to_wire()))) for message in agent.history]

    assert saved[1].content[0] == Thinking(content="", signature="EvEF", provider="google")
    wire = anthropic_mod.AnthropicProvider()._messages_to_wire(saved)
    assert wire[1]["content"] == [{"type": "text", "text": "hello"}]

    requests = _script(monkeypatch, [COMPLETED])
    _stream(StreamRequest(model=MODEL, messages=saved))
    assert requests[0]["body"]["input"][1] == {"type": "thought", "signature": "EvEF"}


def test_model_listing_carries_no_credential_and_gives_bare_ids(monkeypatch):
    captured = {}

    def fake_post_json(url, headers, body=None, *, method="POST", timeout=60.0, rid):
        captured.update(url=url, headers=headers, method=method)
        return {"models": [{"name": "models/gemini-4-argon"}, {"name": "models/gemini-3.8-flash"}]}

    monkeypatch.setattr(gemini_mod._requester, "post_json", fake_post_json)

    assert gemini_mod.GeminiProvider().list_models(rid=1) == ["gemini-3.8-flash", "gemini-4-argon"]
    assert captured["method"] == "GET"
    assert captured["url"] == "https://generativelanguage.googleapis.com/v1/models?pageSize=1000"
    assert "x-goog-api-key" not in captured["headers"]
