"""Running a graph: the schedule, the edges, and what comes out.

The supervisor's part in a run is to start it, schedule each node once what it
depends on has produced something, and collect the outcome. These tests hold
that part down with sandboxes that are scripted rather than real — what is under
test is the scheduling and the delivery, not the agent loop.

Four claims:

* **The edges are the schedule.** A node runs after everything upstream of it,
  and independent nodes run at the same time.
* **An edge is a copy between two workspaces**, so a consumer reads what its
  producer wrote, and fan-out gives each consumer its own copy.
* **Every node run is its own session**, with its own token and its own grant,
  registered before the sandbox starts and revoked after it stops.
* **A failed node fails its descendants, not the run.**
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.graph.layout import read_node_spec  # noqa: E402
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.errors import GraphError, ProviderError  # noqa: E402
from semagentic.runtime.server import SessionStatus  # noqa: E402
from semagentic.supervisor.backends import SandboxBackend  # noqa: E402
from semagentic.supervisor.runner import GraphRunner  # noqa: E402
from semagentic.supervisor.server import Supervisor  # noqa: E402
from semagentic.supervisor.transport import Transport  # noqa: E402
from semagentic.supervisor.workspace import node_workspace  # noqa: E402
from support import declare_graph  # noqa: E402


class Recorder:
    """What every scripted sandbox in one run did, in the order it happened."""

    def __init__(self):
        self.lock = threading.Lock()
        self.started: list[str] = []
        self.finished: list[str] = []
        self.sessions: list[tuple] = []
        self.inboxes: dict = {}
        self.running = 0
        self.most_at_once = 0

    def enter(self, node: str) -> None:
        with self.lock:
            self.started.append(node)
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)

    def leave(self, node: str) -> None:
        with self.lock:
            self.running -= 1
            self.finished.append(node)


class ScriptedBackend(SandboxBackend):
    """A sandbox that produces what a script says instead of running a model.

    It writes into the workspace it is given, exactly as a real runtime would,
    so everything downstream of a node — harvesting, delivery, the outcome — is
    the real path.
    """

    def __init__(self, script: dict, recorder: Recorder, hold: threading.Event = None):
        self.script = script
        self.recorder = recorder
        self.hold = hold
        self.node = None
        self.workspace = None

    def start_session(self, cfg, approver, endpoint, rid: int, network=None) -> None:
        self.workspace = Path(cfg.working_dir)
        self.node = self.workspace.name
        self.recorder.sessions.append((self.node, endpoint.session_id, endpoint.token))

    def run_turn(self, rid: int, prompt: str):
        self.recorder.enter(self.node)
        try:
            mailbox = Mailbox(self.workspace, self.node)
            # Read from the workspace, the way a real runtime learns what it is.
            spec = read_node_spec(self.workspace)
            # What this node could see when it ran, which is how a test tells a
            # delivery that arrived in time from one that did not.
            self.recorder.inboxes[self.node] = {
                port: [mailbox.text_of(e, port) for e in mailbox.inbox(port)]
                for port in spec.input_names()
            }
            if self.hold is not None and self.node in ("critic", "scorer"):
                # Both consumers wait for the other to have started, so a run
                # that serialized them would deadlock rather than pass slowly.
                self.hold.wait(timeout=5)

            action = self.script.get(self.node)
            if isinstance(action, Exception):
                raise action
            for port, text in action or []:
                mailbox.emit(port, text)
            yield {"type": "turn_done", "stop_reason": "end_turn", "usage": {}}
        finally:
            self.recorder.leave(self.node)

    def stop_session(self, rid) -> None:
        return None

    def clear_history(self, rid: int) -> None:
        return None

    def update_config(self, cfg, rid: int) -> None:
        return None

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus("fake", "auto", "openai", 0, [])

    def list_models(self, rid: int) -> list[str]:
        return []


class FakeGateway:
    """Records the grants a run mints and revokes."""

    def __init__(self):
        self.lock = threading.Lock()
        self.registered: list[str] = []
        self.live: set = set()
        self.most_at_once = 0

    # Lifecycle, for the tests that go through a whole supervisor. The gateway
    # is install-lifetime and none of these tests are about that, so they do
    # nothing but be callable.
    def start(self, bind_host: str = "127.0.0.1") -> None:
        return None

    def needs_unlock(self, rid: int) -> bool:
        return False

    def close(self, rid: int) -> None:
        return None

    def get_endpoint(self, rid: int):
        return ("127.0.0.1", 0)

    def register_session(self, session_id: str, token: str, rid: int, proxy: str = "") -> None:
        with self.lock:
            self.registered.append(session_id)
            self.live.add(session_id)
            self.most_at_once = max(self.most_at_once, len(self.live))

    def end_session(self, session_id, rid: int) -> None:
        with self.lock:
            self.live.discard(session_id)


def _spec(name, **spec) -> NodeSpec:
    prompt = spec.pop("prompt", f"you are {name}")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return node


# The graph these tests run: one producer, two consumers of the same output.
_SPECS = {
    "researcher": _spec("researcher", inputs=["brief"], outputs=["draft"]),
    "critic": _spec("critic", inputs=["draft"], outputs=["review"]),
    "scorer": _spec("scorer", inputs=["draft"], outputs=["score"]),
}


def _graph(max_parallel: int = 4) -> GraphSpec:
    return GraphSpec(
        nodes=dict(_SPECS),
        edges=(
            Edge("researcher", "draft", "critic", "draft"),
            Edge("researcher", "draft", "scorer", "draft"),
        ),
        settings=WorkflowSettings(max_parallel=max_parallel),
    )


def _run(script, graph=None, seeds=None, hold=None, gateway=None, events=None):
    graph = graph or _graph()
    recorder = Recorder()
    gateway = gateway if gateway is not None else FakeGateway()
    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: ScriptedBackend(script, recorder, hold),
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=(lambda node, event: events.append((node, event))) if events is not None else (lambda n, e: None),
        max_parallel=graph.settings.max_parallel,
    )
    result = runner.run(rid=1, seeds=seeds if seeds is not None else {"researcher:brief": ["the brief"]})
    return result, recorder, gateway


def test_graph_is_ready_for_input_before_the_first_prompt():
    graph = _graph()
    recorder = Recorder()
    gateway = FakeGateway()
    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )

    result = runner.run(rid=1, seeds={})

    assert result["status"] == "ready"
    assert result["nodes"] == []
    assert result["outputs"] == {}
    assert recorder.started == []


_PIPELINE = {
    "researcher": [("draft", "the draft")],
    "critic": [("review", "sharp")],
    "scorer": [("score", "7")],
}


# -- the schedule -----------------------------------------------------------

def test_a_node_runs_only_after_what_it_depends_on():
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.finished[0] == "researcher"
    assert set(recorder.started[1:]) == {"critic", "scorer"}
    assert recorder.started.index("researcher") == 0


def test_independent_nodes_run_at_the_same_time():
    """Both consumers wait for the other to have started, so a run that
    serialized them would time out rather than pass slowly."""
    hold = threading.Event()
    recorder = Recorder()
    graph = _graph(max_parallel=2)

    def backend():
        return ScriptedBackend(_PIPELINE, recorder, hold)

    # Released once both are in their turn; the wait has a timeout so a
    # serialized run fails on the assertion rather than hanging the suite.
    def release():
        while True:
            with recorder.lock:
                if recorder.running >= 2:
                    hold.set()
                    return
            if hold.wait(timeout=0.01):
                return

    watcher = threading.Thread(target=release, daemon=True)
    watcher.start()

    GraphRunner(
        graph=graph,
        backend_factory=backend,
        gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(),
        send=lambda node, event: None,
        max_parallel=2,
    ).run(rid=1, seeds={"researcher:brief": ["the brief"]})
    watcher.join(timeout=5)

    assert recorder.most_at_once == 2


def test_one_at_a_time_is_still_a_correct_run():
    """The order is the edges; how many run together is only how fast."""
    result, recorder, _ = _run(_PIPELINE, graph=_graph(max_parallel=1))

    assert recorder.most_at_once == 1
    assert [o["status"] for o in result["nodes"]] == ["ok", "ok", "ok"]


# -- the edges --------------------------------------------------------------

def test_a_consumer_reads_what_its_producer_wrote():
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.inboxes["critic"]["draft"] == ["the draft"]


def test_fan_out_delivers_the_same_output_to_every_consumer():
    """One node giving N others the same thing to work on."""
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.inboxes["critic"]["draft"] == recorder.inboxes["scorer"]["draft"] == ["the draft"]


def test_what_the_run_supplies_reaches_the_node_with_no_incoming_edge():
    _, recorder, _ = _run(_PIPELINE, seeds={"researcher:brief": ["look into Q3"]})

    assert recorder.inboxes["researcher"]["brief"] == ["look into Q3"]


def test_a_run_that_supplies_an_input_no_node_has_says_so():
    with pytest.raises(GraphError) as excinfo:
        _run(_PIPELINE, seeds={"researcher:nonesuch": ["x"]})

    assert "researcher:nonesuch" in str(excinfo.value)


def test_a_run_without_any_seed_starts_in_the_ready_state():
    result, recorder, _ = _run(_PIPELINE, seeds={})

    assert result["status"] == "ready"
    assert result["nodes"] == []
    assert result["outputs"] == {}
    assert result["detail"] == "waiting for input"
    assert recorder.started == []


def test_a_run_does_not_read_the_previous_runs_deliveries():
    _run(_PIPELINE, seeds={"researcher:brief": ["first brief"]})
    _, recorder, _ = _run(_PIPELINE, seeds={"researcher:brief": ["second brief"]})

    assert recorder.inboxes["researcher"]["brief"] == ["second brief"]


# -- sessions ---------------------------------------------------------------

def test_every_node_run_is_its_own_session_with_its_own_token():
    _, recorder, gateway = _run(_PIPELINE)

    ids = [session for _, session, _ in recorder.sessions]
    tokens = [token for _, _, token in recorder.sessions]
    assert len(set(ids)) == 3
    assert len(set(tokens)) == 3
    assert sorted(gateway.registered) == sorted(ids)


def test_every_grant_is_revoked_when_its_node_is_done():
    _, _, gateway = _run(_PIPELINE)

    assert gateway.live == set()


def test_a_failed_node_leaves_no_live_grant():
    _, _, gateway = _run({**_PIPELINE, "researcher": ProviderError("provider unreachable")})

    assert gateway.live == set()


def test_grants_for_nodes_running_together_are_live_together():
    """What one grant at a time would have broken: the second node to start
    would have invalidated the first one's token, mid-turn."""
    hold = threading.Event()
    gateway = FakeGateway()
    recorder = Recorder()

    def release():
        while not hold.is_set():
            with recorder.lock:
                if recorder.running >= 2:
                    hold.set()
                    return

    watcher = threading.Thread(target=release, daemon=True)
    watcher.start()
    GraphRunner(
        graph=_graph(max_parallel=2),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder, hold),
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=lambda node, event: None,
        max_parallel=2,
    ).run(rid=1, seeds={"researcher:brief": ["the brief"]})
    watcher.join(timeout=5)

    assert gateway.most_at_once == 2


# -- failure ----------------------------------------------------------------

def test_a_failed_node_is_reported_and_its_dependents_are_skipped():
    result, recorder, _ = _run({**_PIPELINE, "researcher": ProviderError("provider unreachable")})

    outcomes = {o["node"]: o for o in result["nodes"]}
    assert outcomes["researcher"]["status"] == "failed"
    assert "provider unreachable" in outcomes["researcher"]["detail"]
    assert outcomes["critic"]["status"] == "skipped"
    assert outcomes["scorer"]["status"] == "skipped"
    assert recorder.started == ["researcher"]


def test_a_failure_on_one_branch_leaves_the_other_running():
    graph = GraphSpec(
        nodes={
            "researcher": _SPECS["researcher"],
            "critic": _SPECS["critic"],
            "loner": _spec("loner", outputs=["note"]),
        },
        edges=(Edge("researcher", "draft", "critic", "draft"),),
    )
    script = {"researcher": ProviderError("gone"), "critic": [], "loner": [("note", "still here")]}

    result, recorder, _ = _run(script, graph=graph)

    outcomes = {o["node"]: o["status"] for o in result["nodes"]}
    assert outcomes == {"researcher": "failed", "critic": "skipped", "loner": "ok"}
    assert "loner" in recorder.finished


def test_a_node_whose_required_input_never_arrived_is_not_run():
    """Producing nothing on a port is not the same as failing, and the consumer
    has to be told which it was."""
    result, recorder, _ = _run({**_PIPELINE, "researcher": []})

    outcomes = {o["node"]: o for o in result["nodes"]}
    assert outcomes["researcher"]["status"] == "ok"
    assert outcomes["critic"]["status"] == "failed"
    assert "draft" in outcomes["critic"]["detail"]


# -- the outcome ------------------------------------------------------------

def test_the_run_collects_the_outputs_no_edge_carries_away():
    result, _, _ = _run(_PIPELINE)

    produced = {(o["node"], o["port"]): o["text"] for o in result["outputs"]}
    assert produced == {("critic", "review"): "sharp", ("scorer", "score"): "7"}


def test_the_run_keeps_no_archive_of_itself():
    """The result answers the request; the producing node's outbox is the record.

    A directory of past runs would be a second copy of both — going stale as
    soon as a node re-ran, and growing without bound in the meantime.
    """
    from semagentic.supervisor import workspace as workspace_mod

    result, _, _ = _run(_PIPELINE)

    assert "run_dir" not in result
    assert not hasattr(workspace_mod, "runs_dir")
    assert not (workspace_mod.semagentic_home() / "runs").exists()
    # And what the run reported is still readable where it was produced.
    assert [e.text for e in Mailbox(node_workspace("critic"), "critic").outbox("review")] == ["sharp"]


def test_what_a_node_produced_is_reported_per_port():
    result, _, _ = _run({**_PIPELINE, "critic": [("review", "one"), ("review", "two")]})

    outcomes = {o["node"]: o["produced"] for o in result["nodes"]}
    assert outcomes["critic"] == {"review": 2}


def test_every_nodes_events_say_which_node_sent_them():
    """Several nodes stream at once onto one connection."""
    events = []
    _run(_PIPELINE, events=events)

    assert {node for node, _ in events if node} == {"researcher", "critic", "scorer"}


def test_a_graph_run_streams_agent_lifecycle_transitions_and_completion():
    events = []
    _run(_PIPELINE, graph=_graph(max_parallel=1), events=events)

    assert [(node, event["type"]) for node, event in events] == [
        ("researcher", "agent_started"),
        ("researcher", "turn_done"),
        ("researcher", "agent_finished"),
        ("researcher", "work_transitioned"),
        ("researcher", "work_transitioned"),
        ("critic", "agent_started"),
        ("critic", "turn_done"),
        ("critic", "agent_finished"),
        ("scorer", "agent_started"),
        ("scorer", "turn_done"),
        ("scorer", "agent_finished"),
        ("", "pass_complete"),
    ]
    transitions = [event for _, event in events if event["type"] == "work_transitioned"]
    assert {event["to_node"] for event in transitions} == {"critic", "scorer"}


def test_a_node_works_in_its_own_workspace_and_no_other():
    _run(_PIPELINE)

    assert node_workspace("critic") != node_workspace("scorer")
    assert (node_workspace("critic") / "outbox" / "review").is_dir()
    assert not (node_workspace("critic") / "outbox" / "score").exists()


# -- through the supervisor's protocol --------------------------------------
#
# The two verbs a client actually calls. Everything above drives the runner
# directly; these hold the wire between it and the client.

class _ScriptedTransport(Transport):
    def __init__(self, requests):
        self.requests = list(requests)
        self.sent = []

    def open(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def send(self, payload: dict) -> None:
        self.sent.append(payload)

    def receive(self):
        return self.requests.pop(0) if self.requests else None

    def close(self) -> None:
        return None


def _through_supervisor(request, script=None, recorder=None):
    """Serve one request against a supervisor whose sandboxes are scripted."""
    recorder = recorder or Recorder()
    transport = _ScriptedTransport([request])
    supervisor = Supervisor(
        ScriptedBackend(script or _PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(script or _PIPELINE, recorder),
    )
    supervisor.serve()
    return transport.sent, recorder


def test_check_graph_reports_the_graph_without_running_anything():
    declare_graph(
        {
            "researcher": {"inputs": ["brief"], "outputs": ["draft"]},
            "critic": {"inputs": ["draft"], "outputs": ["review"]},
        },
        [{"from": "researcher:draft", "to": "critic:draft"}],
    )

    sent, recorder = _through_supervisor({"rid": 1, "method": "check_graph", "params": {}})

    report = sent[0]["result"]
    assert [n["name"] for n in report["nodes"]] == ["critic", "researcher"]
    assert report["problems"] == []
    assert report["open_inputs"] == ["researcher:brief"]
    assert report["outputs"] == ["critic:review"]
    assert recorder.started == []


def test_check_graph_names_what_is_wrong_rather_than_raising():
    declare_graph(
        {"researcher": {"outputs": ["draft"]}, "critic": {"inputs": ["draft"]}},
        [{"from": "researcher:draft", "to": "critic:brief"}],
    )

    sent, _ = _through_supervisor({"rid": 1, "method": "check_graph", "params": {}})

    assert sent[0]["ok"] is True                      # answering is not failing
    assert any("brief" in p for p in sent[0]["result"]["problems"])


def test_run_graph_streams_every_nodes_events_and_returns_the_outcome():
    declare_graph(
        {
            "researcher": {"inputs": ["brief"], "outputs": ["draft"]},
            "critic": {"inputs": ["draft"], "outputs": ["review"]},
        },
        [{"from": "researcher:draft", "to": "critic:draft"}],
    )

    sent, _ = _through_supervisor(
        {
            "rid": 1,
            "method": "run_graph",
            "params": {"inputs": {"researcher:brief": "look into Q3"}},
        }
    )

    events = [f["event"] for f in sent if f.get("type") == "event"]
    assert events[0]["type"] == "workflow_prompt"
    assert events[0]["text"] == "look into Q3"
    assert {e["node"] for e in events if e["node"]} == {"researcher", "critic"}
    assert events[-1]["type"] == "pass_complete"
    result = [f for f in sent if f.get("type") == "result"][-1]["result"]
    assert [o["status"] for o in result["nodes"]] == ["ok", "ok"]
    assert [o["text"] for o in result["outputs"]] == ["sharp"]


def test_a_failed_node_marks_the_workflow_failed_for_reconnect():
    declare_graph({"researcher": {"inputs": ["brief"], "outputs": ["draft"]}})
    script = {"researcher": ProviderError("provider unavailable")}
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:brief": "one"}}},
        {"rid": 2, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Supervisor(
        ScriptedBackend(script, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(script, recorder),
    )
    supervisor.serve()

    attached = [frame for frame in transport.sent if frame.get("rid") == 2][0]
    assert attached["result"]["workflow_status"] == "failed"


def test_run_graph_takes_one_input_value_without_a_list_around_it():
    declare_graph({"researcher": {"inputs": ["brief"], "outputs": ["draft"]}})

    sent, recorder = _through_supervisor(
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:brief": "one"}}}
    )

    assert sent[-1]["ok"] is True
    assert recorder.inboxes["researcher"]["brief"] == ["one"]


def test_ending_a_workflow_closes_its_active_view_for_reconnect():
    declare_graph({"researcher": {"inputs": ["brief"], "outputs": ["draft"]}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:brief": "one"}}},
        {"rid": 2, "method": "end_workflow", "params": {}},
        {"rid": 3, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Supervisor(
        ScriptedBackend(_PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
    )
    supervisor.serve()

    attached = [frame for frame in transport.sent if frame.get("rid") == 3][0]
    result = attached["result"]
    assert result["workflow_run_id"] is None
    assert result["workflow_status"] == "idle"
    assert result["workflow_events"] == []


def test_multiple_prompts_share_one_workflow_chat_transcript():
    declare_graph({"researcher": {"inputs": ["brief"], "outputs": ["draft"]}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:brief": "one"}}},
        {"rid": 2, "method": "run_graph", "params": {"inputs": {"researcher:brief": "two"}}},
        {"rid": 3, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Supervisor(
        ScriptedBackend(_PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
    )
    supervisor.serve()

    results = [frame["result"] for frame in transport.sent if frame.get("type") == "result"]
    attached = results[-1]
    prompts = [
        frame["event"]["text"]
        for frame in attached["workflow_events"]
        if frame["event"].get("type") == "workflow_prompt"
    ]
    assert prompts == ["one", "two"]
    assert results[0]["workflow_run_id"] == results[1]["workflow_run_id"]


def test_a_graph_that_is_waiting_for_its_first_prompt_is_ready_and_keeps_serving():
    declare_graph({"researcher": {"inputs": ["brief"], "outputs": ["draft"]}})

    sent, recorder = _through_supervisor({"rid": 1, "method": "run_graph", "params": {}})

    events = [f["event"] for f in sent if f.get("type") == "event"]
    assert events and events[-1]["type"] == "pass_complete"
    assert sent[-1]["ok"] is True
    assert sent[-1]["result"]["status"] == "ready"
    assert sent[-1]["result"]["detail"] == "waiting for input"
    assert recorder.started == []


def test_without_a_backend_factory_a_run_is_held_to_one_node_at_a_time():
    """One backend hosts one session, so sharing it between two would be wrong
    rather than slow."""
    declare_graph(
        {
            "researcher": {"inputs": ["brief"], "outputs": ["draft"]},
            "critic": {"inputs": ["draft"], "outputs": ["review"]},
            "scorer": {"inputs": ["draft"], "outputs": ["score"]},
        },
        [
            {"from": "researcher:draft", "to": "critic:draft"},
            {"from": "researcher:draft", "to": "scorer:draft"},
        ],
        max_parallel=4,
    )
    recorder = Recorder()
    transport = _ScriptedTransport(
        [{"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:brief": "b"}}}]
    )
    Supervisor(
        ScriptedBackend(_PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
    ).serve()

    assert recorder.most_at_once == 1
    assert len(recorder.finished) == 3
