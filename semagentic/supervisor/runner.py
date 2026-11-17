"""Running a graph: giving nodes their turns, and carrying messages along the edges.

The supervisor's part in a pass is to start it, give each node a turn once its ports
hold what it needs, and collect what came out. It does not do any node's work —
every node runs in a sandbox, and this process only ever holds the two ends of
an edge.

**A node takes a turn when its messages have arrived.** A turn is one round of
its work: it is given messages, works on them, and what it produced is collected.
There is no order to walk. A node takes a turn when all of its wired input ports
hold a message; a message on an open port gives it a turn on its own, because an
open port is the outside speaking, and the outside does not wait for the other
ports. Both are read off the wiring — the author declares neither — and a node
with no inputs at all takes one turn, at the start, because nothing will ever
arrive to give it another.

**A runner runs part of the graph.** A conversation runs every task outside the
chains, and a scheduled run runs one chain (``GraphSpec.chain``). The two share
no edge, so neither part ever waits on a message from the other. A chain's pass
starts with its scheduled task, which has no inputs and is handed the
schedule's text as its first turn.

**A node may take many turns in one pass.** That is what makes feedback
ordinary: a reviewer sending work back to a drafter is an edge like any other,
and the drafter takes another turn. Each turn takes one message per port and those
messages are gone, which is what keeps a cycle from going round on work it has
already done. Nothing else bounds a cycle: a loop whose condition is never met
keeps taking turns until the workflow or the server is stopped.

**The pass ends when no node can take a turn.** Not when every node has run: with a
cycle there is no such moment, and without one the two agree anyway.

**An edge is a copy between two workspaces, by way of a queue.** A turn's
outbox is harvested and each envelope parked where its consumer will pick it up.
The queue is outside every mount point because a producer may take another turn before
its consumer does, and preparing it for that empties the outbox a reference
would have pointed into. Two edges under one name is fan-out, and each consumer
gets its own copy, so nothing a consumer does can affect what its siblings read.
This process is the only one that touches both workspaces; the two sandboxes
never address each other (architecture §1.5, §1.6 rule 4).

**A node owns one session for the run.** Its id, token and gateway grant are
registered before its first turn and revoked after the graph run ends. A node
can therefore receive follow-up work without rebuilding its runtime or losing
its in-memory conversation.

**A failed node stops taking turns; nothing is skipped.** What made it fail is still
true, so it is not offered again. Its consumers are not marked anything: they
were never scheduled, and a node waiting for a message that never came is the
ordinary state of a node with nothing to do.
"""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional

from ..config import AgentConfig
from ..graph.envelope import Envelope, read_envelope, write_envelope
from ..graph.layout import outbox_dir
from ..graph.mailbox import Mailbox
from ..graph.spec import GraphSpec, NodeSpec
from ..runtime.agent import MAX_TOKENS, SENT_NOTHING, Approver
from ..runtime.errors import EigenError, GraphError, error_code
from ..runtime.providers import build_provider
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import SandboxBackend
from .models import remember_model
from .channel_store import rendering_for_input
from .media import MediaStore
from .workspace import (
    media_root,
    node_queue,
    node_workspace,
    prepare_node_workspace,
    published_mount,
    publishing_dir,
    queue_root,
    source_mount,
)

def clear_queue() -> None:
    """Empty every node's queue. Done when a conversation ends, not between its passes.

    The queue is the conversation's: a message still waiting when a pass ends,
    such as a result for a task whose last turn failed, is the next pass's
    input too.
    """
    root = queue_root()
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


def _enqueue(
    node: str, port: str, envelope: Envelope, source: Optional[Path] = None, source_root: Optional[Path] = None
) -> None:
    """Park one message where ``node`` will pick it up on ``port``.

    ``source`` is the producer's outbox directory, and ``source_root`` the
    producer's workspace: the payload is read below it without following a link,
    because the producer can put one there. A message the run itself supplies
    has no source.

    The payload is copied now rather than referenced where it lies. The producer
    may take another turn before its consumer does, and preparing it for that empties
    the outbox any reference would have pointed into.
    """
    payload = envelope.read_payload(source, source_root) if source is not None and source_root is not None else None
    # The queue is the supervisor's own folder, outside every mount, so it is
    # created here; what is below it is written as anything else is.
    root = queue_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise GraphError(f"could not create the message queue at {root}: {e}", code="supervisor.runner.could_not_create_message")
    write_envelope(node_queue(node, port), envelope, payload=payload, root=root)


def _payload_beside(path: Path, envelope: Envelope) -> Optional[Path]:
    """The file holding ``envelope``'s payload, if it has one on disk."""
    return envelope.payload_path(path.parent)


OK = "ok"
FAILED = "failed"


def mint_session_id() -> str:
    return uuid.uuid4().hex


def mint_session_token() -> str:
    """A bearer token for one session.

    Opaque and unguessable, because it is the only thing that will distinguish
    one sandbox's calls from another's once the gateway is reachable over a
    socket rather than a pipe whose only writer is this process. With several
    nodes running at once there is more than one sandbox calling, which is
    exactly the case it exists for.
    """
    return os.urandom(32).hex()


def with_gateway_app(event, gateway, session_id: Optional[str], rid: int):
    """``event`` with its interactive app as the gateway holds it, or with none.

    A runtime's events are written inside its sandbox, so the ``app`` on one is
    only a claim. The gateway gives the sandbox an id for each app it keeps and
    gives the app itself only over its pipe, so the id is all that is read off
    the event. What reaches root and the browser is the gateway's copy, taken
    for this node's own session.
    """
    if not isinstance(event, dict) or "app" not in event:
        return event
    event = dict(event)
    claimed = event.pop("app")
    if (
        event.get("type") != "tool_result" or event.get("is_error")
        or not isinstance(claimed, dict) or not isinstance(claimed.get("id"), str)
        or session_id is None
    ):
        return event
    try:
        event["app"] = gateway.take_mcp_app(session_id, claimed["id"], rid)
    except EigenError as e:
        event["app"] = {"error": str(e)}
    return event


@dataclass
class NodeOutcome:
    """What became of one node in one run."""

    name: str
    status: str
    detail: str = ""
    turns: int = 0
    produced: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "node": self.name,
            "status": self.status,
            "detail": self.detail,
            "turns": self.turns,
            "produced": self.produced,
        }


@dataclass
class NodeRuntime:
    """A live node backend and the grants that make that backend usable."""

    backend: SandboxBackend
    session_id: str
    proxy_token: str
    network: Optional[str]


class GraphRunner:
    """One run of one graph."""

    def __init__(
        self,
        graph: GraphSpec,
        backend_factory: Callable[[], SandboxBackend],
        gateway,
        config_for: Callable[[NodeSpec], AgentConfig],
        send: Callable[[str, dict], None],
        approver: Optional[Callable[[str], Approver]] = None,
        max_parallel: Optional[int] = None,
        proxy=None,
        tasks: Optional[Iterable[str]] = None,
    ):
        self.graph = graph
        # The tasks this runner gives turns to. The rest of the graph is read, for the
        # edges and the checks, but nothing outside these runs.
        self.tasks: FrozenSet[str] = frozenset(graph.nodes if tasks is None else tasks)
        # The tasks this runner gives turns to that publish, which are the ones given a
        # folder to publish in.
        self.publishers: FrozenSet[str] = graph.publishing_tasks() & self.tasks
        # The tasks a pass gives a turn of their own, apart from any message on
        # their ports, and the text of that turn: a scheduled task when its
        # schedule comes due, or a task listening to one that has just published.
        # Each is taken by that task's next turn.
        self._openings: Dict[str, str] = {}
        self.backend_factory = backend_factory
        self.gateway = gateway
        self.proxy = proxy
        self.config_for = config_for
        self.send = send
        self.approver = approver
        self.max_parallel = max(1, int(max_parallel or graph.settings.max_parallel))
        self.outcomes: Dict[str, NodeOutcome] = {}
        # Which nodes have taken a turn at all, which is the whole of what a node with
        # no input ports waits for.
        self.had_a_turn: set = set()
        # Sink output as it is produced. Collected here rather than read out of
        # the outboxes at the end: a node takes more than one turn in a pass and its
        # outbox holds only the last turn's, so the end is too late to look.
        self.produced_outputs: List[dict] = []
        # Backends are retained by node, not turn. One node has one workspace
        # and one conversation, so concurrent turns of it are already ruled
        # out by ``_ready``.
        self.runtimes: Dict[str, NodeRuntime] = {}
        # Set by :meth:`cancel` and never cleared: a runner whose workflow was
        # stopped runs nothing more. ``_in_turn`` names the nodes whose runtime
        # is in a turn now, which are the ones a cancel has to stop. Both are
        # read and written under ``_cancel_lock``, so a node either sees the
        # cancel before its turn starts or is stopped by it.
        self._cancelled = False
        self._in_turn: set = set()
        self._cancel_lock = threading.Lock()

    # -- the run -----------------------------------------------------------

    def run(self, rid: int, seeds: Dict[str, List[str]], openings: Optional[Dict[str, str]] = None) -> dict:
        """Run every node the graph can reach, and return what came out.

        ``openings`` are the tasks this pass starts with a turn of their own,
        and the text each is given: a scheduled pass's scheduled task, or the
        tasks listening to a task that has just published. Such a task takes a turn
        whether or not anything waits on its ports.
        """
        self._begin_pass()
        # The run's own arguments first. A mistyped endpoint here is the user's
        # command being wrong rather than their graph, and checking the graph
        # first would report a missing input instead of the typo that caused it.
        self._check_seeds(seeds)
        openings = dict(openings or {})
        for task in sorted(openings):
            if task not in self.tasks:
                raise GraphError(f"'{task}' is not a task this pass can start with", code="supervisor.runner.not_task_pass_can")
        self._openings = openings

        # A graph that has not yet been given its first input is not a broken
        # graph: it is a graph waiting for the first prompt or intake event.
        # The initial state is therefore "ready" rather than "running".
        if not seeds and not openings:
            run_id = uuid.uuid4().hex[:12]
            result = {
                "run_id": run_id,
                "status": "ready",
                "nodes": [],
                "outputs": {},
                "detail": "waiting for input",
            }
            self.send("", {"type": "pass_complete", "result": result})
            return result

        problems = self.graph.problems(seeded=tuple(seeds))
        if problems:
            raise GraphError("this workflow cannot run:\n  " + "\n  ".join(problems), code="supervisor.runner.workflow_cannot_run")

        # Names this run in the result, so a caller showing several can tell
        # them apart. Nothing on disk is keyed by it.
        run_id = uuid.uuid4().hex[:12]

        # What an earlier pass of this conversation left queued is kept, so a
        # result that reached a task after its turn failed is read now.
        self._sow(seeds)

        self._schedule(rid)

        result = {
            "run_id": run_id,
            "nodes": [self.outcomes[name].to_dict() for name in sorted(self.outcomes)],
            "outputs": self._collect(),
        }
        self.send("", {"type": "pass_complete", "result": result})
        return result

    def close(self, rid: Optional[int]) -> None:
        """Release the node runtimes retained for this workflow."""
        self._stop_runtimes(rid)

    def cancel(self) -> None:
        """Stop the pass that is running, from another thread.

        No node takes a turn after this, and each node in a turn has its runtime
        stopped where it stands. The thread running the pass then reads the end
        of that runtime's output, the node fails, and the pass ends with no node
        left to take one. The turn that was cut short is not remembered: a runtime
        writes its memory when a turn ends, and this one did not end. Earlier
        turns are already on disk.

        The runtimes are stopped but not released. :meth:`close` still does
        that, and ends their gateway and proxy sessions.
        """
        with self._cancel_lock:
            self._cancelled = True
            busy = [self.runtimes[name] for name in self._in_turn if name in self.runtimes]
        for runtime in busy:
            runtime.backend.cancel()

    def _begin_pass(self) -> None:
        """Reset per-pass bookkeeping without discarding retained runtimes."""
        self.outcomes = {}
        self.had_a_turn = set()
        self.produced_outputs = []

    def _check_seeds(self, seeds: Dict[str, List[str]]) -> None:
        """Every input a pass supplies has to be an open input of some node.

        A wired port is not one of them. The graph promised to fill it from
        inside, and a pass filling it too would be a second producer nobody
        drew.
        """
        open_now = set(self.graph.open_inputs())
        for endpoint in seeds:
            if endpoint not in open_now:
                where = ", ".join(sorted(open_now)) or "none"
                raise GraphError(
                    f"nothing in this workflow has an open input at '{endpoint}' "
                    f"(it has: {where})", code="supervisor.runner.nothing_workflow_open_input"
                )

    def _sow(self, seeds: Dict[str, List[str]]) -> None:
        """Queue what the pass itself supplies for the graph's open inputs."""
        for endpoint, values in seeds.items():
            name, _, port = endpoint.partition(":")
            for seq, value in enumerate(values, start=1):
                # Attributed to the pass rather than to a node, because that is
                # what it is: a consumer reading two envelopes on one port can
                # tell which came from upstream and which the pass supplied.
                _enqueue(name, port, Envelope.new(node="run", port=port, seq=seq, text=value))

    def _schedule(self, rid: int) -> None:
        """Give nodes turns as their messages arrive, several at a time.

        **A node takes a turn when its messages have arrived.** There is no order to
        walk: a node with wired inputs takes a turn once every one of them holds a
        message, and a node with a message on an open port takes one on that alone.
        Both fall out of the wiring, so nothing declares which it is.

        **A node may take many turns in one pass.** That is what makes feedback
        ordinary — a reviewer sending work back to a drafter is an edge like any
        other, and the drafter takes another turn. Each turn picks up one message per
        port and those messages are gone, which is what keeps a cycle from going
        round on work it has already done.

        **The pass ends when no node can take a turn.** Not when every node has run:
        with a cycle in the graph there is no such moment, and without one the
        two conditions agree anyway.
        """
        turns: Dict[str, int] = {name: 0 for name in self.tasks}
        running: Dict[Future, str] = {}

        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            while True:
                for name in self._ready(turns, set(running.values())):
                    if len(running) >= self.max_parallel or self._cancelled:
                        break
                    turns[name] += 1
                    taken = self._take(name)
                    running[pool.submit(self._take_turn, rid, self.graph.nodes[name], taken)] = name

                if not running:
                    # Nothing in flight and nothing ready: every queue that is
                    # still occupied is waiting on a port that will never fill.
                    break

                finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in finished:
                    name = running.pop(future)
                    self._settle(name, future, turns[name])

    def _ready(self, turns: Dict[str, int], busy: set) -> List[str]:
        """The nodes that may take a turn now, in a stable order.

        A node already running is passed over rather than queued behind itself:
        one node is one workspace and one session, so a second turn would be
        two runtimes writing the same mailbox.
        """
        ready = []
        for name in sorted(self.tasks):
            if name in busy:
                continue
            if self._can_take_turn(name):
                ready.append(name)
        return ready

    def _can_take_turn(self, name: str) -> bool:
        """Whether ``name`` has what it needs to run.

        The three cases are the rule for taking a turn, and each is read off the wiring
        rather than off anything the author declared:

        * a message waiting on an open port gives the node a turn on its own, because
          an open port is the outside speaking and the outside does not wait;
        * otherwise every wired input port must hold a message, which is what
          makes a node with two suppliers a join and a node with one a relay;
        * a node with no input ports at all takes one turn, at the start, because
          nothing will ever arrive to give it another.

        Before all three, a turn the pass gave the task itself (``openings``)
        starts it, the way a message on an open port does.
        """
        spec = self.graph.nodes[name]
        open_ports = {p.name for p in spec.open_inputs()}
        wired = [p.name for p in spec.inputs if p.name not in open_ports]

        if name in self._openings:
            return True
        if any(self._queued(name, port) for port in open_ports):
            return True
        if wired:
            return all(self._queued(name, port) for port in wired)
        return not open_ports and name not in self.had_a_turn

    def _queued(self, name: str, port: str) -> List[Path]:
        """The messages waiting for ``name`` on ``port``, oldest first."""
        directory = node_queue(name, port)
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.glob("*.json") if p.is_file())

    def _take(self, name: str) -> Dict[str, List[Envelope]]:
        """Move one message per occupied port out of the queue and into the node.

        The node's mailbox is emptied first, so what it reads is this turn's and
        not the last one's leavings. Everything still queued stays queued, which
        is how a port with a backlog gives the node another turn rather than handing it
        the backlog all at once.
        """
        spec = self.graph.nodes[name]
        workspace = node_workspace(name)
        prepare_node_workspace(spec, self.graph.settings)
        mailbox = Mailbox(workspace, name)

        taken: Dict[str, List[Envelope]] = {}
        for port in spec.input_names():
            waiting = self._queued(name, port)
            if not waiting:
                continue
            path = waiting[0]
            envelope = read_envelope(path, root=queue_root())
            payload = _payload_beside(path, envelope)
            mailbox.deliver(envelope, port, envelope.read_payload(path.parent, queue_root()))
            MediaStore(media_root()).give(name, [m.get("id") for m in envelope.media if isinstance(m.get("id"), str)])
            taken.setdefault(port, []).append(envelope)
            path.unlink(missing_ok=True)
            if payload is not None:
                payload.unlink(missing_ok=True)
        return taken

    def _settle(self, name: str, future: Future, turns: int) -> None:
        """Record what a turn did, and queue what it produced.

        A node that failed is recorded as failed, and takes another turn if a message
        is waiting for it, so a failure such as a dropped connection does not
        strand what arrives after it. Each turn takes the messages it was
        given, so a node that keeps failing uses its messages up rather than
        looping.
        """
        self.had_a_turn.add(name)
        try:
            produced = future.result()
        except EigenError as e:
            # A runtime stopped by a cancel reports only that its output ended,
            # which would read as a crash.
            detail = "the workflow was stopped" if self._cancelled else str(e)
            code = "runner.workflow_stopped" if self._cancelled else error_code(e)
            self.outcomes[name] = NodeOutcome(name=name, status=FAILED, detail=detail, turns=turns)
            self.send(name, {"type": "agent_finished", "status": FAILED, "detail": detail, "code": code})
            return

        previous = self.outcomes.get(name)
        counts = dict(previous.produced) if previous else {}
        for port, envelopes in produced.items():
            if envelopes:
                counts[port] = counts.get(port, 0) + len(envelopes)
        self.outcomes[name] = NodeOutcome(name=name, status=OK, produced=counts, turns=turns)

        self._store_media(name, produced)
        self._keep_outputs(name, produced)
        self._deliver(name, produced)
        self.send(name, {"type": "agent_finished", "status": OK})
        for edge in self.graph.edges_from(name):
            if produced.get(edge.name):
                self.send(name, {"type": "work_transitioned", "to_node": edge.target})

    def _store_media(self, name: str, produced: Dict[str, List[Envelope]]) -> None:
        """Store the images each message names, before anything reads the messages.

        Done once, here, so the copy each consumer is queued and the output the
        user is shown carry the same references.
        """
        store = MediaStore(media_root())
        workspace = node_workspace(name)

        def warn(text: str) -> None:
            self.send(name, {"type": "notice", "text": text})

        for envelopes in produced.values():
            for envelope in envelopes:
                store.collect(name, workspace, envelope, warn)

    def _deliver(self, name: str, produced: Dict[str, List[Envelope]]) -> None:
        """Queue what a turn produced for everything it feeds.

        The payload is copied out of the producer's outbox now rather than
        referenced where it lies. The producer may take another turn before its consumer
        does, and preparing it for that empties the outbox the reference would
        have pointed into.
        """
        source_workspace = node_workspace(name)
        for edge in self.graph.edges_from(name):
            for envelope in produced.get(edge.name) or []:
                _enqueue(
                    edge.target,
                    edge.name,
                    envelope,
                    outbox_dir(source_workspace, edge.name),
                    source_workspace,
                )


    # -- one node ----------------------------------------------------------

    def _take_turn(
        self, rid: int, spec: NodeSpec, taken: Dict[str, List[Envelope]]
    ) -> Dict[str, List[Envelope]]:
        """One turn of one node.

        ``taken`` is what this turn was given, already in the node's inbox. It
        is passed rather than re-read so the record of a turn and the messages
        it consumed are the same thing.
        """
        prompt = self._openings.pop(spec.name, "")
        return self._run_node(rid, spec, prompt)

    def _run_node(self, rid: int, spec: NodeSpec, prompt: str = "") -> Dict[str, List[Envelope]]:
        """Run one turn in this node's retained sandbox and harvest its output."""
        workspace = node_workspace(spec.name)
        mailbox = Mailbox(workspace, spec.name)

        runtime = self.runtimes.get(spec.name)
        if runtime is not None and runtime.backend.ended():
            # A runtime that failed fatally, or crashed, takes no more turns.
            # The node's memory is in its workspace, so the runtime started in
            # its place carries on the node's conversation.
            self._release(self.runtimes.pop(spec.name), rid)
            runtime = None
        if runtime is None:
            runtime = self._start_runtime(rid, spec, workspace)
            self.runtimes[spec.name] = runtime
            self.send(spec.name, {"type": "agent_started"})
        with self._cancel_lock:
            if self._cancelled:
                raise GraphError("the workflow was stopped", code="supervisor.runner.workflow_stopped")
            self._in_turn.add(spec.name)
        stop_reason = None
        try:
            for event in runtime.backend.run_turn(rid, prompt):
                event = with_gateway_app(event, self.gateway, runtime.session_id, rid)
                self.send(spec.name, event)
                if isinstance(event, dict) and event.get("type") == "turn_done":
                    stop_reason = event.get("stop_reason")
        finally:
            with self._cancel_lock:
                self._in_turn.discard(spec.name)

        if stop_reason == SENT_NOTHING:
            # A failure: the task that sent it the message is left waiting for
            # an answer that will not come.
            raise GraphError("finished without answering: it did not call Emit, even after a reminder", code="supervisor.runner.finished_without_answering_did")
        if stop_reason == MAX_TOKENS and spec.output_names():
            # The same failure, but one the author can fix, so the setting is named.
            raise GraphError(
                f"finished without answering: the response reached the output limit of "
                f"{self.config_for(spec).max_tokens} tokens before it called Emit. Raise "
                "Default output tokens under More options (max_tokens in the task's spec)", code="supervisor.runner.finished_without_answering_response"
            )
        return mailbox.harvest(spec.output_names())

    def _allow_model_host(self, spec: NodeSpec, cfg) -> None:
        """Let this node's model through the egress proxy."""
        if self.proxy is not None:
            self.proxy.allow_provider_url(build_provider(cfg.model, cfg).base_url)

    def _start_runtime(self, rid: int, spec: NodeSpec, workspace: Path) -> NodeRuntime:
        cfg = self.config_for(spec)
        remember_model(cfg.model)
        cfg.working_dir = str(workspace)
        cfg.source_dir = str(source_mount(spec.name) or "")
        cfg.published_dirs = {task: str(published_mount(task)) for task in spec.uses_files_from}
        cfg.publish_dir = ""
        if spec.name in self.publishers:
            publishing = publishing_dir(spec.name)
            if not publishing.is_dir():
                raise GraphError(f"nothing was prepared for task '{spec.name}' to publish in", code="supervisor.runner.nothing_prepared_task_publish")
            cfg.publish_dir = str(publishing)
        cfg.rendering = rendering_for_input(self.graph.settings.input)
        self._allow_model_host(spec, cfg)

        session_id = mint_session_id()
        token = mint_session_token()
        proxy_token = mint_session_token()
        backend = self.backend_factory()
        gateway_proxy = (
            self.proxy.gateway_proxy_url(session_id, proxy_token) if self.proxy is not None else ""
        )
        self.gateway.register_session(
            session_id, token, rid, proxy=gateway_proxy,
            allowed_tools=cfg.allowed_tools, disallowed_tools=cfg.disallowed_tools,
            node=spec.name, indexes=[source.name for source in spec.indexed_sources],
        )
        network = None
        try:
            if self.proxy is not None:
                self.proxy.register_session(session_id, proxy_token, node=spec.name)
                network = self.proxy.network_for(session_id)
            host, port = self.gateway.get_endpoint(rid)
            proxy_url = self.proxy.proxy_url(session_id, proxy_token) if self.proxy is not None else ""
            endpoint = GatewayEndpoint(
                host, port, session_id, token, proxy=proxy_url, tunnel=network is not None
            )
            approver = self.approver(spec.name) if self.approver else None
            backend.start_session(cfg, approver, endpoint, rid, network)
        except EigenError:
            self.gateway.end_session(session_id, rid)
            if self.proxy is not None:
                self.proxy.end_session(session_id)
                self.proxy.release_network(session_id)
            raise
        return NodeRuntime(backend, session_id, proxy_token, network)

    def _stop_runtimes(self, rid: Optional[int]) -> None:
        for runtime in self.runtimes.values():
            self._release(runtime, rid)
        self.runtimes.clear()

    def _release(self, runtime: NodeRuntime, rid: Optional[int]) -> None:
        """Stop one node's runtime and end what it was granted."""
        try:
            runtime.backend.stop_session(rid)
        except EigenError:
            pass
        self.gateway.end_session(runtime.session_id, rid)
        if self.proxy is not None:
            self.proxy.end_session(runtime.session_id)
            self.proxy.release_network(runtime.session_id)

    # -- the outcome -------------------------------------------------------

    def _keep_outputs(self, name: str, produced: Dict[str, List[Envelope]]) -> None:
        """Keep, and announce, anything a turn put on an open output port.

        Announced as it happens rather than only at the end, because an open
        output is somebody outside waiting: a node that says something in the
        middle of a pass has said it, and holding that back until the pass drains
        would be holding back half of the conversation the graph is having.
        """
        spec = self.graph.nodes[name]
        source_workspace = node_workspace(name)
        for port in [p.name for p in spec.open_outputs()]:
            for envelope in produced.get(port) or []:
                message = {
                    "node": name,
                    "port": port,
                    "id": envelope.id,
                    "content_type": envelope.content_type,
                    "text": envelope.read_text(outbox_dir(source_workspace, port), source_workspace),
                }
                if envelope.media:
                    message["attachments"] = list(envelope.media)
                self.produced_outputs.append(message)
                self.send(name, {"type": "output", "output": message})

    def _collect(self) -> List[dict]:
        """Everything this pass put on an open output port, in the order it was.

        Kept as each turn produced it rather than read out of the outboxes at
        the end. A node takes more than one turn in a pass and preparing it for its
        next turn empties its outbox, so by the end there is nothing left there
        but the last thing it said.
        """
        return list(self.produced_outputs)
