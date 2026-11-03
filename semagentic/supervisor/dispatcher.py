"""The client seam: one connection's requests, and the answers that go back.

A client talks to the supervisor over a transport, and this is what is on this
end of it. It reads frames, runs one request at a time on a thread of its own,
and writes what comes back — for a browser over a WebSocket, or anything else
that speaks the same verbs.

**It is not a session, and that distinction is the whole reason this class
exists.** A session is one node's: a runtime, the messages it has been given,
the node it is. The verbs a client sends are not all of that shape. `unlock`
opens the host's keychain before any session exists. `load_graph`, `save_graph`
and `check_graph` are about the authored files, which outlive every session that
ever runs them. `run_graph` starts a whole graph, which has no single node to be
a session of. This class reads requests and invokes the owning command handler;
answering them is the job of whichever thing they are actually about.

Three rules hold this together:

* **The record is kept here, and it outlives every connection.** :meth:`_send`
  adds each frame to the transcript before trying to write it, so a client that
  attaches later is caught up from that rather than from what it was there for,
  and a write that fails detaches rather than failing anything.
* **The work is on its own thread.** :meth:`_work` runs requests one at a time
  off a queue, so the thread doing a turn is never the thread reading the
  connection that asked for it — which is what lets a turn outlive the tab that
  started it.
* **An attachment is a view.** One at a time, and the newest wins.
"""

from __future__ import annotations

import os
import queue
import threading
import uuid
from typing import Any, Callable, List, Optional

from ..graph.problems import problem_details
from ..logger import log_fatal, now_stamp, write_entry
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError, error_code
from .gateway_process import GatewayProcess
from .memory import (
    SystemSettings,
    apply_system_settings,
    known_field_names,
    project_root,
    semagentic_home,
    system_settings,
)
from .models import forget_model, known_models, recent_models
from .session import Session
from .transport import Transport
from .workspace import check_graph, open_graph, remove_node, rename_node, save_graph

# How long a thread waiting on an approval sleeps before looking up. The wait
# is bounded rather than indefinite because the thing it is waiting for may
# never arrive: the client that was asked can close its tab, and a detached
# connection has to notice that rather than hold the turn open forever.
APPROVAL_POLL = 0.25

def _client_system_settings() -> dict:
    """The install's settings, as a client needs to see them.

    The stored values, except that the ones with a fallback are sent resolved.
    A field the user has not set is blank on disk, and a client autosaving on a
    blank interval — or writing a blank history policy into every node's config
    — would be acting on a value that means "unset" rather than on the value
    the supervisor would use.
    """
    settings = system_settings()
    data = settings.to_dict()
    data["auto_save_interval_seconds"] = settings.resolved_auto_save_interval()
    data["channel_message_max_chars"] = settings.resolved_channel_message_max_chars()
    data["history_policy"] = settings.resolved_history_policy()
    return data


class Dispatcher:
    """One supervisor's client seam: the session it serves, and who is watching.

    Process-lifetime, like the session it holds. Connections come and go
    against it — :meth:`attach` is called once per connection — and none of
    them owns anything here.
    """

    def __init__(
        self,
        session: Session,
        request_handler: Optional[Callable[[dict], None]] = None,
        gateway: Optional[GatewayProcess] = None,
        transport: Optional[Transport] = None,
        graph_path: Optional[str] = None,
        relay_keychain: Optional[Any] = None,
        first_attach: Optional[Callable[[], bool]] = None,
        mint_rid: Optional[Callable[[], int]] = None,
    ):
        self.session = session
        # Given the params of each frame of a page's audio, on a server that takes voice calls.
        self.call_audio: Optional[Callable[[dict], None]] = None
        # Gives each request a connection delivers its rid
        # (:mod:`semagentic.root.request_ids`). ``None`` where requests arrive
        # already numbered, which is how a child supervisor is handed its
        # passes.
        self.mint_rid = mint_rid
        # The client's ``id`` for each request numbered here, by rid, until its
        # result goes. Frames for that request carry it back, which is how the
        # client matches them to what it asked.
        self._reply_ids: dict = {}
        # Task test sessions are keyed by node name so different tasks may keep
        # independent runtimes instead of overwriting the one current session a
        # browser tab looks at.
        self.sessions: dict[str, Session] = {}
        self._session_key: Optional[str] = None
        self.request_handler = request_handler or self.dispatch_request
        # Held directly rather than reached for through the session, because
        # the keychain is not a session's: `unlock` is answered before one
        # exists, and the same gateway serves every session after it.
        self.gateway = gateway or session.gateway
        # The relay's copy of the same keychain, on a server that runs one:
        # anything with ``locked()`` and ``unlock(passphrase)``. It decrypts
        # the store in its own process, so the passphrase that opens the
        # gateway's store is forwarded to it too, and one prompt opens both.
        self.relay_keychain = relay_keychain
        # Answers, once per project, whether this is the first client ever to
        # attach to it. ``None`` where no project is served, which is never.
        self.first_attach = first_attach
        # Which graph this supervisor reads, for the verbs that are about the
        # authored files rather than about a running node. The session is given
        # the same value for its own reason — it has to find the node it runs.
        self.graph_path = graph_path
        # The one connection this was built around, when it was built around
        # one. ``None`` on a server, where connections arrive at :meth:`attach`
        # instead.
        self.transport = transport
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
        # Everything sent to a client, in order, as a client sees it. It
        # belongs here rather than to a socket: a client attaching later is
        # caught up from this rather than from what it was there for, and one
        # that never attaches costs nothing.
        #
        # Not the process log in ``logger.py``, which records every hop between
        # processes for diagnostics, and not the runtime's ``history``, which is
        # the messages the model is given. Clearing that one leaves this one
        # standing: what the user has already been shown does not un-happen.
        self._transcript: List[dict] = []
        # The connection watching, if any. ``None`` is ordinary — the work goes
        # on, and what it produces waits in the transcript above.
        self._attachment: Optional[Transport] = None
        # A task Test session has its own transcript, so moving to a different
        # task's Test tab cannot replay the session that was active most
        # recently.
        self._test_transcripts: dict[str, List[dict]] = {}
        # Requests read off an attachment, for the worker to run one at a time.
        # A turn runs on the worker's thread rather than on the reader's, which
        # is what lets it outlive the connection that asked for it.
        self._requests: "queue.Queue[Optional[dict]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        # Whether the session this serves is over. A connection going away does
        # not set it: only ``shutdown``, a fatal, or the supervisor stopping do.
        self._ended = False
        self._exit_code = EXIT_OK
        # The rid of the request the worker is handling, for work done on its
        # behalf by code that is not handed the request itself.
        self._last_rid: Optional[int] = None
        # The answer to the one approval that may be outstanding. Delivered by
        # whichever attachment is reading, and waited for on the worker thread.
        self._approval_reply: Optional[dict] = None
        self._approval_ready = threading.Event()
        # Which approval is outstanding, so a decision for an older one — from
        # a client that has since been displaced — is not taken for this one.
        self._pending_approval: Optional[int] = None
        # Workflow run state, kept server-side so a reconnecting client sees the
        # current state. When a workflow run is active, these hold the run's data.
        self._workflow_run_id: Optional[str] = None
        self._workflow_status: str = "idle"  # "idle", "ready", "running", "completed"
        self._workflow_transcript: List[dict] = []
        self._workflow_sinks: List[Callable[[dict], None]] = []

    def session_for(self, node: Optional[str], *, create: bool = False) -> Session:
        """The live session for a node, creating one if this is a task test.

        A browser tab may open several task Test chats, each of which needs its
        own runtime and transcript. The single-session object remains the
        current active session for compatibility with the rest of the code and
        the existing interactive session verbs.
        """
        key = str(node or "")
        if not key:
            return self.session
        existing = self.sessions.get(key)
        if existing is not None:
            return existing
        if not create:
            return self.session

        if self.session.backend_factory is not None:
            backend = self.session.backend_factory()
        else:
            backend = self.session.backend
        created = Session(
            backend,
            gateway=self.gateway,
            backend_factory=self.session.backend_factory,
            graph_path=self.graph_path,
            proxy=self.session.proxy,
        )
        self.sessions[key] = created
        return created

    @property
    def last_rid(self) -> Optional[int]:
        """The rid of the request the worker is handling."""
        return self._last_rid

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

    def _send_workflow_event(self, rid: int, node: str, event: dict) -> None:
        """Send a workflow event and add it to the workflow transcript.

        Workflow events are kept separate from session events because they have
        different lifecycles and reconnecting clients need to see the workflow
        state even if no session is active.
        """
        full_event = {"rid": rid, "type": "event", "event": {**event, "node": node}}
        with self._send_lock:
            self._workflow_transcript.append({"type": "event", "event": {**event, "node": node}})
            if self._attachment is not None:
                try:
                    self._attachment.send(full_event)
                except Exception:
                    # Connection lost; detach will be handled on next receive.
                    pass
            sinks = list(self._workflow_sinks)
        for sink in sinks:
            try:
                sink(full_event)
            except Exception:
                pass

    def submit(self, request: dict) -> None:
        """Put one non-client request onto the same worker queue clients use."""
        self._requests.put(request)

    def add_workflow_sink(self, sink: Callable[[dict], None]) -> None:
        """Subscribe a process-local consumer to workflow events."""
        with self._send_lock:
            self._workflow_sinks.append(sink)

    def send_job_event(self, event: dict) -> None:
        """Stream one update to a root-owned job.

        Not added to the transcript: root keeps each job's own record, and a
        client catches up from that with ``list_jobs``.
        """
        self._send(event, record=False)

    def remove_workflow_sink(self, sink: Callable[[dict], None]) -> None:
        with self._send_lock:
            self._workflow_sinks = [existing for existing in self._workflow_sinks if existing is not sink]

    def app_result(self, node: str, call_id: str) -> dict:
        """An app emitted by this node's single-task Test session."""
        with self._send_lock:
            frames = list(self._test_transcripts.get(node, []))
        for frame in reversed(frames):
            event = frame.get("event") or {}
            if event.get("type") == "tool_result" and event.get("id") == call_id:
                app = event.get("app")
                if (
                    isinstance(app, dict) and app.get("tool") == event.get("name")
                    and "error" not in app
                ):
                    return app
                break
        raise EigenError("this Test session has no such interactive map", code="supervisor.dispatcher.test_session_no_such")

    def _record(self, payload: dict) -> None:
        """Put one frame in the transcript without sending it to anybody.

        For what the attached client already knows and a later one will not.
        """
        with self._send_lock:
            self._transcript.append(payload)
            if self._session_key:
                self._test_transcripts.setdefault(self._session_key, []).append(payload)

    def _stamp(self, request: dict) -> None:
        """Give one request from the client its rid, and keep its ``id`` for the reply."""
        rid = self.mint_rid()
        request["rid"] = rid
        with self._send_lock:
            self._reply_ids[rid] = request.get("id")

    def _with_reply_id(self, payload: dict) -> dict:
        """``payload`` with the client's ``id`` on it, when it answers a request numbered here.

        The result is the last frame of a request, so it lets the ``id`` go.
        Called with ``_send_lock`` held.
        """
        rid = payload.get("rid")
        if rid is None or rid not in self._reply_ids:
            return payload
        if payload.get("type") == "result":
            reply_id = self._reply_ids.pop(rid)
        else:
            reply_id = self._reply_ids[rid]
        return {**payload, "id": reply_id}

    def _send(self, payload: dict, record: bool = True) -> None:
        """Add one frame to the transcript, and give it to whoever is attached.

        Recorded first and unconditionally, because the record is this class's
        and the connection is not: a client that attaches after this was sent is
        caught up from the transcript, and one that never attaches costs
        nothing.

        Writing is best effort for the same reason. A connection that has gone
        detaches here rather than ending anything — the work carries on, and
        what it produces waits in the transcript for whoever attaches next.
        """
        with self._send_lock:
            if record:
                self._transcript.append(payload)
                if self._session_key:
                    self._test_transcripts.setdefault(self._session_key, []).append(payload)
            # The ``id`` goes on the copy sent, not the one recorded: it is the
            # sending connection's, and a client that attaches later numbers its
            # own requests from scratch.
            outgoing = self._with_reply_id(payload)
            transport = self._attachment
            if transport is None:
                return
            try:
                transport.send(self._dated(outgoing))
            except EigenError:
                self._attachment = None

    def keychain_locked(self, rid) -> bool:
        """Whether any process that reads the keychain still needs the passphrase.

        The relay's store is asked about as well as the gateway's: a relay
        started after the gateway was unlocked has its own copy still locked.
        """
        if self.gateway.needs_unlock(rid):
            return True
        return self.relay_keychain is not None and self.relay_keychain.locked()

    def _test_call_ended(self, rid: int, failure: Optional[Exception]) -> None:
        # An event rather than a failed result, so it is in the record a chat is redrawn from.
        if failure is not None:
            self._send({"rid": rid, "type": "event", "event": {
                "type": "call_failed", "detail": str(failure), "code": error_code(failure),
            }})
        self._send({"rid": rid, "type": "result", "ok": True, "result": {"done": failure is None}})

    def send_result(self, rid, result) -> None:
        """Send a successful command result to the attached client."""
        self._send({"rid": rid, "type": "result", "ok": True, "result": result})

    def send_error(self, rid, error: str, problems: Optional[List[str]] = None, *, code: str) -> None:
        """Send a recoverable command error to the attached client.

        ``problems`` is each thing wrong, when the error is a list of them, so
        the client can show them one by one rather than as one block of text.
        ``problem_details`` carries them with their codes, as ``check_graph`` does.
        ``code`` names where the error was raised (:class:`EigenError`).
        """
        frame = {"rid": rid, "type": "result", "ok": False, "error": error, "code": code}
        if problems:
            frame["problems"] = list(problems)
            frame["problem_details"] = problem_details(problems)
        self._send(frame)

    def close_workflow(self, job_id: str) -> None:
        """End one job's conversation.

        What every task in it remembers ends with it -- a pairing that begins
        with the first thing said and ends when somebody says the exchange is
        over, never at the end of a turn. ``job_id`` names the browser job this
        came from, for callers that route several; this dispatcher's own single
        direct graph pass (below) has no job id of its own, so it is the one
        that is actually reset here.
        """
        with self._send_lock:
            self._workflow_run_id = None
            self._workflow_status = "idle"
            self._workflow_transcript = []
        self.session.end_workflow(self._last_rid)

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
        attaching later is caught up from is what happened, not when a frame it
        will never see went out.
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
                            "code": "dispatcher.approval_id_mismatch",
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

    def _notify_stopping(self, rid) -> None:
        """Tell the client this end is going, while the connection still works.

        Sent before the teardown rather than after, so a client can say the
        server is shutting down instead of showing a connection that stopped
        answering for no stated reason. It is why :meth:`Transport.interrupt`
        ends only the read: a supervisor asked to stop can still speak.

        Best effort, and to whichever connection is attached rather than to
        the one in :attr:`transport`: on a server there is no such connection,
        and the client being told is the one that arrived later. A
        client that has already gone is the ordinary case here, not a failure
        worth ending a shutdown over.

        Not recorded. The transcript is what a later client is caught up from,
        and there is no later client for a process that is stopping.
        """
        self._send(
            {"rid": rid, "type": "shutdown", "reason": "supervisor is stopping"},
            record=False,
        )

    def _fatal(self, rid, error: str, *, code: str) -> None:
        """End this process's life in the right order.

        Log it, tear down the session, then tell the client. The gateway is not
        torn down here — it belongs to ``serve``, which stops it once, on the
        way out, however this process ends.

        To whichever connection is attached, like every other frame that goes
        out here: on a server there is no connection this was built around, and
        the client owed the error is the one attached now.
        """
        log_fatal("super", error)
        self.session.teardown(rid)
        self._send({"rid": rid, "type": "result", "ok": False, "fatal": True, "error": error, "code": code})

    def start(self) -> None:
        """Start the worker, before any connection is watching.

        Separate from :meth:`attach` because this outlives the connections it
        serves: the thread started here is the one that runs every request, and
        a client arriving or leaving does not repeat it.

        The gateway is not started here. It is install-lifetime and shared by
        every session, so the process that owns it starts it before any session
        exists — see ``Supervisor.start``.
        """
        if self._worker is None:
            self._worker = threading.Thread(
                target=self._work, name="dispatcher", daemon=True
            )
            self._worker.start()

    def attach(self, transport: Transport) -> None:
        """Read one connection until that connection goes.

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
        """Make this connection the one that is spoken to."""
        if self.mint_rid is not None:
            transport.stamp = self._stamp
        with self._send_lock:
            previous, self._attachment = self._attachment, transport
            if previous is not transport:
                # An ``id`` is the connection's own count, and a new connection
                # starts it again: a result still owed to the last one must not
                # arrive here under a number this one has reused.
                self._reply_ids.clear()
        if previous is not None and previous is not transport:
            self._displace(previous)

    @property
    def ended(self) -> bool:
        """Whether the session served here is over rather than merely unattached."""
        return self._ended

    def cancel(self) -> None:
        """Cut short the pass the worker is running, so :meth:`finish` need not wait for it.

        For a workflow being stopped, where the user wants the work to end now.
        Without it, ``finish`` waits for the pass to run to its end, however
        long the model takes.
        """
        self.session.cancel_workflow()

    def finish(self, *, forget: bool = True, rid: Optional[int] = None) -> int:
        """Stop the worker and tear the session down, once. Returns its code.

        Reached when the session has ended deliberately or the server is
        stopping — never because a client went away, which leaves the session
        running for whoever attaches next. ``forget`` false keeps what the
        workflow's nodes remember, for a conversation that is frozen rather than
        ended. ``rid`` is the request that ended it; a server stopping, or a
        conversation that went idle, has none.
        """
        self._drain_requests()
        self.session.teardown(rid, forget=forget)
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
                self._send({"rid": None, "type": "result", "ok": False, "error": str(e), "code": error_code(e)})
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
            if method == "call_audio":
                # Not behind whatever request the worker is on. Speech that waits
                # is speech that arrives late.
                params = msg.get("params") or {}
                tested = self.sessions.get(str(params.get("node") or ""))
                if tested is not None:
                    if tested.test_call is not None:
                        tested.test_call.spoken_audio(params.get("data"))
                elif self.call_audio is not None:
                    self.call_audio(params)
                continue
            self._requests.put(msg)

    def _deliver_approval(self, msg: dict) -> None:
        """Hand one decision to the turn waiting for it."""
        if self._pending_approval is None:
            self._send(
                {"rid": msg.get("rid"), "type": "result", "ok": False, "error": "no pending approval", "code": "dispatcher.no_pending_approval"}
            )
            return
        self._approval_reply = msg
        self._approval_ready.set()

    def _work(self) -> None:
        """Run a client's requests, one at a time, for as long as this lives.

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
            self.request_handler(req)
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

    def dispatch_request(self, req: dict) -> None:
        """Handle ordinary session and build requests from a client.

        Six different things, and the grouping below is the point of this
        class. The **gateway's** keychain, which no session owns and which is
        opened before the first one exists. The **authored files**, which
        outlive every session that runs them. The **install**, which outlives
        those files in turn — emptying it is not an edit to a graph. This
        **build**, which outlives every install of it — the curated model ids
        are the same answer on every machine. The **session**, which is one
        node's. And the **log**, which is the process's. Only the session group
        reaches :attr:`session`.
        """
        rid = req.get("rid")
        method = req.get("method")
        params = req.get("params") or {}
        # Kept because teardown reads it. A supervisor torn down before any
        # request arrived has none, and the ``None`` that reaches the log then
        # is the true one: there is no turn to attribute the teardown to.
        self._last_rid = rid

        try:
            if method == "log":
                # Fire and forget. The client is not waiting on a reply, and a
                # round trip per log line would put the log in the hot path of
                # the thing it observes.
                write_entry(params.get("entry") or {})

            # -- this connection's own view ----------------------------------
            elif method == "attach":
                # How a client that was not there for the earlier part of this
                # session catches up. The reply is not recorded: it is this
                # client's copy of the record, not a new entry in it.
                after = max(0, int(params.get("after") or 0))
                node = str(params.get("node") or "")
                target = self.sessions.get(node) if node else self.session
                transcript = self._test_transcripts.get(node, []) if node else self._transcript
                self._send(
                    {
                        "rid": rid,
                        "type": "result",
                        "ok": True,
                        "result": {
                            "events": transcript[after:],
                            "next": len(transcript),
                            "node": (target.node_name or "") if target is not None else "",
                            "started": target is not None and target.started,
                            # Workflow run state: what is current on the server.
                            # A reconnecting client sees the exact state the server
                            # is in, so disconnection has zero impact on workflow.
                            "workflow_run_id": self._workflow_run_id,
                            "workflow_status": self._workflow_status,
                            "workflow_events": self._workflow_transcript[after:],
                            # Which project this is, and the state folder in
                            # it. A client that has just
                            # attached is entitled to know which project it is
                            # looking at, and it is the same answer for every
                            # session, so it is said once here rather than
                            # repeated in each session's status.
                            "project": str(project_root()),
                            "home": str(semagentic_home()),
                            # True for the first client ever to attach to this
                            # project, which offers to fill its empty keychain.
                            "first_attach": bool(self.first_attach()) if self.first_attach else False,
                            # Sent with the catch-up rather than left to a
                            # second request, because a client without them
                            # would autosave on the wrong interval until the
                            # answer arrived.
                            "system_settings": _client_system_settings(),
                        },
                    },
                    record=False,
                )

            # -- the gateway's keychain, which belongs to no session ----------
            elif method == "needs_unlock":
                # The gateway owns the keychain state. Asking it on every
                # fresh attachment avoids relying on a stale install setting;
                # it also knows whether an empty store needs no passphrase.
                needed = self.keychain_locked(rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"needed": needed}})
            elif method == "unlock":
                # Sent before the first session, once the gateway has
                # reported a locked keychain. Forwarded, not held: this
                # process has no use for the passphrase, and keeping one
                # would put a key to every secret in a process that
                # reads none. The gateway checks it before the relay is given
                # it, so a mistyped one never reaches the relay.
                passphrase = str(params.get("passphrase") or "")
                self.gateway.unlock(passphrase, rid)
                if self.relay_keychain is not None:
                    self.relay_keychain.unlock(passphrase)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"unlocked": True}})
            elif method == "secrets_status":
                # What the "Manage secrets" dialog needs before it draws
                # anything. Forwarded, like ``unlock``: this process holds no
                # secret, only the gateway that reads them.
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": self.gateway.secrets_status(rid),
                })
            elif method == "get_secrets":
                # Every stored secret's current value, so the dialog can show
                # what is actually stored rather than asking blind. Forwarded
                # the same way: this process never holds one either.
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": self.gateway.get_secrets(rid),
                })
            elif method == "set_secrets":
                # The dialog's OK button. Forwarded whole, and the flag this
                # install remembers is only ever set to what the gateway
                # actually did — a passphrase that failed to unlock the store
                # leaves every secret untouched, and the flag with it.
                incoming = params.get("values")
                passphrase = str(params.get("passphrase") or "")
                stored = self.gateway.set_secrets(
                    incoming if isinstance(incoming, dict) else {},
                    passphrase,
                    rid,
                )
                # The gateway has just rewritten the store under this
                # passphrase, which may not be the one the relay holds. The
                # relay reads the file afresh on every lookup, so it is given
                # the new one rather than left decrypting with the old.
                if passphrase and self.relay_keychain is not None:
                    self.relay_keychain.unlock(passphrase)
                current = system_settings().to_dict()
                current["secrets_stored"] = stored
                apply_system_settings(SystemSettings.from_dict(current))
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": _client_system_settings(),
                })

            # -- the authored graph, which outlives every session -------------
            # Each of these is a route and nothing more: what a graph is
            # belongs to :mod:`semagentic.graph`, and where the install keeps
            # one to :mod:`semagentic.supervisor.workspace`. They are the whole
            # of what a client may do to the authored files — there is no other
            # way in, and no verb below the graph: a client authors a graph, and
            # one node of it is a graph with one node in it.
            elif method == "check_graph":
                self._send({"rid": rid, "type": "result", "ok": True, "result": check_graph(self.graph_path)})
            elif method == "load_graph":
                self._send({"rid": rid, "type": "result", "ok": True, "result": open_graph(self.graph_path)})
            elif method == "delete_node":
                # The one edit a save cannot express. `save_graph` writes the
                # graph it is given and leaves a spec it does not name on disk,
                # so a client that has dropped a task has no way to say the
                # node's files should go — this is that way, and it names the
                # node rather than describing a graph without it.
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": remove_node(params, self.graph_path),
                })
            elif method == "save_graph":
                self._send({"rid": rid, "type": "result", "ok": True, "result": save_graph(params, self.graph_path)})
            elif method == "rename_node":
                self._send({"rid": rid, "type": "result", "ok": True, "result": rename_node(params, self.graph_path)})

            # -- the install's own settings, which outlive every workflow -----
            # Separate verbs from the graph's, because they are a separate
            # document: a workflow travels to another install and these do not.
            # Keeping them apart is also what stops a client writing the
            # install's settings by describing a graph.
            elif method == "get_system_settings":
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": _client_system_settings(),
                })
            elif method == "save_system_settings":
                # Only the fields this version knows, so a payload from another
                # process cannot add a key by naming one. Values are taken as
                # given: an unusable one falls back to its default where it is
                # read, rather than making the save fail.
                known = known_field_names()
                current = system_settings().to_dict()
                incoming = params.get("settings")
                current.update({
                    key: value
                    for key, value in (incoming if isinstance(incoming, dict) else {}).items()
                    if key in known
                })
                # Applied to this process as well as written, so a client is
                # not told a setting took while the supervisor still runs on the
                # old one. The log's path is resolved per write, so the next
                # entry lands in the new place.
                apply_system_settings(SystemSettings.from_dict(current))
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": _client_system_settings(),
                })

            # -- what this build knows, which belongs to no install ----------
            elif method == "list_known_models":
                # The curated ids and the engine names, so every client offers
                # the same ones. Constants, so this is answered with no session,
                # no keychain and no provider behind it — it is what the build
                # knows a provider serves, not what an account can reach.
                self._send({"rid": rid, "type": "result", "ok": True, "result": known_models()})

            # -- what the install has noticed, which belongs to no session ----
            elif method == "recent_models":
                # The ids this install has been asked to run. Answered without
                # a session because a client wants them before it starts one:
                # it is filling in a picker, not asking a provider anything.
                self._send({"rid": rid, "type": "result", "ok": True, "result": recent_models()})
            elif method == "forget_model":
                # The only thing a client may do to that list. It cannot add
                # one: what belongs there is what actually ran.
                self._send({
                    "rid": rid, "type": "result", "ok": True,
                    "result": forget_model(str(params.get("model") or "")),
                })

            # -- a run of the whole graph, which is no single node's session --
            elif method == "run_graph":
                # One workflow chat may run the graph several times, once per
                # prompt. Its transcript and identity live until end_workflow;
                # only the first prompt opens them.
                if self._workflow_run_id is None:
                    with self._send_lock:
                        self._workflow_run_id = uuid.uuid4().hex[:12]
                        self._workflow_transcript = []
                self._workflow_status = "running" if params.get("inputs") or params.get("chain") or params.get("wake") or params.get("call") else "ready"

                inputs = params.get("inputs") or {}
                if inputs:
                    prompt_parts = []
                    for value in inputs.values():
                        values = value if isinstance(value, list) else [value]
                        prompt_parts.extend(str(item) for item in values)
                    prompt_event = {"type": "workflow_prompt", "text": "\n".join(prompt_parts)}
                    origin = params.get("origin")
                    if isinstance(origin, dict):
                        prompt_event["origin"] = {
                            key: str(value)
                            for key, value in origin.items()
                            if key in {"channel", "account", "sender", "sender_label", "conversation"}
                        }
                    self._send_workflow_event(
                        rid,
                        "",
                        prompt_event,
                    )

                result = self.session.run_graph(
                    rid,
                    params,
                    send=lambda node, event: self._send_workflow_event(
                        rid, node, event
                    ),
                    approver=lambda node: (
                        lambda _rid, name, input_dict: self._approval_callback(
                            _rid, name, input_dict, node
                        )
                    ),
                )
                # The runner's id names this graph pass. The workflow id names
                # the chat containing every pass until the user ends it.
                result["workflow_run_id"] = self._workflow_run_id
                if result.get("status") == "ready":
                    # Still waiting for first prompt, don't change status.
                    pass
                else:
                    outcomes = result.get("nodes") or []
                    if not all(outcome.get("status") == "ok" for outcome in outcomes):
                        self._workflow_status = "failed"
                    elif self.session.workflow_open_inputs():
                        self._workflow_status = "waiting_for_input"
                    else:
                        self._workflow_status = "completed"
                self._send({"rid": rid, "type": "result", "ok": True, "result": result})

            # -- one node's session -------------------------------------------
            elif method == "start_session":
                # A session being replaced takes the record with it. The
                # transcript is what a client attaching later is caught up
                # from, and turns belonging to a node that is no longer running
                # are not a record of the session that is. Cleared here rather
                # than in the session, because the record was never the
                # session's — nothing between this and the start writes to it.
                node = str(params.get("node") or "")
                test = bool(params.get("test"))
                target = self.session_for(node, create=bool(node and test))
                if node and test:
                    self._session_key = node
                    self.session = target
                    self._test_transcripts[node] = []
                elif not node:
                    self._session_key = None
                    self.session = self.session_for(None)
                if target.started:
                    with self._send_lock:
                        self._transcript = []
                target.start_node(
                    node,
                    params.get("config") or {},
                    rid,
                    approver=self._approval_callback,
                    test=test,
                )
                self._send({"rid": rid, "type": "result", "ok": True, "result": target.status(rid)})
            elif method == "end_session":
                # The session ends; this process does not. One supervisor holds
                # one session at a time, so ending one leaves it able to start
                # the next — a user finished with a chat has not said they are
                # finished with the editor.
                #
                # The record goes with it, for the same reason it does when
                # `start_session` replaces one: the transcript is what a client
                # attaching later is caught up from, and turns belonging to a
                # session that has ended are not a record of anything running.
                node = str(params.get("node") or "")
                target = self.session_for(node, create=False)
                if node:
                    self._session_key = None
                    self.session = self.session_for(None)
                    self.sessions.pop(node, None)
                    self._test_transcripts.pop(node, None)
                with self._send_lock:
                    self._transcript = []
                target.forget()
                target.teardown(rid)
                # Not recorded, or the record cleared a line above would hold
                # one frame: the last word about a session that is no longer
                # there for a later client to be caught up on.
                self._send(
                    {"rid": rid, "type": "result", "ok": True, "result": {"ended": True}},
                    record=False,
                )
            elif method == "run_turn":
                prompt = str(params.get("prompt", ""))
                node = str(params.get("node") or "")
                target = self.session_for(node, create=False)
                if node:
                    self._session_key = node
                    self.session = target
                # Recorded and not sent. The client that asked has already put
                # its own prompt on screen, but the record is what a client
                # attaching later is caught up from, and a transcript of
                # answers with nothing they answer is not one.
                self._record({"rid": rid, "type": "event", "event": {"type": "prompt", "text": prompt}})
                for event in target.run_turn(rid, prompt):
                    self._send({"rid": rid, "type": "event", "event": event})
                # What the node emitted, sent after the turn it belongs to. The
                # tool call that produced it is already in the stream, but a tool
                # call is a step and this is the answer — a client drawing only
                # the stream would show the node reporting how many bytes it
                # wrote and never what they said.
                for message in target.spoken():
                    self._send({"rid": rid, "type": "event",
                                "event": {"type": "output", "output": message}})
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"done": True}})
            elif method == "start_test_call":
                # Answered when the call ends, like a turn. It runs on its own thread,
                # so this worker is free to take the request that hangs up.
                node = str(params.get("node") or "")
                self.session_for(node, create=False).start_test_call(
                    rid,
                    lambda event, rid=rid, node=node: self._send(
                        {"rid": rid, "type": "event", "event": {**event, "node": node}}),
                    lambda frame, node=node: self._send(
                        {**{key: frame[key] for key in ("data", "clear") if key in frame},
                         "type": "call_audio", "node": node, "unlogged": True},
                        record=False),
                    lambda failure, rid=rid: self._test_call_ended(rid, failure),
                )
            elif method == "end_test_call":
                call = self.session_for(str(params.get("node") or ""), create=False).test_call
                if call is not None:
                    call.hang_up()
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"ended": call is not None}})
            elif method == "test_call_input":
                call = self.session_for(str(params.get("node") or ""), create=False).test_call
                if call is None:
                    raise EigenError("this session has no call open", code="supervisor.dispatcher.no_call_open")
                text = str(params.get("text") or "")
                self._record({"rid": call.rid, "type": "event", "event": {"type": "prompt", "text": text}})
                call.typed(text)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"sent": True}})
            elif method == "clear_history":
                node = str(params.get("node") or "")
                target = self.session_for(node, create=False)
                if node:
                    self.session = target
                target.clear_history(rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": {"cleared": True}})
            elif method == "set_config":
                node = str(params.get("node") or "")
                target = self.session_for(node, create=False)
                if node:
                    self.session = target
                status = target.set_config(params.get("config") or {}, rid)
                self._send({"rid": rid, "type": "result", "ok": True, "result": status})
            elif method == "status":
                node = str(params.get("node") or "")
                target = self.session_for(node, create=False)
                if node:
                    self.session = target
                self._send({"rid": rid, "type": "result", "ok": True, "result": target.status(rid)})
            elif method == "models":
                self._send({"rid": rid, "type": "result", "ok": True, "result": self.session.list_models(rid)})
            elif method == "approval_decision":
                self._send({"rid": rid, "type": "result", "ok": False, "error": "no pending approval", "code": "dispatcher.no_pending_approval"})
            elif method == "shutdown":
                # The session itself, ended deliberately. This is the one way
                # it ends now that a client leaving is only a detach — a tab
                # that closes keeps its session, and a user who says they are
                # finished does not.
                self.session.teardown(rid)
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
                self._send({"rid": rid, "type": "result", "ok": False, "error": f"unknown method: {method}", "code": "dispatcher.unknown_method"})
        except EigenError as e:
            if e.recoverable:
                # A failed turn is not a failed session: report it and keep
                # serving so the user can try again.
                self._send({"rid": rid, "type": "result", "ok": False, "error": str(e), "code": error_code(e)})
                return
            self._fatal(rid, str(e), code=error_code(e))
            self._ended, self._exit_code = True, EXIT_FATAL
        except Exception as e:
            # Unknown, so unrecoverable by definition — this process is in a
            # state nobody reasoned about.
            self._fatal(rid, f"unknown: {e!r}", code="dispatcher.unexpected")
            self._ended, self._exit_code = True, EXIT_FATAL

    # -- serving one connection for the whole of a session's life ------------

    def serve_one(self) -> int:
        """Read :attr:`transport` until it ends, answer what it asked, return.

        For a supervisor that is its own process: its client started it, so
        that connection ending is the session ending and there is no next
        client to keep anything for. A server keeps its sessions instead and
        calls :meth:`attach` per connection.

        The sequence here is not obvious, and each step is load-bearing:

        * **Drained while still bound.** The answers to what this client asked
          have to reach it, and detaching first would record them and send them
          nowhere — on this path the connection is the only audience, and it is
          still there until the replies are out.
        * **A stop is explained before the read ends.** The client is owed a
          reason and gets it while the connection can still carry one.
        * **Then the read side goes.** The caller's log drain reads the
          client's last entries until it sees the end of the input, and on a
          connection this end is closing there is no end coming — the client
          has not left, it is being left.
        """
        self.transport.open()
        self._bind(self.transport)
        self._read_from(self.transport)
        self._drain_requests()
        if self._stopping:
            # No request asked for this: the process is being stopped.
            self._notify_stopping(None)
            self.transport.interrupt()
        return self._exit_code
