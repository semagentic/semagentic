"""A call on GPT-Live: an API whose tools are called by a second model, and that marks no turns."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

import semagentic
from semagentic.config import AgentConfig
from semagentic.gateway import live as gateway_live
from semagentic.graph.layout import prepare_workspace
from semagentic.graph.spec import MEMORY_TOOLS, GraphSpec, NodeSpec, VoiceSpec
from semagentic.relay.message import InboundMessage
from semagentic.relay.spec import MemoryConfig
from semagentic.root.memory import has_visitor_memory, memory_binding, user_for_message
from semagentic.supervisor.channel_store import consent_revision, set_channel_memory
from semagentic.runtime.errors import GatewayClientError
from semagentic.runtime.live_providers import Failed, ToolCall, WorkFailed, live_provider_class
from semagentic.runtime.live_providers.openai import OpenAILive, seed_items, split_for_append
from semagentic.runtime.server import RuntimeServer
from semagentic.runtime.types import Message, ToolDef
from support import RunningGateway
from test_voice_gateway import FakeGemini, Rig as GatewayRig, _echo, worker_mod
from test_voice_runtime import FakeAgent, Rig, ToolResultContent, _until

MODEL = "gpt-live-1"
KNOWN_MODELS = Path(semagentic.__file__).parent / "known_models.yaml"


def _adapter(voice=None):
    return OpenAILive(MODEL, voice or VoiceSpec())


def test_the_name_finds_this_adapter_and_a_typed_model_is_left_alone():
    assert live_provider_class(MODEL) is OpenAILive
    assert live_provider_class("gpt-5.6-luna") is None


def _tool(name="WebSearch"):
    return ToolDef(name, "d", {"type": "object", "properties": {"query": {"type": "string"}}})


def _function_call(call_id="c1", name="WebSearch", arguments='{"query": "score"}'):
    item = {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
    return {"type": "response.output_item.done", "item": item}


def test_the_session_offers_the_tasks_tools_as_functions_to_the_model_it_delegates_to():
    session = _adapter().opening("be brief", [_tool()], [])[0]["session"]
    assert session["model"] == MODEL
    assert session["delegation"]["type"] == "responses"
    responses = session["delegation"]["responses"]
    assert responses["model"] in {m["model"] for m in yaml.safe_load(KNOWN_MODELS.read_text())["models"]}
    assert responses["tools"] == [{"type": "function", "name": "WebSearch", "description": "d", "parameters": _tool().input_schema}]
    assert responses["parallel_tool_calls"] is False
    assert "be brief" in responses["instructions"] and "be brief" in session["instructions"]


def test_a_task_with_no_tools_offers_none():
    session = _adapter().opening("be brief", [], [])[0]["session"]
    assert session["instructions"] == "be brief"
    assert "tools" not in session["delegation"]["responses"]


@pytest.mark.parametrize("model,trigger", [("gpt-live-1", "Generate <|SpawnThinking|>"),
                                           ("gpt-live-1.2", "Delegate to the backend")])
def test_a_preferred_name_triggers_delegation_only_with_memory(model, trigger):
    provider = OpenAILive(model, VoiceSpec())
    plain = provider.opening("brief", [_tool()], [])[0]["session"]
    assert "preferred name" not in plain["instructions"]
    session = provider.opening("brief", [_tool(name) for name in MEMORY_TOOLS], [])[0]["session"]
    assert trigger in session["instructions"]
    assert "preferred name" in session["instructions"]
    assert "MemoryUpdateProfile" in session["delegation"]["responses"]["instructions"]
    assert "<|SpawnThinking|>" not in session["delegation"]["responses"]["instructions"]


def test_a_voice_name_is_passed_on():
    session = _adapter(VoiceSpec(voice_name="quartz")).opening("s", [], [])[0]["session"]
    assert session["audio"] == {"output": {"voice": "quartz"}}


def test_history_is_seeded_as_one_text_part_each():
    items = seed_items([Message.user("hi"), Message.assistant("hello")])
    assert [(item["type"], item["role"], item["content"][0]["type"]) for item in items] == [
        ("message", "user", "input_text"), ("message", "assistant", "output_text"),
    ]
    assert [item["content"][0]["text"] for item in items] == ["hi", "hello"]


def test_seeded_history_keeps_the_latest_and_stays_within_the_limits():
    assert len(seed_items([Message.user("x") for _ in range(500)])) == 128
    items = seed_items([Message.user("old " * 3000), Message.user("new")])
    assert [item["content"][0]["text"] for item in items] == ["new"]


@pytest.mark.parametrize("text", ["short", "word " * 900, "\u4f60\u597d" * 900, "x" * 3000])
def test_a_long_message_is_sent_whole_in_pieces_an_append_can_take(text):
    pieces = split_for_append(text)
    assert all(0 < len(piece.encode("utf-8")) <= 500 for piece in pieces)
    assert "".join(pieces).replace(" ", "") == text.replace(" ", "")


def test_what_the_api_sends_is_read_as_the_events_of_a_call():
    adapter = _adapter()
    assert [type(e).__name__ for e in adapter.read({"type": "session.started", "session": {}})] == ["Ready"]
    assert adapter.read({"type": "session.input_transcript.delta", "delta": "hi"})[0].text == "hi"
    assert adapter.read({"type": "session.output_transcript.delta", "delta": "yo"})[0].text == "yo"
    assert adapter.read({"type": "session.output_audio.delta", "delta": "PCM"})[0].data == "PCM"
    assert adapter.read({"type": "session.usage.updated", "usage": {"seconds": 1}}) == []


def test_an_error_before_the_session_starts_ends_the_call_and_one_after_does_not():
    adapter = _adapter()
    error = {"type": "error", "error": {"code": "bad", "message": "no such model"}}
    assert adapter.read(error) == [Failed("no such model")]
    adapter.read({"type": "session.started"})
    assert adapter.read(error) == []


def test_a_function_call_is_read_as_a_tool_call():
    events = _adapter().read({"type": "response.event", "delegation_id": "d1", "event": _function_call()})
    assert events == [ToolCall("c1", "WebSearch", {"query": "score"})]


@pytest.mark.parametrize("arguments", ["not json", "[1]", None])
def test_arguments_that_are_not_an_object_are_no_arguments(arguments):
    events = _adapter().read({"type": "response.event", "event": _function_call(arguments=arguments)})
    assert events == [ToolCall("c1", "WebSearch", {})]


def test_other_events_of_the_delegated_work_are_passed_over():
    adapter = _adapter()
    delta = {"type": "response.event", "event": {"type": "response.output_text.delta", "delta": "hi"}}
    assert adapter.read(delta) == []
    text = {"type": "response.event", "event": {"type": "response.output_item.done", "item": {"type": "message"}}}
    assert adapter.read(text) == []
    assert adapter.read({"type": "session.delegation.created", "delegation": {"id": "d1", "target": "responses"}}) == []


def test_delegated_work_failing_is_reported_and_other_errors_after_the_start_are_not():
    adapter = _adapter()
    adapter.read({"type": "session.started"})
    failed = {"type": "response.failed", "response": {"error": {"code": "x", "message": "no capacity"}}}
    assert adapter.read({"type": "response.event", "event": failed}) == [WorkFailed("no capacity")]
    refused = {"type": "error", "error": {"code": "responses_validation_failed", "message": "bad schema"}}
    assert adapter.read(refused) == [WorkFailed("bad schema")]
    assert adapter.read({"type": "error", "error": {"code": "invalid_audio", "message": "odd bytes"}}) == []


@pytest.mark.parametrize("reason, ends", [("close_requested", False), ("expired", True), ("content", True)])
def test_a_session_that_closes_by_itself_ends_the_call(reason, ends):
    events = _adapter().read({"type": "session.closed", "reason": reason})
    assert bool(events) is ends


def test_a_message_goes_on_no_delegation():
    assert _adapter().text("typed")[0]["delegation_id"] is None


@pytest.mark.parametrize("is_error", [False, True])
def test_a_result_is_sent_and_the_model_resumed(is_error):
    item, resume = _adapter().tool_result("c1", "WebSearch", "rain", is_error, True)
    assert item == {"type": "response.item.create", "item": {"type": "function_call_output", "call_id": "c1", "output": "rain"}}
    assert resume == {"type": "response.create"}


# -- a whole call -------------------------------------------------------------


def test_signed_in_caller_gets_memory_on_redial_and_in_a_new_chat(tmp_path):
    set_channel_memory("chat_server", {"enabled": True})
    node = NodeSpec.from_dict("desk", {"can_interact": True, "config": {"model": MODEL},
                                      "memory_instructions": "Remember preferred names."})
    graph = GraphSpec(nodes={"desk": node})
    gateway = RunningGateway(register=False)
    runtime = RuntimeServer()

    def start_chat(rid, account="private-id"):
        folder = tmp_path / str(rid)
        chat = f"~c_{rid:016x}"
        message = InboundMessage("chat_server", chat, chat, "1", starts_call=True, user_account="\0builtin:" + account,
                                 memory_consent=consent_revision(MemoryConfig(enabled=True)))
        binding = memory_binding(user_for_message(message), graph, MemoryConfig(enabled=True), chat)
        prepare_workspace(folder, node)
        gateway.process.register_session(gateway.session_id, gateway.token, rid, memory=binding.grant, allowed_tools=[])
        runtime.start_session(AgentConfig(model=MODEL, working_dir=str(folder), allowed_tools=[]), gateway.link, rid)

    try:
        start_chat(1)
        first = Rig(tmp_path, runtime=runtime).start()
        model = first.first()
        initial = model.next("session")
        assert {tool["name"] for tool in initial["delegation"]["responses"]["tools"]} == set(MEMORY_TOOLS)
        assert "private-id" not in str(initial)
        model.say(type="session.started")
        model.say(type="session.input_transcript.delta", delta="My name is Sam.")
        model.say(type="response.event", delegation_id="d1",
                  event=_function_call(name="MemoryUpdateProfile", arguments='{"profile":"Preferred name: Sam"}'))
        assert not first.event("tool_result")["is_error"]
        first.end()
        assert has_visitor_memory()

        for new_chat in (False, True):
            if new_chat:
                runtime.stop_session()
                gateway.process.end_session(gateway.session_id, 2)
                start_chat(3)
            again = Rig(tmp_path, runtime=runtime).start()
            session = again.first().next("session")
            again.end()
            assert "Preferred name: Sam" in session["instructions"]
            assert "Preferred name: Sam" in session["delegation"]["responses"]["instructions"]
            assert ("input" in session) == (not new_chat)

        runtime.stop_session()
        gateway.process.end_session(gateway.session_id, 4)
        start_chat(5, "different-account")
        other = Rig(tmp_path, runtime=runtime).start()
        session = other.first().next("session")
        other.end()
        assert "Sam" not in str(session)
        assert "different-account" not in str(session)
    finally:
        runtime.stop_session()
        gateway.close(6)


class Call:
    def __init__(self, tmp_path):
        self.ran = []

        def run(rid, use):
            self.ran.append((use.name, use.input))
            return ToolResultContent.text("rain at noon"), False

        tools = [_tool("Emit"), _tool("WebSearch"), _tool("Bash")]
        self.rig = Rig(tmp_path, FakeAgent(tools, dispatch=run), voice={"model": MODEL})
        self.rig.start()
        self.model = self.rig.first()
        self.session = self.model.next("session")
        self.model.say(type="session.started", session={})
        assert _until(self.rig.call._ready.is_set)

    def call_tool(self, name, arguments):
        event = _function_call(f"c-{name}", name, json.dumps(arguments))
        self.model.say(type="response.event", delegation_id="d1", event=event)

    def until_sent(self, kind):
        while True:
            message = self.model.sent.get(timeout=5)
            if message.get("type") == kind:
                return message


def test_the_model_is_offered_all_granted_tools(tmp_path):
    call = Call(tmp_path)
    offered = [tool["name"] for tool in call.session["delegation"]["responses"]["tools"]]
    assert offered == ["Emit", "WebSearch", "Bash"]
    call.rig.end()


def test_a_tool_call_runs_as_it_does_for_any_model_and_its_result_goes_back(tmp_path):
    call = Call(tmp_path)
    call.call_tool("WebSearch", {"query": "score"})
    assert call.until_sent("response.item.create")["item"] == {
        "type": "function_call_output", "call_id": "c-WebSearch", "output": "rain at noon",
    }
    assert call.until_sent("response.create")
    assert call.ran == [("WebSearch", {"query": "score"})]
    assert call.rig.event("tool_call")["name"] == "WebSearch"
    assert call.rig.event("tool_result")["output"] == "rain at noon"
    call.rig.end()


def test_a_granted_shell_tool_runs_and_answers_during_a_call(tmp_path):
    call = Call(tmp_path)
    call.call_tool("Bash", {"command": "ls"})
    assert call.until_sent("response.item.create")["item"]["call_id"] == "c-Bash"
    assert call.until_sent("response.create")
    assert call.ran == [("Bash", {"command": "ls"})]
    call.rig.end()


def test_an_emit_runs_and_is_answered_like_any_other_tool(tmp_path):
    call = Call(tmp_path)
    call.call_tool("Emit", {"port": "job", "content": "find flights"})
    assert call.until_sent("response.item.create")["item"]["call_id"] == "c-Emit"
    assert call.until_sent("response.create")
    assert call.ran == [("Emit", {"port": "job", "content": "find flights"})]
    call.rig.end()


def test_a_message_from_a_worker_reaches_the_model_on_no_delegation(tmp_path):
    call = Call(tmp_path)
    call.rig.stdin.put(method="call_input", params={"port": "result", "from": "worker:result", "text": "the Chiefs won"})
    appended = call.until_sent("session.commentary.append")
    assert appended["delegation_id"] is None
    assert "the Chiefs won" in appended["content"]
    call.rig.end()


def test_delegated_work_failing_tells_the_model_and_the_call_goes_on(tmp_path):
    call = Call(tmp_path)
    call.model.say(type="error", error={"code": "responses_validation_failed", "message": "bad schema"})
    assert "bad schema" in call.until_sent("session.commentary.append")["content"]
    assert "bad schema" in call.rig.event("notice")["text"]
    call.model.say(type="session.input_transcript.delta", delta="hello")
    assert call.rig.event("call_said")["text"] == "hello"
    call.rig.end()


def test_a_turn_ends_when_both_sides_have_gone_quiet(tmp_path):
    call = Call(tmp_path)
    call.model.say(type="session.input_transcript.delta", delta="hello")
    call.model.say(type="session.output_transcript.delta", delta="hi there")
    said = [call.rig.event("call_said"), call.rig.event("call_said")]
    assert [(s["role"], s["text"]) for s in said] == [("user", "hello"), ("model", "hi there")]
    call.rig.event("call_turn_done")
    call.rig.end()


def test_a_turn_ends_while_audio_goes_on_arriving(tmp_path):
    call = Call(tmp_path)
    streaming = threading.Event()

    def stream():
        while not streaming.wait(0.04):
            call.model.say(type="session.output_audio.delta", delta="PCM")

    feeder = threading.Thread(target=stream, daemon=True)
    feeder.start()
    try:
        call.model.say(type="session.input_transcript.delta", delta="hello")
        assert call.rig.event("call_said")["text"] == "hello"
    finally:
        streaming.set()
        feeder.join(1)
    call.rig.end()


def test_the_session_is_closed_when_the_call_ends(tmp_path):
    call = Call(tmp_path)
    call.rig.end()
    messages = []
    while not call.model.sent.empty():
        messages.append(call.model.sent.get())
    assert messages[-1] == {"type": "session.close"}


def test_a_refused_session_ends_the_call_with_the_apis_reason(tmp_path):
    rig = Rig(tmp_path, FakeAgent(), voice={"model": MODEL}).start()
    rig.first().next("session")
    rig.first().say(type="error", error={"code": "bad", "message": "no such model"})
    rig.event("call_over")
    rig.end()
    assert "no such model" in str(rig.error)
    assert rig.error.code == "runtime.live.provider_ended"


# -- the gateway --------------------------------------------------------------


def test_the_key_goes_in_a_header_and_not_the_url(monkeypatch):
    fake = FakeGemini(_echo)
    endpoint = replace(gateway_live._ENDPOINTS["openai"], scheme="ws", host=f"127.0.0.1:{fake.port}")
    monkeypatch.setitem(gateway_live._ENDPOINTS, "openai", endpoint)
    rig = GatewayRig(monkeypatch, fake)
    rig.sessions.grant_voice("s1", "openai")
    channel = rig.link.open_live(1, "openai")
    channel.send(json.dumps({"ok": 1}))
    assert channel.receive().strip() == "echo:" + json.dumps({"ok": 1})
    channel.close()
    request = fake.requests[0]
    assert request.target == "/v1/live/sessions"
    assert request.header("authorization") == "Bearer " + worker_mod.get_secret("anything")


def test_no_key_names_the_one_it_needs(monkeypatch):
    fake = FakeGemini(_echo)
    endpoint = replace(gateway_live._ENDPOINTS["openai"], scheme="ws", host=f"127.0.0.1:{fake.port}")
    monkeypatch.setitem(gateway_live._ENDPOINTS, "openai", endpoint)
    rig = GatewayRig(monkeypatch, fake, key="")
    rig.sessions.grant_voice("s1", "openai")
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "openai")
    assert raised.value.code == "gateway.live.no_key"
    assert fake.requests == []
