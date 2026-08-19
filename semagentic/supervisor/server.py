"""Supervisor process.

- A client talks to this process over a transport; today that is the browser.
- The supervisor owns runtime lifecycle through a uniform backend interface.
- The supervisor owns the tool gateway, which outlives every session.
- Runtime events are serialized and streamed back to the client.

This module keeps the protocol separate from the transport, so the same session
contract serves a client that started this process and speaks to it over pipes
(``--stdio``) and one that connected to it over a socket (``--listen``, and
``serve_clients`` below). Nothing here can tell which it is answering.

Three lifetimes meet here, and keeping them apart is the design (architecture
§3.4). The **gateway** is install-lifetime: started once when this process
starts serving, shared by every session, stopped when this process exits. A
**session** lasts until someone ends it: the supervisor mints its identity,
registers it with the gateway *before* the runtime can make a single call, and
revokes it on the way out. Registering first is not tidiness — a runtime whose
first tool call reaches a gateway that has never heard of its session gets a
correct refusal, which presents as a permissions bug.

An **attachment** is the shortest of the three, and the one nothing else
depends on. It is one connection watching a session, and it comes and goes
freely: a session runs whether or not anything is attached, keeps what it
produces for whoever attaches next, and is never ended by a client leaving.
Only the session's own record travels between them, which is why ``Supervisor``
holds one rather than writing straight to a socket.
"""

from __future__ import annotations

import argparse
import os
import queue
import signal
import sys
import threading
from dataclasses import asdict
from typing import Callable, List, Optional

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - not a POSIX terminal
    # Windows, where this runs inside a WSL2 distribution and therefore has
    # these anyway. Absent means the quit key is simply not offered.
    termios = tty = None

from ..config import AgentConfig
from ..graph.spec import NodeKind, NodeSpec, load_node
from ..logger import clear_log, log_fatal, write_entry
from ..runtime.errors import (
    EXIT_ERROR,
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    GraphError,
    PeerGoneError,
)
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import (
    BACKEND_ENV,
    BACKEND_NAMES,
    DEFAULT_BACKEND,
    SandboxBackend,
    build_backend,
    gateway_bind_host_for,
)
from .gateway_process import GatewayProcess
from .memory import apply_settings_to_environment
from .runner import GraphRunner, mint_session_id, mint_session_token
from .transport import (
    DEFAULT_SUPERVISOR_PORT,
    ServerSideLocalTransport,
    SupervisorListener,
    Transport,
)
from .workspace import (
    defaults_path,
    node_workspace,
    nodes_dir,
    prepare_node_workspace,
    prompts_dir,
    read_graph,
)


# The node a session runs when the caller names none: one agent, no ports, no
# edges. It is a graph of one, which is what an interactive session is.
INTERACTIVE_NODE = "session"

# How long a thread waiting on an approval sleeps before looking up. The wait
# is bounded rather than indefinite because the thing it is waiting for may
# never arrive: the client that was asked can close its tab, and a detached
# session has to notice that rather than hold the turn open forever.
APPROVAL_POLL = 0.25


def interactive_node() -> NodeSpec:
    """The single-node graph a session with no node named runs.

    Constructed rather than looked up, so talking to one agent needs no authored
    graph — but it is still an ordinary node in every other respect: its own
    workspace, its own prompt, its own session, the same runtime. Nothing about
    it is privileged, and nothing in a real graph refers to it.

    If the user has written ``nodes/session.json`` it is read like any other
    spec — and, like any other, its prompt is ``prompts/session.md`` beside it.
    That is how the agent they chat with is given an objective and a model.
    Absent both, it runs with no prompt. A node's prompt is the whole of its
    system prompt, so text invented here would be a prompt every interactive
    session carried without anyone having written it.
    """
    path = nodes_dir() / f"{INTERACTIVE_NODE}.json"
    if path.is_file():
        return load_node(path, prompts_dir())
    return NodeSpec(name=INTERACTIVE_NODE, kind=NodeKind.AGENT)


def _seeds_from(raw) -> dict:
    """What a run supplies to the graph's open inputs, as ``node:port`` to values.

    A single string is taken as one value, because supplying one input is the
    ordinary case and making the caller wrap it in a list would be ceremony.
    """
    if not isinstance(raw, dict):
        raise GraphError("'inputs' must be an object keyed by 'node:port'")
    seeds = {}
    for endpoint, value in raw.items():
        values = value if isinstance(value, list) else [value]
        seeds[str(endpoint)] = [str(item) for item in values]
    return seeds


class Supervisor:
    def __init__(
        self,
        backend: SandboxBackend,
        transport: Optional[Transport] = None,
        gateway: Optional[GatewayProcess] = None,
        owns_gateway: bool = True,
        backend_factory: Optional[Callable[[], SandboxBackend]] = None,
        graph_path: Optional[str] = None,
    ):
        self.backend = backend
        # How a graph run gets a backend per node. A backend hosts one session,
        # so running nodes at the same time needs one each; without a factory
        # there is only the instance above, and a run is held to one node at a
        # time rather than quietly sharing a backend between two.
        self.backend_factory = backend_factory
        # Which graph this supervisor reads. ``None`` is the install's own; a
        # path is one the client named, so a graph can live with the project it
        # is for.
        self._graph_path = graph_path
        self.transport = transport or ServerSideLocalTransport()
        self.gateway = gateway or GatewayProcess()
        # Whether starting and stopping the gateway is this supervisor's to do.
        #
        # True for a supervisor that is the whole of its process's serving: the
        # gateway is install-lifetime, and for that process the install and the
        # session end together. False for one session among many on a server,
        # where the gateway was started before any client arrived and outlives
        # this one — stopping it there would take the keychain, the egress
        # proxy and the unlocked store away from the next client.
        #
        # It also decides who clears the log, for the same reason: the log
        # covers the run of the process that writes it, and on a server that
        # run is the server's rather than one session's.
        self.owns_gateway = owns_gateway
        self.session_id: Optional[str] = None
        # Which node the session on this connection is for, when there is one.
        # A graph run has no single answer to this and does not set it: every
        # node it starts carries its own name on every event it sends.
        self.node_name: Optional[str] = None
        # What this run asked for, on top of the files. Kept across the
        # session: each ``set_config`` names only what it changes, and a config
        # is rebuilt from the files every time, so a model chosen earlier would
        # be lost by a later change of permissions if it were not held here.
        self._overrides: dict = {}
        # One writer at a time on the way out. A graph run streams events from
        # several node threads at once, and two frames interleaved on one
        # connection is a frame neither end can parse.
        self._send_lock = threading.Lock()
        # And one question at a time on the way back. An approval is the one
        # exchange where this end reads the client mid-turn, so two nodes asking
        # together would have each thread reading for the other's answer.
        self._approval_lock = threading.Lock()
        # Whether something has asked this supervisor to stop, and whether it
        # is idle between requests when the asking happens. See
        # :meth:`request_stop`.
        self._stopping = False
        self._awaiting_request = False
        # Everything this session has sent, in order, as the client sees it.
        # A session outlives the connections that watch it, so its output
        # belongs to the session rather than to a socket: a client attaching
        # later is caught up from this rather than from what it was there for.
        #
        # Not the process log in ``logger.py``, which records every hop between
        # processes for diagnostics, and not the runtime's ``history``, which is
        # the messages the model is given. Clearing that one leaves this one
        # standing: what the user has already been shown does not un-happen.
        self._transcript: List[dict] = []
        # The connection watching this session, if any. ``None`` is ordinary —
        # a session with nobody attached goes on working, and what it produces
        # waits in the transcript above.
        self._attachment: Optional[Transport] = None
        # Requests read off an attachment, for the worker to run one at a time.
        # A turn runs on the worker's thread rather than on the reader's, which
        # is what lets it outlive the connection that asked for it.
        self._requests: "queue.Queue[Optional[dict]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        # Whether this session is over. A connection going away does not set
        # it: only ``end_session``, a fatal, or the supervisor stopping do.
        self._ended = False
        self._exit_code = EXIT_OK
        # The rid of the last request the worker took, for the teardown to
        # attribute itself to. ``None`` until one arrives, which is the truthful
        # answer for a session torn down before any client asked it anything.
        self._last_rid: Optional[int] = None
        # The answer to the one approval that may be outstanding. Delivered by
        # whichever attachment is reading, and waited for on the worker thread.
        self._approval_reply: Optional[dict] = None
        self._approval_ready = threading.Event()
        # Which approval is outstanding, so a decision for an older one — from
        # a client that has since been displaced — is not taken for this one.
        self._pending_approval: Optional[int] = None

    def request_stop(self) -> None:
        """Ask this supervisor to stop once the work in hand is done.

        The one way to end a session from outside it. What it does *not* do is
        any part of the ending: no child is signalled here, no session is torn
        down, no gateway is stopped. It arranges for :meth:`serve` to return,
        and returning is what runs the teardown that has always run.

        Two states to end from, and they differ:

        * **Waiting for the next request.** There is nothing to finish, so the
          wait is ended — the transport is asked to interrupt it and the read
          comes back as end-of-input.
        * **In the middle of a turn.** The turn is left alone to finish, and
          its events and result reach the client as they would have. This flag
          is read at the top of the loop, so the next thing after that result
          is the stop rather than another request.

        The read is deliberately not ended in that second case. A turn may
        still need it: an approval round-trip asks the client for an answer
        that arrives on this same connection, and a read cut short there is not
        a stop but a silent refusal of whatever the model asked to do.

        Safe to call from a signal handler, which is where it is called from:
        it sets a flag and makes at most one syscall, and touches no buffered
        object the interrupted thread might hold.
        """
        self._stopping = True
        # Nothing is ended here, and the read least of all. The worker is the
        # one thing that knows whether a turn is in flight, so it is woken and
        # left to decide: idle, it takes this and stops; mid-turn, this waits
        # behind the turn and is taken when that turn's result has gone. Ending
        # the connection's read is then its to do, once there is nothing left
        # that needs an answer on it.
        self._requests.put(None)

    def _record(self, payload: dict) -> None:
        """Put one frame in the transcript without sending it to anybody.

        For what the attached client already knows and a later one will not.
        """
        with self._send_lock:
            self._transcript.append(payload)

    def _send(self, payload: dict, record: bool = True) -> None:
        """Add one frame to the transcript, and give it to whoever is attached.

        Recorded first and unconditionally, because the record is the session's
        and the connection is not: a client that attaches after this was sent is
        caught up from the log, and one that never attaches costs the session
        nothing.

        Writing is best effort for the same reason. A connection that has gone
        detaches here rather than ending the session — the work carries on, and
        what it produces waits in the transcript for whoever attaches next.
        """
        with self._send_lock:
            if record:
                self._transcript.append(payload)
            transport = self._attachment
            if transport is None:
                return
            try:
                transport.send(payload)
            except EigenError:
                self._attachment = None

    def _approval_callback(
        self, rid: int, tool_name: str, input_dict: dict, node: Optional[str] = None
    ) -> bool:
        with self._approval_lock:
            return self._ask_approval(rid, tool_name, input_dict, node)

    def _ask_approval(
        self, rid: int, tool_name: str, input_dict: dict, node: Optional[str]
    ) -> bool:
        approval_id = int.from_bytes(os.urandom(4), "big")
        event = {
            "type": "approval_request",
            "approval_id": approval_id,
            "tool_name": tool_name,
            "input": input_dict,
        }
        if node:
            event["node"] = node

        # Armed before the question goes out, so a decision that arrives while
        # this thread is still setting up is waited for rather than missed.
        self._pending_approval = approval_id
        self._approval_reply = None
        self._approval_ready.clear()
        self._send({"rid": rid, "type": "event", "event": event})

        try:
            while True:
                if self._attachment is None:
                    # Nobody is watching, so nobody can approve. A mutation
                    # gated on a person is refused rather than assumed when
                    # there is no person there — the turn carries on with the
                    # call denied, which is what it would do if they said no.
                    return False
                if not self._approval_ready.wait(APPROVAL_POLL):
                    # Nothing yet. The wait is bounded so that an attachment
                    # going away is noticed here rather than only when the
                    # client that left answers, which it never will.
                    continue
                reply = self._approval_reply or {}
                self._approval_reply = None
                self._approval_ready.clear()
                params = reply.get("params") or {}
                if int(params.get("approval_id", -1)) != approval_id:
                    self._send(
                        {
                            "rid": reply.get("rid"),
                            "type": "result",
                            "ok": False,
                            "error": "approval_id mismatch",
                        }
                    )
                    continue
                approved = bool(params.get("approved", False))
                self._send(
                    {"rid": reply.get("rid"), "type": "result", "ok": True, "result": {"accepted": approved}}
                )
                return approved
        finally:
            self._pending_approval = None

    def _node(self, name: str) -> NodeSpec:
        """The spec for the node a session is on.

        Which node a session runs is the caller's to say: no node in a graph is
        the one a supervisor would otherwise pick.

        Naming nothing is not that question, though. It asks for a session with
        no graph behind it at all, which is a graph of one node: the interactive
        case, where a user is talking to a single agent rather than running
        something they wired up. That node is constructed here (see
        :func:`interactive_node`) rather than looked up, so it is not a node in
        anybody's graph and has no standing in one.
        """
        if not name:
            return interactive_node()

        graph = read_graph(self._graph_path)
        spec = graph.nodes.get(name)
        if spec is None:
            known = ", ".join(sorted(graph.nodes)) or "none"
            raise GraphError(f"this graph has no node called '{name}' (it has: {known})")
        return spec

    def _cfg_for(self, spec: NodeSpec) -> AgentConfig:
        """Resolve a node's config: the files, then what this run asked for.

        The whole chain lives here rather than half here and half in the client,
        because the middle layer is the node's own spec and this is the process
        that reads it. The client sends only what it was told explicitly — a
        flag — and this adds the rest.

        Where the node works is not part of it. That is assigned by whoever
        starts the session, so neither a file nor a payload can move a node.
        """
        cfg = AgentConfig()
        cfg.merge_file(defaults_path())
        cfg.apply_overrides(spec.config)
        cfg.apply_overrides(self._overrides)
        return cfg

    def _start_session(self, spec: NodeSpec, rid: int) -> None:
        """Register the session, then start the runtime. In that order.

        The gateway must know the session before anything can call it. Reverse
        these two and the runtime's first tool call races a gateway that has
        never heard of it.
        """
        # Before either, because the mount, the runtime's file tools and the
        # node's own copy of its spec all need the folder to be there already.
        cfg = self._cfg_for(spec)
        cfg.working_dir = str(prepare_node_workspace(spec))
        self.node_name = spec.name
        session_id = mint_session_id()
        token = mint_session_token()
        self.gateway.register_session(session_id, token, rid)
        self.session_id = session_id
        try:
            # Where the gateway listens and which session this is: the two
            # halves only the supervisor knows. Handed over as coordinates so
            # the backend can connect, pass them down a pipe, or put them in a
            # container's environment, depending on where its runtime lives.
            host, port = self.gateway.get_endpoint(rid)
            endpoint = GatewayEndpoint(host, port, session_id, token)
            self.backend.start_session(
                cfg, lambda _rid, n, i: self._approval_callback(_rid, n, i), endpoint, rid
            )
        except Exception:
            # A session that never started must leave nothing behind: no live
            # grant at the gateway, and no link still bound in the runtime.
            #
            # This is here for the *recoverable* failure specifically. The
            # other two exits already revoke: an unrecoverable one goes through
            # ``_fatal``, and anything unwinding out of ``serve`` hits its
            # ``finally``. A recoverable one does neither — ``serve`` reports
            # it and carries on — so without this the supervisor would keep
            # serving while the gateway held a credential for a session that
            # does not exist.
            #
            # It unwinds and re-raises: nothing is classified here, and the
            # error reaches the same handler it would have reached anyway.
            self._teardown_session(rid)
            raise

    # -- the graph ---------------------------------------------------------

    def check_graph(self, params: dict) -> dict:
        """Read the graph and report what is wrong with it, without running it.

        Answered here rather than in the client because the client is not the
        process that knows where the install keeps its files — and because a
        graph checked by one process and run by another is two readings of it.
        """
        graph = read_graph(params.get("graph") or self._graph_path)
        return {
            "nodes": [
                {
                    "name": name,
                    "kind": spec.kind.value,
                    "description": spec.description,
                    "inputs": spec.input_names(),
                    "outputs": spec.output_names(),
                }
                for name, spec in sorted(graph.nodes.items())
            ],
            "edges": [edge.to_dict() for edge in graph.edges],
            "problems": graph.problems(),
            "open_inputs": graph.open_inputs(),
            "outputs": [f"{node}:{port}" for node, port in graph.sink_outputs()],
        }

    def run_graph(self, rid: int, params: dict) -> dict:
        """Run every node in the graph, in dependency order, and collect the result.

        The whole of this end's part in a run: start it, and be told when each
        node is done so the next can be scheduled. Nothing here does a node's
        work — each one runs in its own sandbox, and this process holds only the
        two ends of each edge.
        """
        # What the run named explicitly — a model, a permission mode — on top of
        # every node's own config. A run-wide flag is the outermost layer, so it
        # is applied to each node as its config is resolved.
        self._overrides.update(params.get("config") or {})

        graph = read_graph(params.get("graph") or self._graph_path)
        seeds = _seeds_from(params.get("inputs") or {})

        if self.backend_factory is None and graph.max_parallel > 1:
            # One backend hosts one session. Without a way to make more, running
            # two nodes at once would have them share it, so the run is held to
            # one at a time instead — correct, and slower, rather than wrong.
            max_parallel = 1
        else:
            max_parallel = params.get("max_parallel") or graph.max_parallel

        runner = GraphRunner(
            graph=graph,
            backend_factory=self.backend_factory or (lambda: self.backend),
            gateway=self.gateway,
            config_for=self._cfg_for,
            send=lambda node, event: self._send(
                {"rid": rid, "type": "event", "event": {**event, "node": node}}
            ),
            approver=lambda node: (
                lambda _rid, name, input_dict: self._approval_callback(_rid, name, input_dict, node)
            ),
            max_parallel=max_parallel,
        )
        return runner.run(rid, seeds)

    def _status_payload(self, rid: int) -> dict:
        """The runtime's status, plus the fact only this process holds.

        The runtime cannot report where its node's folder is on this machine:
        in a container it only ever sees ``/workspace``, and the host path
        behind that mount is deliberately never told to it.
        """
        payload = asdict(self.backend.status(rid))
        if self.node_name:
            payload["workspace"] = str(node_workspace(self.node_name))
        return payload

    def _end_session(self, rid: int) -> None:
        session_id, self.session_id = self.session_id, None
        if session_id is None:
            return
        try:
            self.gateway.end_session(session_id, rid)
        except Exception:
            # Teardown is best-effort and must never mask the root failure.
            pass

    def _teardown_session(self, rid: int) -> None:
        try:
            self.backend.stop_session(rid)
        except Exception:
            # Teardown should be best-effort and never mask the root failure.
            pass

        # Revoke after the runtime has stopped calling, but unconditionally:
        # a backend that failed to stop must not keep a usable grant.
        self._end_session(rid)

    def _notify_stopping(self, rid) -> None:
        """Tell the client this end is going, while the connection still works.

        Sent before the teardown rather than after, so a dashboard can say the
        server is shutting down instead of showing a connection that stopped
        answering for no stated reason. It is why :meth:`Transport.interrupt`
        ends only the read: a session asked to stop can still speak.

        Best effort. A client that has already gone is the ordinary case here,
        not a failure worth ending a shutdown over.
        """
        try:
            self.transport.send({"rid": rid, "type": "shutdown", "reason": "supervisor is stopping"})
        except EigenError:
            pass

    def _fatal(self, rid, error: str) -> None:
        """End this process's life in the right order.

        Log it, tear down the session we created, then tell the client. The
        gateway is not torn down here — it belongs to ``serve``, which stops it
        once, on the way out, however this process ends.
        """
        log_fatal("super", error)
        self._teardown_session(rid)
        self.transport.send(
            {"rid": rid, "type": "result", "ok": False, "fatal": True, "error": error}
        )

    def start(self) -> None:
        """Bring the session up, before any connection is watching it.

        Separate from :meth:`attach` because a session outlives the connections
        that watch it: what is started here belongs to the session, and a client
        arriving or leaving does not repeat it.
        """
        if self.owns_gateway:
            # This process writes the log, so this process starts it. A session
            # on a server does not: the log there was started with the server,
            # and truncating it per client would throw away the record of the
            # gateway they all share.
            clear_log()
            # Install-lifetime, and started before a single session exists: a
            # gateway that cannot start is a supervisor that cannot serve, said
            # once here rather than as a puzzling tool failure later. A server
            # started its own before it began accepting.
            self.gateway.start(bind_host=self.backend.gateway_bind_host())
        if self._worker is None:
            self._worker = threading.Thread(
                target=self._work, name="session", daemon=True
            )
            self._worker.start()

    def attach(self, transport: Transport) -> None:
        """Read one connection into this session until that connection goes.

        Returns on disconnect, and a disconnect is a detach rather than the end
        of anything: the runtime, the history and any turn still running belong
        to the session, and the next connection is caught up from the log by
        asking to ``attach``.

        One connection at a time, and the newest wins. A second client displaces
        the first rather than queueing behind it — queueing is what let a closed
        tab hold the next client out of a session it could not reach.
        """
        transport.open()
        self._bind(transport)
        try:
            self._read_from(transport)
        finally:
            self._detach(transport)

    def _bind(self, transport: Transport) -> None:
        """Make this connection the one the session speaks to."""
        with self._send_lock:
            previous, self._attachment = self._attachment, transport
        if previous is not None and previous is not transport:
            self._displace(previous)

    @property
    def ended(self) -> bool:
        """Whether this session is over rather than merely unattached."""
        return self._ended

    def finish(self) -> int:
        """Stop the worker and tear the session down, once. Returns its code.

        Reached when the session has ended deliberately or the server is
        stopping — never because a client went away, which leaves the session
        running for whoever attaches next.
        """
        self._drain_requests()
        self._teardown_session(self._last_rid)
        if self.owns_gateway:
            self.gateway.close(self._last_rid)
        return self._exit_code

    def _displace(self, transport: Transport) -> None:
        """Let go of the connection a newer one has taken over from."""
        for act in (
            lambda: transport.send(
                {"type": "detached", "reason": "another client attached to this session"}
            ),
            transport.interrupt,
            transport.close,
        ):
            try:
                act()
            except Exception:
                pass  # it is being dropped; how it goes is not worth an error

    def _detach(self, transport: Transport) -> None:
        """Forget a connection, unless a newer one has already replaced it."""
        with self._send_lock:
            if self._attachment is transport:
                self._attachment = None

    def _read_from(self, transport: Transport) -> None:
        """Take what one connection says, for as long as it says anything.

        Nothing is run here. Requests go to the worker, so the thread reading a
        connection is never the thread doing the work — which is what lets the
        work outlive the connection.
        """
        while True:
            try:
                msg = transport.receive()
            except EigenError as e:
                # A frame that would not parse. The rid was inside it, so there
                # is none to answer with, and the client is told that rather
                # than left waiting on a reply that will never come.
                self._send({"rid": None, "type": "result", "ok": False, "error": str(e)})
                if not e.recoverable:
                    break
                continue
            if msg is None:
                break
            if not msg:
                continue
            method = msg.get("method")
            if method == "log":
                # Fire and forget. The client is not waiting on a reply, and a
                # round trip per log line would put the log in the hot path of
                # the thing it observes.
                write_entry((msg.get("params") or {}).get("entry") or {})
                continue
            if method == "approval_decision":
                self._deliver_approval(msg)
                continue
            self._requests.put(msg)

    def _deliver_approval(self, msg: dict) -> None:
        """Hand one decision to the turn waiting for it."""
        if self._pending_approval is None:
            self._send(
                {"rid": msg.get("rid"), "type": "result", "ok": False, "error": "no pending approval"}
            )
            return
        self._approval_reply = msg
        self._approval_ready.set()

    def _work(self) -> None:
        """Run this session's requests, one at a time, for as long as it lives.

        On a thread of its own, which is the whole point: a turn runs here
        rather than on the thread reading the connection that asked for it, so a
        client closing its tab never reaches the work.
        """
        while True:
            self._awaiting_request = True
            req = self._requests.get()
            self._awaiting_request = False
            if req is None or self._ended:
                break
            self._dispatch(req)
            if self._ended or self._stopping:
                break
        # Nothing more will be answered on the connection, so the read that is
        # waiting for the next request is ended here. Doing it from this thread
        # is what keeps it off a turn: this runs only once the turn in hand has
        # finished and its result has gone.
        self._stop_reading()

    def _stop_reading(self) -> None:
        """End the read a connection is waiting in, without closing it.

        The read side only, so a session that is going can still say why on the
        way out — which is what :meth:`_notify_stopping` then does.
        """
        with self._send_lock:
            attachment = self._attachment
        if attachment is not None:
            attachment.interrupt()

    def _drain_requests(self) -> None:
        """Let the worker finish what it has been given, then stop it."""
        self._requests.put(None)
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.join()

    def _dispatch(self, req: dict) -> None:
        rid = req.get("rid")
        method = req.get("method")
        params = req.get("params") or {}
        # Kept because teardown reads it. A session torn down before any request
        # arrived has none, and the ``None`` that reaches the log then is the
        # true one: there is no turn to attribute the teardown to.
        self._last_rid = rid

        try:
            if method == "log":
                # Fire and forget. The client is not waiting on a reply, and a
                # round trip per log line would put the log in the hot path of
                # the thing it observes.
                write_entry(params.get("entry") or {})
            elif method == "attach":
                # How a client that was not there for the earlier part of this
                # session catches up. The reply is not recorded: it is this
                # client's copy of the record, not a new entry in it.
                after = max(0, int(params.get("after") or 0))
                self._send(
                    {
                        "rid": rid,
                        "type": "result",
                        "ok": True,
                        "result": {
                            "events": self._transcript[after:],
                            "next": len(self._transcript),
                            "node": self.node_name or "",
                            "started": self.session_id is not None,
                        },
                    },
                    record=False,
                )
            elif method == "needs_unlock":
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"needed": self.gateway.needs_unlock(rid)}})
            elif method == "unlock":
                # Sent before the first session, once the gateway has
                # reported a locked keychain. Forwarded, not held: this
                # process has no use for the passphrase, and keeping one
                # would put a key to every secret in a process that
                # reads none.
                self.gateway.unlock(str(params.get("passphrase") or ""), rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"unlocked": True}})
            elif method == "check_graph":
                self._send({"rid": rid, "type": "result", "ok": True, "result": self.check_graph(params)})
            elif method == "run_graph":
                self._send({"rid": rid, "type": "result", "ok": True, "result": self.run_graph(rid, params)})
            elif method == "start_session":
                self._overrides.update(params.get("config") or {})
                self._start_session(self._node(str(params.get("node") or "")), rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
            elif method == "run_turn":
                prompt = str(params.get("prompt", ""))
                # Recorded and not sent. The client that asked has already put
                # its own prompt on screen, but the record is what a client
                # attaching later is caught up from, and a transcript of
                # answers with nothing they answer is not one.
                self._record({"rid": rid, "type": "event", "event": {"type": "prompt", "text": prompt}})
                for event in self.backend.run_turn(rid, prompt):
                    self._send({"rid": rid, "type": "event", "event": event})
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"done": True}})
            elif method == "clear_history":
                self.backend.clear_history(rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"cleared": True}})
            elif method == "set_config":
                self._overrides.update(params.get("config") or {})
                cfg = self._cfg_for(self._node(self.node_name or ""))
                cfg.working_dir = str(node_workspace(self.node_name or ""))
                self.backend.update_config(cfg, rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
            elif method == "status":
                self._send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
            elif method == "models":
                self._send({"rid": rid, "type": "result", "ok": True, "result": self.backend.list_models(rid)})
            elif method == "approval_decision":
                self._send({"rid": rid, "type": "result", "ok": False, "error": "no pending approval"})
            elif method == "shutdown":
                # The session itself, ended deliberately. This is the one way
                # it ends now that a client leaving is only a detach — a tab
                # that closes keeps its session, and a user who says they are
                # finished does not.
                self._teardown_session(rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"bye": True}})
                self._ended = True
                # A client that has asked to end has said everything it was
                # going to. Waiting for it to close its own connection makes
                # this end's exit depend on a client that has already been
                # answered — a browser tab that keeps its socket open would
                # hold the server where not even a signal reaches.
                with self._send_lock:
                    attachment = self._attachment
                if attachment is not None:
                    attachment.interrupt()
            else:
                self._send({"rid": rid, "type": "result", "ok": False, "error": f"unknown method: {method}"})
        except EigenError as e:
            if e.recoverable:
                # A failed turn is not a failed session: report it and keep
                # serving so the user can try again.
                self._send({"rid": rid, "type": "result", "ok": False, "error": str(e)})
                return
            self._fatal(rid, str(e))
            self._ended, self._exit_code = True, EXIT_FATAL
        except Exception as e:
            # Unknown, so unrecoverable by definition — this process is in a
            # state nobody reasoned about.
            self._fatal(rid, f"unknown: {e!r}")
            self._ended, self._exit_code = True, EXIT_FATAL

    def serve(self) -> int:
        """Serve one connection for the whole of this session's life.

        What a supervisor that is its own process does: its client started it,
        so that connection ending is the session ending, and there is no next
        client to keep anything for. A server keeps its sessions instead — see
        :func:`serve_clients`, which attaches connections to one that lives on.
        """
        self.start()
        try:
            self.transport.open()
            self._bind(self.transport)
            self._read_from(self.transport)
            # Drained while still bound, so the answers to what this client
            # asked reach it. Detaching first would record them and send them
            # nowhere — on this path the connection is the session's only
            # audience, and it is still there until the replies are out.
            self._drain_requests()
            if self._stopping:
                # The client is owed a reason, and gets it while the connection
                # can still carry one.
                self._notify_stopping(self._last_rid)
                # And then the read side goes. The drain below reads the
                # client's last entries until it sees the end of the input, and
                # on a connection this end is closing there is no end coming —
                # the client has not left, it is being left.
                self.transport.interrupt()
            return self._exit_code
        finally:
            self._teardown_session(self._last_rid)
            # Strict reverse of startup: the session goes before the gateway it
            # was calling, and the gateway before this process's own transport.
            # A gateway this supervisor did not start is left running — it
            # belongs to the server, and the next client is about to need it.
            if self.owns_gateway:
                self.gateway.close(self._last_rid)
            self._drain_client_logs()
            self.transport.close()

    def _drain_client_logs(self) -> None:
        """Write the client's last entries before this process stops writing.

        The client records receiving the final result only after this process
        has answered it and left the request loop, so that entry arrives with
        nothing left to collect it — the one hop in the system logged as a send
        with no receive.

        Reading on to end-of-file is what collects it. The client closes this
        pipe before waiting for the exit, so the end always comes; a client that
        died instead closes it by dying, which is the same end.

        Entries only. A session that ended fatally leaves this process reading
        here while its client is still working through its own shutdown, and a
        client blocked waiting for an answer never reaches the close that would
        end this loop. So anything that is not an entry ends it instead: the
        transport closes, and the client reads the end of the pipe rather than
        an answer this process is no longer serving.
        """
        while True:
            try:
                msg = self.transport.receive()
            except Exception:
                return  # the pipe is gone, and with it anything still unread
            if msg is None or msg.get("method") != "log":
                return
            write_entry((msg.get("params") or {}).get("entry") or {})


_STOPPING_NOTICE = b"\nstopping: finishing the session in hand, then shutting down.\n"
_FORCE_NOTICE = b"interrupt again to stop without an orderly shutdown.\n"


class _StopSignals:
    """Turn SIGINT and SIGTERM into the two endings this process already has.

    A server is stopped by a signal — Ctrl-C at a shell, SIGTERM from a service
    manager — and Python's default for SIGTERM ends the process where it
    stands, leaving the gateway and the runtime with no parent.

    This handler performs no teardown. It converts a signal into the exit
    conditions the two layers already own, and each layer then ends the way it
    ends every other time:

    * the **listener** is closed, which is how the accept loop learns there
      are no more clients;
    * the **supervisor** is asked to stop through ``request_stop``, which is
      how a session learns it is the last one. What that costs, and when it
      takes effect, is the supervisor's business — this end does not know
      whether a turn is running and does not need to.

    Nothing here touches a transport, a child process or a session. That is
    the point: the teardown sequence in ``Supervisor.serve`` predates the
    accept loop, is the only teardown, and stays the only teardown.

    A second signal restores the default disposition, so a third ends the
    process the way an unhandled interrupt always would. Notices go out with
    ``os.write``, which is a syscall — ``print`` would touch a buffered writer
    the interrupted thread may be holding.
    """

    def __init__(self, listener: SupervisorListener):
        self._listener = listener
        self._supervisor: Optional["Supervisor"] = None
        self._signalled = False
        self._previous: dict = {}

    def serving(self, supervisor: Optional["Supervisor"]) -> None:
        """Note the supervisor to ask, if a signal arrives while it is serving."""
        self._supervisor = supervisor

    def request_stop(self) -> None:
        """Ask the server to stop, whatever asked. Safe to call more than once.

        The two conditions the loops above already own, and nothing else: the
        listener is closed so the accept loop learns there are no more clients,
        and the supervisor is asked to stop so a session learns it is the last.
        No teardown happens here.

        Called from a signal handler and from the quit-key thread, so it takes
        no lock: both callers may pass the flag at once, and the cost of that
        is closing an already-closed listener and setting a flag twice. A lock
        held by a signal handler would be a worse trade.
        """
        if self._signalled:
            return
        self._signalled = True
        self._listener.close()
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.request_stop()

    def _stop(self, signum, frame) -> None:
        if self._signalled:
            self._restore()
            os.write(2, _FORCE_NOTICE)
            return
        os.write(2, _STOPPING_NOTICE)
        self.request_stop()

    def _restore(self) -> None:
        previous, self._previous = self._previous, {}
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    def __enter__(self) -> "_StopSignals":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self._previous[sig] = signal.signal(sig, self._stop)
            except ValueError:
                # Not the main thread, so this process's signals are not ours
                # to take. A caller there is driving the loop itself.
                pass
        return self

    def __exit__(self, *exc) -> None:
        self._restore()


class _QuitKey:
    """Stop the server when the terminal it was started in says ``q``.

    A convenience for the case where somebody is looking at the process they
    started, and nothing more: it converts a keystroke into the same
    ``request_stop`` a signal converts to, so there is still one way to stop
    and one teardown. A server with no terminal — under a service manager, or
    with its input piped — arms nothing and is stopped by SIGTERM as before.

    **cbreak, not raw.** cbreak leaves ``ISIG`` set, so Ctrl-C still raises
    SIGINT rather than arriving here as the byte ``0x03``. That is what keeps
    the two ways to stop independent: adding this one must not quietly take
    the other one away.

    The terminal's settings are restored on the way out. The reader thread is
    a daemon and may still be blocked in its read when that happens, which is
    why it never touches them itself — the thread that changed them is the one
    that puts them back.
    """

    def __init__(self, stop: Callable[[], None]):
        self._stop = stop
        self._fd: Optional[int] = None
        self._saved = None

    @property
    def armed(self) -> bool:
        """Whether a key will actually be read, and so worth telling a user about."""
        return self._saved is not None

    def __enter__(self) -> "_QuitKey":
        if termios is None or tty is None:
            return self
        try:
            if not sys.stdin.isatty():
                return self
            fd = sys.stdin.fileno()
            saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except Exception:
            # No terminal to put in cbreak, or one that will not have it. Not
            # a reason to fail a server whose other way to stop is unaffected.
            return self
        self._fd, self._saved = fd, saved
        threading.Thread(target=self._watch, name="quit-key", daemon=True).start()
        return self

    def _watch(self) -> None:
        while True:
            try:
                key = os.read(self._fd, 1)
            except (OSError, ValueError):
                return  # the terminal went, or its settings were put back
            if not key:
                return  # end of input: nothing more will be typed
            if key in (b"q", b"Q"):
                os.write(2, _STOPPING_NOTICE)
                self._stop()
                return

    def __exit__(self, *exc) -> None:
        fd, saved = self._fd, self._saved
        self._fd, self._saved = None, None
        if fd is None or saved is None:
            return
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        except Exception:
            pass


def serve_clients(address: str, backend: str) -> int:
    """Serve one session, to the clients that come and go against it.

    This is the supervisor as a server: it is started by whoever runs the host
    — a service manager, or a shell in a WSL distribution — and clients arrive
    on its socket. They do not each get a session. There is one, held here
    across connections, and a client that connects attaches to it: its
    identity, its agent, its history and the overrides it has accumulated are
    the session's, and every client watching sees the same one.

    That is what the gateway can register. It grants one session at a time
    (architecture §1.5 defers concurrent per-agent grants), so two sessions at
    once would be one the gateway correctly refuses — and one session with
    several views in turn asks it for nothing it cannot give.

    **A client going away is a detach.** It is not the end of anything: the
    runtime, the history and any turn still running belong to the session, and
    the next client is caught up from its record. Whether a client is still
    there is not reliably knowable — a closed tab, a dropped tunnel and a
    sleeping laptop look alike from here — so nothing is torn down on the
    strength of a guess about it. A session ends when a client asks it to, or
    when this loop does on the way out. An ended one is collected at the next
    ``accept``; if it ended fatally the server stops with it, because that says
    this process is in a state nobody reasoned about and the next client would
    be attaching to exactly that.

    **Accepting never waits on a connection.** Each one is read on a thread of
    its own, so this loop returns to ``accept`` at once. Reading a connection
    lasts as long as that client cares to stay, and doing it here would put
    every later client behind whoever is currently connected.

    **The gateway is the server's, not the session's** (architecture §3.4). It
    is started here, before the first client can connect, and stopped when this
    loop is done — so it is one process behind every session rather than one
    per client. That is what the gateway was always documented to be, and it
    buys three things a per-client gateway cannot:

    * **The keychain is unlocked once per server run.** The passphrase opens
      the store inside the gateway process, so a gateway that outlives the
      client outlives the unlock, and the second client is not asked again.
    * **Starting it is a startup failure.** A broken install says so before it
      says it is listening, rather than once per client at their first tool
      call.
    * **A session costs a session.** Ending one no longer takes the egress
      proxy and the secret store down with it.

    Stopping is a signal, handled by ``_StopSignals``, or the ``q`` key when
    there is a terminal to type it on (``_QuitKey``). Both reach the same
    ``request_stop``, so there is one way to stop however it was asked for.
    This loop ends when its listener says there are no more clients, which is
    the same ending whether the listener was closed by a signal, a keystroke,
    or the caller.
    """
    listener = SupervisorListener(address)
    # Once, here, because the log covers the run of the process that writes it
    # and this process's run is the whole server's. Clearing it per session
    # instead would throw away the record of every earlier client each time a
    # new one connected, on the one deployment where there are earlier clients
    # to lose. It grows for as long as the server runs; ``LOG_OUTPUT_TYPE=none``
    # is how a long-lived one turns it off.
    clear_log()
    gateway = GatewayProcess()
    # Asked once, from the backend name, because the gateway binds its socket
    # at startup and every session here runs on the same kind of backend.
    bind_host = gateway_bind_host_for(backend)
    # The session being served, kept across connections. A client closing its
    # tab is a detach, so the session it was watching outlives it and the next
    # client attaches to that rather than starting a second one.
    session: Optional[Supervisor] = None
    try:
        # Before the first client, so a gateway that cannot start is reported
        # by the process that failed to start it rather than by whoever
        # happened to connect first.
        gateway.start(bind_host=bind_host)
        with _StopSignals(listener) as signals, _QuitKey(signals.request_stop) as quit_key:
            # Printed from inside the contexts, so what it says about stopping
            # is what is actually armed rather than what was hoped for.
            print(f"supervisor listening on {listener.host}:{listener.port}", file=sys.stderr)
            # The token is in the URL because that is how it reaches a browser:
            # the user opens this, and the page hands it back on the socket it
            # opens. A client that was never given this address cannot have it.
            print(f"  open {listener.url}", file=sys.stderr)
            stop_key = "press q to stop, or Ctrl-C" if quit_key.armed else "press Ctrl-C to stop"
            print(f"  {stop_key}", file=sys.stderr)
            while True:
                transport = listener.accept()
                if transport is None:
                    return EXIT_OK
                # Idempotent while it is running, and a restart for one that
                # died under the previous client — which is the only thing that
                # makes a shared gateway safe to depend on. A restarted gateway
                # has a locked store again, and the next client is asked for
                # the passphrase, which is the truthful answer.
                gateway.start(bind_host=bind_host)
                if session is not None and session.ended:
                    # Collected here rather than on the thread that ended it:
                    # that thread is one attachment among several, and the
                    # session is not its to bury.
                    code = session.finish()
                    session = None
                    if code == EXIT_FATAL:
                        return code
                if session is None:
                    session = Supervisor(
                        build_backend(backend),
                        gateway=gateway,
                        owns_gateway=False,
                        # A graph run needs a backend per node it runs at once,
                        # so it is given the means to make them rather than the
                        # one above, which serves this session itself.
                        backend_factory=lambda: build_backend(backend),
                    )
                    session.start()
                    signals.serving(session)
                # On a thread, so this loop goes straight back to accepting.
                threading.Thread(
                    target=_attach, args=(session, transport), daemon=True
                ).start()
    except KeyboardInterrupt:
        return EXIT_OK
    finally:
        # The session outlives its clients but not its server: nothing else is
        # going to end one that is still running, and leaving it would leave a
        # runtime and its grant behind.
        if session is not None:
            session.finish()
        # The gateway goes with the server that started it, after the last
        # session it served has ended.
        gateway.close(None)
        listener.close()


def _attach(session: "Supervisor", transport: Transport) -> None:
    """Read one connection into a session, and let go of it when it ends.

    Nothing here ends the session. A client's connection dying — cleanly or
    otherwise — is a detach: the runtime, the history and any turn in flight
    stay with the session for whoever attaches next.
    """
    try:
        session.attach(transport)
    except PeerGoneError as e:
        # The connection died in a way that could not be read as an ordinary
        # end. Still only this client's affair.
        print(f"client gone: {e}", file=sys.stderr)
    except Exception as e:
        # This runs on a thread of its own, so an exception escaping here would
        # be lost and take nothing but this attachment with it. Said out loud
        # instead, and the session goes on serving whoever attaches next.
        print(f"attachment ended: {e!r}", file=sys.stderr)


# Where the supervisor listens when nothing says otherwise. Loopback, and only
# loopback, for the reason ``SupervisorListener`` refuses anything else.
DEFAULT_LISTEN_ADDRESS = f"127.0.0.1:{DEFAULT_SUPERVISOR_PORT}"


def main(argv=None) -> int:
    # Before the arguments are read, because the default backend below is one
    # of the settings the file carries, and before any child process is
    # started, because they are given this environment rather than the file.
    apply_settings_to_environment()

    parser = argparse.ArgumentParser(prog="semagentic-supervisor")

    # The two ways to serve, and a process does one or the other. Serving is
    # the whole of what this process is for, so one of them is what happens
    # when neither is asked for — and it is the server, because a client that
    # wants the other kind starts this process itself and says so.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--stdio",
        action="store_true",
        help="serve one client over stdin/stdout, the way a client that started this process does",
    )
    mode.add_argument(
        "--listen",
        metavar="ADDRESS",
        nargs="?",
        const=DEFAULT_LISTEN_ADDRESS,
        # Absent rather than defaulted, and the address is filled in below.
        # ``argparse`` skips the mutual-exclusion check for a value that *is*
        # the action's default, so a bare ``--listen`` defaulted to the same
        # object would not count as given — and ``--stdio --listen`` would be
        # quietly accepted while ``--stdio --listen HOST`` was refused.
        default=None,
        help=(
            f"serve clients on a socket (default: {DEFAULT_LISTEN_ADDRESS}). "
            "Loopback only: clients elsewhere reach it through an SSH tunnel."
        ),
    )
    parser.add_argument(
        "--backend",
        choices=list(BACKEND_NAMES),
        default=os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND,
    )
    args = parser.parse_args(argv)

    if args.stdio:
        return Supervisor(
            build_backend(args.backend),
            backend_factory=lambda: build_backend(args.backend),
        ).serve()

    try:
        return serve_clients(args.listen or DEFAULT_LISTEN_ADDRESS, args.backend)
    except EigenError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    main()
