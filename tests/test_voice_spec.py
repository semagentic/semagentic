"""What a voice task is in the files, and that a workflow without one is unchanged by it."""

from __future__ import annotations

import threading
import time

import pytest

from semagentic.config import AgentConfig
from semagentic.egress import KNOWN_EGRESS_HOSTS, LIVE_HOSTS
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec
from semagentic.graph.mailbox import Mailbox
from semagentic.graph.workflow_settings import WorkflowSettings
from semagentic.logger import message_entry
from semagentic.runtime.errors import EigenError, GraphError
from semagentic.runtime.server import SessionStatus
from semagentic.supervisor.backends import SandboxBackend
from semagentic.supervisor.call import VoiceEnabledRunner
from semagentic.supervisor.dispatcher import Dispatcher
from semagentic.supervisor.models import known_models
from semagentic.supervisor.runner import GraphRunner
from semagentic.supervisor.session import Session
from semagentic.supervisor.workspace import graph_file, node_workspace
from support import declare_graph


GEMINI_LIVE_HOST = LIVE_HOSTS["gemini"]
MODEL = "gemini-3.8-live"


def _wait(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def _codes(problems):
    return [problem.code for problem in problems]


def test_a_task_without_voice_has_no_voice_key_in_its_file():
    assert "voice" not in NodeSpec.from_dict("a", {"can_interact": True}).to_dict()


def test_voice_comes_back_as_it_was_written():
    data = {"can_interact": True, "voice": {"voice_name": "Puck", "prompt": "be brief"}}
    spec = NodeSpec.from_dict("a", data)
    assert NodeSpec.from_dict("a", spec.to_dict()).voice == spec.voice
    assert spec.to_dict()["voice"] == data["voice"]


def test_a_task_is_a_voice_task_by_its_own_model_and_nothing_else():
    assert NodeSpec.from_dict("a", {"config": {"model": MODEL}}).voice_model == MODEL
    assert NodeSpec.from_dict("a", {"config": {"model": "gpt-5.6-luna"}}).voice_model == ""
    assert NodeSpec.from_dict("a", {}).voice_model == ""
    # Settings for how it talks are kept on any model, so a change of model loses nothing.
    spec = NodeSpec.from_dict("a", {"config": {"model": "gpt-5.6-luna"}, "voice": {"prompt": "be brief"}})
    assert spec.voice_model == ""
    assert spec.to_dict()["voice"] == {"prompt": "be brief"}
    graph = GraphSpec(nodes={"a": spec}, edges=()).derive_ports()
    assert graph.voice_tasks() == frozenset()


def test_a_function_task_is_never_a_voice_task():
    spec = NodeSpec.from_dict("a", {"kind": "function", "entrypoint": "f.py:f", "config": {"model": MODEL}})
    assert spec.voice_model == ""


def test_a_voice_task_needs_editor_chat_or_builtin_hosting():
    from semagentic.supervisor.channel_store import set_channel_service_url
    from semagentic.supervisor.workspace import chat_server_problems

    spec = NodeSpec.from_dict("a", {"can_interact": True, "config": {"model": MODEL}})
    spec.prompt = "p"
    local = GraphSpec(nodes={"a": spec}, edges=()).derive_ports()
    assert "voice_not_local" not in _codes(local.problems())
    service = GraphSpec(nodes={"a": spec}, edges=(), settings=WorkflowSettings(input="slack")).derive_ports()
    assert "voice_not_local" in _codes(service.problems())
    visitor = GraphSpec(nodes={"a": spec}, edges=(), settings=WorkflowSettings(input="chat_server")).derive_ports()
    assert not visitor.problems() and not chat_server_problems(visitor)
    other = NodeSpec.from_dict("b", {"can_interact": True})
    multiple = GraphSpec(nodes={"a": spec, "b": other}, edges=(), settings=visitor.settings).derive_ports()
    assert "voice_input" in _codes(chat_server_problems(multiple))
    set_channel_service_url("chat_server", "https://shop.example/chat/api")
    assert "voice_external" in _codes(chat_server_problems(visitor))


def test_a_bad_voice_block_is_refused():
    with pytest.raises(GraphError):
        NodeSpec.from_dict("a", {"voice": "yes"})
    with pytest.raises(GraphError):
        NodeSpec.from_dict("a", {"voice": {"modle": "m"}})
    # The model is the task's own, not the block's.
    with pytest.raises(GraphError):
        NodeSpec.from_dict("a", {"voice": {"model": MODEL}})


def test_only_an_interactive_agent_can_take_calls():
    spec = NodeSpec.from_dict("a", {"config": {"model": MODEL}})
    spec.prompt = "p"
    assert "voice_not_interactive" in _codes(spec.problems())
    spec = NodeSpec.from_dict("a", {"config": {"model": MODEL}, "can_interact": True})
    spec.prompt = "p"
    assert "voice_not_interactive" not in _codes(spec.problems())


def test_a_scheduled_task_cannot_take_calls():
    # Interactive is what it needs, and a schedule rules that out.
    spec = NodeSpec.from_dict("a", {
        "config": {"model": MODEL}, "can_interact": True,
        "schedules": [{"name": "s", "repeat": "day", "at": "09:00", "timezone": "UTC"}],
    })
    spec.prompt = "p"
    graph = GraphSpec(nodes={"a": spec}, edges=()).derive_ports()
    assert "scheduled_interactive" in _codes(graph.problems())


def _voice_graph(*edges):
    nodes = {
        "front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": MODEL}}),
        "one": NodeSpec.from_dict("one", {}),
        "two": NodeSpec.from_dict("two", {}),
    }
    for node in nodes.values():
        node.prompt = "p"
    return GraphSpec(nodes=nodes, edges=edges).derive_ports()


def test_a_voice_task_may_send_to_one_worker_and_hear_back():
    graph = _voice_graph(Edge("job", "front", "one"), Edge("result", "one", "front"))
    assert "voice_too_many_workers" not in _codes(graph.problems())


def test_a_voice_task_with_no_worker_is_fine():
    assert "voice_too_many_workers" not in _codes(_voice_graph().problems())


def test_a_voice_task_cannot_send_to_two_workers():
    graph = _voice_graph(Edge("a", "front", "one"), Edge("b", "front", "two"))
    problem = next(p for p in graph.problems() if p.code == "voice_too_many_workers")
    assert problem.params == {"task": "front", "workers": "one,two"}


def test_one_port_fanning_out_to_two_workers_is_two_workers():
    graph = _voice_graph(Edge("job", "front", "one"), Edge("job", "front", "two"))
    assert "voice_too_many_workers" in _codes(graph.problems())


def test_two_connections_to_one_worker_are_refused():
    graph = _voice_graph(Edge("a", "front", "one"), Edge("b", "front", "one"))
    assert "voice_too_many_workers" in _codes(graph.problems())


def test_a_worker_may_still_send_to_as_many_as_it_likes():
    graph = _voice_graph(Edge("job", "front", "one"), Edge("x", "one", "two"), Edge("y", "one", "front"))
    assert "voice_too_many_workers" not in _codes(graph.problems())


def test_a_voice_models_host_is_not_one_every_install_allows():
    # Some providers' hosts are already allowed for their typed models. This one is not.
    assert GEMINI_LIVE_HOST not in KNOWN_EGRESS_HOSTS


def test_an_unlogged_frame_makes_no_log_entry():
    assert message_entry("a", "b", {"type": "call_audio", "unlogged": True}, "send") is None
    assert message_entry("a", "b", {"type": "event"}, "send") is not None


class _Backend(SandboxBackend):
    def start_session(self, cfg, approver, endpoint, rid, network=None): pass
    def run_turn(self, rid, prompt): yield {"type": "turn_done", "stop_reason": "end_turn"}
    def stop_session(self, rid): pass
    def clear_history(self, rid): pass
    def update_config(self, cfg, rid): pass
    def status(self, rid): raise NotImplementedError
    def list_models(self, rid): return []
    def ended(self): return False


class _Gateway:
    def get_endpoint(self, rid): return "127.0.0.1", 1
    def register_session(self, *args, **kwargs): pass
    def end_session(self, *args, **kwargs): pass
    def grant_voice(self, *args, **kwargs): pass


class _Proxy:
    managed = True

    def __init__(self):
        self.allowed = []

    def set_allowlist(self, allowlist): self.allowlist = list(allowlist)
    def allow_provider_url(self, url): self.allowed.append(url)
    def register_session(self, *args, allowlist=None, **kwargs): self.session_allowlist = allowlist
    def end_session(self, *args, **kwargs): pass
    def network_for(self, session_id): return None
    def release_network(self, session_id): pass
    def gateway_proxy_url(self, *args): return ""
    def proxy_url(self, *args): return ""


def _session():
    proxy = _Proxy()
    return Session(_Backend(), gateway=_Gateway(), backend_factory=_Backend, graph_path=str(graph_file()), proxy=proxy), proxy


def _pass(session, **params):
    return session.run_graph(1, params, send=lambda node, event: None, approver=None)


def test_a_workflow_with_no_voice_task_is_run_by_the_plain_runner_and_never_allows_gemini():
    declare_graph({"a": {"can_interact": True}})
    session, proxy = _session()
    _pass(session, inputs={"a:input": "hello"})
    assert type(session._graph_runner) is GraphRunner
    assert not any(GEMINI_LIVE_HOST in url for url in proxy.allowed)


def test_a_workflow_with_a_voice_task_gets_the_voice_runner_and_allows_gemini_each_pass():
    declare_graph({"a": {"can_interact": True, "config": {"model": MODEL}}})
    session, proxy = _session()
    _pass(session, inputs={"a:input": "hello"})
    _pass(session, inputs={"a:input": "again"})
    assert type(session._graph_runner) is VoiceEnabledRunner
    assert [url for url in proxy.allowed if GEMINI_LIVE_HOST in url] == [f"https://{GEMINI_LIVE_HOST}"] * 2


@pytest.mark.parametrize("config,address", [
    ({"model": "accounts/fireworks/models/kimi-k3"}, "https://api.fireworks.ai/inference/v1"),
    ({"model": "gemini-3.8-flash"}, "https://generativelanguage.googleapis.com/v1"),
    ({"model": "vllm/my-model", "base_url": "https://models.example.com/v1"}, "https://models.example.com/v1"),
])
def test_a_second_pass_keeps_the_model_host_of_a_runtime_that_is_still_up(config, address):
    """Each pass replaces the proxy's list, and a runtime from an earlier pass does not start again."""
    declare_graph({"a": {"can_interact": True, "config": config}})
    session, proxy = _session()
    proxy.set_allowlist = lambda allowlist: proxy.allowed.clear()

    _pass(session, inputs={"a:input": "hello"})
    assert address in proxy.allowed
    _pass(session, inputs={"a:input": "again"})
    assert address in proxy.allowed


def test_a_scheduled_chain_of_a_workflow_with_a_voice_task_gets_the_plain_runner():
    declare_graph({
        "a": {"can_interact": True, "config": {"model": MODEL}},
        "b": {"schedules": [{"name": "s", "repeat": "day", "at": "09:00", "timezone": "UTC"}]},
    })
    session, proxy = _session()
    _pass(session, chain="b", opening="go")
    assert type(session._graph_runner) is GraphRunner
    assert proxy.allowed == [] or not any(GEMINI_LIVE_HOST in url for url in proxy.allowed)


def test_a_call_on_a_task_that_does_not_take_them_is_refused_before_anything_starts():
    declare_graph({"a": {"can_interact": True}})
    session, _ = _session()
    with pytest.raises(EigenError) as raised:
        _pass(session, call="a")
    assert raised.value.code == "supervisor.session.not_voice_task"
    assert session._graph_runner is None


class _CallBackend(_Backend):
    """A runtime holding a call: what it says is scripted, and it ends on ``call_end``."""

    def __init__(self, says=(), failure=None):
        self.says = list(says)
        self.failure = failure
        self.written = []
        self.hung_up = threading.Event()
        self.asked = []

    def status(self, rid):
        self.asked.append("status")
        return SessionStatus(model=MODEL, permissions="auto", provider_kind="ollama", history_messages=0, tool_names=[], node="a", kind="agent")

    def clear_history(self, rid):
        self.asked.append("clear_history")

    def call(self, rid, audio):
        self.asked.append("call")
        return self._events()

    def _events(self):
        if self.failure is not None:
            raise self.failure
        yield from self.says
        assert self.hung_up.wait(5)

    def call_write(self, frame):
        self.written.append(frame)
        if frame.get("method") == "call_end":
            self.hung_up.set()


class _TestCallRig:
    def __init__(self, backend):
        declare_graph({"a": {"can_interact": True, "config": {"model": MODEL}}})
        self.backend = backend
        self.gateway = _Gateway()
        self.proxy = _Proxy()
        self.session = Session(backend, gateway=self.gateway, graph_path=str(graph_file()), proxy=self.proxy)
        self.session.start_node("a", {}, 1, approver=lambda *_: True, test=True)
        self.events = []
        self.ended = threading.Event()
        self.failure = None

    def start(self):
        self.session.start_test_call(2, self.events.append, lambda frame: None, self._on_end)
        return self

    def _on_end(self, failure):
        self.failure = failure
        self.ended.set()


def test_a_test_session_on_a_voice_model_allows_only_that_models_host():
    rig = _TestCallRig(_CallBackend())
    assert GEMINI_LIVE_HOST in rig.proxy.session_allowlist
    assert not rig.proxy.allowed


def test_a_typed_task_test_allows_its_custom_model_and_workflow_hosts_only_in_its_session():
    declare_graph({"a": {"can_interact": True, "config": {
        "model": "vllm/my-model", "base_url": "https://models.example.com/v1",
    }}}, egress_allowlist=["*.example.org"])
    session, proxy = _session()
    session.start_node("a", {}, 1, approver=None, test=True)
    assert "models.example.com" in proxy.session_allowlist
    assert "*.example.org" in proxy.session_allowlist
    assert not proxy.allowed


def test_a_test_session_on_a_voice_model_is_granted_voice():
    grants = []
    declare_graph({"a": {"can_interact": True, "config": {"model": MODEL}}})
    gateway = _Gateway()
    gateway.grant_voice = lambda session_id, provider, rid: grants.append(provider)
    session = Session(_CallBackend(), gateway=gateway, graph_path=str(graph_file()), proxy=_Proxy())
    session.start_node("a", {}, 1, approver=lambda *_: True, test=True)
    assert grants == ["gemini"]


def test_a_test_session_names_the_voice_models_provider():
    rig = _TestCallRig(_CallBackend())
    assert rig.session.status(2)["provider_kind"] == "gemini"


def test_a_failed_test_call_is_in_the_record_a_chat_is_redrawn_from():
    rig = _TestCallRig(_CallBackend(failure=EigenError("no key", code="test.no_key"))).start()
    assert rig.ended.wait(5)
    dispatcher = Dispatcher(rig.session)
    dispatcher._test_call_ended(2, rig.failure)
    recorded = [frame for frame in dispatcher._transcript if frame.get("type") == "event"]
    assert [(frame["event"]["type"], frame["event"]["code"]) for frame in recorded] == [("call_failed", "test.no_key")]


def test_a_voice_task_takes_no_typed_turn_in_a_test():
    rig = _TestCallRig(_CallBackend())
    with pytest.raises(GraphError) as raised:
        rig.session.run_turn(2, "hello")
    assert raised.value.code == "supervisor.session.voice_task_call_only"


def _voice_task_with_tools(permissions, **config):
    task = {"can_interact": True, "config": {"model": MODEL, **config}}
    return GraphSpec(
        nodes={"front": NodeSpec.from_dict("front", task)}, edges=(),
        settings=WorkflowSettings(input="local", permissions=permissions),
    ).derive_ports()


@pytest.mark.parametrize("permissions, expected", [
    ("ask", "Bash,WriteFiles,Edit"),
    ("auto", None),
])
def test_a_tool_a_call_cannot_run_is_a_problem_that_names_it(permissions, expected):
    tools = ["Emit", "WebSearch", "ReadFiles", "Bash", "WriteFiles", "Edit", "mcp__s__t"]
    found = [p for p in _voice_task_with_tools(permissions, allowed_tools=tools).problems() if p.code == "voice_tools_need_auto"]
    if expected is None:
        assert found == []
    else:
        assert [p.params for p in found] == [{"task": "front", "tools": expected, "permissions": permissions}]


def test_only_a_tool_the_author_named_is_a_problem():
    def codes(**config):
        return _codes(_voice_task_with_tools("ask", **config).problems())

    assert "voice_tools_need_auto" not in codes()
    assert "voice_tools_need_auto" not in codes(allowed_tools=["Emit", "WebSearch"])
    assert "voice_tools_need_auto" not in codes(allowed_tools=["Emit", "Bash"], disallowed_tools=["Bash"])


def test_a_typed_task_may_be_granted_tools_that_ask():
    graph = GraphSpec(
        nodes={"front": NodeSpec.from_dict("front", {"can_interact": True, "config": {"model": "gpt-5.6-luna", "allowed_tools": ["Emit", "Bash"]}})},
        edges=(), settings=WorkflowSettings(input="local"),
    ).derive_ports()
    assert "voice_tools_need_auto" not in _codes(graph.problems())


def test_a_test_call_needs_a_test_of_a_voice_task():
    declare_graph({"a": {"can_interact": True}})
    session = Session(_CallBackend(), gateway=_Gateway(), graph_path=str(graph_file()), proxy=_Proxy())
    session.start_node("a", {}, 1, approver=lambda *_: True, test=True)
    with pytest.raises(GraphError) as raised:
        session.start_test_call(2, lambda _event: None, lambda _frame: None, lambda _failure: None)
    assert raised.value.code == "supervisor.session.not_voice_test"


def test_a_test_call_runs_until_it_is_hung_up_and_passes_on_what_is_said():
    said = {"type": "call_said", "role": "model", "text": "hi"}
    rig = _TestCallRig(_CallBackend(says=[said])).start()
    assert _wait(lambda: said in rig.events)
    assert not rig.ended.is_set()
    assert rig.session.test_call is not None

    rig.session.test_call.typed("hello")
    assert _wait(lambda: any(f.get("method") == "call_input" for f in rig.backend.written))

    rig.session.test_call.hang_up()
    assert rig.ended.wait(5)
    assert rig.failure is None
    assert rig.session.test_call is None
    assert [event["type"] for event in rig.events] == ["call_started", "call_said", "call_ended"]


def test_what_a_task_emits_on_a_test_call_is_shown_and_not_shown_twice():
    rig = _TestCallRig(_CallBackend(says=[{"type": "call_turn_done"}, {"type": "call_turn_done"}]))
    Mailbox(node_workspace("a"), "a").emit("output", "a link")
    rig.start()
    assert _wait(lambda: any(event["type"] == "output" for event in rig.events))
    rig.session.test_call.hang_up()
    assert rig.ended.wait(5)
    shown = [event["output"] for event in rig.events if event["type"] == "output"]
    assert [(message["port"], message["text"]) for message in shown] == [("output", "a link")]
    assert "unreachable" not in shown[0]


def test_nothing_else_reaches_the_runtime_while_a_test_call_holds_it():
    rig = _TestCallRig(_CallBackend()).start()
    assert _wait(lambda: "call" in rig.backend.asked)
    asked = list(rig.backend.asked)

    assert rig.session.status(3)["model"] == MODEL
    with pytest.raises(GraphError):
        rig.session.clear_history(3)
    with pytest.raises(GraphError):
        rig.session.start_test_call(3, lambda _e: None, lambda _f: None, lambda _r: None)
    assert rig.backend.asked == asked

    rig.session.test_call.hang_up()
    assert rig.ended.wait(5)
    rig.session.clear_history(3)
    assert "clear_history" in rig.backend.asked


def test_a_test_call_that_fails_says_so_and_frees_the_session():
    failure = EigenError("no key", code="test.no_key")
    rig = _TestCallRig(_CallBackend(failure=failure)).start()
    assert rig.ended.wait(5)
    assert rig.failure is failure
    assert rig.events[-1]["type"] == "call_ended"
    assert rig.session.test_call is None


def test_ending_a_test_session_hangs_up_its_call_first():
    rig = _TestCallRig(_CallBackend()).start()
    assert _wait(lambda: "call" in rig.backend.asked)
    rig.session.teardown(3)
    assert rig.ended.is_set()
    assert rig.backend.hung_up.is_set()


def test_audio_named_by_node_goes_to_that_tests_call_and_no_further():
    class Transport:
        def __init__(self, frames):
            self.frames = iter(frames)

        def receive(self):
            return next(self.frames, None)

    rig = _TestCallRig(_CallBackend()).start()
    assert _wait(lambda: "call" in rig.backend.asked)
    dispatcher = Dispatcher(rig.session)
    dispatcher.sessions["a"] = rig.session
    to_conversations = []
    dispatcher.call_audio = to_conversations.append
    dispatcher._read_from(Transport([
        {"method": "call_audio", "params": {"node": "a", "data": "SOUND"}},
        {"method": "call_audio", "params": {"job_id": "job-1", "data": "OTHER"}},
    ]))
    assert _wait(lambda: any(f.get("params", {}).get("data") == "SOUND" for f in rig.backend.written))
    assert to_conversations == [{"job_id": "job-1", "data": "OTHER"}]
    rig.session.test_call.hang_up()
    assert rig.ended.wait(5)


def test_the_list_tells_a_client_how_to_recognise_a_voice_model():
    prefixes = known_models()["voice_model_prefixes"]
    assert any(MODEL.startswith(prefix) for prefix in prefixes)
