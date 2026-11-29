"""Mistral routing, requests, reasoning replay, key handling and tool follow-ups, without network."""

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
    ThinkingSignatureDelta,
    ToolDef,
    ToolUseDelta,
    ToolUseStart,
    build_provider,
    kind_from_model,
)
from semagentic.runtime.providers import mistral as mistral_mod  # noqa: E402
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
    ToolResult,
    ToolResultContent,
    ToolUse,
)
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402

MODEL = "mistral/mistral-large-4"
SMALL = "mistral/mistral-small-2603"
FINISHED = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


def _delta(**delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}


def _thinking(text, **extra):
    return {"type": "thinking", "thinking": [{"type": "text", "text": text}], **extra}


def _script(monkeypatch, *replies):
    """Answer each request with the next list of frames, and return what was sent."""
    requests = []

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        requests.append({"url": url, "headers": headers, "body": body})
        for frame in replies[len(requests) - 1]:
            yield "data: " + json.dumps(frame)
        yield "data: [DONE]"

    monkeypatch.setattr(mistral_mod._requester, "post_stream", fake_post_stream)
    return requests


def _stream(req):
    from support import request_with_model_capabilities

    return list(build_provider(req.model).stream(request_with_model_capabilities(req), rid=1))


@pytest.mark.parametrize("model", [MODEL, SMALL, "mistral/ministral-14b-2512"])
def test_a_mistral_prefixed_id_routes_here(model):
    assert kind_from_model(model) is ProviderKind.MISTRAL
    assert isinstance(build_provider(model), mistral_mod.MistralProvider)


def test_the_default_model_routes_here():
    assert kind_from_model(ProviderKind.MISTRAL.default_model()) is ProviderKind.MISTRAL


@pytest.mark.parametrize("model", ["mistral", "mistral-nemo", "mistral-small3.2", "ollama/mistral/x", "devstral"])
def test_bare_mistral_names_stay_on_ollama(model):
    assert kind_from_model(model) is ProviderKind.OLLAMA


def test_a_local_address_left_in_the_box_does_not_move_the_request():
    """An id typed under "Local model…" starts with a local address filled in."""
    provider = build_provider(MODEL, SimpleNamespace(base_url="http://localhost:8000/v1"))

    assert provider.base_url == "https://api.mistral.ai/v1"


def test_a_request_goes_to_chat_completions_without_the_prefix_or_a_credential(monkeypatch):
    requests = _script(monkeypatch, [FINISHED])
    tool = ToolDef("ReadFiles", "read", {"type": "object", "properties": {}})
    _stream(StreamRequest(model=MODEL, messages=[Message.user("hi")], system="be brief", tools=[tool], max_tokens=50))

    sent = requests[0]
    assert sent["url"] == "https://api.mistral.ai/v1/chat/completions"
    assert sent["headers"] == {"Accept": "text/event-stream"}
    assert sent["body"]["model"] == "mistral-large-4"
    assert sent["body"]["max_tokens"] == 50
    assert sent["body"]["stream"] is True
    assert sent["body"]["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert sent["body"]["tools"] == [{
        "type": "function",
        "function": {"name": "ReadFiles", "description": "read", "parameters": {"type": "object", "properties": {}}},
    }]
    assert "tool_choice" not in sent["body"]


@pytest.mark.parametrize("model, budget, level, effort", [
    (MODEL, None, None, None),
    (MODEL, None, "medium", "medium"),
    (SMALL, 0, None, "none"),
    (SMALL, None, "high", "high"),
    ("mistral/zai-glm-5-3", None, "max", "max"),
    ("mistral/zai-glm-5-3", 2048, None, "low"),
])
def test_a_level_or_budget_becomes_a_reasoning_effort(monkeypatch, model, budget, level, effort):
    requests = _script(monkeypatch, [FINISHED])
    _stream(StreamRequest(model=model, messages=[], thinking_budget=budget, thinking_level=level))

    assert requests[0]["body"].get("reasoning_effort") == effort


@pytest.mark.parametrize("model, budget, level", [
    (MODEL, 0, None),
    (MODEL, 2048, None),
    (MODEL, None, "none"),
    (SMALL, None, "low"),
    (MODEL, 0, "high"),
])
def test_settings_a_curated_model_cannot_take_are_refused_before_sending(monkeypatch, model, budget, level):
    requests = _script(monkeypatch, [FINISHED])
    with pytest.raises(ProviderError):
        _stream(StreamRequest(model=model, messages=[], thinking_budget=budget, thinking_level=level))
    assert requests == []


def _sent_for(monkeypatch, messages):
    requests = _script(monkeypatch, [FINISHED])
    _stream(StreamRequest(model=MODEL, messages=messages))
    return requests[0]["body"]["messages"]


def test_earlier_reasoning_goes_back_as_a_thinking_chunk_with_its_signature(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message.user("one"),
        Message(role=Role.ASSISTANT, content=[
            Thinking(content="first thought", signature="sig", provider="mistral"),
            Text(text="answer"),
        ]),
        Message.user("two"),
    ])

    assert sent[1] == {"role": "assistant", "content": [
        _thinking("first thought", signature="sig"),
        {"type": "text", "text": "answer"},
    ]}


def test_a_tool_call_goes_back_with_its_reasoning(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[
            Thinking(content="look it up"),
            ToolUse(id="call_1", name="ReadFiles", input={"path": "a"}),
        ]),
    ])

    assert sent == [{
        "role": "assistant",
        "content": [_thinking("look it up")],
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "ReadFiles", "arguments": '{"path": "a"}'},
        }],
    }]


def test_a_tool_call_without_reasoning_or_text_sends_no_content(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[ToolUse(id="call_1", name="ReadFiles", input={})]),
    ])

    assert sent[0]["content"] is None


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


def test_images_go_out_as_data_urls_from_the_user_and_from_a_tool(monkeypatch):
    source = ImageSource(media_type="image/png", data="AAAA")
    sent = _sent_for(monkeypatch, [Message(role=Role.USER, content=[
        ToolResult(tool_use_id="call_1", content=ToolResultContent([TextBlock(text="a.png"), ImageBlock(source=source)])),
        Text(text="and this"),
        Image(source=source),
    ])])

    url = {"type": "image_url", "image_url": "data:image/png;base64,AAAA"}
    assert sent == [
        {"role": "tool", "tool_call_id": "call_1", "content": [{"type": "text", "text": "a.png"}, url]},
        {"role": "user", "content": [{"type": "text", "text": "and this"}, url]},
    ]


def test_reasoning_then_answer_stream_as_they_arrive_with_usage(monkeypatch):
    _script(monkeypatch, [
        _delta(role="assistant", content=[_thinking("let me ")]),
        _delta(content=[_thinking("see", signature="sig")]),
        _delta(content=[_thinking(""), {"type": "text", "text": "hel"}]),
        _delta(content="lo"),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 64},
        }},
    ])
    events = _stream(StreamRequest(model=MODEL, messages=[]))

    assert [ev.text for ev in events if isinstance(ev, ThinkingDelta)] == ["let me ", "see"]
    assert [(ev.signature, ev.provider) for ev in events if isinstance(ev, ThinkingSignatureDelta)] == [("sig", "mistral")]
    assert [ev.text for ev in events if isinstance(ev, TextDelta)] == ["hel", "lo"]
    stop = events[-1]
    assert isinstance(stop, MessageStop)
    assert stop.stop_reason == "end_turn"
    assert (stop.usage.input_tokens, stop.usage.cache_read_input_tokens, stop.usage.output_tokens) == (36, 64, 20)


def _call(index, **fields):
    function = {k: fields.pop(k) for k in ("name", "arguments") if k in fields}
    return {"index": index, **fields, "function": function}


def test_calls_come_out_whole_and_in_order_with_object_arguments_as_json(monkeypatch):
    _script(monkeypatch, [
        _delta(tool_calls=[_call(0, id="abcDEF123", name="ReadFiles", arguments={"path": "a"}),
                           _call(1, id="ghiJKL456", name="Emit", arguments='{"x"')]),
        _delta(tool_calls=[_call(1, arguments=":1}")]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ])
    events = _stream(StreamRequest(model=MODEL, messages=[]))

    assert [(ev.id, ev.name) for ev in events if isinstance(ev, ToolUseStart)] == [
        ("abcDEF123", "ReadFiles"), ("ghiJKL456", "Emit"),
    ]
    assert [json.loads(ev.partial_json) for ev in events if isinstance(ev, ToolUseDelta)] == [{"path": "a"}, {"x": 1}]
    assert events[-1].stop_reason == "tool_use"


def test_a_call_cut_off_at_the_limit_is_not_run(monkeypatch):
    _script(monkeypatch, [
        _delta(tool_calls=[_call(0, id="abcDEF123", name="ReadFiles", arguments='{"pa')]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
    ])
    events = _stream(StreamRequest(model=MODEL, messages=[]))

    assert not [ev for ev in events if isinstance(ev, ToolUseStart)]
    assert events[-1].stop_reason == "max_tokens"


@pytest.mark.parametrize("frames, code", [
    ([_delta(content="par"), {"object": "error", "message": "overloaded", "type": "busy"}], "providers.mistral.stream_error"),
    ([_delta(content="par")], "providers.mistral.stream_ended_early"),
    ([{"choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]}], "providers.mistral.response_error"),
])
def test_a_failed_stream_is_raised_with_its_code(monkeypatch, frames, code):
    _script(monkeypatch, frames)

    with pytest.raises(ProviderError) as raised:
        _stream(StreamRequest(model=MODEL, messages=[]))
    assert raised.value.code == code


def test_models_are_listed_with_the_prefix_that_routes_them(monkeypatch):
    monkeypatch.setattr(mistral_mod._requester, "post_json",
                        lambda url, headers, body=None, *, method, rid: {"data": [{"id": "mistral-small-2603"}]})

    assert build_provider(MODEL).list_models(rid=1) == ["mistral/mistral-small-2603"]


def test_the_context_window_is_asked_of_the_api_and_a_failure_is_unknown(monkeypatch):
    asked = []

    def answer(url, headers, body=None, *, method, rid):
        asked.append(url)
        return {"id": "mistral-large-4", "max_context_length": 1048576}

    monkeypatch.setattr(mistral_mod._requester, "post_json", answer)
    assert build_provider(MODEL).get_model_max_context(MODEL, rid=1) == 1048576
    assert asked == ["https://api.mistral.ai/v1/models/mistral-large-4"]

    def fail(url, headers, body=None, *, method, rid):
        raise ProviderError("404", code="runtime.requester.http_error")

    monkeypatch.setattr(mistral_mod._requester, "post_json", fail)
    assert build_provider(MODEL).get_model_max_context(MODEL, rid=1) is None


def test_the_key_goes_to_mistral_and_no_other_host(monkeypatch):
    monkeypatch.setattr(worker_mod, "get_secret", lambda name: f"secret-of-{name}")
    gateway_request = worker_mod._build_gateway_request()

    def sent_to(url):
        return gateway_request.prepare(url).headers

    assert sent_to("https://api.mistral.ai/v1/chat/completions") == {"Authorization": "Bearer secret-of-mistral_api_key"}
    assert sent_to("https://api.fireworks.ai/inference/v1/chat/completions") == {
        "Authorization": "Bearer secret-of-fireworks_api_key",
    }
    assert sent_to("http://localhost:11434/api/chat") == {}


def test_the_host_is_allowed_for_a_task_on_it_and_not_for_every_install():
    host = urlparse(build_provider(MODEL).base_url).hostname

    assert host == "api.mistral.ai"
    assert host not in KNOWN_EGRESS_HOSTS


def test_agent_sends_its_reasoning_back_on_a_tool_followup(monkeypatch, tmp_path):
    monkeypatch.setattr(WorkspacePath, "root", tmp_path)
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    requests = _script(
        monkeypatch,
        [
            _delta(content=[_thinking("read the note", signature="sig")]),
            _delta(tool_calls=[_call(0, id="abcDEF123", name="ReadFiles", arguments='{"path":"note.txt"}')]),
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
    assert call["content"] == [_thinking("read the note", signature="sig")]
    assert call["tool_calls"][0]["id"] == output["tool_call_id"] == "abcDEF123"
    assert "hello" in output["content"]
    assert replayed.index(output) == replayed.index(call) + 1
    assert "".join(ev.text for ev in events if isinstance(ev, ThinkingChunk)) == "read the note"
    assert "".join(ev.text for ev in events if isinstance(ev, TextChunk)) == "hello"
    assert next(ev for ev in events if isinstance(ev, TurnDone)).stop_reason == "end_turn"
