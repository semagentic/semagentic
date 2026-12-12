"""A whole call across the real process boundary, up to a fake Gemini.

The runtime is a real process driven by the real backend wire, and the gateway's
real socket code dials a loopback server that follows Google's documented protocol.
Only the container and the egress proxy are left out. Nothing here shows what
Gemini itself does: a test against the real service needs a key.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from dataclasses import asdict, replace

import pytest

from semagentic.config import AgentConfig
from semagentic.gateway import default as gateway_default, live as live_mod, worker as worker_mod
from semagentic.gateway.search import WebSearchTool
from semagentic.gateway.worker import ToolChannel, _Sessions
from semagentic.graph.layout import read_history
from semagentic.graph.mailbox import Mailbox
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec
from semagentic.graph.layout import prepare_workspace
from semagentic.graph.workflow_settings import WorkflowSettings
from semagentic.runtime.errors import EigenError
from semagentic.runtime.socket_gateway_link import GatewayEndpoint
from semagentic.supervisor.backends import ContainerSandboxBackend
from test_voice_gateway import FakeGemini


def _front() -> NodeSpec:
    graph = GraphSpec(
        nodes={
            "front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": "gemini-3.8-live"}}),
            "worker": NodeSpec.from_dict("worker", {}),
        },
        edges=(Edge("job", "front", "worker"), Edge("result", "worker", "front")),
        settings=WorkflowSettings(input="local"),
    ).derive_ports()
    node = graph.nodes["front"]
    node.prompt = "you are the front desk"
    return node


class Script:
    """Plays Gemini: answers the setup, then one spoken exchange."""

    def __init__(self):
        self.received: list = []
        self.tool_response = threading.Event()
        self.tool_call = {"id": "c1", "name": "Emit", "args": {"port": "job", "content": "find flights"}}

    def __call__(self, conn):
        send = lambda **message: conn.send_text(json.dumps(message))
        spoken = False
        while True:
            text = conn.receive_text()
            if text is None:
                return
            message = json.loads(text)
            self.received.append(message)
            if "setup" in message:
                send(setupComplete={})
            elif "toolResponse" in message:
                self.tool_response.set()
                send(serverContent={"turnComplete": True})
            elif "realtimeInput" in message and not spoken and "audio" in message["realtimeInput"]:
                spoken = True
                send(serverContent={"inputTranscription": {"text": "please find flights"}})
                send(serverContent={"outputTranscription": {"text": "On it."}})
                send(serverContent={"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "UENN"}}]}})
                send(toolCall={"functionCalls": [self.tool_call]})


@pytest.fixture
def stack(monkeypatch, tmp_path):
    script = Script()
    gemini = FakeGemini(script)
    endpoint = replace(live_mod._ENDPOINTS["gemini"], scheme="ws", host=f"127.0.0.1:{gemini.port}")
    monkeypatch.setitem(live_mod._ENDPOINTS, "gemini", endpoint)
    monkeypatch.setattr(worker_mod, "get_secret", lambda name: "the-key")
    sessions = _Sessions()
    sessions.register("s1", "t1")
    sessions.grant_voice("s1", "gemini")
    channel = ToolChannel(gateway_default(), sessions)
    channel.start()

    workspace = tmp_path / "front"
    workspace.mkdir()
    prepare_workspace(workspace, _front())

    backend = ContainerSandboxBackend()
    backend._proc = subprocess.Popen(
        [sys.executable, "-m", "semagentic.runtime", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
    )
    cfg = AgentConfig(model="gpt-test", working_dir=str(workspace), permissions="auto")
    endpoint = GatewayEndpoint(channel.host, channel.port, "s1", "t1")
    backend._request(1, "start_session", {"config": asdict(cfg), "gateway": endpoint.to_wire()})
    yield backend, script, workspace, sessions, gemini
    backend._proc.kill()
    backend._proc.wait()


def _run_call(backend, audio):
    events: list = []
    failure: list = []

    def read():
        try:
            for event in backend.call(1, audio.append):
                events.append(event)
                if event.get("type") == "call_turn_done":
                    backend.call_write({"rid": 1, "method": "call_end"})
                if event.get("type") == "call_over":
                    backend.call_write({"rid": 1, "method": "call_end"})
        except EigenError as e:
            failure.append(e)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread, events, failure


def test_one_spoken_exchange_from_end_to_end(stack):
    backend, script, workspace, _, gemini = stack
    audio: list = []
    thread, events, failure = _run_call(backend, audio)
    backend.call_write({"rid": 1, "method": "call_audio", "params": {"data": "TUlD"}, "unlogged": True})
    # Audio sent before Gemini is ready is dropped, so this keeps sending until it lands.
    while not script.tool_response.is_set() and thread.is_alive():
        backend.call_write({"rid": 1, "method": "call_audio", "params": {"data": "TUlD"}, "unlogged": True})
        script.tool_response.wait(0.05)
    thread.join(15)
    assert not thread.is_alive()
    assert failure == []

    # The model's audio reached the backend, and not as an event anyone records.
    assert [frame["data"] for frame in audio] == ["UENN"]
    assert not any("UENN" in json.dumps(event) for event in events)

    said = [(e["role"], e["text"]) for e in events if e.get("type") == "call_said"]
    assert said == [("user", "please find flights"), ("model", "On it.")]

    # Emit ran through the node's real tool, so the message is really in its outbox.
    outbox = Mailbox(workspace, "front").outbox("job")
    assert [envelope.text for envelope in outbox] == ["find flights"]
    assert [e["name"] for e in events if e.get("type") == "tool_call"] == ["Emit"]

    assert [m["role"] for m in read_history(workspace)] == ["user", "assistant"]

    setup = script.received[0]["setup"]
    assert setup["model"] == "models/gemini-3.8-live"
    assert "Emit" in {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
    assert any("audio" in m.get("realtimeInput", {}) for m in script.received)

    # Frames still on their way when a call ends get no answer, so the answer to
    # the next request is the answer to that request.
    for method in ("call_audio", "call_input", "call_end"):
        backend.call_write({"rid": 1, "method": method, "params": {}, "unlogged": True})
    assert backend.status(1).node == "front"


def test_a_web_search_on_a_call_goes_through_the_gateway_and_back_to_the_model(stack, monkeypatch):
    backend, script, _, _, _ = stack
    monkeypatch.setattr(WebSearchTool, "call", lambda self, input: "rain at noon")
    script.tool_call = {"id": "c1", "name": "WebSearch", "args": {"query": "weather"}}
    thread, events, failure = _run_call(backend, [])
    while not script.tool_response.is_set() and thread.is_alive():
        backend.call_write({"rid": 1, "method": "call_audio", "params": {"data": "TUlD"}, "unlogged": True})
        script.tool_response.wait(0.05)
    thread.join(15)
    assert not thread.is_alive()
    assert failure == []

    assert "WebSearch" in {d["name"] for d in script.received[0]["setup"]["tools"][0]["functionDeclarations"]}
    response = next(m["toolResponse"] for m in script.received if "toolResponse" in m)["functionResponses"][0]
    assert response["response"] == {"output": "rain at noon"}
    assert [(e["name"], e["is_error"]) for e in events if e.get("type") == "tool_result"] == [("WebSearch", False)]


def test_a_session_ended_at_the_gateway_ends_the_call_with_an_error(stack):
    backend, script, workspace, sessions, gemini = stack
    audio: list = []
    thread, events, failure = _run_call(backend, audio)
    while not script.received:
        backend.call_write({"rid": 1, "method": "call_audio", "params": {"data": "TUlD"}, "unlogged": True})
        thread.join(0.02)
    sessions.end("s1")
    thread.join(15)
    assert not thread.is_alive()
    assert any(e.get("type") == "call_over" for e in events)
    assert failure and failure[0].code == "runtime.live.connection_ended"
    assert backend.status(1).node == "front"
