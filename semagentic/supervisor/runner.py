"""Running a graph: scheduling the nodes, and carrying data along the edges.

The supervisor's part in a run is to start it, schedule each node once what it
depends on has produced something, and collect the outcome when the last one is
done. It does not do any node's work — every node runs in a sandbox, and this
process only ever holds the two ends of an edge.

**Scheduling is the dependency graph and nothing else.** A node is ready when
every node upstream of it has finished; ready nodes run at the same time, up to
``max_parallel``. There is no queue order to tune and no priority: the edges are
the schedule.

**An edge is a copy between two workspaces.** When a node finishes, its outbox is
harvested and each envelope is written into the inbox of every node its output
ports feed. Two edges from one port is fan-out, and each consumer gets its own
copy, so nothing a consumer does can affect what its siblings read. This process
is the only one that touches both workspaces; the two sandboxes never address
each other (architecture §1.5, §1.6 rule 4).

**Every node run is its own session.** Its own id, its own token, its own grant
at the gateway, registered before the sandbox starts and revoked after it stops —
the ordering a single session already kept, now kept several times over. That is
what makes the gateway able to tell one node's calls from another's.

**A failed node fails its descendants, not the run.** Nodes on other branches
have nothing to do with it and keep going; the ones that were waiting on its
output are reported as skipped, because there is nothing for them to read.
"""

from __future__ import annotations

import os
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..config import AgentConfig
from ..graph.envelope import Envelope
from ..graph.layout import outbox_dir
from ..graph.mailbox import Mailbox
from ..graph.spec import GraphSpec, NodeSpec
from ..runtime.agent import Approver
from ..runtime.errors import EigenError, GraphError
from ..runtime.providers import build_provider
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import SandboxBackend
from .models import remember_model
from .workspace import node_workspace, prepare_node_workspace

OK = "ok"
FAILED = "failed"
SKIPPED = "skipped"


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


@dataclass
class NodeOutcome:
    """What became of one node in one run."""

    name: str
    status: str
    detail: str = ""
    produced: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "node": self.name,
            "status": self.status,
            "detail": self.detail,
            "produced": self.produced,
        }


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
    ):
        self.graph = graph
        self.backend_factory = backend_factory
        self.gateway = gateway
        self.proxy = proxy
        self.config_for = config_for
        self.send = send
        self.approver = approver
        self.max_parallel = max(1, int(max_parallel or graph.settings.max_parallel))
        self.outcomes: Dict[str, NodeOutcome] = {}

    # -- the run -----------------------------------------------------------

    def run(self, rid: int, seeds: Dict[str, List[str]]) -> dict:
        """Run every node the graph can reach, and return what came out."""
        # The run's own arguments first. A mistyped endpoint here is the user's
        # command being wrong rather than their graph, and checking the graph
        # first would report a missing input instead of the typo that caused it.
        self._check_seeds(seeds)

        # A graph that has not yet been given its first input is not a broken
        # graph: it is a graph waiting for the first prompt or intake event.
        # The initial state is therefore "ready" rather than "running".
        if not seeds:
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
            raise GraphError("this graph cannot run:\n  " + "\n  ".join(problems))

        # Names this run in the result, so a caller showing several can tell
        # them apart. Nothing on disk is keyed by it.
        run_id = uuid.uuid4().hex[:12]

        # Every workspace is prepared before any node runs, which is what lets a
        # producer deliver into a consumer's inbox the moment it finishes:
        # preparing clears the mailboxes, so doing it later would throw away
        # what had already been delivered.
        for spec in self.graph.nodes.values():
            prepare_node_workspace(spec, self.graph.settings)
        self._sow(seeds)

        self._schedule(rid)

        result = {
            "run_id": run_id,
            "nodes": [self.outcomes[name].to_dict() for name in sorted(self.outcomes)],
            "outputs": self._collect(),
        }
        self.send("", {"type": "pass_complete", "result": result})
        return result

    def _check_seeds(self, seeds: Dict[str, List[str]]) -> None:
        """Every input this run supplies has to be an input some node has."""
        for endpoint in seeds:
            name, _, port = endpoint.partition(":")
            spec = self.graph.nodes.get(name)
            if spec is None or not spec.has_input(port):
                raise GraphError(f"nothing in this graph has an input at '{endpoint}'")

    def _sow(self, seeds: Dict[str, List[str]]) -> None:
        """Deliver what the run itself supplies to the graph's open inputs."""
        for endpoint, values in seeds.items():
            name, _, port = endpoint.partition(":")
            mailbox = Mailbox(node_workspace(name), name)
            for seq, value in enumerate(values, start=1):
                # Attributed to the run rather than to a node, because that is
                # what it is: a consumer reading two envelopes on one port can
                # tell which came from upstream and which the run supplied.
                mailbox.deliver(Envelope.new(node="run", port=port, seq=seq, text=value), port)

    def _schedule(self, rid: int) -> None:
        """Run nodes as their dependencies clear, several at a time."""
        waiting = {name: set(self.graph.upstream(name)) for name in self.graph.nodes}
        running: Dict[Future, str] = {}

        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            while waiting or running:
                for name in sorted(n for n, deps in waiting.items() if not deps):
                    del waiting[name]
                    running[pool.submit(self._run_node, rid, self.graph.nodes[name])] = name

                if not running:
                    # Nothing runnable and nothing running: what is left is
                    # waiting on a node that failed, and was marked skipped when
                    # it did.
                    break

                finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in finished:
                    name = running.pop(future)
                    self._settle(name, future, waiting)

    def _settle(self, name: str, future: Future, waiting: Dict[str, set]) -> None:
        """Record what a node did, and unblock or skip what was waiting on it."""
        try:
            produced = future.result()
        except EigenError as e:
            # A node that failed for a reason it declared is a failed node. An
            # error nobody declared is deliberately not caught: it happened in
            # this process rather than in the sandbox, so it goes to the
            # supervisor's fatal boundary like any other unknown.
            self.outcomes[name] = NodeOutcome(name=name, status=FAILED, detail=str(e))
            self.send(name, {"type": "agent_finished", "status": FAILED, "detail": str(e)})
            self._skip_downstream(name, waiting)
            return

        self.outcomes[name] = NodeOutcome(
            name=name,
            status=OK,
            produced={port: len(envelopes) for port, envelopes in produced.items() if envelopes},
        )
        self._deliver(name, produced)
        self.send(name, {"type": "agent_finished", "status": OK})
        for deps in waiting.values():
            deps.discard(name)
        for edge in self.graph.edges_from(name):
            self.send(name, {"type": "work_transitioned", "to_node": edge.target})

    def _deliver(self, name: str, produced: Dict[str, List[Envelope]]) -> None:
        """Copy what a node produced into the inbox of everything it feeds."""
        source_workspace = node_workspace(name)
        for edge in self.graph.edges_from(name):
            envelopes = produced.get(edge.source_port) or []
            mailbox = Mailbox(node_workspace(edge.target), edge.target)
            for envelope in envelopes:
                mailbox.deliver(envelope, edge.target_port, outbox_dir(source_workspace, edge.source_port))

    def _skip_downstream(self, name: str, waiting: Dict[str, set]) -> None:
        """Mark everything that was waiting on a failed node, and their dependents.

        Reported rather than silently omitted: a node that never ran because its
        input never arrived is a different thing from one that ran and produced
        nothing, and only one of them is a bug in the graph.
        """
        frontier = [name]
        while frontier:
            current = frontier.pop()
            for edge in self.graph.edges_from(current):
                target = edge.target
                if target in self.outcomes or target not in waiting:
                    continue
                del waiting[target]
                self.outcomes[target] = NodeOutcome(
                    name=target,
                    status=SKIPPED,
                    detail=f"'{current}' did not produce what it depends on",
                )
                self.send(
                    target,
                    {
                        "type": "agent_finished",
                        "status": SKIPPED,
                        "detail": f"'{current}' did not produce what it depends on",
                    },
                )
                frontier.append(target)

    # -- one node ----------------------------------------------------------

    def _run_node(self, rid: int, spec: NodeSpec) -> Dict[str, List[Envelope]]:
        """Start a sandbox for one node, run its turn, and harvest what it made.

        Registration before the sandbox and revocation after it, in that order:
        a runtime whose first tool call reaches a gateway that has never heard
        of its session gets a correct refusal, which presents as a permissions
        bug (architecture §3.5).
        """
        workspace = node_workspace(spec.name)
        mailbox = Mailbox(workspace, spec.name)

        # Before a sandbox is started, because there is nothing for one to do.
        # A producer that ran and emitted nothing on a port leaves its consumer
        # with no work and no way to say so — reported here as the consumer
        # failing for a named reason, rather than as a container that starts and
        # immediately refuses.
        missing = [p.name for p in spec.required_inputs() if not mailbox.inbox(p.name)]
        if missing:
            raise GraphError(
                f"node '{spec.name}' cannot run: nothing arrived on its required "
                f"input port(s): {', '.join(missing)}"
            )

        cfg = self.config_for(spec)
        remember_model(cfg.model)
        cfg.working_dir = str(workspace)
        if self.proxy is not None:
            self.proxy.allow_provider_url(build_provider(cfg.model, cfg).base_url)

        session_id = mint_session_id()
        token = mint_session_token()
        # A second credential, for the other enforcer. One per boundary, so a
        # sandbox reading its own proxy address out of the environment learns
        # nothing it could spend on the gateway.
        proxy_token = mint_session_token()
        backend = self.backend_factory()

        # The gateway makes this session's outbound requests through the proxy
        # as this session, using the host-published address.
        gateway_proxy = (
            self.proxy.gateway_proxy_url(session_id, proxy_token)
            if self.proxy is not None
            else ""
        )
        self.gateway.register_session(session_id, token, rid, proxy=gateway_proxy)
        network = None
        try:
            if self.proxy is not None:
                # Before the sandbox, and in this order for the reason above:
                # a runtime whose first request reaches a proxy that has never
                # heard of it gets a refusal that reads like a network fault.
                self.proxy.register_session(session_id, proxy_token, node=spec.name)
                # Allocate a session network for the containerized runtime.
                network = self.proxy.network_for(session_id)
            host, port = self.gateway.get_endpoint(rid)
            proxy_url = (
                self.proxy.proxy_url(session_id, proxy_token)
                if self.proxy is not None
                else ""
            )
            endpoint = GatewayEndpoint(
                host, port, session_id, token, proxy=proxy_url, tunnel=network is not None
            )
            approver = self.approver(spec.name) if self.approver else None
            backend.start_session(cfg, approver, endpoint, rid, network)
            self.send(spec.name, {"type": "agent_started"})
            for event in backend.run_turn(rid, ""):
                self.send(spec.name, event)
        finally:
            try:
                backend.stop_session(rid)
            except EigenError:
                # Teardown is best-effort and must never mask what actually went
                # wrong with the node.
                pass
            # Revoked after the sandbox has stopped calling, but unconditionally:
            # a backend that failed to stop must not keep a usable grant.
            self.gateway.end_session(session_id, rid)
            if self.proxy is not None:
                self.proxy.end_session(session_id)
                # After the grant, because the network is what the sandbox would
                # have been reaching the proxy over.
                self.proxy.release_network(session_id)

        return mailbox.harvest(spec.output_names())

    # -- the outcome -------------------------------------------------------

    def _collect(self) -> List[dict]:
        """The run's result: every output port no edge carries away.

        Read out of the sink nodes' outboxes and returned to whoever asked for
        the run. Nothing is filed anywhere: this process keeps no archive of
        past runs, because the result is the answer to a request and the caller
        is the one who decides whether it is worth keeping.

        Until that node is scheduled again its outbox still holds the same
        envelopes, so the supervisor can also read them back on request — which
        is the reason a copy elsewhere would only ever be a second, staler one.
        """
        collected = []
        for name, port in self.graph.sink_outputs():
            outcome = self.outcomes.get(name)
            if outcome is None or outcome.status != OK:
                continue
            workspace = node_workspace(name)
            for envelope in Mailbox(workspace, name).outbox(port):
                collected.append(
                    {
                        "node": name,
                        "port": port,
                        "id": envelope.id,
                        "content_type": envelope.content_type,
                        "text": envelope.read_text(outbox_dir(workspace, port)),
                    }
                )
        return collected
