"""Transport abstractions between the client and supervisor.

Two of them, and the difference is where the supervisor is.

* **Local** — the client starts a supervisor of its own and speaks to it over
  that child's pipes. The supervisor's life is the client's life.
* **Remote** — the supervisor is already running, on this machine or on a host
  the user owns, and the client connects to a socket it is listening on. It
  started before this client and outlives it.

Both carry the same JSON-lines protocol in both directions, which is what keeps
the session contract in ``server.py`` free of any knowledge of which one it is
serving.
"""

from __future__ import annotations

import ipaddress
import json
import os
import select
import socket
import subprocess
import sys
from abc import ABC, abstractmethod
from typing import IO, Optional, Tuple

from ..logger import log_message
from ..runtime.errors import EigenError, PeerGoneError, TransportError
from .websocket import (
    HttpRequest,
    WebSocketConnection,
    WebSocketError,
    handshake_response,
    http_response,
    mint_token,
    read_http_request,
)


# How long to let the supervisor exit on its own after it has answered
# ``shutdown``. It has to cover the teardown that follows that answer: waiting
# on the runtime and the gateway for their own shutdown replies, then joining
# both log drains. Comfortably longer than the sum of those, because the cost
# of being too short is losing the record of how the session ended, and the
# cost of being too long is only paid by a supervisor that is already wedged.
SUPERVISOR_EXIT_GRACE = 10.0

# The port a listening supervisor binds when the address names no other
# (architecture §3.2). It is the server's port: a client on another machine
# reaches it by forwarding it to a local port of its own, which may be any.
DEFAULT_SUPERVISOR_PORT = 8080

# How long to wait for a supervisor to accept a connection. Only the connect is
# bounded — every read after it is waiting on a turn, and a turn takes as long
# as the model does.
CONNECT_TIMEOUT = 10.0

# How long a new connection has to say what it is before the listener drops it.
# Every client here speaks first — a JSON line, or an HTTP request — so this
# bounds nothing legitimate, and it keeps a connection that says nothing from
# holding the accept loop against the clients waiting behind it.
SNIFF_TIMEOUT = 10.0

# What a browser is told when it asks this port for a page. There is no page
# yet: this listener serves the client protocol, and the dashboard that would
# be served here is not built. Said plainly, because the alternative is a
# browser rendering whatever a line protocol makes of an HTTP request.
_NO_PAGE_YET = (
    "This is the semagentic supervisor's client port.\n"
    "It serves the client protocol over a WebSocket, not a page.\n"
)


def _is_log_frame(payload: dict) -> bool:
    """Whether this frame is itself a log entry on its way to the writer.

    Those are not logged. On the client the rule is load-bearing rather than
    tidy: logging a log frame would produce another one, without end.
    """
    return isinstance(payload, dict) and payload.get("method") == "log"


def parse_address(text: str) -> Tuple[str, int]:
    """Read ``host``, ``host:port`` or ``tcp://host:port`` into its two halves.

    A URL is accepted because that is the form a dashboard is configured with,
    but only for a scheme this protocol actually speaks: the frames below are
    JSON lines on a socket, so an ``http://`` address would name a server that
    is not there.
    """
    raw = (text or "").strip()
    if not raw:
        raise EigenError("no supervisor address was given")

    if "://" in raw:
        scheme, _, raw = raw.partition("://")
        if scheme.lower() != "tcp":
            raise EigenError(
                f"unsupported supervisor address scheme '{scheme}': the supervisor "
                f"speaks JSON lines over a socket, so the address is tcp://host:port"
            )
    raw = raw.strip("/")

    if raw.startswith("["):
        # ``[::1]:8080`` — the brackets are what separates an IPv6 address from
        # its port, since the address is itself full of colons.
        host, closed, rest = raw[1:].partition("]")
        if not closed:
            raise EigenError(f"malformed supervisor address: {text!r}")
        port_text = rest.lstrip(":")
    else:
        host, sep, port_text = raw.rpartition(":")
        if not sep:
            host, port_text = raw, ""

    host = host.strip()
    if not host:
        raise EigenError(f"malformed supervisor address: {text!r}")
    if not port_text:
        return host, DEFAULT_SUPERVISOR_PORT
    try:
        port = int(port_text)
    except ValueError:
        raise EigenError(f"supervisor port is not a number: {port_text!r}")
    # Zero is allowed and means "whichever port the OS hands out", which a
    # listener asks for and reports back. A client given it reaches nothing,
    # and says so at the connect.
    if not 0 <= port < 65536:
        raise EigenError(f"supervisor port is out of range: {port}")
    return host, port


def _family_for(host: str) -> int:
    """Which address family to bind ``host`` in.

    ``create_connection`` resolves this for itself; a listener cannot, because
    it is given the address rather than asked to reach one.
    """
    try:
        version = ipaddress.ip_address(host.strip()).version
    except ValueError:
        return socket.AF_INET  # a name, and ``localhost`` resolves to both
    return socket.AF_INET6 if version == 6 else socket.AF_INET


def is_loopback(host: str) -> bool:
    """Whether only this machine can reach a socket bound to ``host``."""
    name = (host or "").strip().lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        # A name this process would have to resolve to answer, which is not a
        # question to answer by guessing when the answer decides who can reach
        # a control channel.
        return False


class Transport(ABC):
    @abstractmethod
    def open(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def is_open(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def send(self, payload: dict) -> None:
        raise NotImplementedError

    @abstractmethod
    def receive(self) -> Optional[dict]:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    def interrupt(self) -> None:
        """End a read that is waiting, so its reader can stop.

        The default does nothing, which is right for a transport whose reads
        end on their own: the local pair is driven by a client that closes its
        pipe, and there is nobody else to ask.

        A transport that overrides this is promising one thing — that a
        ``receive`` blocked when this is called returns end-of-input rather
        than the frame it was waiting for. Anything more is the caller's, and
        the caller is the process that owns this transport.
        """
        return None

    def disconnect_reason(self) -> str:
        """What to tell the user when the far end stops answering.

        The client learns a supervisor is gone by reading the end of its input,
        and what that means depends on the transport: a child process has an
        exit code, and a server on another machine has an address that stopped
        answering. Asking the transport keeps the client from having to know
        which kind it holds.
        """
        return "supervisor exited unexpectedly"


class ClientSideLocalTransport(Transport):
    """Client-side transport that launches a local supervisor subprocess."""

    def __init__(self, backend: str, cwd: Optional[str] = None):
        self.backend = backend
        self.cwd = cwd
        self._proc: Optional[subprocess.Popen] = None

    @property
    def process(self) -> Optional[subprocess.Popen]:
        return self._proc

    def open(self) -> None:
        if self.is_open():
            return

        cmd = [sys.executable, "-m", "semagentic.supervisor", "--stdio", "--backend", self.backend]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                bufsize=1,
                # Where the user is, which is where its log file goes. Not
                # the agent's workspace: that is a folder the supervisor hands
                # out, and it does not exist yet when this starts.
                cwd=self.cwd or os.getcwd(),
            )
        except OSError as e:
            raise EigenError(f"failed to start supervisor: {e}")

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def send(self, payload: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise EigenError("supervisor transport is not connected")
        try:
            if not _is_log_frame(payload):
                log_message("cli", "super", payload, "send")
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()
        except OSError as e:
            raise EigenError(f"failed to write supervisor request: {e}")

    def receive(self) -> Optional[dict]:
        if self._proc is None or self._proc.stdout is None:
            raise EigenError("supervisor transport is not connected")
        line = self._proc.stdout.readline()
        if not line:
            return None
        try:
            payload = json.loads(line)
            log_message("super", "cli", payload, "receive")
            return payload
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid supervisor response: {e}")

    def disconnect_reason(self) -> str:
        code = self._proc.poll() if self._proc is not None else None
        return f"supervisor exited unexpectedly (exit={code})"

    def close(self) -> None:
        """Let the supervisor finish before signalling it.

        By the time this runs the supervisor has already answered ``shutdown``
        and is working through its own teardown — stopping the runtime, telling
        the gateway to stop and reading its reply, draining both children's
        logs. Terminating on the strength of that answer arrives in the middle
        of all of it, and the work it interrupts is exactly the part that
        records how the session ended.

        So wait for the exit first. Signalling stays as the backstop for a
        supervisor that is wedged rather than busy.
        """
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
            # Closed before the wait, not after: the supervisor reads on to
            # end-of-file to collect the entries queued above, and this is the
            # end. Waiting first would leave both sides waiting on each other.
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=SUPERVISOR_EXIT_GRACE)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


class ServerSideLocalTransport(Transport):
    """Supervisor-side JSONL transport over stdin/stdout."""

    def __init__(self, reader: Optional[IO[str]] = None, writer: Optional[IO[str]] = None):
        self.reader = reader or sys.stdin
        self.writer = writer or sys.stdout

    def open(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def send(self, payload: dict) -> None:
        log_message("super", "cli", payload, "send")
        self.writer.write(json.dumps(payload, ensure_ascii=True) + "\n")
        self.writer.flush()

    def receive(self) -> Optional[dict]:
        raw = self.reader.readline()
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            if not _is_log_frame(payload):
                log_message("cli", "super", payload, "receive")
            return payload
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid JSON request: {e}")

    def close(self) -> None:
        return None


class _SocketTransport(Transport):
    """One socket, and the log labels of the end of the seam that holds it.

    Everything about owning the connection lives here — attaching to it,
    ending a waiting read, closing it — along with the rules for turning a
    payload into a message and back, which are the same whatever frames that
    message travels in. What a subclass adds is the framing: a line of JSON,
    or a WebSocket text frame.
    """

    #: Who this end is and who is on the other side of it, as the logger names
    #: them. A frame sent is ``near → far``; one received is ``far → near``.
    near = ""
    far = ""
    #: The far end in words, for a message a user reads.
    peer = ""
    #: Whether the framing below reads bytes rather than text.
    binary = False

    def __init__(self, sock: Optional[socket.socket] = None):
        self._sock: Optional[socket.socket] = None
        self._reader = None
        self._writer = None
        if sock is not None:
            self._attach(sock)

    def _attach(self, sock: socket.socket) -> None:
        # Blocking, with no timeout, for the life of the connection. A read
        # here is waiting for the other end to have something to say, and on
        # the client's side that is a turn — which takes as long as the model
        # takes, and has no bound worth inventing.
        sock.settimeout(None)
        self._sock = sock
        if self.binary:
            self._reader = sock.makefile("rb")
            self._writer = sock.makefile("wb")
        else:
            self._reader = sock.makefile("r", encoding="utf-8")
            self._writer = sock.makefile("w", encoding="utf-8")

    def is_open(self) -> bool:
        return self._sock is not None

    # -- one message, whatever carries it ----------------------------------

    def _encode(self, payload: dict) -> str:
        """The text of one outgoing message, recorded on its way out."""
        if not _is_log_frame(payload):
            log_message(self.near, self.far, payload, "send")
        return json.dumps(payload, ensure_ascii=True)

    def _decode(self, text: str) -> dict:
        """One incoming message, recorded on its way in."""
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid JSON from the {self.peer}: {e}")
        if not _is_log_frame(payload):
            log_message(self.far, self.near, payload, "receive")
        return payload

    def _gone(self, e: Exception) -> PeerGoneError:
        """The error for a message that could not be written.

        Named as what it is rather than as a generic failure: the supervisor
        serves one client after another, and "this client is gone" is the end
        of a session where any other error is the end of a process.
        """
        return PeerGoneError(f"failed to write to the {self.peer}: {e}")

    def interrupt(self) -> None:
        """End a waiting read, and only that. The connection can still be written.

        Half of the socket, deliberately. Shutting down the read side leaves
        this end able to say why it is going before it closes, which is the
        difference between a client that is told and a client whose socket
        simply stopped answering.

        A syscall on the descriptor, because this is reached from a signal
        handler running on the thread already blocked in :meth:`receive`, and
        closing the reader from inside its own read raises ``RuntimeError:
        reentrant call inside <_io.BufferedReader>`` — which then unwinds from
        wherever the signal happened to land. The buffered objects are closed
        by :meth:`close`, on the normal path, by the thread that owns them.
        """
        sock = self._sock
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RD)
        except OSError:
            # Already reset by the peer, or never connected. Either way there
            # is nothing still waiting to be read.
            pass

    def close(self) -> None:
        sock, self._sock = self._sock, None
        reader, self._reader = self._reader, None
        writer, self._writer = self._writer, None
        for closeable in (writer, reader, sock):
            if closeable is None:
                continue
            try:
                closeable.close()
            except OSError:
                pass


class _JsonLinesTransport(_SocketTransport):
    """One message per line, which is the protocol as the pipes carry it."""

    def send(self, payload: dict) -> None:
        if self._writer is None:
            raise EigenError(f"the {self.peer} connection is not open")
        try:
            self._writer.write(self._encode(payload) + "\n")
            self._writer.flush()
        except OSError as e:
            raise self._gone(e)

    def receive(self) -> Optional[dict]:
        if self._reader is None:
            raise EigenError(f"the {self.peer} connection is not open")
        try:
            line = self._reader.readline()
        except OSError:
            # A peer that vanishes resets the connection rather than closing
            # it. Both are the same end of the same conversation, so they read
            # the same way here.
            return None
        except ValueError:
            # This end closed the socket while this read was blocked on it,
            # which is how the supervisor is told to stop serving. Also the end
            # of the conversation, and reported as one so the teardown that
            # follows is the ordinary one.
            return None
        if not line:
            return None
        return self._decode(line)


class ClientSideRemoteTransport(_JsonLinesTransport):
    """Client-side transport that connects to a supervisor already running.

    The supervisor is a server here rather than a child. This end starts
    nothing, holds no handle on the process, and closing drops the connection
    and nothing else — so a client leaving and a client crashing are the same
    event to the supervisor, which is what a session's teardown can rely on.

    **The channel carries no authentication of its own.** Anyone who can open
    this socket can start a session with the user's agents and credentials, so
    the supervisor binds loopback and the reach across a machine boundary is an
    SSH tunnel — which is what authenticates the user and encrypts the bytes.
    That is why the address a dashboard is configured with is a local one:
    ``ssh -N -L 8080:127.0.0.1:8080 user@host`` makes the far supervisor
    answer at ``tcp://127.0.0.1:8080`` here. §5.1 replaces the tunnel with TLS
    and a token; until then the address being loopback is the whole control.
    """

    near, far, peer = "cli", "super", "supervisor"

    def __init__(self, address: str, connect_timeout: float = CONNECT_TIMEOUT):
        super().__init__()
        self.host, self.port = parse_address(address)
        # Named in every failure this end reports. Which supervisor stopped
        # answering is the part a user of a tunnelled dashboard cannot infer.
        self.peer = f"supervisor at {self.host}:{self.port}"
        self._connect_timeout = connect_timeout

    def open(self) -> None:
        if self.is_open():
            return
        try:
            sock = socket.create_connection(
                (self.host, self.port), timeout=self._connect_timeout
            )
        except OSError as e:
            raise EigenError(f"cannot reach the supervisor at {self.host}:{self.port}: {e}")
        self._attach(sock)

    def disconnect_reason(self) -> str:
        return f"the {self.peer} closed the connection"


class ServerSideRemoteTransport(_JsonLinesTransport):
    """Supervisor-side transport over one accepted client connection.

    Built by :class:`SupervisorListener` from a connection it accepted, never
    by binding one of its own: the socket clients arrive on outlives every
    session, and a transport that owned it would take it down with the first
    client that left.
    """

    near, far, peer = "super", "cli", "client"

    def __init__(self, conn: socket.socket):
        super().__init__(conn)

    def open(self) -> None:
        return None  # already connected: the listener accepted it


class ServerSideWebSocketTransport(_SocketTransport):
    """Supervisor-side transport over a WebSocket, for a browser client.

    The same messages as every other transport here — this changes what
    carries them, not what they are, which is why a session cannot tell a
    browser from a terminal.

    The handshake is not done here. :class:`SupervisorListener` performs it,
    because deciding whether a connection may become a session at all — the
    token, the origin — is the listener's business and has to happen before
    there is a transport to hand anybody.
    """

    near, far, peer = "super", "cli", "browser"
    binary = True

    def __init__(self, conn: socket.socket, reader=None, writer=None):
        super().__init__()
        # Why the conversation ended, when it ended badly. Kept rather than
        # raised — see :meth:`receive` — and reported by
        # :meth:`disconnect_reason`.
        self._framing_error: Optional[str] = None
        # The handshake's own streams, when there are some. A browser may put
        # its first frame in the same packet as the request that upgraded the
        # connection, so those bytes are already in that reader's buffer —
        # a fresh ``makefile`` here would start after them and never see them.
        conn.settimeout(None)
        self._sock = conn
        self._reader = reader if reader is not None else conn.makefile("rb")
        self._writer = writer if writer is not None else conn.makefile("wb")
        self._ws = WebSocketConnection(self._reader, self._writer)

    def open(self) -> None:
        return None  # already connected, and already upgraded

    def send(self, payload: dict) -> None:
        if self._sock is None:
            raise EigenError(f"the {self.peer} connection is not open")
        try:
            self._ws.send_text(self._encode(payload))
        except (OSError, WebSocketError) as e:
            raise self._gone(e)

    def receive(self) -> Optional[dict]:
        if self._sock is None:
            raise EigenError(f"the {self.peer} connection is not open")
        try:
            text = self._ws.receive_text()
        except (OSError, ValueError):
            # Gone mid-frame, or read after this end shut the socket down —
            # both the end of the conversation, as in the line protocol.
            return None
        except WebSocketError as e:
            # Reported as the end of the input rather than raised, and that is
            # the difference between this and a malformed JSON *line*. A line
            # is delimited by something outside itself, so the next one can be
            # read and the reader can carry on. A frame is delimited by a
            # length inside the part that was not understood, so there is no
            # next frame to find — and a caller that answered the error and
            # read again would meet it forever.
            self._framing_error = str(e)
            return None
        if text is None:
            return None
        return self._decode(text)

    def disconnect_reason(self) -> str:
        if self._framing_error is not None:
            return f"the {self.peer} sent a frame this end could not read: {self._framing_error}"
        return f"the {self.peer} closed the connection"

    def close(self) -> None:
        # A close frame before the socket goes, so the browser reports a
        # normal closure rather than a connection that died on it.
        if self._sock is not None:
            self._ws.send_close()
        super().close()


class SupervisorListener:
    """The socket clients connect to, and one served connection at a time.

    Install-lifetime, like the gateway (architecture §3.4): it is bound before
    any client exists and stays bound as clients come and go. Each accepted
    connection becomes one transport for one supervisor session, and the next
    client waits in the backlog until that session ends — the gateway
    registers one session at a time, so serving two clients at once would be a
    second session it would correctly refuse.

    **Two kinds of client arrive here**, and the first bytes say which. A
    browser opens with an HTTP request line and is upgraded to a WebSocket; a
    terminal client sends a JSON line and is taken as-is. Nothing above this
    can tell the difference afterwards.

    The bind address must be loopback, and a browser is the reason that is no
    longer the whole story. Loopback keeps other *machines* out, which an SSH
    tunnel is then the way through. It says nothing about which *programs on
    this machine* may connect — and a browser runs code from every page the
    user has open, any of which can open a socket to a loopback port. So a
    connection must also present the token this listener minted, and come from
    an origin it recognises.
    """

    def __init__(self, address: str, backlog: int = 8, token: Optional[str] = None):
        self.host, self.port = parse_address(address)
        if not is_loopback(self.host):
            raise EigenError(
                f"the supervisor will not listen on '{self.host}': the client "
                f"protocol has no authentication of its own, so it binds loopback "
                f"only. Reach it from another machine with an SSH tunnel, e.g. "
                f"ssh -N -L {self.port}:127.0.0.1:{self.port} user@this-host"
            )
        # Minted here rather than taken from the environment: it is this
        # listener's for this run, and a token that outlived a run would be one
        # more thing to leak.
        self.token = token or mint_token()
        try:
            self._sock = socket.create_server(
                (self.host, self.port), family=_family_for(self.host), backlog=backlog
            )
        except OSError as e:
            raise EigenError(f"cannot listen on {self.host}:{self.port}: {e}")
        # What the OS actually gave out, which is the whole address when the
        # port asked for was 0.
        self.host, self.port = self._sock.getsockname()[:2]
        # How :meth:`close` reaches a wait that has already begun. Closing the
        # listening socket does not reliably end a blocked ``accept`` — the
        # wait can outlive the descriptor — so the wait is on this pair as
        # well, and closing writes to it. Sending a byte is one syscall, which
        # is what makes this usable from the signal handler that stops the
        # server.
        self._wake_out, self._wake_in = socket.socketpair()

    @property
    def url(self) -> str:
        """What to open, token and all. The address a user is given."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}/?token={self.token}"

    def accept(self) -> Optional[Transport]:
        """Wait for a client this listener will serve.

        ``None`` once the listener is closed. A connection that arrives and is
        refused — a browser with no token, something that is not a client at
        all — is answered and dropped here, and this keeps waiting: one
        rejected connection is not the end of a server.
        """
        while True:
            try:
                ready, _, _ = select.select([self._sock, self._wake_in], [], [])
            except (OSError, ValueError):
                # Closed, from here or from the signal handler. A closed socket
                # has no descriptor to wait on, which ``select`` reports as a
                # value error rather than an OS one.
                return None
            if self._wake_in in ready:
                return None  # closed, and the byte is still there for the next call
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return None
            try:
                transport = self._admit(conn)
            except (OSError, WebSocketError):
                transport = None  # gone, or never spoke a protocol this serves
            if transport is not None:
                return transport
            try:
                conn.close()
            except OSError:
                pass

    def _admit(self, conn: socket.socket) -> Optional[Transport]:
        """Decide what this connection is, and whether it may have a session.

        The first byte decides the kind: ``G`` begins the ``GET`` of an HTTP
        request, and anything else is the line protocol. Peeked rather than
        read, so a line client's first frame is still there for the transport
        that will read it.

        Bounded, because this runs on the accept loop: every client in the
        protocol speaks first, so one that connects and then says nothing is
        either broken or not a client — and waiting on it indefinitely would
        hold up everyone behind it in the backlog.
        """
        conn.settimeout(SNIFF_TIMEOUT)
        try:
            first = conn.recv(1, socket.MSG_PEEK)
        except OSError:
            return None  # including a timeout: it had its chance to speak
        if not first:
            return None
        if first != b"G":
            return ServerSideRemoteTransport(conn)

        reader = conn.makefile("rb")
        writer = conn.makefile("wb")
        request = read_http_request(reader)
        if request is None:
            return None
        if not request.wants_upgrade():
            # A browser asking for the page rather than the socket. There is
            # nothing to serve it yet, and saying so plainly beats the JSON
            # error frames a line protocol would answer an HTTP request with.
            self._respond(writer, http_response("404 Not Found", _NO_PAGE_YET))
            return None
        refusal = self._refuse_upgrade(request)
        if refusal is not None:
            self._respond(writer, http_response("403 Forbidden", refusal))
            return None

        self._respond(writer, handshake_response(request.header("sec-websocket-key")))
        return ServerSideWebSocketTransport(conn, reader, writer)

    def _refuse_upgrade(self, request: HttpRequest) -> Optional[str]:
        """Why this handshake may not become a session, or ``None`` to admit it.

        Two checks, and they answer different questions. The **token** says the
        connection came from something the user started — it is in the URL this
        listener printed, so a page that was not opened from there cannot know
        it. The **origin** says the page asking is not some other site the user
        happens to have open: browsers send it on every WebSocket handshake and
        do not let a page forge it, but they will happily *make* the connection,
        so refusing it is this end's job.
        """
        if request.query.get("token", "") != self.token:
            return "this connection carries no valid token"

        origin = request.header("origin")
        if origin and origin not in self._allowed_origins():
            return f"connections from {origin} are not served"
        return None

    def _allowed_origins(self) -> set:
        """The origins a page may legitimately be served from: this listener's.

        Both spellings of loopback, because a user may type either and a
        browser compares origins as strings rather than as addresses.
        """
        return {
            f"http://{host}:{self.port}"
            for host in ("127.0.0.1", "localhost", "[::1]")
        }

    @staticmethod
    def _respond(writer, data: bytes) -> None:
        writer.write(data)
        writer.flush()

    def close(self) -> None:
        # The wake first, so an ``accept`` already waiting learns of this even
        # though the descriptor it is waiting on is about to go.
        try:
            self._wake_out.send(b"\0")
        except OSError:
            pass
        for closeable in (self._sock, self._wake_out):
            try:
                closeable.close()
            except OSError:
                pass