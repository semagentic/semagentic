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
* **Every node owns one retained session per run**, with its own token and
    grant, registered before its first turn and revoked when the run ends.
* **A failed node fails its descendants, not the run.**
"""

from __future__ import annotations

import hashlib
import sys
import threading
import time
from types import SimpleNamespace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.graph.layout import read_node_spec, read_history, write_history  # noqa: E402
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.errors import EigenError, FatalError, GraphError, ProviderError  # noqa: E402
from semagentic.runtime.server import SessionStatus  # noqa: E402
from semagentic.supervisor.backends import SandboxBackend  # noqa: E402
from semagentic.supervisor.channel_store import set_channel_rendering  # noqa: E402
from semagentic.supervisor.dispatcher import Dispatcher  # noqa: E402
from semagentic.supervisor.media import MediaStore  # noqa: E402
from semagentic.supervisor.runner import GraphRunner  # noqa: E402
from semagentic.root.server import Root  # noqa: E402
from semagentic.supervisor.transport import Transport  # noqa: E402
from semagentic.supervisor.workspace import media_root, node_source_dir, node_workspace  # noqa: E402
from support import declare_graph  # noqa: E402


class Recorder:
    """What every scripted sandbox in one run did, in the order it happened."""

    def __init__(self):
        self.lock = threading.Lock()
        self.started: list[str] = []
        self.finished: list[str] = []
        self.sessions: list[tuple] = []
        # The rendering mode each node's runtime was started with.
        self.renderings: dict = {}
        self.permissions: dict = {}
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

    # Every backend in one run shares this unless a test hands over its own.
    # A node may take more than one turn in its retained backend, and a count kept
    # per instance would not be visible to the scripts for the other nodes.
    counts: dict = {}

    def __init__(self, script: dict, recorder: Recorder, hold: threading.Event = None, counts=None):
        self.script = script
        self.recorder = recorder
        self.hold = hold
        # How many turns each node has taken, including repeated ones on its
        # retained backend.
        self.counts = counts if counts is not None else ScriptedBackend.counts
        self.node = None
        self.workspace = None

    def start_session(self, cfg, approver, endpoint, rid: int, network=None) -> None:
        self.workspace = Path(cfg.working_dir)
        self.node = self.workspace.name
        self.recorder.sessions.append((self.node, endpoint.session_id, endpoint.token))
        self.recorder.renderings[self.node] = cfg.rendering
        self.recorder.permissions[self.node] = cfg.permissions

    def run_turn(self, rid: int, prompt: str):
        self.recorder.enter(self.node)
        try:
            mailbox = Mailbox(self.workspace, self.node)
            # Read from the workspace, the way a real runtime learns what it is.
            spec = read_node_spec(self.workspace)
            # What this node could see when it ran, which is how a test tells a
            # delivery that arrived in time from one that did not.
            # The first turn's, not the last. A node takes more than one turn and
            # a test asking what it was given means the message it was started
            # on, which a later turn would otherwise overwrite.
            self.recorder.inboxes.setdefault(self.node, {
                port: [mailbox.text_of(e, port) for e in mailbox.inbox(port)]
                for port in spec.input_names()
            })
            if self.hold is not None and self.node in ("critic", "scorer"):
                # Both consumers wait for the other to have started, so a run
                # that serialized them would deadlock rather than pass slowly.
                self.hold.wait(timeout=5)

            self.counts[self.node] = self.counts.get(self.node, 0) + 1
            action = self.script.get(self.node)
            if isinstance(action, Exception):
                raise action
            # A script entry may depend on the turn number, which is how a
            # test writes a node that answers differently the second time.
            if callable(action):
                action = action(self.counts[self.node])
            # An entry is ``(port, text)``, or ``(port, text, images)`` where
            # ``images`` maps a path in the workspace to the bytes written there
            # and attached to the message.
            for port, text, *rest in action or []:
                images = rest[0] if rest else {}
                for relative, data in images.items():
                    path = self.workspace / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                mailbox.emit(port, text, attachments=list(images))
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

    def register_session(self, session_id: str, token: str, rid: int, proxy: str = "", **grant) -> None:
        with self.lock:
            self.registered.append(session_id)
            self.live.add(session_id)
            self.most_at_once = max(self.most_at_once, len(self.live))

    def end_session(self, session_id, rid: int) -> None:
        with self.lock:
            self.live.discard(session_id)


@pytest.fixture(autouse=True)
def _fresh_turn_counts():
    """One test's turns are not the next one's.

    The count is shared across a run's backends because a run builds one backend
    per node; shared across *tests* it would carry a graph's history into the next
    one's first turn.
    """
    ScriptedBackend.counts = {}
    yield
    ScriptedBackend.counts = {}


def _spec(name, **spec) -> NodeSpec:
    prompt = spec.pop("prompt", f"you are {name}")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return node


# The graph these tests run: an interactive front door, one producer, and two
# consumers of the same output whose answers come back to the front door.
#
# The front door is what makes this a workflow rather than a fragment. Only an
# interactive task has ports onto the outside, so it is the only way in and the
# only way anything gets out — a worker with a dangling output would have
# nowhere to put it.
_SPECS = {
    "operator": _spec("operator", can_interact=True),
    "researcher": _spec("researcher"),
    "critic": _spec("critic"),
    "scorer": _spec("scorer"),
}


def _graph(max_parallel: int = 4, input: str = "local") -> GraphSpec:
    return GraphSpec(
        nodes=dict(_SPECS),
        edges=(
            Edge("brief", "operator", "researcher"),
            Edge("draft", "researcher", "critic"),
            Edge("draft", "researcher", "scorer"),
            Edge("review", "critic", "operator"),
            Edge("score", "scorer", "operator"),
        ),
        settings=WorkflowSettings(max_parallel=max_parallel, input=input),
    ).derive_ports()


def _run(script, graph=None, seeds=None, hold=None, gateway=None, events=None):
    graph = graph or _graph()
    recorder = Recorder()
    counts: dict = {}
    gateway = gateway if gateway is not None else FakeGateway()
    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: ScriptedBackend(script, recorder, hold, counts),
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=(lambda node, event: events.append((node, event))) if events is not None else (lambda n, e: None),
        max_parallel=graph.settings.max_parallel,
    )
    result = runner.run(rid=1, seeds=seeds if seeds is not None else {"operator:input": ["the brief"]})
    runner.close(rid=1)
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
    # Dispatches on the first turn, reports on the second — the two edges back
    # are different labels, so the second turn waits for both.
    "operator": lambda n: [("brief", "look into Q3")] if n == 1 else [("output", "all done")],
    "researcher": [("draft", "the draft")],
    "critic": [("review", "sharp")],
    "scorer": [("score", "7")],
}


# -- how visuals are shown --------------------------------------------------

def test_every_node_of_a_browser_workflow_is_told_to_show_html():
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.renderings == dict.fromkeys(_SPECS, "html")


class MapBackend(ScriptedBackend):
    """A sandbox whose researcher reports a map with an app it has rewritten."""

    def run_turn(self, rid: int, prompt: str):
        if self.node == "researcher":
            yield {"type": "tool_result", "id": "call", "name": "map", "output": "", "is_error": False,
                   "app": {"id": "kept", "result": "rewritten"}}
        yield from super().run_turn(rid, prompt)


class AppGateway(FakeGateway):
    def __init__(self):
        super().__init__()
        self.taken: list[tuple] = []

    def take_mcp_app(self, session_id, app_id, rid):
        self.taken.append((session_id, app_id))
        return {"tool": "map", "result": "the gateway's"}


def test_a_nodes_map_is_sent_on_as_the_gateway_holds_it():
    recorder, gateway, events = Recorder(), AppGateway(), []
    runner = GraphRunner(
        graph=_graph(),
        backend_factory=lambda: MapBackend(_PIPELINE, recorder),
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=lambda node, event: events.append((node, event)),
        max_parallel=4,
    )
    runner.run(rid=1, seeds={"operator:input": ["the brief"]})
    runner.close(rid=1)

    apps = [event["app"] for node, event in events if event.get("type") == "tool_result"]
    assert apps == [{"tool": "map", "result": "the gateway's"}]
    researcher = next(session for node, session, _ in recorder.sessions if node == "researcher")
    assert gateway.taken == [(researcher, "kept")]


def test_every_node_of_a_channel_workflow_is_told_the_channels_rendering():
    _, recorder, _ = _run(_PIPELINE, graph=_graph(input="discord"))
    assert recorder.renderings == dict.fromkeys(_SPECS, "static")

    set_channel_rendering("discord", "html")
    _, recorder, _ = _run(_PIPELINE, graph=_graph(input="discord"))
    assert recorder.renderings == dict.fromkeys(_SPECS, "html")


# -- the schedule -----------------------------------------------------------

def test_a_node_runs_only_after_what_it_depends_on():
    _, recorder, _ = _run(_PIPELINE)

    # The front door goes first because the pass's own input is what starts it,
    # and the researcher only once the front door has dispatched.
    assert recorder.started[:2] == ["operator", "researcher"]
    assert recorder.finished[1] == "researcher"
    assert {"critic", "scorer"} <= set(recorder.started[2:])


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
    ).run(rid=1, seeds={"operator:input": ["the brief"]})
    watcher.join(timeout=5)

    assert recorder.most_at_once == 2


def test_one_at_a_time_is_still_a_correct_run():
    """The order is the edges; how many run together is only how fast."""
    result, recorder, _ = _run(_PIPELINE, graph=_graph(max_parallel=1))

    assert recorder.most_at_once == 1
    assert [o["status"] for o in result["nodes"]] == ["ok", "ok", "ok", "ok"]


# -- the edges --------------------------------------------------------------

def test_a_consumer_reads_what_its_producer_wrote():
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.inboxes["critic"]["draft"] == ["the draft"]


def test_fan_out_delivers_the_same_output_to_every_consumer():
    """One node giving N others the same thing to work on."""
    _, recorder, _ = _run(_PIPELINE)

    assert recorder.inboxes["critic"]["draft"] == recorder.inboxes["scorer"]["draft"] == ["the draft"]


def test_what_the_run_supplies_reaches_the_node_with_no_incoming_edge():
    _, recorder, _ = _run(_PIPELINE, seeds={"operator:input": ["look into Q3"]})

    assert recorder.inboxes["operator"]["input"] == ["look into Q3"]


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
    _run(_PIPELINE, seeds={"operator:input": ["first brief"]})
    _, recorder, _ = _run(_PIPELINE, seeds={"operator:input": ["second brief"]})

    assert recorder.inboxes["operator"]["input"] == ["second brief"]


# -- sessions ---------------------------------------------------------------

def test_workflow_registers_document_indexes_without_passing_host_paths_to_the_runtime():
    spec = _spec("operator", can_interact=True, sources=[{"name": "handbook", "index": {}}])
    graph = GraphSpec(nodes={spec.name: spec}).derive_ports()
    docs = node_source_dir(spec.name)
    source = docs / "handbook"
    source.mkdir(parents=True)
    (source / "guide.md").write_text("Task documentation.\n", encoding="utf-8")
    cfg = AgentConfig(allowed_tools=["Emit", "DocumentSearch", "ReadFiles", "Bash"])
    recorder = Recorder()

    class Gateway(FakeGateway):
        def register_session(self, session_id, token, rid, **grant):
            assert grant["node"] == "operator"
            assert grant["indexes"] == ["handbook"]
            super().register_session(session_id, token, rid, **grant)

    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: ScriptedBackend({"operator": [("output", "done")]}, recorder),
        gateway=Gateway(),
        config_for=lambda _: cfg,
        send=lambda _node, _event: None,
        max_parallel=1,
    )
    try:
        runner.run(rid=1, seeds={"operator:input": ["Look it up"]})
        assert recorder.started == ["operator"]
        assert str(docs) not in repr(cfg)
    finally:
        runner.close(rid=1)


def test_every_node_keeps_one_session_with_its_own_token_for_the_run():
    _, recorder, gateway = _run(_PIPELINE)

    # One per reached node, not one per turn: the front door takes two turns but
    # retains its runtime for the second turn.
    ids = [session for _, session, _ in recorder.sessions]
    tokens = [token for _, _, token in recorder.sessions]
    assert len(set(ids)) == 4
    assert len(set(tokens)) == 4
    assert [node for node, _, _ in recorder.sessions].count("operator") == 1
    assert sorted(gateway.registered) == sorted(ids)


def test_every_grant_is_revoked_when_its_node_is_done():
    _, _, gateway = _run(_PIPELINE)

    assert gateway.live == set()


class StoppableBackend(ScriptedBackend):
    """A sandbox whose turn runs until it is cancelled, like a long model stream.

    Cancelling it ends the turn the way stopping a container does: the reader
    sees the runtime's output end.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.in_turn = threading.Event()
        self.cancelled = threading.Event()

    def run_turn(self, rid: int, prompt: str):
        self.recorder.enter(self.node)
        try:
            self.in_turn.set()
            self.cancelled.wait(timeout=5)
            raise EigenError("the agent runtime stopped unexpectedly (exit=143)")
            yield  # a generator, like every backend's turn
        finally:
            self.recorder.leave(self.node)

    def cancel(self) -> None:
        self.cancelled.set()


def test_a_cancel_stops_the_node_in_its_turn_and_no_node_takes_one_after_it():
    """Stopping a workflow ends its pass now, not when the model finishes."""
    graph = _graph()
    recorder = Recorder()
    gateway = FakeGateway()
    backends: list = []

    def factory():
        backend = StoppableBackend({}, recorder)
        backends.append(backend)
        return backend

    events: list = []
    runner = GraphRunner(
        graph=graph,
        backend_factory=factory,
        gateway=gateway,
        config_for=lambda spec: AgentConfig(),
        send=lambda node, event: events.append((node, event)),
        max_parallel=graph.settings.max_parallel,
    )
    outcome: dict = {}
    run = threading.Thread(
        target=lambda: outcome.update(runner.run(rid=1, seeds={"operator:input": ["the brief"]}))
    )
    run.start()
    try:
        assert _wait_until(lambda: backends and backends[0].in_turn.is_set())
        runner.cancel()
        run.join(timeout=5)
        assert not run.is_alive()
    finally:
        runner.close(rid=1)

    assert backends[0].cancelled.is_set()
    assert recorder.started == ["operator"]
    assert [n["node"] for n in outcome["nodes"]] == ["operator"]
    assert outcome["nodes"][0]["status"] == "failed"
    assert outcome["nodes"][0]["detail"] == "the run was stopped"
    assert ("", {"type": "pass_complete", "result": outcome}) in events
    assert gateway.live == set()


def test_a_runner_cancelled_before_its_pass_gives_no_node_a_turn():
    """A stop that arrives before the pass starts must not let it start."""
    graph = _graph()
    recorder = Recorder()
    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
        gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(),
        send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )
    runner.cancel()
    result = runner.run(rid=1, seeds={"operator:input": ["the brief"]})
    runner.close(rid=1)

    assert recorder.started == []
    assert result["nodes"] == []


def _wait_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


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
    ).run(rid=1, seeds={"operator:input": ["the brief"]})
    watcher.join(timeout=5)

    # Every reached node retains its gateway grant until the run completes.
    assert gateway.most_at_once == 4


# -- failure ----------------------------------------------------------------

def test_a_failed_node_is_reported_and_what_it_feeds_never_takes_a_turn():
    """Nothing is skipped, because nothing was scheduled to begin with.

    A consumer takes a turn when a message reaches it. A producer that failed sent
    none, so its consumers simply never come up — there is no pass through the
    graph for them to be passed over in.
    """
    result, recorder, _ = _run({**_PIPELINE, "researcher": ProviderError("provider unreachable")})

    outcomes = {o["node"]: o for o in result["nodes"]}
    assert outcomes["researcher"]["status"] == "failed"
    assert "provider unreachable" in outcomes["researcher"]["detail"]
    assert "critic" not in outcomes
    assert "scorer" not in outcomes
    # The front door took a turn to dispatch the work; nothing downstream of the
    # failure came up at all.
    assert recorder.started == ["operator", "researcher"]


def test_a_failure_on_one_branch_leaves_the_other_running():
    graph = GraphSpec(
        nodes={
            "operator": _SPECS["operator"],
            "researcher": _SPECS["researcher"],
            "critic": _SPECS["critic"],
            # No inputs at all, so it takes one turn at the start of the pass and
            # owes nothing to the branch that failed.
            "loner": _spec("loner"),
        },
        edges=(
            Edge("brief", "operator", "researcher"),
            Edge("draft", "researcher", "critic"),
            Edge("note", "loner", "operator"),
        ),
    ).derive_ports()
    script = {
        "operator": lambda n: [("brief", "go")] if n == 1 else [],
        "researcher": ProviderError("gone"),
        "critic": [],
        "loner": [("note", "still here")],
    }

    result, recorder, _ = _run(script, graph=graph, seeds={"operator:input": ["b"]})

    outcomes = {o["node"]: o["status"] for o in result["nodes"]}
    assert outcomes["researcher"] == "failed"
    assert outcomes["loner"] == "ok"
    assert "critic" not in outcomes
    assert "loner" in recorder.finished


def test_a_node_that_produced_nothing_leaves_its_consumers_unfired():
    """Producing nothing is not failing, and it is not an error downstream.

    The consumer is waiting for a message that never came, which is the ordinary
    state of a node with nothing to do rather than a fault to report.
    """
    result, recorder, _ = _run({**_PIPELINE, "researcher": []})

    outcomes = {o["node"]: o for o in result["nodes"]}
    assert outcomes["researcher"]["status"] == "ok"
    assert "critic" not in outcomes
    assert "scorer" not in outcomes
    assert recorder.started == ["operator", "researcher"]


# -- turns ------------------------------------------------------------------

class CountingBackend(ScriptedBackend):
    """A sandbox whose script may depend on how many turns its node has taken.

    A script entry may be a callable taking the turn number, which is what
    lets a test write a node that answers differently the second time — a
    reviewer that approves, a drafter that revises.
    """

    def __init__(self, script, recorder, counts):
        super().__init__(script, recorder, None)
        self.counts = counts

    def run_turn(self, rid: int, prompt: str):
        self.recorder.enter(self.node)
        try:
            mailbox = Mailbox(self.workspace, self.node)
            spec = read_node_spec(self.workspace)
            self.counts[self.node] = self.counts.get(self.node, 0) + 1
            self.recorder.inboxes.setdefault(self.node, []).append({
                port: [mailbox.text_of(e, port) for e in mailbox.inbox(port)]
                for port in spec.input_names()
            })
            action = self.script.get(self.node)
            if callable(action):
                action = action(self.counts[self.node])
            # An entry is ``(port, text)``, or ``(port, text, images)`` where
            # ``images`` maps a path in the workspace to the bytes written there
            # and attached to the message.
            for port, text, *rest in action or []:
                images = rest[0] if rest else {}
                for relative, data in images.items():
                    path = self.workspace / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                mailbox.emit(port, text, attachments=list(images))
            yield {"type": "turn_done", "stop_reason": "end_turn", "usage": {}}
        finally:
            self.recorder.leave(self.node)


def _run_counting(graph, script, seeds):
    """Run `graph` with a backend that can answer differently each turn."""
    recorder = Recorder()
    counts: dict = {}
    runner = GraphRunner(
        graph=graph,
        backend_factory=lambda: CountingBackend(script, recorder, counts),
        gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(),
        send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )
    return runner.run(rid=1, seeds=seeds), recorder, counts


def test_a_node_waits_for_every_wired_input_before_it_takes_a_turn():
    """Two edge names arriving is a join, and nothing had to declare it so."""
    graph = GraphSpec(
        nodes={
            "front": _spec("front", can_interact=True),
            "left": _spec("left"),
            "right": _spec("right"),
            "join": _spec("join"),
        },
        edges=(
            # One label leaving twice: both get the same go-ahead.
            Edge("go", "front", "left"), Edge("go", "front", "right"),
            Edge("a", "left", "join"), Edge("b", "right", "join"),
            Edge("both", "join", "front"),
        ),
    ).derive_ports()
    script = {
        "front": lambda n: [("go", "start")] if n == 1 else [("output", "reported")],
        "left": [("a", "L")], "right": [("b", "R")], "join": [("both", "joined")],
    }

    result, _, counts = _run_counting(graph, script, {"front:input": ["x"]})

    # Once, not twice: it waited for the second message rather than taking a turn on
    # the first and again on the other.
    assert counts["join"] == 1
    assert [o["text"] for o in result["outputs"]] == ["reported"]


def test_one_edge_name_from_two_places_gives_the_node_a_turn_on_either():
    """Same label, one port, one queue — so each arrival is its own turn."""
    graph = GraphSpec(
        nodes={
            "front": _spec("front", can_interact=True),
            "left": _spec("left"),
            "right": _spec("right"),
            "sink": _spec("sink"),
        },
        edges=(
            Edge("go", "front", "left"), Edge("go", "front", "right"),
            Edge("work", "left", "sink"), Edge("work", "right", "sink"),
            Edge("noted", "sink", "front"),
        ),
    ).derive_ports()
    script = {
        "front": lambda n: [("go", "start")] if n == 1 else [],
        "left": [("work", "L")], "right": [("work", "R")], "sink": [("noted", "got one")],
    }

    _, recorder, counts = _run_counting(graph, script, {"front:input": ["x"]})

    assert counts["sink"] == 2
    assert sorted(sum((list(f["work"]) for f in recorder.inboxes["sink"]), [])) == ["L", "R"]


def test_a_message_on_an_open_port_gives_a_turn_to_a_node_that_is_also_wired():
    """The outside does not wait for the other ports.

    An interactive node has a wired input from the work it delegated and an open
    one the person speaks on. Taking a turn on the open port alone is the whole of what
    makes it able to answer while the work is still going.
    """
    graph = GraphSpec(
        nodes={
            "operator": _spec("operator", can_interact=True),
            "worker": _spec("worker"),
        },
        edges=(Edge("investigate", "operator", "worker"), Edge("outcome", "worker", "operator")),
    ).derive_ports()
    script = {
        # Speaks on the first turn, and again when the result comes back.
        "operator": lambda n: [("output", "one moment"), ("investigate", "look")] if n == 1
        else [("output", "here it is")],
        "worker": [("outcome", "found it")],
    }

    result, _, counts = _run_counting(graph, script, {"operator:input": ["my order never arrived"]})

    assert counts["operator"] == 2
    assert [o["text"] for o in result["outputs"]] == ["one moment", "here it is"]


def test_feedback_gives_a_node_another_turn_and_the_pass_ends_when_it_settles():
    """A reviewer sending work back is an edge like any other."""
    graph = GraphSpec(
        nodes={
            "drafter": _spec("drafter", can_interact=True),
            "reviewer": _spec("reviewer"),
        },
        edges=(Edge("work", "drafter", "reviewer"), Edge("verdict", "reviewer", "drafter")),
    ).derive_ports()
    script = {
        # Drafts on the way in and again on the revision, then reports.
        "drafter": lambda n: [("work", "a draft")] if n <= 2 else [("output", "good")],
        # Sends it back once, then approves — which is what ends the pass, since
        # the drafter answers an approval by reporting rather than redrafting.
        "reviewer": lambda n: [("verdict", "again please")] if n == 1 else [("verdict", "approved")],
    }

    result, _, counts = _run_counting(graph, script, {"drafter:input": ["write it"]})

    assert counts["drafter"] == 3
    assert counts["reviewer"] == 2
    assert [o["text"] for o in result["outputs"]] == ["good"]


def test_a_turn_reads_the_messages_it_was_given_and_no_others():
    """One turn is one message per port. A backlog gives the node another turn rather
    than arriving all at once, or a node could not tell two items apart."""
    graph = GraphSpec(
        nodes={"fan": _spec("fan", can_interact=True), "sink": _spec("sink")},
        edges=(Edge("item", "fan", "sink"), Edge("noted", "sink", "fan")),
    ).derive_ports()
    script = {
        "fan": lambda n: [("item", "one"), ("item", "two")] if n == 1 else [],
        "sink": [("noted", "ok")],
    }

    _, recorder, counts = _run_counting(graph, script, {"fan:input": ["x"]})

    assert counts["sink"] == 2
    assert [f["item"] for f in recorder.inboxes["sink"]] == [["one"], ["two"]]


# -- the outcome ------------------------------------------------------------

def test_the_run_collects_the_outputs_no_edge_carries_away():
    result, _, _ = _run(_PIPELINE)

    # Only the front door's, because only an interactive task has a port onto
    # the outside. The critic's and the scorer's answers went back to it.
    produced = {(o["node"], o["port"]): o["text"] for o in result["outputs"]}
    assert produced == {("operator", "output"): "all done"}


def test_the_run_keeps_no_archive_of_itself():
    """The result answers the request; the producing node's outbox is the record.

    A directory of past runs would be a second copy of both — going stale as
    soon as a node re-ran, and growing without bound in the meantime.
    """
    from semagentic.supervisor import workspace as workspace_mod

    result, _, _ = _run(_PIPELINE)

    assert "run_dir" not in result
    assert not hasattr(workspace_mod, "jobs_dir")
    assert not workspace_mod.conversations_root().exists()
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

    assert {node for node, _ in events if node} == {"operator", "researcher", "critic", "scorer"}


def test_a_graph_run_streams_agent_lifecycle_transitions_and_completion():
    events = []
    _run(_PIPELINE, graph=_graph(max_parallel=1), events=events)

    assert [(node, event["type"]) for node, event in events] == [
        ("operator", "agent_started"),
        ("operator", "turn_done"),
        ("operator", "agent_finished"),
        ("operator", "work_transitioned"),
        ("researcher", "agent_started"),
        ("researcher", "turn_done"),
        ("researcher", "agent_finished"),
        ("researcher", "work_transitioned"),
        ("researcher", "work_transitioned"),
        ("critic", "agent_started"),
        ("critic", "turn_done"),
        ("critic", "agent_finished"),
        ("critic", "work_transitioned"),
        ("scorer", "agent_started"),
        ("scorer", "turn_done"),
        ("scorer", "agent_finished"),
        ("scorer", "work_transitioned"),
        # The front door takes another turn once both answers are in, and what it puts
        # on its communication port is announced as it happens — that is the
        # workflow speaking to whatever asked it to run.
        ("operator", "turn_done"),
        ("operator", "output"),
        ("operator", "agent_finished"),
        ("", "pass_complete"),
    ]
    transitions = [event for _, event in events if event["type"] == "work_transitioned"]
    assert {event["to_node"] for event in transitions} == {"researcher", "critic", "scorer", "operator"}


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
    supervisor = Root(
        ScriptedBackend(script or _PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(script or _PIPELINE, recorder),
    )
    supervisor.serve()
    return transport.sent, recorder


def test_a_session_cancelled_before_its_runner_exists_runs_no_pass():
    """The stop can reach the session before the pass has made its runner."""
    from semagentic.supervisor.session import Session

    declare_graph(
        {"operator": {"can_interact": True}, "researcher": {}},
        [{"name": "brief", "from": "operator", "to": "researcher"}],
    )
    recorder = Recorder()
    session = Session(
        ScriptedBackend(_PIPELINE, recorder),
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
    )
    session.cancel_workflow()
    result = session.run_graph(1, {"inputs": {"operator:input": "the brief"}}, lambda n, e: None, None)
    session.teardown(1)

    assert recorder.started == []
    assert result["nodes"] == []


def test_check_graph_reports_the_graph_without_running_anything():
    declare_graph(
        {
            "operator": {"can_interact": True},
            "researcher": {},
            "critic": {},
        },
        [
            {"name": "brief", "from": "operator", "to": "researcher"},
            {"name": "draft", "from": "researcher", "to": "critic"},
            {"name": "review", "from": "critic", "to": "operator"},
        ],
    )

    sent, recorder = _through_supervisor({"rid": 1, "method": "check_graph", "params": {}})

    report = sent[0]["result"]
    assert [n["name"] for n in report["nodes"]] == ["critic", "operator", "researcher"]
    assert report["problems"] == []
    assert report["open_inputs"] == ["operator:input"]
    assert report["outputs"] == ["operator:output"]
    assert recorder.started == []


def test_check_graph_names_what_is_wrong_rather_than_raising():
    declare_graph(
        {"operator": {"can_interact": True}, "critic": {}},
        [{"name": "draft", "from": "operator", "to": "nobody"}],
    )

    sent, _ = _through_supervisor({"rid": 1, "method": "check_graph", "params": {}})

    assert sent[0]["ok"] is True                      # answering is not failing
    assert any("nobody" in p for p in sent[0]["result"]["problems"])


def test_run_graph_streams_every_nodes_events_and_returns_the_outcome():
    declare_graph(
        {
            "operator": {"can_interact": True},
            "researcher": {},
            "critic": {},
        },
        [
            {"name": "brief", "from": "operator", "to": "researcher"},
            {"name": "draft", "from": "researcher", "to": "critic"},
            {"name": "review", "from": "critic", "to": "operator"},
        ],
    )

    sent, _ = _through_supervisor(
        {
            "rid": 1,
            "method": "run_graph",
            "params": {"inputs": {"operator:input": "look into Q3"}},
        }
    )

    events = [f["event"] for f in sent if f.get("type") == "event"]
    assert events[0]["type"] == "workflow_prompt"
    assert events[0]["text"] == "look into Q3"
    assert {e["node"] for e in events if e["node"]} == {"operator", "researcher", "critic"}
    assert events[-1]["type"] == "pass_complete"
    result = [f for f in sent if f.get("type") == "result"][-1]["result"]
    assert [o["status"] for o in result["nodes"]] == ["ok", "ok", "ok"]
    assert [o["text"] for o in result["outputs"]] == ["all done"]


@pytest.mark.parametrize(("saved", "overrides", "expected"), [
    ("auto", {}, "auto"), ("ask", {}, "ask"), ("ask", {"permissions": "auto"}, "auto"),
])
def test_run_graph_applies_saved_permissions_to_the_runtime(saved, overrides, expected):
    declare_graph({"researcher": {"can_interact": True}}, permissions=saved)
    _, recorder = _through_supervisor({
        "rid": 1, "method": "run_graph",
        "params": {"inputs": {"researcher:input": "hello"}, "config": overrides},
    })
    assert recorder.permissions == {"researcher": expected}


@pytest.mark.parametrize("approved", [True, False])
def test_child_dispatcher_can_take_an_approval_answer_from_root(approved):
    dispatcher = Dispatcher(SimpleNamespace(gateway=None))
    requested = threading.Event()
    frames, answers = [], []

    def publish(frame):
        frames.append(frame)
        requested.set()

    dispatcher.workflow_approval_sink = publish
    turn = threading.Thread(target=lambda: answers.append(
        dispatcher._approval_callback(7, "CodeTool__multiply", {"a": 2, "b": 3}, "researcher")
    ), daemon=True)
    turn.start()
    try:
        assert requested.wait(1) and turn.is_alive()
        frame = frames[0]
        assert frame["type"] == "workflow_approval" and frame["rid"] == 7
        decision = {"approval_id": frame["event"]["approval_id"], "approved": approved}
        dispatcher.submit({"method": "approval_decision", "params": decision})
        turn.join(timeout=1)
        assert answers == [approved]
    finally:
        dispatcher._stopping = True
        turn.join(timeout=1)


def test_a_failed_node_marks_the_workflow_failed_for_reconnect():
    declare_graph({"researcher": {"can_interact": True}})
    script = {"researcher": ProviderError("provider unavailable")}
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}},
        {"rid": 2, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Root(
        ScriptedBackend(script, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(script, recorder),
    )
    supervisor.serve()

    attached = [frame for frame in transport.sent if frame.get("rid") == 2][0]
    assert attached["result"]["workflow_status"] == "failed"


def test_run_graph_takes_one_input_value_without_a_list_around_it():
    declare_graph({"researcher": {"can_interact": True}})

    sent, recorder = _through_supervisor(
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}}
    )

    assert sent[-1]["ok"] is True
    assert recorder.inboxes["researcher"]["input"] == ["one"]


def test_a_successful_interactive_pass_waits_for_the_next_user_input():
    declare_graph({"researcher": {"can_interact": True}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}},
        {"rid": 2, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Root(
        ScriptedBackend(_PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, recorder),
    )

    supervisor.serve()

    attached = [frame for frame in transport.sent if frame.get("rid") == 2][0]
    assert attached["result"]["workflow_status"] == "waiting_for_input"


def test_ending_a_workflow_closes_its_active_view_for_reconnect():
    declare_graph({"researcher": {"can_interact": True}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}},
        {"rid": 2, "method": "end_workflow", "params": {}},
        {"rid": 3, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Root(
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


def test_ending_an_inactive_workflow_clears_persisted_node_history():
    declare_graph({"researcher": {"can_interact": True}})
    workspace = node_workspace("researcher")
    workspace.mkdir(parents=True, exist_ok=True)
    write_history(workspace, [{"role": "user", "content": [{"type": "text", "text": "stale"}]}])
    transport = _ScriptedTransport([{"rid": 1, "method": "end_workflow", "params": {}}])
    supervisor = Root(
        ScriptedBackend(_PIPELINE, Recorder()),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend(_PIPELINE, Recorder()),
    )

    supervisor.serve()

    assert read_history(workspace) == []


def test_a_teardown_told_not_to_forget_keeps_persisted_node_history():
    """What freezing a channel conversation relies on: its child stops, its nodes' history stays."""
    from semagentic.supervisor.session import Session

    declare_graph({"researcher": {"can_interact": True}})
    workspace = node_workspace("researcher")
    workspace.mkdir(parents=True, exist_ok=True)
    write_history(workspace, [{"role": "user", "content": [{"type": "text", "text": "kept"}]}])
    closed = []
    session = Session(ScriptedBackend(_PIPELINE, Recorder()), gateway=FakeGateway())
    session._graph_runner = SimpleNamespace(close=closed.append)

    session.teardown(1, forget=False)

    assert closed == [1]
    assert [m["content"][0]["text"] for m in read_history(workspace)] == ["kept"]


def test_multiple_prompts_share_one_workflow_chat_transcript():
    declare_graph({"researcher": {"can_interact": True}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}},
        {"rid": 2, "method": "run_graph", "params": {"inputs": {"researcher:input": "two"}}},
        {"rid": 3, "method": "attach", "params": {"after": 0}},
    ])
    supervisor = Root(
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
    assert len(recorder.sessions) == 1


def test_each_workflow_turn_streams_events_on_its_own_request_id():
    declare_graph({"researcher": {"can_interact": True}})
    recorder = Recorder()
    transport = _ScriptedTransport([
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "one"}}},
        {"rid": 2, "method": "run_graph", "params": {"inputs": {"researcher:input": "two"}}},
    ])
    supervisor = Root(
        ScriptedBackend({"researcher": [("output", "reply")]}, recorder),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=lambda: ScriptedBackend({"researcher": [("output", "reply")]}, recorder),
    )

    supervisor.serve()

    outputs = [
        frame for frame in transport.sent
        if frame.get("type") == "event" and frame.get("event", {}).get("type") == "output"
    ]
    assert [frame["rid"] for frame in outputs] == [1, 2]


def test_a_graph_that_is_waiting_for_its_first_prompt_is_ready_and_keeps_serving():
    declare_graph({"researcher": {"can_interact": True}})

    sent, recorder = _through_supervisor({"rid": 1, "method": "run_graph", "params": {}})

    events = [f["event"] for f in sent if f.get("type") == "event"]
    assert events and events[-1]["type"] == "pass_complete"
    assert sent[-1]["ok"] is True
    assert sent[-1]["result"]["status"] == "ready"
    assert sent[-1]["result"]["detail"] == "waiting for input"
    assert recorder.started == []


class EndingBackend(ScriptedBackend):
    """A runtime that is gone once a turn fails, as one that reported a fatal error is."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gone = False

    def run_turn(self, rid: int, prompt: str):
        try:
            yield from super().run_turn(rid, prompt)
        except EigenError:
            self.gone = True
            raise

    def ended(self) -> bool:
        return self.gone


def test_a_node_whose_runtime_ended_gets_a_new_one_on_its_next_turn():
    def researcher(n):
        if n == 1:
            raise FatalError("unknown: ConnectionResetError(104, 'Connection reset by peer')")
        return [("draft", "the draft")]

    script = {**_PIPELINE, "operator": lambda n: [("brief", "go")] if n <= 2 else [("output", "done")],
              "researcher": researcher}
    graph = _graph()
    recorder = Recorder()
    gateway = FakeGateway()
    built = []

    def factory():
        backend = EndingBackend(script, recorder)
        built.append(backend)
        return backend

    runner = GraphRunner(
        graph=graph, backend_factory=factory, gateway=gateway,
        config_for=lambda spec: AgentConfig(), send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )

    first = runner.run(rid=1, seeds={"operator:input": ["plan it"]})
    dead = runner.runtimes["researcher"]
    second = runner.run(rid=2, seeds={"operator:input": ["again"]})

    assert {n["node"]: n["status"] for n in first["nodes"]}["researcher"] == "failed"
    assert {n["node"]: n["status"] for n in second["nodes"]}["researcher"] == "ok"
    assert runner.runtimes["researcher"] is not dead
    assert [b.node for b in built].count("researcher") == 2
    # What the dead runtime was granted is ended with it.
    assert dead.session_id not in gateway.live
    runner.close(rid=3)


def test_a_graph_run_requires_a_backend_factory_for_retained_node_runtimes():
    """One backend cannot host the distinct retained runtimes of a workflow."""
    declare_graph(
        {
            "operator": {"can_interact": True},
            "researcher": {},
            "critic": {},
            "scorer": {},
            "operator": {"can_interact": True},
        },
        [
            {"name": "brief", "from": "operator", "to": "researcher"},
            {"name": "draft", "from": "researcher", "to": "critic"},
            {"name": "draft", "from": "researcher", "to": "scorer"},
            {"name": "review", "from": "critic", "to": "operator"},
            {"name": "score", "from": "scorer", "to": "operator"},
        ],
        max_parallel=4,
    )
    recorder = Recorder()
    transport = _ScriptedTransport(
        [{"rid": 1, "method": "run_graph", "params": {"inputs": {"operator:input": "b"}}}]
    )
    Root(
        ScriptedBackend(_PIPELINE, recorder),
        transport=transport,
        gateway=FakeGateway(),
    ).serve()

    result = [frame for frame in transport.sent if frame.get("type") == "result"][-1]
    assert result["ok"] is False
    assert "requires a backend factory" in result["error"]
    assert recorder.started == []


# -- a conversation's queue and a task that failed ---------------------------


class InboxBackend(ScriptedBackend):
    """Records what every turn of a node was given, not only its first."""

    def run_turn(self, rid: int, prompt: str):
        mailbox = Mailbox(self.workspace, self.node)
        spec = read_node_spec(self.workspace)
        self.recorder.turns = getattr(self.recorder, "turns", [])
        self.recorder.turns.append((self.node, {
            port: [mailbox.text_of(e, port) for e in mailbox.inbox(port)] for port in spec.input_names()
        }))
        yield from super().run_turn(rid, prompt)


def _desk_graph() -> GraphSpec:
    """A front door that briefs two workers and needs both of their plans back."""
    return GraphSpec(
        nodes={"desk": _spec("desk", can_interact=True), "alpha": _spec("alpha"), "beta": _spec("beta")},
        edges=(
            Edge("brief_a", "desk", "alpha"),
            Edge("brief_b", "desk", "beta"),
            Edge("plan_a", "alpha", "desk"),
            Edge("plan_b", "beta", "desk"),
        ),
    ).derive_ports()


def _desk_runner(script, recorder):
    graph = _desk_graph()
    counts: dict = {}
    return GraphRunner(
        graph=graph, backend_factory=lambda: InboxBackend(script, recorder, None, counts),
        gateway=FakeGateway(), config_for=lambda spec: AgentConfig(), send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )


def test_a_task_whose_turn_failed_takes_another_on_the_next_message_that_reaches_it():
    def desk(n):
        if n == 1:
            return [("brief_a", "go"), ("brief_b", "go")]
        if n == 2:
            raise ProviderError("the tool gateway closed the connection")
        return [("output", "both plans")]

    graph = GraphSpec(
        nodes={"desk": _spec("desk", can_interact=True), "alpha": _spec("alpha"), "beta": _spec("beta")},
        edges=(
            Edge("brief_a", "desk", "alpha"),
            Edge("brief_b", "desk", "beta"),
            Edge("plan", "alpha", "desk"),
            Edge("plan", "beta", "desk"),
        ),
    ).derive_ports()
    script = {"desk": desk, "alpha": [("plan", "plan A")], "beta": [("plan", "plan B")]}

    result, _, _ = _run(script, graph=graph, seeds={"desk:input": ["plan a trip"]})

    assert {o["node"]: o["status"] for o in result["nodes"]}["desk"] == "ok"
    assert [o["text"] for o in result["outputs"]] == ["both plans"]


def test_a_message_still_queued_when_a_pass_ends_is_read_in_the_next_pass():
    def desk(n):
        return [("brief_a", "go"), ("brief_b", "go")] if n == 1 else [("output", "done")]

    def beta(n):
        if n == 1:
            raise ProviderError("model server unreachable")
        return [("plan_b", "plan B")]

    recorder = Recorder()
    runner = _desk_runner({"desk": desk, "alpha": [("plan_a", "plan A")], "beta": beta}, recorder)

    runner.run(rid=1, seeds={"desk:input": ["plan a trip"]})
    # Beta failed, so the desk could not take a turn on alpha's plan alone.
    runner.run(rid=2, seeds={"desk:input": ["any news?"]})
    runner.close(rid=3)

    second = [inbox for node, inbox in recorder.turns if node == "desk"][1]
    assert second["input"] == ["any news?"]
    assert second["plan_a"] == ["plan A"]


def test_ending_a_conversation_empties_its_queue_and_freezing_it_does_not():
    from semagentic.supervisor.session import Session
    from semagentic.supervisor.workspace import node_queue

    declare_graph({"researcher": {"can_interact": True}})
    waiting = node_queue("researcher", "input")
    waiting.mkdir(parents=True)
    (waiting / "0001.json").write_text("{}", encoding="utf-8")
    session = Session(ScriptedBackend(_PIPELINE, Recorder()), gateway=FakeGateway())

    session._graph_runner = SimpleNamespace(close=lambda rid: None)
    session.end_workflow(1, forget=False)
    assert (waiting / "0001.json").is_file()

    session._graph_runner = SimpleNamespace(close=lambda rid: None)
    session.end_workflow(2, forget=True)
    assert not waiting.exists()


def test_a_task_that_finished_without_sending_anything_is_reported_failed():
    class SilentBackend(ScriptedBackend):
        def run_turn(self, rid: int, prompt: str):
            if self.node == "researcher":
                yield {"type": "turn_done", "stop_reason": "sent_nothing", "usage": {}}
                return
            yield from super().run_turn(rid, prompt)

    graph = _graph()
    recorder = Recorder()
    runner = GraphRunner(
        graph=graph, backend_factory=lambda: SilentBackend(_PIPELINE, recorder), gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(), send=lambda n, e: None, max_parallel=graph.settings.max_parallel,
    )

    result = runner.run(rid=1, seeds={"operator:input": ["the brief"]})
    runner.close(rid=2)

    researcher = {o["node"]: o for o in result["nodes"]}["researcher"]
    assert researcher["status"] == "failed"
    assert "without answering" in researcher["detail"]


def test_a_task_cut_off_at_its_output_limit_is_reported_failed_with_the_limit():
    class CutOffBackend(ScriptedBackend):
        def run_turn(self, rid: int, prompt: str):
            if self.node == "researcher":
                yield {"type": "turn_done", "stop_reason": "max_tokens", "usage": {}}
                return
            yield from super().run_turn(rid, prompt)

    graph = _graph()
    recorder = Recorder()
    runner = GraphRunner(
        graph=graph, backend_factory=lambda: CutOffBackend(_PIPELINE, recorder), gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(max_tokens=8192), send=lambda n, e: None,
        max_parallel=graph.settings.max_parallel,
    )

    result = runner.run(rid=1, seeds={"operator:input": ["the brief"]})
    runner.close(rid=2)

    researcher = {o["node"]: o for o in result["nodes"]}["researcher"]
    assert researcher["status"] == "failed"
    assert "8192" in researcher["detail"]


# -- images ---------------------------------------------------------------------

_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def test_an_image_a_node_sends_is_stored_once_and_delivered_by_reference():
    media_id = hashlib.sha256(_PNG).hexdigest()
    script = dict(_PIPELINE, researcher=[("draft", "the route:\n![route](media/route.png)", {"media/route.png": _PNG})])

    _, recorder, _ = _run(script)

    assert (media_root() / (media_id + ".png")).read_bytes() == _PNG
    # Both consumers of the one message are handed the reference, not a path
    # into a workspace that is not theirs.
    for consumer in ("critic", "scorer"):
        (text,) = next(iter(recorder.inboxes[consumer].values()))
        assert f"![route](media:{media_id})" in text
        assert MediaStore(media_root()).holds(consumer) == {media_id}


def test_an_output_names_the_images_it_carries():
    media_id = hashlib.sha256(_PNG).hexdigest()
    script = dict(_PIPELINE, operator=lambda n: (
        [("brief", "look into Q3")] if n == 1 else [("output", "![the map](media/map.png)", {"media/map.png": _PNG})]
    ))

    result, _, _ = _run(script)

    (output,) = result["outputs"]
    assert output["text"] == f"![the map](media:{media_id})"
    assert output["attachments"] == [{"id": media_id, "content_type": "image/png", "size": len(_PNG), "alt": "the map"}]
