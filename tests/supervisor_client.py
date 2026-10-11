"""A client of the supervisor: the protocol, over whichever transport.

This is the whole of what talking to a supervisor involves — open a connection,
send a request and read its result, stream a run's events until it ends, and say
goodbye. It renders nothing and prompts for nothing, so a test can drive a
supervisor without reimplementing the protocol.

It lives here rather than in the package because nothing a user runs speaks
this side of the seam: the client this project serves is the browser dashboard,
which speaks it in JavaScript. What this end covers is the *line* client the
doorman still accepts — a socket carrying JSON lines rather than a WebSocket —
and the server behaviour that is easiest to drive over one: a session outliving
the client watching it, a gateway outliving every client on the server, a
keychain unlocked once for all of them.

It reads no long-lived credential. The one secret that passes through it is the
keychain passphrase, forwarded to the gateway on behalf of whoever collected it
— which is not this class, because collecting one means having somewhere to ask.
"""

from __future__ import annotations

from collections import deque
from typing import Callable, Optional

from semagentic.logger import set_sink
from semagentic.runtime.errors import EigenError, FatalError
from semagentic.supervisor.transport import Transport

# How many of the client's own entries to hold before the oldest are lost.
#
# The realistic ceiling is one turn's events, so this is a bound on a runaway
# rather than a working limit. Dropping the oldest is the right end to lose:
# the entries nearest a failure are the ones worth having.
_LOG_QUEUE_MAX = 10000


class SupervisorClient:
    def __init__(self, transport: Transport):
        # Named rather than chosen. A supervisor is a server and was serving
        # before this client existed, so where it is answering is the caller's
        # to say; this end only speaks the protocol over what it is handed.
        self.transport = transport
        self._seq = 0
        self._pending_approval_ids: set[int] = set()
        # Whether this connection has been opened. Not the same question as
        # whether the transport is: the supervisor was serving before this
        # client existed, and opening is this end deciding to speak to it.
        self._connected = False

        # This process does not write the log; the supervisor does.
        self._log_queue: deque[dict] = deque(maxlen=_LOG_QUEUE_MAX)
        self._streaming = False
        set_sink(self._log_sink)

    # -- the log ------------------------------------------------------------

    def _log_sink(self, entry: dict) -> None:
        """Take one entry from the logger and get it to the writer.

        An entry recording a frame is made while that frame is being sent, so
        forwarding it here puts it on the wire ahead of the frame it describes,
        and the supervisor writes the two in the order they happened.

        The exception is a streaming run, which is why the queue exists: the
        supervisor is writing events then and is not reading its stdin, so a
        client that forwarded an entry per received event would fill the pipe
        and block — while the supervisor blocked writing the next event to a
        client that had stopped reading. Two processes wedged, on the path that
        exists to observe them.
        """
        self._log_queue.append(entry)
        if not self._streaming:
            self._flush_logs()

    def _flush_logs(self) -> None:
        """Hand queued entries to the supervisor, at a moment it is reading."""
        while self._log_queue:
            entry = self._log_queue.popleft()
            try:
                self.transport.send({"method": "log", "params": {"entry": entry}})
            except Exception:
                # The supervisor is gone or not yet started. Everything still
                # queued shares that fate, so stop rather than spin.
                self._log_queue.appendleft(entry)
                return

    # -- the connection -----------------------------------------------------

    def connect(self) -> None:
        """Open the connection. Doing it twice is doing it once."""
        if self._connected:
            return
        self.transport.open()
        self._connected = True

    def close(self) -> None:
        # The client's record of *receiving* the shutdown result is the one
        # entry that cannot reach the log: by the time it is made, the process
        # that writes the log has already been told to stop. The supervisor's
        # record of sending that result stands in its place.
        if not self.transport.is_open():
            return
        self._connected = False
        try:
            self.request("shutdown", {})
        except Exception:
            pass
        finally:
            self.transport.close()

    # -- the keychain -------------------------------------------------------
    #
    # Both are ordinary verbs, and neither collects anything. The gateway is the
    # process that opens the store, so whether a passphrase is wanted is its
    # answer rather than a guess made here — which is what keeps this process
    # from importing the secret module to find out. Who asks the user, and how,
    # belongs to whichever client has somewhere to ask.

    def needs_unlock(self) -> bool:
        return bool(self.request("needs_unlock", {}).get("needed"))

    def unlock(self, passphrase: str) -> None:
        self.request("unlock", {"passphrase": passphrase})

    # -- verbs --------------------------------------------------------------

    def start(self, overrides: Optional[dict] = None, node: Optional[str] = None) -> dict:
        """Start a session on one node.

        The node is named by the caller. Nothing here decides which one: no node
        in a graph is the one a supervisor would otherwise pick, and the config
        chain — the node's own spec, the install's defaults — is resolved where
        the node is known, which is the other end.
        """
        self.connect()
        return self.request("start_session", {"config": dict(overrides or {}), "node": node})

    def status(self) -> dict:
        return self.request("status", {})

    def run_turn(self, prompt: str):
        """One turn on the session this connection started, as a stream of events."""
        return self.events("run_turn", {"prompt": prompt})

    def send_approval(self, approval_id: int, approved: bool) -> None:
        request_id = self._next_id()
        self._pending_approval_ids.add(request_id)
        self._send(
            {
                "id": request_id,
                "method": "approval_decision",
                "params": {"approval_id": approval_id, "approved": bool(approved)},
            }
        )

    # -- the wire -----------------------------------------------------------

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def _send(self, payload: dict) -> None:
        self.transport.send(payload)

    def _read(self) -> dict:
        msg = self.transport.receive()
        if msg is None:
            # What the end of the input means is the transport's to say: a
            # supervisor this process started has an exit code, and one it
            # connected to has an address that stopped answering.
            raise EigenError(self.transport.disconnect_reason())
        return msg

    def request(self, method: str, params: dict) -> dict:
        self._flush_logs()
        request_id = self._next_id()
        self._send({"id": request_id, "method": method, "params": params})
        while True:
            msg = self._read()
            if msg.get("id") != request_id:
                continue
            if msg.get("type") != "result":
                continue
            if not msg.get("ok", False):
                if msg.get("fatal") is True:
                    raise FatalError(msg.get("error", "supervisor reported a fatal error"))
                raise EigenError(msg.get("error", f"supervisor {method} failed"))
            return msg.get("result", {})

    def events(self, method: str, params: dict):
        """Send one request and yield its events, returning its result at the end.

        A run and a turn are the same exchange from this end: events until the
        result arrives. What differs is only how many nodes are producing them,
        and that is on the events themselves.
        """
        request_id = self._next_id()
        self._send({"id": request_id, "method": method, "params": params})
        # The supervisor is writing events from here until its result arrives,
        # and is not reading. The client's entries wait that out.
        self._streaming = True
        try:
            while True:
                msg = self._read()
                mid = msg.get("id")
                if mid in self._pending_approval_ids and msg.get("type") == "result":
                    self._pending_approval_ids.discard(mid)
                    continue
                if mid != request_id:
                    continue
                if msg.get("type") == "event":
                    yield msg.get("event", {})
                    continue
                if msg.get("type") == "result":
                    if not msg.get("ok", False):
                        if msg.get("fatal") is True:
                            raise FatalError(
                                msg.get("error", "supervisor reported a fatal error")
                            )
                        raise EigenError(msg.get("error", f"{method} failed"))
                    return msg.get("result", {})
        finally:
            self._streaming = False
            self._flush_logs()

    def stream(self, method: str, params: dict, on_event: Callable[[dict], None]) -> dict:
        """The same exchange, driven for a caller that renders rather than iterates."""
        stream = self.events(method, params)
        while True:
            try:
                on_event(next(stream))
            except StopIteration as done:
                return done.value or {}
