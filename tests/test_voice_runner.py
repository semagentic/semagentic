"""A voice call in a workflow: the runner that holds one, with scripted runtimes.

What is under test is how a call fits a pass. Nothing here reaches a model:
the call's events are fed in by the test, and worker turns are scripted.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

import pytest

from semagentic.config import AgentConfig
from semagentic.graph.layout import read_node_spec
from semagentic.graph.mailbox import Mailbox
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec
from semagentic.graph.workflow_settings import WorkflowSettings
from semagentic.runtime.errors import EigenError, ReportedError
from semagentic.supervisor.backends import SandboxBackend
from semagentic.supervisor.call import VoiceEnabledRunner
from semagentic.supervisor.workspace import node_workspace

_END = object()


class World:
    """What every backend in one test shares."""

    def __init__(self):
        self.calls: "queue.Queue" = queue.Queue()      # events the test feeds the call
        self.frames: "queue.Queue" = queue.Queue()     # frames the runner wrote to the runtime
        self.call_open = threading.Event()
        self.typed_turns: list = []
        self.worker_prompts: list = []
        self.worker_hold = threading.Event()
        self.worker_hold.set()
        self.sessions: dict = {}


class Backend(SandboxBackend):
    def __init__(self, world: World):
        self.world = world
        self.workspace = None
        self.node = ""
        self.cancelled = False

    def start_session(self, cfg, approver, endpoint, rid, network=None):
        self.workspace = Path(cfg.working_dir)
        self.node = self.workspace.name
        self.world.sessions[self.node] = endpoint.session_id

    def run_turn(self, rid, prompt):
        mailbox = Mailbox(self.workspace, self.node)
        spec = read_node_spec(self.workspace)
        received = [
            mailbox.text_of(envelope, port)
            for port, envelopes in mailbox.inbox_all(spec.input_names()).items()
            for envelope in envelopes
        ]
        if self.node == "worker":
            self.world.worker_hold.wait(5)
            self.world.worker_prompts.append(received)
            mailbox.emit("result", "answer to " + ",".join(received))
        else:
            self.world.typed_turns.append(received)
            if "reply" in spec.output_names():
                mailbox.emit("reply", "typed reply")
        yield {"type": "turn_done", "stop_reason": "end_turn"}

    def call(self, rid, audio):
        self.world.call_open.set()
        self.audio = audio
        return self._events()

    def _events(self):
        while True:
            event = self.world.calls.get(timeout=10)
            if event is _END:
                return
            if isinstance(event, Exception):
                raise event
            yield event

    def call_write(self, frame):
        self.world.frames.put(frame)
        if frame.get("method") == "call_end":
            self.world.calls.put(_END)

    def cancel(self):
        self.cancelled = True
        self.world.calls.put(ReportedError("output ended", code="test.cancelled"))

    def ended(self):
        return False

    def stop_session(self, rid):
        pass

    def clear_history(self, rid):
        pass

    def update_config(self, cfg, rid):
        pass

    def status(self, rid):
        raise NotImplementedError

    def list_models(self, rid):
        return []


class Gateway:
    def __init__(self):
        self.voice_grants: list = []
        self.ended: list = []
        self.audio: list = []

    def call_audio(self, frame):
        self.audio.append(frame)

    def get_endpoint(self, rid):
        return "127.0.0.1", 1

    def register_session(self, session_id, token, rid, proxy="", allowed_tools=None, disallowed_tools=None, **grant):
        pass

    def end_session(self, session_id, rid):
        self.ended.append(session_id)

    def grant_voice(self, session_id, provider, rid):
        self.voice_grants.append((session_id, provider))


def _spec(name, **fields) -> NodeSpec:
    node = NodeSpec.from_dict(name, fields)
    node.prompt = f"you are {name}"
    return node


def _graph(max_parallel=4) -> GraphSpec:
    return GraphSpec(
        nodes={"front": _spec("front", can_interact=True, config={"model": "gemini-3.8-live"}), "worker": _spec("worker")},
        edges=(Edge("job", "front", "worker"), Edge("result", "worker", "front")),
        settings=WorkflowSettings(max_parallel=max_parallel, input="local"),
    ).derive_ports()


class Running:
    """One runner with a pass on a thread of its own."""

    def __init__(self, max_parallel=4):
        self.world = World()
        self.gateway = Gateway()
        self.events: list = []
        self.backends: list = []
        self.runner = VoiceEnabledRunner(
            graph=_graph(max_parallel),
            backend_factory=self._backend,
            gateway=self.gateway,
            config_for=lambda spec: AgentConfig(),
            send=lambda node, event: self.events.append((node, event)),
            max_parallel=max_parallel,
        )
        self.result = None
        self.thread = None

    def _backend(self):
        backend = Backend(self.world)
        self.backends.append(backend)
        return backend

    def start_call(self):
        def go():
            self.result = self.runner.run_call(1, "front")
        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()
        assert self.world.call_open.wait(5)
        return self

    def emit(self, text, port="job"):
        Mailbox(node_workspace("front"), "front").emit(port, text)

    def end_turn(self):
        self.world.calls.put({"type": "call_turn_done"})

    def hang_up(self):
        self.runner.call_frame({"method": "call_end"})
        self.thread.join(10)
        assert not self.thread.is_alive()
        return self.result

    def next_input(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                frame = self.world.frames.get(timeout=0.05)
            except queue.Empty:
                continue
            if frame.get("method") == "call_input":
                return frame["params"]
        raise AssertionError("nothing reached the session")

    def outcome(self, name):
        return next(node for node in self.result["nodes"] if node["node"] == name)


def _wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_what_a_spoken_turn_emits_reaches_a_worker_and_its_reply_goes_into_the_session():
    run = Running().start_call()
    run.emit("find flights")
    run.end_turn()

    arrived = run.next_input()
    assert arrived["port"] == "result"
    assert arrived["text"] == "answer to find flights"
    assert arrived["from"] == "worker:result"

    run.hang_up()
    assert run.world.worker_prompts == [["find flights"]]
    assert run.outcome("front")["status"] == "ok"
    assert run.outcome("worker")["status"] == "ok"
    assert run.outcome("front")["produced"] == {"job": 1}


def test_silence_does_not_end_the_pass():
    run = Running().start_call()
    time.sleep(0.2)
    assert run.thread.is_alive()
    assert not any(event.get("type") == "pass_complete" for _, event in run.events)
    run.hang_up()
    assert any(event.get("type") == "pass_complete" for _, event in run.events)


def test_a_call_holds_no_worker_slot():
    # With one slot, a call that took it would leave the worker waiting for ever.
    run = Running(max_parallel=1).start_call()
    run.emit("work")
    run.end_turn()
    assert run.next_input()["text"] == "answer to work"
    run.hang_up()


def test_a_reply_arriving_mid_call_does_not_wipe_an_emit_not_yet_collected():
    run = Running().start_call()
    run.emit("first")
    run.end_turn()
    run.next_input()
    # Written, and not yet collected, when the next reply reaches the node.
    run.emit("second")
    run.end_turn()
    assert run.next_input()["text"] == "answer to second"
    run.hang_up()
    assert run.world.worker_prompts == [["first"], ["second"]]


def test_each_collected_emit_is_delivered_once():
    run = Running().start_call()
    run.emit("once")
    run.end_turn()
    run.next_input()
    run.end_turn()
    run.end_turn()
    run.hang_up()
    assert run.world.worker_prompts == [["once"]]
    assert run.outcome("front")["produced"] == {"job": 1}


def test_what_is_emitted_last_is_collected_at_the_hang_up():
    run = Running().start_call()
    run.emit("goodbye")
    # No turn ended after it. Hanging up leaves the worker's reply to the node.
    result = run.hang_up()
    assert run.world.worker_prompts == [["goodbye"]]
    assert result is not None


def test_a_reply_after_the_hang_up_waits_for_the_next_call():
    run = Running()
    run.world.worker_hold.clear()
    run.start_call()
    run.emit("slow job")
    run.end_turn()
    assert _wait_for(lambda: any(e.get("type") == "agent_started" for n, e in run.events if n == "worker"))
    # Hung up while the worker is still working, which carries on.
    run.runner.call_frame({"method": "call_end"})
    assert _wait_for(lambda: any(e.get("type") == "call_ended" for _, e in run.events))
    run.world.worker_hold.set()
    run.thread.join(10)
    assert not run.thread.is_alive()
    assert run.world.typed_turns == []

    run.world.call_open.clear()
    run.start_call()
    assert "answer to slow job" in run.next_input()["text"]
    run.hang_up()
    assert run.world.typed_turns == []


def test_a_failed_call_fails_its_node_and_the_pass_still_ends():
    run = Running().start_call()
    run.world.calls.put(ReportedError("gemini went away", code="test.gone"))
    run.thread.join(10)
    assert not run.thread.is_alive()
    assert run.outcome("front")["status"] == "failed"
    assert any(event.get("type") == "call_ended" for _, event in run.events)


def test_the_call_ends_before_the_pass_is_reported_complete():
    run = Running().start_call()
    run.hang_up()
    kinds = [event.get("type") for _, event in run.events]
    assert kinds.index("call_ended") < kinds.index("pass_complete")


def test_a_cancel_stops_the_call():
    run = Running().start_call()
    assert _wait_for(lambda: "front" in run.runner._in_turn)
    run.runner.cancel()
    run.thread.join(10)
    assert not run.thread.is_alive()
    assert run.backends[0].cancelled
    assert run.outcome("front")["status"] == "failed"


def test_frames_from_the_page_reach_the_runtime_and_audio_comes_back():
    run = Running().start_call()
    assert _wait_for(lambda: run.runner._call is not None and run.runner._call._backend is not None)
    frame = {"method": "call_audio", "params": {"data": "AAAA"}, "unlogged": True}
    run.runner.call_frame(frame)
    assert run.world.frames.get(timeout=5) == frame
    run.backends[0].audio({"type": "call_audio", "data": "BBBB"})
    assert run.gateway.audio == [{"type": "call_audio", "data": "BBBB"}]
    run.hang_up()


def test_audio_is_dropped_rather_than_queued_without_limit():
    run = Running()
    from semagentic.supervisor.call import _OUTGOING_FRAMES, Call
    call = Call(run.runner, 1, run.runner.graph.nodes["front"])
    for _ in range(_OUTGOING_FRAMES + 50):
        call.send({"method": "call_audio"})
    assert call._outgoing.qsize() == _OUTGOING_FRAMES


def test_frames_with_no_call_open_go_nowhere():
    run = Running()
    run.runner.call_frame({"method": "call_audio"})
    assert run.world.frames.empty()


def test_only_the_voice_node_is_granted_voice():
    run = Running().start_call()
    run.emit("work")
    run.end_turn()
    run.next_input()
    run.hang_up()
    # Only the provider its own model needs, so no other key can be spent for it.
    assert run.gateway.voice_grants == [(run.world.sessions["front"], "gemini")]


def test_a_pass_with_no_call_gives_the_voice_task_no_turn():
    run = Running()
    run.runner.run(1, {"front:input": ["typed"]})
    assert run.world.typed_turns == []
    assert not run.world.call_open.is_set()
    run.start_call()
    assert "typed" in run.next_input()["text"]
    run.hang_up()


def test_a_voice_tasks_model_gets_no_typed_host_through_the_proxy():
    class Proxy:
        def __init__(self):
            self.allowed = []

        def allow_provider_url(self, url):
            self.allowed.append(url)

    run = Running()
    run.runner.proxy = Proxy()
    run.runner._allow_model_host(run.runner.graph.nodes["front"], AgentConfig(model="gemini-3.8-live"))
    assert run.runner.proxy.allowed == []
    run.runner._allow_model_host(run.runner.graph.nodes["worker"], AgentConfig(model="gpt-5.6-luna"))
    assert len(run.runner.proxy.allowed) == 1


def test_a_call_cannot_be_made_on_a_task_without_voice():
    run = Running()
    with pytest.raises(EigenError) as raised:
        run.runner.run_call(1, "worker")
    assert raised.value.code == "supervisor.call.not_voice_task"


def test_a_pass_that_could_not_start_leaves_the_next_pass_ordinary(monkeypatch):
    run = Running()
    with monkeypatch.context() as patch:
        patch.setattr(run.runner.graph, "problems", lambda seeded=None: ["broken"])
        with pytest.raises(EigenError):
            run.runner.run_call(1, "front")
    run.runner.run(1, {"front:input": ["typed"]})
    assert not run.world.call_open.is_set()
