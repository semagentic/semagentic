"""Fireworks routing, requests, key handling and tool follow-ups, without network."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.egress import KNOWN_EGRESS_HOSTS  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.runtime.agent import Agent, TextChunk, ThinkingChunk, TurnDone  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    MessageStop,
    ProviderKind,
    StreamRequest,
    TextDelta,
    ThinkingDelta,
    ToolDef,
    ToolUseDelta,
    ToolUseStart,
    build_provider,
    kind_from_model,
)
from semagentic.runtime.providers import fireworks as fireworks_mod  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.types import (  # noqa: E402
    Message,
    Role,
    Text,
    Thinking,
    ToolResult,
    ToolResultContent,
    ToolUse,
)
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402

MODEL = "accounts/fireworks/models/kimi-k3"
FINISHED = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


def _delta(**delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}


def _script(monkeypatch, *replies):
    """Answer each request with the next list of frames, and return what was sent."""
    requests = []

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        requests.append({"url": url, "headers": headers, "body": body})
        for frame in replies[len(requests) - 1]:
            yield "data: " + json.dumps(frame)
        yield "data: [DONE]"

    monkeypatch.setattr(fireworks_mod._requester, "post_stream", fake_post_stream)
    return requests


@pytest.mark.parametrize("model", [
    MODEL,
    "accounts/fireworks/routers/kimi-k3-fast",
    "accounts/my-team/deployments/abc123",
])
def test_a_fireworks_resource_name_routes_here(model):
    assert kind_from_model(model) is ProviderKind.FIREWORKS
    assert isinstance(build_provider(model), fireworks_mod.FireworksProvider)


def test_the_default_model_routes_here():
    assert kind_from_model(ProviderKind.FIREWORKS.default_model()) is ProviderKind.FIREWORKS


@pytest.mark.parametrize("model", ["ollama/accounts/x", "vllm/accounts/x", "gpt-5.6-luna", "qwen3.5"])
def test_other_ids_do_not_route_here(model):
    assert kind_from_model(model) is not ProviderKind.FIREWORKS


def test_a_local_address_left_in_the_box_does_not_move_the_request():
    """An id typed under "Local model…" starts with a local address filled in."""
    provider = build_provider(MODEL, SimpleNamespace(base_url="http://localhost:8000/v1"))

    assert provider.base_url == "https://api.fireworks.ai/inference/v1"


def test_a_request_goes_to_chat_completions_and_carries_no_credential(monkeypatch):
    requests = _script(monkeypatch, [FINISHED])
    tool = ToolDef("ReadFiles", "read", {"type": "object", "properties": {}})
    req = StreamRequest(model=MODEL, messages=[Message.user("hi")], system="be brief", tools=[tool], max_tokens=50)
    list(build_provider(MODEL).stream(req, rid=1))

    sent = requests[0]
    assert sent["url"] == "https://api.fireworks.ai/inference/v1/chat/completions"
    assert sent["headers"] == {"Accept": "text/event-stream"}
    assert sent["body"]["model"] == MODEL
    assert sent["body"]["max_tokens"] == 50
    assert sent["body"]["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert sent["body"]["tools"] == [{
        "type": "function",
        "function": {"name": "ReadFiles", "description": "read", "parameters": {"type": "object", "properties": {}}},
    }]


@pytest.mark.parametrize("budget, effort", [(None, None), (0, "none"), (2048, "low")])
def test_a_thinking_budget_becomes_an_effort(monkeypatch, budget, effort):
    requests = _script(monkeypatch, [FINISHED])
    list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[], thinking_budget=budget), rid=1))

    assert requests[0]["body"].get("reasoning_effort") == effort


def test_a_thinking_level_is_sent_as_reasoning_effort(monkeypatch):
    from support import request_with_model_capabilities

    requests = _script(monkeypatch, [FINISHED])
    req = request_with_model_capabilities(StreamRequest(model=MODEL, messages=[], thinking_level="max"))
    list(build_provider(MODEL).stream(req, rid=1))
    assert requests[0]["body"]["reasoning_effort"] == "max"


def _sent_for(monkeypatch, messages):
    requests = _script(monkeypatch, [FINISHED])
    list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=messages), rid=1))
    return requests[0]["body"]["messages"]


def test_earlier_reasoning_goes_back_on_its_own_message(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message.user("one"),
        Message(role=Role.ASSISTANT, content=[Thinking(content="first thought"), Text(text="answer")]),
        Message.user("two"),
    ])

    assert sent[1] == {"role": "assistant", "content": "answer", "reasoning_content": "first thought"}


def test_a_tool_call_goes_back_with_its_reasoning_and_no_text(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[
            Thinking(content="look it up"),
            ToolUse(id="call_1", name="ReadFiles", input={"path": "a"}),
        ]),
    ])

    assert sent == [{
        "role": "assistant",
        "content": None,
        "reasoning_content": "look it up",
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "ReadFiles", "arguments": '{"path": "a"}'},
        }],
    }]


def test_another_providers_signed_reasoning_is_left_out(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[
            Thinking(content="from claude", signature="abc"),
            Thinking(content="from gemini", signature="def", provider="google"),
            Text(text="answer"),
        ]),
    ])

    assert sent == [{"role": "assistant", "content": "answer"}]


def test_tool_results_go_out_before_text_in_the_same_message(monkeypatch):
    sent = _sent_for(monkeypatch, [Message(role=Role.USER, content=[
        Text(text="carry on"),
        ToolResult(tool_use_id="call_1", content=ToolResultContent.text("file contents")),
    ])])

    assert sent == [
        {"role": "tool", "tool_call_id": "call_1", "content": "file contents"},
        {"role": "user", "content": "carry on"},
    ]


def test_text_and_reasoning_stream_as_they_arrive_with_usage(monkeypatch):
    _script(monkeypatch, [
        _delta(role="assistant", reasoning_content="hm"),
        _delta(content="hel"),
        _delta(content="lo"),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": None},
        {"choices": [], "usage": {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 60},
            "completion_tokens_details": {"reasoning_tokens": 5},
        }},
    ])
    events = list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))

    assert [ev.text for ev in events if isinstance(ev, ThinkingDelta)] == ["hm"]
    assert [ev.text for ev in events if isinstance(ev, TextDelta)] == ["hel", "lo"]
    stop = events[-1]
    assert isinstance(stop, MessageStop)
    assert stop.stop_reason == "end_turn"
    assert stop.usage.input_tokens == 40
    assert stop.usage.cache_read_input_tokens == 60
    assert stop.usage.output_tokens == 20
    assert stop.usage.reasoning_output_tokens == 5


def test_usage_on_the_finishing_chunk_is_read_too(monkeypatch):
    _script(monkeypatch, [{
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }])
    stop = list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))[-1]

    assert (stop.usage.input_tokens, stop.usage.output_tokens) == (7, 3)


def _call_piece(index, **fields):
    function = {k: fields.pop(k) for k in ("name", "arguments") if k in fields}
    return {"index": index, **fields, "function": function}


def test_parallel_calls_in_pieces_come_out_whole_and_in_order(monkeypatch):
    _script(monkeypatch, [
        _delta(tool_calls=[_call_piece(0, id="call_a", name="ReadFiles", arguments=""),
                           _call_piece(1, id="call_b", name="Emit", arguments='{"x"')]),
        _delta(tool_calls=[_call_piece(0, arguments='{"path":"a"}')]),
        _delta(tool_calls=[_call_piece(1, arguments=":1}")]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ])
    events = list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))

    assert [(ev.id, ev.name) for ev in events if isinstance(ev, ToolUseStart)] == [
        ("call_a", "ReadFiles"), ("call_b", "Emit"),
    ]
    assert [ev.partial_json for ev in events if isinstance(ev, ToolUseDelta)] == ['{"path":"a"}', '{"x":1}']
    assert events[-1].stop_reason == "tool_use"


def test_a_call_cut_off_at_the_limit_is_not_run(monkeypatch):
    _script(monkeypatch, [
        _delta(tool_calls=[_call_piece(0, id="call_a", name="ReadFiles", arguments='{"pa')]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
    ])
    events = list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))

    assert not [ev for ev in events if isinstance(ev, ToolUseStart)]
    assert events[-1].stop_reason == "max_tokens"


@pytest.mark.parametrize("required, sent", [(True, "required"), (False, None)])
def test_a_tool_is_required_only_when_the_request_says_so(monkeypatch, required, sent):
    requests = _script(monkeypatch, [FINISHED])
    tool = ToolDef("Emit", "send", {"type": "object", "properties": {}})
    req = StreamRequest(model=MODEL, messages=[], tools=[tool], tool_required=required)
    list(build_provider(MODEL).stream(req, rid=1))

    assert requests[0]["body"].get("tool_choice") == sent


def test_tool_choice_is_not_sent_without_tools(monkeypatch):
    requests = _script(monkeypatch, [FINISHED])
    list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[], tool_required=True), rid=1))

    assert "tool_choice" not in requests[0]["body"]


def test_an_error_in_the_stream_is_raised_with_its_code(monkeypatch):
    _script(monkeypatch, [_delta(content="par"), {"error": {"message": "overloaded", "code": "busy"}}])

    with pytest.raises(ProviderError) as raised:
        list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))
    assert raised.value.code == "providers.fireworks.stream_error"
    assert "overloaded" in str(raised.value)


def test_a_stream_that_ends_without_finishing_is_an_error(monkeypatch):
    _script(monkeypatch, [_delta(content="par")])

    with pytest.raises(ProviderError) as raised:
        list(build_provider(MODEL).stream(StreamRequest(model=MODEL, messages=[]), rid=1))
    assert raised.value.code == "providers.fireworks.stream_ended_early"


def test_each_key_goes_to_its_own_host_and_no_other(monkeypatch):
    monkeypatch.setattr(worker_mod, "get_secret", lambda name: f"secret-of-{name}")
    gateway_request = worker_mod._build_gateway_request()

    def sent_to(url):
        return gateway_request.prepare(url).headers

    assert sent_to("https://api.fireworks.ai/inference/v1/responses") == {
        "Authorization": "Bearer secret-of-fireworks_api_key",
    }
    assert sent_to("https://api.openai.com/v1/responses") == {
        "Authorization": "Bearer secret-of-openai_api_key",
    }
    assert sent_to("http://localhost:8000/v1/responses") == {}


def test_the_host_is_allowed_for_a_task_on_it_and_not_for_every_install():
    host = urlparse(build_provider(MODEL).base_url).hostname

    assert host == "api.fireworks.ai"
    assert host not in KNOWN_EGRESS_HOSTS


def test_agent_sends_its_reasoning_back_on_a_tool_followup(monkeypatch, tmp_path):
    monkeypatch.setattr(WorkspacePath, "root", tmp_path)
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    requests = _script(
        monkeypatch,
        [
            _delta(reasoning_content="read the note"),
            _delta(tool_calls=[_call_piece(0, id="call_1", name="ReadFiles", arguments='{"path":"note.txt"}')]),
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
             "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}},
        ],
        [
            _delta(content="hello"),
            FINISHED,
        ],
    )
    agent = Agent(provider=build_provider(MODEL), registry=ToolRegistry.default(), system="test",
                  model=MODEL, permissions="auto", allowed_tools=["ReadFiles"])
    events = list(agent.run(1, "Read note.txt"))

    assert len(requests) == 2
    replayed = requests[1]["body"]["messages"]
    call = next(item for item in replayed if item.get("tool_calls"))
    output = next(item for item in replayed if item["role"] == "tool")
    assert call["reasoning_content"] == "read the note"
    assert call["tool_calls"][0]["id"] == output["tool_call_id"] == "call_1"
    assert "hello" in output["content"]
    assert replayed.index(output) == replayed.index(call) + 1
    assert "".join(ev.text for ev in events if isinstance(ev, ThinkingChunk)) == "read the note"
    assert "".join(ev.text for ev in events if isinstance(ev, TextChunk)) == "hello"
    assert next(ev for ev in events if isinstance(ev, TurnDone)).stop_reason == "end_turn"
