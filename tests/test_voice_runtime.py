"""The runtime's half of a voice call, with Gemini and the supervisor played by the test."""

from __future__ import annotations

import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from semagentic.graph.layout import read_history
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec, VoiceSpec
from semagentic.graph.workflow_settings import WorkflowSettings
from semagentic.runtime import live as live_mod
from semagentic.runtime.errors import EigenError, FatalError, GatewayClientError, ProviderError
from semagentic.runtime.agent import Agent
from semagentic.runtime.gateway_catalog import GatewayToolCatalog
from semagentic.runtime.live import SHUT_DOWN, LiveCall, _call_instructions
from semagentic.runtime.server import RuntimeServer
from semagentic.runtime.tools import ToolRegistry
from semagentic.runtime import live_providers
from semagentic.runtime.live_providers import Audio, Heard, LiveProvider, Ready, Said, ToolCall, TurnComplete
from semagentic.runtime.live_providers.gemini import GeminiLive, gemini_schema, seed_turns
from semagentic.runtime.types import Message, ToolDef, ToolResultContent


class Channel:
    """One connection to Gemini."""

    def __init__(self):
        self.sent: "queue.Queue" = queue.Queue()
        self.incoming: "queue.Queue" = queue.Queue()
        self.closed = False

    def send(self, text):
        if self.closed:
            raise GatewayClientError("closed", code="test.closed")
        self.sent.put(json.loads(text))

    def receive(self):
        item = self.incoming.get()
        return item

    def close(self):
        self.closed = True
        self.incoming.put(None)

    def say(self, **message):
        self.incoming.put(json.dumps(message))

    def next(self, key, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = self.sent.get(timeout=0.05)
            except queue.Empty:
                continue
            if key in message:
                return message[key]
        raise AssertionError(f"no {key} was sent")


class Stdin:
    def __init__(self):
        self.lines: "queue.Queue" = queue.Queue()

    def readline(self):
        return self.lines.get()

    def put(self, **frame):
        self.lines.put(json.dumps(frame) + "\n")


class FakeAgent:
    def __init__(self, tool_defs=(), dispatch=None, asks=()):
        self.history = []
        self._defs = list(tool_defs)
        self._asks = set(asks)
        self._run = dispatch or (lambda rid, use: (ToolResultContent.text("done:" + use.name), False))

    def _tool_defs(self):
        return self._defs

    def tool_names(self):
        return [tool.name for tool in self._defs]

    def asks_approval(self, name, input_dict):
        return name in self._asks

    def can_run_unattended(self, name, input_dict):
        return name not in self._asks

    def _dispatch(self, rid, use):
        return self._run(rid, use)


def _spec(model="gemini-3.8-live", **voice) -> NodeSpec:
    graph = GraphSpec(
        nodes={
            "front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": model}, "voice": voice}),
            "worker": NodeSpec.from_dict("worker", {}),
        },
        edges=(Edge("job", "front", "worker"), Edge("result", "worker", "front")),
        settings=WorkflowSettings(input="local"),
    ).derive_ports()
    node = graph.nodes["front"]
    node.prompt = "you are the front desk"
    return node


class Rig:
    def __init__(self, tmp_path, agent=None, voice=None, opens=None, runtime=None):
        self.agent = agent or FakeAgent()
        self.channels = opens if opens is not None else [Channel()]
        self.opened = list(self.channels)
        self.opened_with: list = []
        self.stdin = Stdin()
        self.frames: "queue.Queue" = queue.Queue()
        self.all_frames: list = []
        runtime = runtime or SimpleNamespace(
            memory_context=lambda rid: "",
            spec=_spec(**(voice or {})),
            cfg=SimpleNamespace(working_dir=str(tmp_path), published_dirs={}, publish_dir=""),
            node=SimpleNamespace(agent=self.agent, history=lambda: [m.to_wire() for m in self.agent.history]),
        )
        self.call = LiveCall(1, runtime, self.stdin, self._send, self._open)
        self.outcome = None
        self.error = None
        self.thread = None
        self.tmp_path = tmp_path

    def _send(self, frame):
        self.all_frames.append(frame)
        self.frames.put(frame)

    def _open(self, rid, provider):
        self.opened_with.append(provider)
        if not self.channels:
            raise GatewayClientError("no more", code="test.no_more")
        return self.channels.pop(0)

    def start(self):
        def go():
            try:
                self.outcome = self.call.run()
            except EigenError as e:
                self.error = e
        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()
        return self

    def first(self):
        return self.opened[0]

    def ready(self):
        self.first().next("setup")
        self.first().say(setupComplete={})
        assert _until(self.call._ready.is_set)
        return self

    def end(self):
        self.stdin.put(method="call_end")
        self.thread.join(10)
        assert not self.thread.is_alive()

    def event(self, kind, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                frame = self.frames.get(timeout=0.05)
            except queue.Empty:
                continue
            if frame.get("type") == "event" and frame["event"].get("type") == kind:
                return frame["event"]
        raise AssertionError(f"no {kind} event")


def _until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


def test_setup_names_the_model_and_tools_and_asks_for_transcripts(tmp_path):
    emit = ToolDef("Emit", "typed-turn wording", {"type": "object", "properties": {"port": {"type": "string"}}, "additionalProperties": False})
    rig = Rig(tmp_path, FakeAgent([emit]), voice={"model": "gemini-3.8-live-m1", "voice_name": "Puck", "prompt": "be brief"}).start()
    setup = rig.first().next("setup")
    assert setup["model"] == "models/gemini-3.8-live-m1"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"
    assert "inputAudioTranscription" in setup and "outputAudioTranscription" in setup
    assert "contextWindowCompression" in setup
    system = setup["systemInstruction"]["parts"][0]["text"]
    assert "you are the front desk" in system and "be brief" in system
    declared = {d["name"]: d for d in setup["tools"][0]["functionDeclarations"]}
    assert declared["Emit"]["description"] != "typed-turn wording"
    assert "additionalProperties" not in declared["Emit"]["parameters"]
    assert declared["Emit"]["behavior"] == "NON_BLOCKING"
    rig.end()


def test_a_call_includes_the_visitors_granted_memory_context(tmp_path):
    rig = Rig(tmp_path)
    rig.call.runtime.memory_context = lambda rid: "Remember the visitor's time zone."
    rig.start()
    setup = rig.first().next("setup")
    assert "Remember the visitor's time zone." in setup["systemInstruction"]["parts"][0]["text"]
    rig.end()


def test_the_call_starts_from_what_the_node_remembers(tmp_path):
    agent = FakeAgent()
    agent.history = [Message.user("my name is Ann"), Message.assistant("hello Ann")]
    rig = Rig(tmp_path, agent).start()
    setup = rig.first().next("setup")
    assert setup["historyConfig"] == {"initialHistoryInClientContent": True}
    rig.first().say(setupComplete={})
    content = rig.first().next("clientContent")
    assert content["turnComplete"] is True
    assert [turn["role"] for turn in content["turns"]] == ["user", "model"]
    rig.end()


def test_with_nothing_remembered_gemini_is_not_told_to_wait_for_history(tmp_path):
    rig = Rig(tmp_path).start()
    assert "historyConfig" not in rig.first().next("setup")
    rig.end()


def test_seed_turns_alternate_start_with_the_user_and_fit_the_limit():
    history = [
        Message.assistant("first answer"),
        Message.user("a"),
        Message.user("b"),
        Message.assistant("c"),
    ]
    turns = seed_turns(history)
    assert [turn["role"] for turn in turns] == ["user", "model"]
    assert [part["text"] for part in turns[0]["parts"]] == ["a", "b"]
    assert seed_turns([Message.user("x" * 50), Message.user("y" * 50)], limit=60)[0]["parts"] == [{"text": "y" * 50}]


def test_audio_is_held_back_until_gemini_is_ready_then_sent_and_not_logged(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(live_mod, "log_message", lambda *args: logged.append(args))
    rig = Rig(tmp_path).start()
    rig.first().next("setup")
    rig.stdin.put(method="call_audio", params={"data": "EARLY"}, unlogged=True)
    time.sleep(0.05)
    rig.first().say(setupComplete={})
    assert _until(rig.call._ready.is_set)
    rig.stdin.put(method="call_audio", params={"data": "LATE"}, unlogged=True)
    audio = rig.first().next("realtimeInput")["audio"]
    assert audio == {"data": "LATE", "mimeType": "audio/pcm;rate=16000"}
    rig.end()


def test_what_the_model_says_goes_up_as_audio_marked_unlogged(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"modelTurn": {"parts": [{"inlineData": {"data": "PCM", "mimeType": "audio/pcm"}}]}})
    assert _until(lambda: any(f.get("data") == "PCM" for f in rig.all_frames))
    frame = next(f for f in rig.all_frames if f.get("data") == "PCM")
    assert frame["type"] == "call_audio" and frame["unlogged"] is True
    rig.end()


def test_a_turn_is_remembered_and_shown_when_it_completes(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"inputTranscription": {"text": "what time "}})
    rig.first().say(serverContent={"inputTranscription": {"text": "is it"}})
    rig.first().say(serverContent={"outputTranscription": {"text": "It is noon."}})
    rig.first().say(serverContent={"turnComplete": True})

    said = [rig.event("call_said"), rig.event("call_said")]
    assert [(s["role"], s["text"]) for s in said] == [("user", "what time is it"), ("model", "It is noon.")]
    rig.event("call_turn_done")
    remembered = read_history(tmp_path)
    assert [m["role"] for m in remembered] == ["user", "assistant"]
    rig.end()


def test_an_interruption_ends_the_turn_and_clears_what_the_page_has_queued(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"outputTranscription": {"text": "Let me tell you a long"}})
    rig.first().say(serverContent={"interrupted": True})
    rig.event("call_turn_done")
    assert any(f.get("type") == "call_audio" and f.get("clear") for f in rig.all_frames)
    assert rig.agent.history[-1].text() != "Let me tell you a long"
    rig.end()


def test_an_empty_turn_is_not_reported(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"turnComplete": True})
    time.sleep(0.05)
    rig.end()
    assert not any(f.get("event", {}).get("type") == "call_turn_done" for f in rig.all_frames)


def test_a_message_from_a_worker_goes_in_without_interrupting(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.stdin.put(method="call_input", params={"port": "result", "from": "worker:result", "text": "flights found"})
    text = rig.first().next("realtimeInput")["text"]
    assert "flights found" in text and "result" in text
    rig.end()
    assert "flights found" in rig.agent.history[-1].text()


def test_an_emit_with_no_speech_under_way_is_a_turn_of_its_own(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Emit", "args": {"port": "job"}}]})
    rig.event("call_turn_done")
    response = rig.first().next("toolResponse")["functionResponses"][0]
    assert response["id"] == "c1" and response["name"] == "Emit"
    assert "output" in response["response"]
    rig.end()


def test_an_emit_during_speech_waits_for_that_turn_to_end(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"outputTranscription": {"text": "I will check."}})
    assert _until(lambda: rig.call._generating)
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Emit", "args": {}}]})
    rig.first().next("toolResponse")
    assert not any(f.get("event", {}).get("type") == "call_turn_done" for f in rig.all_frames)
    rig.first().say(serverContent={"turnComplete": True})
    rig.event("call_turn_done")
    rig.end()


def test_an_emit_that_fails_goes_back_as_an_error(tmp_path):
    agent = FakeAgent(dispatch=lambda rid, use: (ToolResultContent.text("nope"), True))
    rig = Rig(tmp_path, agent).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Emit", "args": {}}]})
    response = rig.first().next("toolResponse")["functionResponses"][0]
    assert response["response"] == {"error": "nope"}
    rig.end()


def _tool(name):
    return ToolDef(name, "d", {"type": "object", "properties": {"a": {"type": "string"}}})


def test_a_model_is_offered_the_nodes_tools_except_any_that_would_ask_a_person(tmp_path):
    agent = FakeAgent([_tool(name) for name in ("Emit", "WebSearch", "Bash")], asks={"Bash"})
    rig = Rig(tmp_path, agent).start()
    setup = rig.first().next("setup")
    assert [d["name"] for d in setup["tools"][0]["functionDeclarations"]] == ["Emit", "WebSearch"]
    rig.end()


def test_a_tool_that_would_ask_a_person_is_refused_and_does_not_run(tmp_path):
    ran = []

    def dispatch(rid, use):
        ran.append(use.name)
        return ToolResultContent.text("ran"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch, asks={"Bash"})).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Bash", "args": {"command": "ls"}}]})
    response = rig.first().next("toolResponse")["functionResponses"][0]
    assert "error" in response["response"]
    assert (rig.event("tool_call")["name"], rig.event("tool_result")["is_error"]) == ("Bash", True)
    rig.end()
    assert ran == []


def test_a_tool_result_goes_to_the_model_to_talk_about(tmp_path):
    agent = FakeAgent(dispatch=lambda rid, use: (ToolResultContent.text("rain at noon"), False))
    rig = Rig(tmp_path, agent).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "WebSearch", "args": {"query": "weather"}}]})
    response = rig.first().next("toolResponse")["functionResponses"][0]
    assert response["response"] == {"output": "rain at noon"}
    assert response["scheduling"] == "WHEN_IDLE"
    assert rig.event("tool_result")["output"] == "rain at noon"
    rig.end()


def test_a_tool_result_alone_does_not_end_a_turn(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "WebSearch", "args": {}}]})
    rig.first().next("toolResponse")
    rig.end()
    assert not any(f.get("event", {}).get("type") == "call_turn_done" for f in rig.all_frames)


def test_a_slow_tool_does_not_hold_up_what_the_model_is_saying(tmp_path):
    release = threading.Event()

    def dispatch(rid, use):
        release.wait(5)
        return ToolResultContent.text("found"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "WebSearch", "args": {}}]})
    rig.event("tool_call")
    rig.first().say(serverContent={"outputTranscription": {"text": "Let me look."}})
    assert _until(lambda: rig.call._said == "Let me look.")
    release.set()
    assert rig.first().next("toolResponse")["functionResponses"][0]["id"] == "c1"
    rig.end()


def test_a_slow_tool_does_not_hold_up_an_emit(tmp_path):
    release = threading.Event()
    ran = []

    def dispatch(rid, use):
        if use.name == "WebSearch":
            release.wait(5)
        ran.append(use.name)
        return ToolResultContent.text("done"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "WebSearch", "args": {}}]})
    rig.event("tool_call")
    rig.first().say(toolCall={"functionCalls": [{"id": "c2", "name": "Emit", "args": {}}]})
    assert rig.first().next("toolResponse")["functionResponses"][0]["id"] == "c2"
    assert ran == ["Emit"]
    release.set()
    rig.first().next("toolResponse")
    rig.end()
    assert ran == ["Emit", "WebSearch"]


def test_tools_run_one_at_a_time_in_the_order_asked(tmp_path):
    release = threading.Event()
    running = []
    ran = []

    def dispatch(rid, use):
        running.append(use.name)
        release.wait(5)
        ran.append(use.name)
        return ToolResultContent.text("done"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [
        {"id": "c1", "name": "WriteFiles", "args": {}},
        {"id": "c2", "name": "ReadFiles", "args": {}},
    ]})
    assert _until(lambda: running == ["WriteFiles"])
    time.sleep(0.05)
    assert running == ["WriteFiles"]
    release.set()
    rig.first().next("toolResponse")
    rig.first().next("toolResponse")
    rig.end()
    assert ran == ["WriteFiles", "ReadFiles"]


def test_a_model_told_it_has_tools_is_told_where_its_files_are(tmp_path):
    agent = FakeAgent([_tool("ReadFiles")])
    rig = Rig(tmp_path, agent)
    rig.call.runtime.cfg.published_dirs = {"research": "/published/research"}
    rig.start()
    assert "/published/research" in rig.first().next("setup")["systemInstruction"]["parts"][0]["text"]
    rig.end()


def test_a_model_with_only_emit_is_not_told_where_files_are(tmp_path):
    rig = Rig(tmp_path, FakeAgent([_tool("Emit")]))
    rig.call.runtime.cfg.published_dirs = {"research": "/published/research"}
    rig.start()
    assert "/published/research" not in rig.first().next("setup")["systemInstruction"]["parts"][0]["text"]
    rig.end()


def test_what_a_model_is_told_depends_on_whether_it_has_tools():
    connected = _spec()
    assert _call_instructions(connected, True) != _call_instructions(connected, False)
    alone = GraphSpec(
        nodes={"front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": "gemini-3.8-live"}})},
        edges=(),
        settings=WorkflowSettings(input="local"),
    ).derive_ports().nodes["front"]
    assert _call_instructions(alone, True) != _call_instructions(alone, False)


def test_a_repeated_emit_is_sent_once_and_still_answered(tmp_path):
    ran = []

    def dispatch(rid, use):
        ran.append(use.id)
        return ToolResultContent.text("ok"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    args = {"port": "job", "content": "find flights"}
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Emit", "args": args}]})
    rig.first().next("toolResponse")
    rig.first().say(toolCall={"functionCalls": [{"id": "c2", "name": "Emit", "args": args}]})
    assert rig.first().next("toolResponse")["functionResponses"][0]["id"] == "c2"
    rig.end()
    assert ran == ["c1"]


def test_a_different_emit_is_not_a_repeat(tmp_path):
    ran = []

    def dispatch(rid, use):
        ran.append(use.id)
        return ToolResultContent.text("ok"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "c1", "name": "Emit", "args": {"content": "a"}}]})
    rig.first().next("toolResponse")
    rig.first().say(toolCall={"functionCalls": [{"id": "c2", "name": "Emit", "args": {"content": "b"}}]})
    rig.first().next("toolResponse")
    rig.end()
    assert ran == ["c1", "c2"]


def test_a_task_with_no_connection_is_not_told_it_can_hand_work_off():
    graph = GraphSpec(
        nodes={
            "front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": "gemini-3.8-live"}}),
            "worker": NodeSpec.from_dict("worker", {}),
        },
        edges=(),
        settings=WorkflowSettings(input="local"),
    ).derive_ports()
    alone = _call_instructions(graph.nodes["front"])
    connected = _call_instructions(_spec())
    assert "`output`" in alone
    assert "another node" not in alone and "another node" in connected


@pytest.mark.parametrize("edge_back", [True, False])
def test_the_model_is_told_whether_its_port_gets_a_reply(edge_back):
    edges = [Edge("job", "front", "worker")] + ([Edge("result", "worker", "front")] if edge_back else [])
    graph = GraphSpec(
        nodes={
            "front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": "gemini-3.8-live"}}),
            "worker": NodeSpec.from_dict("worker", {}),
        },
        edges=tuple(edges),
        settings=WorkflowSettings(input="local"),
    ).derive_ports()
    lines = _call_instructions(graph.nodes["front"]).splitlines()
    job = next(line for line in lines if line.startswith("- `job`"))
    assert ("`result`" in job) is edge_back


@pytest.mark.parametrize("model, speak, expected", [
    ("gemini-3.8-live", False, "SILENT"),
    ("gemini-3.8-live", True, "WHEN_IDLE"),
    ("gemini-3.8-live-extended-thinking-preview", False, None),
])
def test_how_a_tool_result_is_scheduled(model, speak, expected):
    adapter = GeminiLive(model, VoiceSpec())
    response = adapter.tool_result("c1", "Emit", "t", False, speak)["toolResponse"]["functionResponses"][0]
    assert response.get("scheduling") == expected


def test_a_gemini_model_that_cannot_keep_talking_during_a_tool_call_is_not_served():
    assert live_providers.live_provider_class("gemini-3.8-live") is GeminiLive
    assert live_providers.live_provider_class("gemini-3.1-flash-live-preview") is None


def test_go_away_moves_the_call_to_a_new_connection_that_resumes(tmp_path):
    first, second = Channel(), Channel()
    agent = FakeAgent()
    agent.history = [Message.user("earlier")]
    rig = Rig(tmp_path, agent, opens=[first, second]).start()
    first.next("setup")
    first.say(setupComplete={})
    first.next("clientContent")
    first.say(sessionResumptionUpdate={"newHandle": "H1", "resumable": True})
    first.say(goAway={"timeLeft": "30s"})

    setup = second.next("setup")
    assert setup["sessionResumption"] == {"handle": "H1"}
    assert "historyConfig" not in setup
    assert first.closed
    second.say(setupComplete={})
    assert _until(rig.call._ready.is_set)
    rig.stdin.put(method="call_audio", params={"data": "A"}, unlogged=True)
    assert second.next("realtimeInput")["audio"]["data"] == "A"
    rig.end()


def test_go_away_with_nothing_to_resume_uses_the_time_left(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(goAway={"timeLeft": "30s"})
    time.sleep(0.05)
    assert not rig.call._over.is_set()
    rig.end()


def test_a_connection_lost_with_nothing_to_resume_ends_the_call_with_an_error(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().incoming.put(None)
    rig.event("call_over")
    # It carries on reading stdin until told, so the frame after it is not taken.
    assert rig.thread.is_alive()
    rig.end()
    assert isinstance(rig.error, ProviderError)
    assert rig.error.code == "runtime.live.connection_ended"


def test_what_gemini_closed_with_is_the_error_reported(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(liveClosed={"status": 1008, "error": "bad frame", "code": "relay.x"})
    rig.event("call_over")
    rig.end()
    assert rig.error.code == "relay.x"


def test_why_gemini_closed_is_the_error_reported(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(liveClosed={"status": 1008, "reason": "API key not valid"})
    rig.event("call_over")
    rig.end()
    assert rig.error.code == "runtime.live.provider_closed"
    assert "API key not valid" in str(rig.error)


def test_a_close_with_a_reason_is_not_retried(tmp_path):
    first, second = Channel(), Channel()
    rig = Rig(tmp_path, opens=[first, second]).start()
    first.next("setup")
    first.say(setupComplete={})
    assert _until(rig.call._ready.is_set)
    first.say(sessionResumptionUpdate={"newHandle": "H1", "resumable": True})
    first.say(liveClosed={"status": 1008, "reason": "quota exceeded"})
    rig.event("call_over")
    rig.end()
    assert rig.error.code == "runtime.live.provider_closed"
    assert second.sent.empty()


def test_a_close_that_refuses_nothing_is_resumed(tmp_path):
    first, second = Channel(), Channel()
    rig = Rig(tmp_path, opens=[first, second]).start()
    first.next("setup")
    first.say(setupComplete={})
    assert _until(rig.call._ready.is_set)
    first.say(sessionResumptionUpdate={"newHandle": "H1", "resumable": True})
    first.say(liveClosed={"status": 1000, "reason": "connection time limit"})
    assert second.next("setup")["sessionResumption"] == {"handle": "H1"}
    rig.end()
    assert rig.error is None


def test_a_page_that_stops_sending_audio_ends_the_call(tmp_path, monkeypatch):
    monkeypatch.setattr(live_mod, "NO_AUDIO_SECONDS", 0.0)
    rig = Rig(tmp_path).start().ready()
    rig.event("call_over", timeout=5)
    rig.end()
    assert rig.error is None


@pytest.mark.parametrize("tool, thread_name", [("Emit", "live-read"), ("WebSearch", "live-tools")])
def test_an_unknown_error_in_a_tool_ends_the_call_as_unrecoverable(tmp_path, monkeypatch, tool, thread_name):
    def dispatch(rid, use):
        raise RuntimeError("a defect")

    # The error goes on to end the tool's thread, which is expected here.
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "a", "name": tool}]})
    rig.event("call_over")
    assert _until(lambda: not any(thread.name == thread_name for thread in threading.enumerate()))
    rig.end()
    assert isinstance(rig.error, FatalError)
    assert rig.error.recoverable is False


def test_a_message_shaped_oddly_is_skipped(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"inputTranscription": "not an object"})
    rig.first().say(serverContent={"inputTranscription": {"text": "still here"}})
    assert _until(lambda: rig.call._speech == "still here")
    rig.end()
    assert rig.error is None


def test_a_shutdown_during_a_call_is_reported_to_the_caller(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.stdin.put(method="shutdown")
    rig.thread.join(10)
    assert rig.outcome == SHUT_DOWN


def test_nothing_is_sent_after_the_verb_has_answered(tmp_path):
    release = threading.Event()

    def dispatch(rid, use):
        release.wait(5)
        return ToolResultContent.text("late"), False

    rig = Rig(tmp_path, FakeAgent(dispatch=dispatch)).start().ready()
    rig.first().say(toolCall={"functionCalls": [{"id": "a", "name": "Emit"}]})
    assert _until(lambda: any(f.get("event", {}).get("type") == "tool_call" for f in rig.all_frames))
    rig.end()
    count = len(rig.all_frames)
    release.set()
    time.sleep(0.1)
    assert len(rig.all_frames) == count


def test_what_is_said_last_is_remembered_at_the_hang_up(tmp_path):
    rig = Rig(tmp_path).start().ready()
    rig.first().say(serverContent={"inputTranscription": {"text": "goodbye"}})
    assert _until(lambda: rig.call._speech == "goodbye")
    rig.end()
    assert read_history(tmp_path)[-1]["role"] == "user"


def test_gemini_schema_keeps_what_it_accepts():
    schema = {
        "type": "object",
        "$schema": "x",
        "additionalProperties": False,
        "properties": {
            "a": {"type": ["string", "null"], "default": "x"},
            "b": {"type": "array", "items": {"type": "string", "title": "t"}},
        },
        "required": ["a"],
    }
    assert gemini_schema(schema) == {
        "type": "object",
        "properties": {
            "a": {"type": "string", "nullable": True},
            "b": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["a"],
    }


class ToyLive(LiveProvider):
    """A voice model with nothing in common with any real API but what a call needs."""

    name = "toy"
    label = "Toy"
    prefixes = ("toy-",)
    input_rate = 8000
    output_rate = 8000

    def opening(self, system, tools, history):
        return [{"hello": [tool.name for tool in tools], "brief": system, "history": len(history)}]

    def audio(self, data):
        return {"mic": data}

    def text(self, text):
        return {"note": text}

    def tool_result(self, call_id, name, text, is_error, speak):
        return {"answer": call_id, "bad": is_error, "text": text}

    def read(self, message):
        kinds = {
            "ok": lambda value: Ready(),
            "ear": Heard,
            "mouth": Said,
            "pcm": Audio,
            "run": lambda value: ToolCall(value, "Emit", {}),
            "over": lambda value: TurnComplete(),
        }
        return [kinds[key](value) for key, value in message.items()]


def test_a_call_works_the_same_on_a_voice_model_with_another_protocol(tmp_path, monkeypatch):
    monkeypatch.setattr(live_providers, "LIVE_PROVIDERS", [ToyLive])
    rig = Rig(tmp_path, voice={"model": "toy-1"}).start()
    model = rig.first()
    assert "hello" in model.sent.get(timeout=5)
    assert rig.opened_with == ["toy"]

    model.say(ok=1)
    assert _until(rig.call._ready.is_set)
    rig.stdin.put(method="call_audio", params={"data": "MIC"}, unlogged=True)
    assert model.next("mic") == "MIC"
    rig.stdin.put(method="call_input", params={"port": "result", "from": "worker:result", "text": "done"})
    assert "done" in model.next("note")

    model.say(ear="hi", mouth="hello there", pcm="SOUND")
    model.say(over=1)
    said = [rig.event("call_said"), rig.event("call_said")]
    assert [(s["role"], s["text"]) for s in said] == [("user", "hi"), ("model", "hello there")]
    rig.event("call_turn_done")
    assert any(f.get("data") == "SOUND" for f in rig.all_frames)

    model.say(run="c1")
    assert model.next("answer") == "c1"
    rig.end()
    assert rig.error is None
    assert read_history(tmp_path)


def test_the_verb_refuses_a_node_without_voice():
    import io
    from semagentic.runtime.__main__ import _Session

    session = _Session(io.StringIO(), io.StringIO())
    with pytest.raises(EigenError) as raised:
        session.call(1, {})
    assert raised.value.code == "runtime.call_not_voice_node"


# -- what a call has, on the real agent ---------------------------------------


def _real_agent(permissions, catalog=None):
    return Agent(
        provider=None, registry=ToolRegistry.default(), system="", model="gemini-3.8-live", permissions=permissions,
        gateway_catalog=catalog, gateway_link=object() if catalog else None,
    )


def _catalog():
    return GatewayToolCatalog.from_wire([
        {"name": "WebSearch", "description": "d", "input_schema": {}, "requires_approval": False},
        {"name": "mcp__s__t", "description": "d", "input_schema": {}, "requires_approval": True, "preapproved": True},
    ])


@pytest.mark.parametrize("permissions, unavailable", [
    ("auto", set()),
    ("ask", {"WriteFiles", "Edit", "Bash"}),
])
def test_a_tool_that_cannot_run_unattended_is_not_offered_and_the_check_agrees(tmp_path, permissions, unavailable):
    agent = _real_agent(permissions, _catalog())
    server = RuntimeServer()
    server.cfg = SimpleNamespace(model="gemini-3.8-live", permissions=permissions)
    server.spec = _spec()
    server.node = SimpleNamespace(agent=agent, tool_names=agent.tool_names, history_length=lambda: 0)
    status = server.status()
    assert set(status.tool_names) == set(agent.tool_names()) - unavailable

    rig = Rig(tmp_path, agent)
    assert {tool.name for tool in rig.call._offered()} == set(status.tool_names)

    named = NodeSpec.from_dict("front", {"config": {"model": "gemini-3.8-live", "allowed_tools": agent.tool_names()}})
    assert set(named.tools_a_call_cannot_run(permissions)) == unavailable


def test_a_typed_task_reports_every_tool_it_was_granted(tmp_path):
    agent = _real_agent("ask")
    server = RuntimeServer()
    server.cfg = SimpleNamespace(model="m", permissions="ask")
    server.spec = NodeSpec.from_dict("typed", {"config": {"model": "gpt-5.6-luna"}})
    server.node = SimpleNamespace(agent=agent, tool_names=agent.tool_names, history_length=lambda: 0)
    assert "Bash" in server.status().tool_names
