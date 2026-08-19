"""One agent node's session: its runtime, its record, and the clients watching it.

A session belongs to the supervisor process rather than to any connection. It
is keyed by the node it runs — one node, one session — and it outlives the
clients that watch it: closing a tab detaches a view and does nothing else, and
the next client attaches to the same session and is caught up from the record
it kept.

Three things follow from that, and they are the whole of what this class is:

* **The record is the session's.** :meth:`_send` adds every frame to the
  transcript before trying to write it, and a write that fails detaches rather
  than failing the session.
* **The work is on its own thread.** :meth:`_work` runs requests one at a time
  off a queue, so the thread doing a turn is never the thread reading the
  connection that asked for it.
* **An attachment is a view.** One at a time, and the newest wins.

The gateway is not this class's to start or stop. It is install-lifetime and
shared by every session (architecture §3.4), so a session registers its own
grant with it and revokes that on the way out, and nothing more.
"""

from __future__ import annotations

import os
import queue
import threading
from dataclasses import asdict
from typing import Callable, List, Optional

from ..config import AgentConfig
from ..graph.spec import NodeKind, NodeSpec, load_node
from ..logger import log_fatal, now_stamp, write_entry
from ..runtime.errors import (
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    GraphError,
)
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import SandboxBackend
from .gateway_process import GatewayProcess
from .runner import GraphRunner, mint_session_id, mint_session_token
from .transport import Transport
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


class Session:
    def __init__(
        self,
        backend: SandboxBackend,
        transport: Optional[Transport] = None,
        gateway: Optional[GatewayProcess] = None,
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
        # The one connection this session was built around, when it was built
        # around one. ``None`` on a server, where a session outlives every
        # connection and is given each one by :meth:`attach` instead.
        self.transport = transport
        self.gateway = gateway or GatewayProcess()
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
                transport.send(self._dated(payload))
            except EigenError:
                self._attachment = None

    @staticmethod
    def _dated(payload: dict) -> dict:
        """One outgoing frame, with this process's clock on it if it is a reply.

        The supervisor writes the log, so its clock is the one every entry has
        to be dated in — and a browser is on a machine of its own, agreeing
        with this one only as well as whatever disciplines the two. A second
        apart is ordinary and is thousands of times the hop being measured, so
        without this every streamed event is recorded as arriving before it
        left and ``tools/log_to_csv.py`` reads each one as two halves that
        never met.

        On replies rather than on everything, because a reading is only usable
        beside the moment the client sent the request it answers: that pair is
        what gives the round trip the estimate is drawn from. Events arrive
        unprompted and have no such moment.

        A copy, so the reading does not enter the transcript. What a client
        attaching later is caught up from is what this session did, not when a
        frame it will never see went out.
        """
        if payload.get("type") != "result":
            return payload
        return {**payload, "now": now_stamp()}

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

        Best effort, and to whichever connection is attached rather than to
        the one this session was built around: on a server there is no such
        connection, and the client being told is the one that arrived later. A
        client that has already gone is the ordinary case here, not a failure
        worth ending a shutdown over.

        Not recorded. The transcript is what a later client is caught up from,
        and there is no later client for a process that is stopping.
        """
        self._send(
            {"rid": rid, "type": "shutdown", "reason": "supervisor is stopping"},
            record=False,
        )

    def _fatal(self, rid, error: str) -> None:
        """End this process's life in the right order.

        Log it, tear down the session we created, then tell the client. The
        gateway is not torn down here — it belongs to ``serve``, which stops it
        once, on the way out, however this process ends.

        To whichever connection is attached, like every other frame this
        session sends: on a server there is no connection this session was
        built around, and the client owed the error is the one attached now.
        """
        log_fatal("super", error)
        self._teardown_session(rid)
        self._send({"rid": rid, "type": "result", "ok": False, "fatal": True, "error": error})

    def start(self) -> None:
        """Bring the session up, before any connection is watching it.

        Separate from :meth:`attach` because a session outlives the connections
        that watch it: what is started here belongs to the session, and a client
        arriving or leaving does not repeat it.

        The gateway is not started here. It is install-lifetime and shared by
        every session, so the process that owns it starts it before any session
        exists — see ``Supervisor.start``.
        """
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
