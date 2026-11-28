"""Ollama requests, streaming, context size, thinking and tool follow-ups, without network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
from semagentic.runtime.providers import ollama as ollama_mod  # noqa: E402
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

MODEL = "ollama/qwen3.5"
DONE = {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
        "prompt_eval_count": 10, "eval_count": 2}
SHOW = {"model_info": {"general.architecture": "qwen3", "qwen3.context_length": 262144}, "capabilities": ["completion", "tools"]}


def _part(**message):
    return {"message": {"role": "assistant", **message}, "done": False}


def _script(monkeypatch, *replies, show=SHOW):
    """Answer each chat request with the next list of lines, and ``/api/show`` with ``show``."""
    requests, shown = [], []

    def fake_post_stream(url, headers, body, *, rid, chunk_timeout=None):
        requests.append({"url": url, "body": body})
        for line in replies[len(requests) - 1]:
            yield json.dumps(line)

    def fake_post_json(url, headers, body=None, *, method="POST", rid):
        shown.append((url, body))
        if isinstance(show, Exception):
            raise show
        return show

    monkeypatch.setattr(ollama_mod._requester, "post_stream", fake_post_stream)
    monkeypatch.setattr(ollama_mod._requester, "post_json", fake_post_json)
    return requests, shown


def _stream(req):
    return list(build_provider(req.model).stream(req, rid=1))


@pytest.mark.parametrize("model", [MODEL, "qwen3.5", "codellama:13b", "mistral", "mistral-nemo"])
def test_local_tags_route_here(model):
    assert kind_from_model(model) is ProviderKind.OLLAMA


def test_a_request_names_the_bare_tag_and_runs_at_the_models_full_context(monkeypatch):
    requests, shown = _script(monkeypatch, [DONE])
    tool = ToolDef("ReadFiles", "read", {"type": "object", "properties": {}})
    _stream(StreamRequest(model=MODEL, messages=[Message.user("hi")], system="be brief", tools=[tool],
                          max_tokens=50, temperature=0.2))

    sent = requests[0]
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert sent["body"]["model"] == "qwen3.5"
    assert sent["body"]["options"] == {"temperature": 0.2, "num_predict": 50, "num_ctx": 262144}
    assert sent["body"]["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert "think" not in sent["body"]
    assert shown == [("http://localhost:11434/api/show", {"model": "qwen3.5"})]


def test_the_context_is_asked_once_per_model_and_is_the_window_the_agent_sizes_from(monkeypatch):
    requests, shown = _script(monkeypatch, [DONE], [DONE])
    provider = build_provider(MODEL)
    for _ in range(2):
        list(provider.stream(StreamRequest(model=MODEL, messages=[]), rid=1))

    assert len(shown) == 1
    assert provider.get_model_max_context(MODEL, rid=1) == 262144


def test_a_server_that_cannot_say_leaves_the_context_to_ollama(monkeypatch):
    requests, _ = _script(monkeypatch, [DONE], show=ProviderError("404", code="runtime.requester.http_error"))
    provider = build_provider(MODEL)
    list(provider.stream(StreamRequest(model=MODEL, messages=[]), rid=1))

    assert "num_ctx" not in requests[0]["body"].get("options", {})
    assert provider.get_model_max_context(MODEL, rid=1) is None


@pytest.mark.parametrize("budget, level, think", [(None, None, None), (0, None, False), (2048, None, True), (None, "high", "high")])
def test_a_budget_or_level_becomes_think(monkeypatch, budget, level, think):
    requests, _ = _script(monkeypatch, [DONE])
    _stream(StreamRequest(model=MODEL, messages=[], thinking_budget=budget, thinking_level=level))

    assert requests[0]["body"].get("think") == think


def _sent_for(monkeypatch, messages):
    requests, _ = _script(monkeypatch, [DONE])
    _stream(StreamRequest(model=MODEL, messages=messages))
    return requests[0]["body"]["messages"]


def test_history_goes_back_with_reasoning_tool_names_and_results_before_text(monkeypatch):
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[
            Thinking(content="look it up"),
            Thinking(content="from claude", signature="abc"),
            ToolUse(id="call_x", name="ReadFiles", input={"path": "a"}),
        ]),
        Message(role=Role.USER, content=[
            Text(text="carry on"),
            ToolResult(tool_use_id="call_x", content=ToolResultContent.text("file contents")),
        ]),
    ])

    assert sent == [
        {"role": "assistant", "content": "", "thinking": "look it up",
         "tool_calls": [{"function": {"name": "ReadFiles", "arguments": {"path": "a"}}}]},
        {"role": "tool", "content": "file contents", "tool_name": "ReadFiles"},
        {"role": "user", "content": "carry on"},
    ]


def test_images_go_out_as_base64_from_the_user_and_from_a_tool(monkeypatch):
    source = ImageSource(media_type="image/png", data="AAAA")
    sent = _sent_for(monkeypatch, [
        Message(role=Role.ASSISTANT, content=[ToolUse(id="call_x", name="ReadFiles", input={})]),
        Message(role=Role.USER, content=[
            ToolResult(tool_use_id="call_x", content=ToolResultContent([TextBlock(text="a.png"), ImageBlock(source=source)])),
            Image(source=source),
        ]),
    ])

    assert sent[1:] == [
        {"role": "tool", "content": "a.png", "tool_name": "ReadFiles", "images": ["AAAA"]},
        {"role": "user", "content": "", "images": ["AAAA"]},
    ]


def test_reasoning_text_and_calls_stream_with_the_servers_ids_and_usage(monkeypatch):
    _script(monkeypatch, [
        _part(thinking="hm", content=""),
        _part(content="hel"),
        _part(content="lo"),
        _part(content="", tool_calls=[{"id": "call_abc", "function": {"index": 0, "name": "ReadFiles", "arguments": {"path": "a"}}}]),
        {**DONE, "prompt_eval_count": 100, "prompt_eval_cached_count": 60, "eval_count": 20},
    ])
    events = _stream(StreamRequest(model=MODEL, messages=[]))

    assert [ev.text for ev in events if isinstance(ev, ThinkingDelta)] == ["hm"]
    assert [ev.text for ev in events if isinstance(ev, TextDelta)] == ["hel", "lo"]
    assert [(ev.id, ev.name) for ev in events if isinstance(ev, ToolUseStart)] == [("call_abc", "ReadFiles")]
    assert [json.loads(ev.partial_json) for ev in events if isinstance(ev, ToolUseDelta)] == [{"path": "a"}]
    stop = events[-1]
    assert isinstance(stop, MessageStop) and stop.stop_reason == "tool_use"
    assert (stop.usage.input_tokens, stop.usage.cache_read_input_tokens, stop.usage.output_tokens) == (40, 60, 20)


def test_calls_without_a_server_id_get_ids_that_do_not_repeat(monkeypatch):
    call = _part(content="", tool_calls=[{"function": {"name": "ReadFiles", "arguments": {}}}])
    _script(monkeypatch, [call, DONE], [call, DONE])
    provider = build_provider(MODEL)
    ids = [ev.id for _ in range(2)
           for ev in provider.stream(StreamRequest(model=MODEL, messages=[]), rid=1) if isinstance(ev, ToolUseStart)]

    assert len(ids) == 2 and len(set(ids)) == 2


def test_a_reply_cut_off_at_the_limit_says_so(monkeypatch):
    _script(monkeypatch, [_part(content="par"), {**DONE, "done_reason": "length"}])

    assert _stream(StreamRequest(model=MODEL, messages=[]))[-1].stop_reason == "max_tokens"


@pytest.mark.parametrize("lines, code", [
    ([_part(content="par"), {"error": "model runner has unexpectedly stopped"}], "providers.ollama.stream_error"),
    ([_part(content="par")], "providers.ollama.stream_ended_early"),
])
def test_a_failed_stream_is_raised_with_its_code(monkeypatch, lines, code):
    _script(monkeypatch, lines)

    with pytest.raises(ProviderError) as raised:
        _stream(StreamRequest(model=MODEL, messages=[]))
    assert raised.value.code == code


@pytest.mark.parametrize("thinking, wire", [
    ({"values": [True, False], "default": True}, {"mode": "adaptive", "can_disable": True, "supports_budget": False}),
    ({"values": ["low", "medium", "high"], "default": "medium"},
     {"mode": "adaptive", "can_disable": False, "supports_budget": False,
      "levels": ["low", "medium", "high"], "default_level": "medium"}),
    ({"values": [False], "default": False}, None),
    (None, None),
])
def test_the_thinking_control_follows_what_the_server_lists(thinking, wire):
    show = {**SHOW, **({"thinking": thinking} if thinking is not None else {})}
    capability = ollama_mod.thinking_from_show(show)

    assert (capability.to_wire() if capability else None) == wire


def test_agent_sends_its_reasoning_and_the_tools_name_back_on_a_followup(monkeypatch, tmp_path):
    monkeypatch.setattr(WorkspacePath, "root", tmp_path)
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    requests, _ = _script(
        monkeypatch,
        [
            _part(thinking="read the note", content=""),
            _part(content="", tool_calls=[{"id": "call_1", "function": {"name": "ReadFiles", "arguments": {"path": "note.txt"}}}]),
            DONE,
        ],
        [_part(content="hello"), DONE],
    )
    agent = Agent(provider=build_provider(MODEL), registry=ToolRegistry.default(), system="test",
                  model=MODEL, permissions="auto", allowed_tools=["ReadFiles"])
    events = list(agent.run(1, "Read note.txt"))

    assert len(requests) == 2
    replayed = requests[1]["body"]["messages"]
    call = next(item for item in replayed if item.get("tool_calls"))
    output = next(item for item in replayed if item["role"] == "tool")
    assert call["thinking"] == "read the note"
    assert output["tool_name"] == "ReadFiles" and "hello" in output["content"]
    assert replayed.index(output) == replayed.index(call) + 1
    assert "".join(ev.text for ev in events if isinstance(ev, ThinkingChunk)) == "read the note"
    assert "".join(ev.text for ev in events if isinstance(ev, TextChunk)) == "hello"
    assert next(ev for ev in events if isinstance(ev, TurnDone)).stop_reason == "end_turn"
