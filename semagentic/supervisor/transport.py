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
import queue
import re
import select
import socket
import threading
import time
from urllib.parse import urlsplit
from abc import ABC, abstractmethod
from typing import Callable, Dict, List, Optional, Tuple

from ..logger import log_message
from ..runtime.errors import EigenError, PeerGoneError, TransportError
from ..web.dashboard import asset_for
from ..websocket import WebSocketConnection
from .httprequest import (
    HttpRequest,
    WebSocketError,
    handshake_response,
    http_response,
    mint_token,
    read_http_request,
)

_VISITOR_HOST = re.compile(r"chat-[a-f0-9]{20}(?:-local)?\.localhost(?::[0-9]{1,5})?")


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

# How many session connections may wait for their turn at once. A handful,
# because each one is a client that has been read and not yet answered: past
# this the honest reply is "not now" rather than a socket held open forever.
PENDING_SESSIONS = 4

# How long :meth:`SupervisorListener.accept` waits before looking at the closed
# flag again. It is idle time between sessions, so the cost of the poll is
# nothing; the alternative is a lock or a condition variable that ``close``
# would have to take from inside a signal handler.
ACCEPT_POLL = 0.25

# How long a new connection has to say what it is before the listener drops it.
# Every client here speaks first — a JSON line, or an HTTP request — so this
# bounds nothing legitimate, and it keeps connections that will never say
# anything from accumulating on a server that is waiting for a real one.
SNIFF_TIMEOUT = 10.0

# What a browser is told when it asks this port for something that is not one
# of the dashboard's files. Said plainly, because the alternative is a browser
# rendering whatever a line protocol makes of an HTTP request.
_NOT_SERVED = (
    "This is the semagentic supervisor's client port.\n"
    "It serves the dashboard at / and the client protocol over a WebSocket.\n"
)

# What a client is told when more are arriving than this server will hold at
# once. Not a queue for a session — connections are taken up as fast as they
# are accepted — but a bound on how many may be waiting to be read at all.
_TOO_MANY = (
    "This supervisor already has as many connections waiting as it will hold.\n"
    "Try again in a moment.\n"
)


def _close(sock: socket.socket) -> None:
    """Close a socket that is being dropped, whatever state it is in."""
    try:
        sock.close()
    except OSError:
        pass


def _has_gone(conn: socket.socket) -> bool:
    """Whether the peer has closed a connection that is waiting its turn.

    Readable with nothing to read is end-of-input, which on a connection that
    has said everything it was going to say means the peer left. A connection
    with bytes still on it has not: a line client's first frame is sitting
    there unread, by design.
    """
    try:
        ready, _, _ = select.select([conn], [], [], 0)
        if not ready:
            return False
        return not conn.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


class _Waiting:
    """A session connection the doorman has read but not answered.

    Held whole rather than as a socket, because what has already been read off
    it cannot be read again: a browser's handshake request is consumed to
    decide it *is* a handshake, and the reader that consumed it is the one the
    transport must go on using — a fresh ``makefile`` would start after bytes
    the browser has already sent.
    """

    __slots__ = ("conn", "reader", "writer", "request")

    def __init__(self, conn, reader=None, writer=None, request=None):
        self.conn = conn
        self.reader = reader
        self.writer = writer
        #: The upgrade request for a browser; ``None`` for a line client, which
        #: has no handshake to complete.
        self.request = request


#: Put on the queue by the doorman as it leaves, to end a wait that has already
#: begun. Not a connection, and never answered as one.
_NO_MORE_CLIENTS = _Waiting(None)


def _is_log_frame(payload: dict) -> bool:
    """Whether this frame is itself a log entry on its way to the writer.

    Those are not logged. On the client the rule is load-bearing rather than
    tidy: logging a log frame would produce another one, without end.
    """
    return isinstance(payload, dict) and payload.get("method") == "log"


def _is_replay(payload: dict) -> bool:
    """Whether this frame is a session's transcript being handed to a client.

    An ``attach`` reply carries the frames a session already sent, so a client
    arriving partway through is caught up on what it missed. Those are a copy
    of a record, not news.
    """
    if not isinstance(payload, dict):
        return False
    result = payload.get("result")
    return isinstance(result, dict) and isinstance(result.get("events"), list)


def is_unlogged(payload: dict) -> bool:
    """Whether this frame is one the log does not record, and why there are two.

    Logging happens where a frame crosses a process boundary, so this is the
    level that decides — the writer below is told what to record and knows
    nothing about which frames these are.

    A **log frame** must not be logged or the entry would produce another one,
    without end. A **replay** must not be logged because it is a copy of a
    session's transcript: every frame in it was logged when it was first sent,
    so writing it again puts that session in a second time, and again on the
    next attach — a log that grows with how often a session is reattached to
    rather than with what happened in it.

    Both are asked on the way out and on the way in, so neither end records
    what the other declined to.
    """
    return _is_log_frame(payload) or _is_replay(payload) or payload.get("unlogged") is True


def parse_address(text: str) -> Tuple[str, int]:
    """Read ``host``, ``host:port`` or ``tcp://host:port`` into its two halves.

    A URL is accepted because that is the form a dashboard is configured with,
    but only for a scheme this protocol actually speaks: the frames below are
    JSON lines on a socket, so an ``http://`` address would name a server that
    is not there.
    """
    raw = (text or "").strip()
    if not raw:
        raise EigenError("no supervisor address was given", code="supervisor.transport.no_supervisor_address_given")

    if "://" in raw:
        scheme, _, raw = raw.partition("://")
        if scheme.lower() != "tcp":
            raise EigenError(
                f"unsupported supervisor address scheme '{scheme}': the supervisor "
                f"speaks JSON lines over a socket, so the address is tcp://host:port", code="supervisor.transport.unsupported_supervisor_address_scheme"
            )
    raw = raw.strip("/")

    if raw.startswith("["):
        # ``[::1]:8080`` — the brackets are what separates an IPv6 address from
        # its port, since the address is itself full of colons.
        host, closed, rest = raw[1:].partition("]")
        if not closed:
            raise EigenError(f"malformed supervisor address: {text!r}", code="supervisor.transport.malformed_supervisor_address")
        port_text = rest.lstrip(":")
    else:
        host, sep, port_text = raw.rpartition(":")
        if not sep:
            host, port_text = raw, ""

    host = host.strip()
    if not host:
        raise EigenError(f"malformed supervisor address: {text!r}", code="supervisor.transport.malformed_supervisor_address")
    if not port_text:
        return host, DEFAULT_SUPERVISOR_PORT
    try:
        port = int(port_text)
    except ValueError:
        raise EigenError(f"supervisor port is not a number: {port_text!r}", code="supervisor.transport.supervisor_port_not_number")
    # Zero is allowed and means "whichever port the OS hands out", which a
    # listener asks for and reports back. A client given it reaches nothing,
    # and says so at the connect.
    if not 0 <= port < 65536:
        raise EigenError(f"supervisor port is out of range: {port}", code="supervisor.transport.supervisor_port_out_range")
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


_DEFAULT_PORTS = {"http": 80, "https": 443}


def parse_origin(value: str) -> Tuple[str, str, int]:
    """The scheme, host and port of an origin, with the scheme's port filled in.

    An origin is what a browser sends in ``Origin``: a scheme, a host and an
    optional port, and nothing else. Raises :class:`EigenError` for anything
    more or less than that, such as a path, a user name or a scheme other than
    ``http`` and ``https``. ``https://app.example.com`` and
    ``https://app.example.com:443`` are the same origin, so both come back with
    port 443.
    """
    parts = urlsplit(str(value or "").strip())
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        port = None
        scheme = ""
    if (
        scheme not in _DEFAULT_PORTS
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise EigenError(
            f"'{value}' is not an origin: write a scheme and a host, and a port if it is not the "
            f"scheme's own, such as https://app.example.com", code="supervisor.transport.not_an_origin"
        )
    return scheme, parts.hostname.lower(), port if port is not None else _DEFAULT_PORTS[scheme]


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
        #: Called with each request read, before it is logged. Root sets it to
        #: give the request its rid, so the log's record of the receive carries
        #: the number every frame after it will.
        self.stamp: Optional[Callable[[dict], None]] = None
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
        if not is_unlogged(payload):
            log_message(self.near, self.far, payload, "send")
        return json.dumps(payload, ensure_ascii=True)

    def _decode(self, text: str) -> dict:
        """One incoming message, recorded on its way in."""
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid JSON from the {self.peer}: {e}", code="supervisor.transport.invalid_json")
        if self.stamp is not None and isinstance(payload, dict) and payload.get("method") not in (None, "log", "call_audio"):
            self.stamp(payload)
        if not is_unlogged(payload):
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
            raise EigenError(f"the {self.peer} connection is not open", code="supervisor.transport.connection_not_open")
        try:
            self._writer.write(self._encode(payload) + "\n")
            self._writer.flush()
        except OSError as e:
            raise self._gone(e)

    def receive(self) -> Optional[dict]:
        if self._reader is None:
            raise EigenError(f"the {self.peer} connection is not open", code="supervisor.transport.connection_not_open")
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
            raise EigenError(f"cannot reach the supervisor at {self.host}:{self.port}: {e}", code="supervisor.transport.cannot_reach_supervisor")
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
            raise EigenError(f"the {self.peer} connection is not open", code="supervisor.transport.connection_not_open")
        try:
            self._ws.send_text(self._encode(payload))
        except (OSError, WebSocketError) as e:
            raise self._gone(e)

    def receive(self) -> Optional[dict]:
        if self._sock is None:
            raise EigenError(f"the {self.peer} connection is not open", code="supervisor.transport.connection_not_open")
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
    """The socket clients connect to.

    Install-lifetime, like the gateway (architecture §3.4): it is bound before
    any client exists and stays bound as clients come and go. Each accepted
    connection becomes one transport, which its caller attaches to the session
    it is serving. No connection waits here for a session to be free — a
    session takes attachments as they arrive — so what bounds the queue below
    is how many connections may be waiting to be *read*, not how many clients
    may be served.

    **Two kinds of client arrive here**, and the first bytes say which. A
    browser opens with an HTTP request line and is upgraded to a WebSocket; a
    terminal client sends a JSON line and is taken as-is. Nothing above this
    can tell the difference afterwards.

    **Answering the door is not serving a session, and the two are separated
    here.** A connection to a session lasts as long as that client cares to
    stay; the page's files are four small requests that must be answered
    whenever they are asked for. On one thread a stylesheet would wait behind
    an hour-long chat, and a reload would hang for as long as that chat lasted.

    So a **doorman thread** runs for the life of this listener and answers
    everything that is not a session: the dashboard's files, a request for a
    path that is not one, a handshake with no token or a foreign origin. What
    it does *not* do is answer a connection that will become a session. Those
    it puts on a queue, unanswered, for :meth:`accept` to hand on.

    The handshake stays with :meth:`accept` deliberately. Completing it in the
    doorman would tell a browser it was connected before anything was reading
    it; leaving it undone keeps that tab reporting "connecting" until the
    supervisor is genuinely ready for it.

    The bind address must be loopback, and a browser is the reason that is no
    longer the whole story. Loopback keeps other *machines* out, which an SSH
    tunnel is then the way through. It says nothing about which *programs on
    this machine* may connect — and a browser runs code from every page the
    user has open, any of which can open a socket to a loopback port. So a
    connection must also present the token this listener minted, and come from
    an origin it recognises.

    ``token`` replaces the minted one, for a server whose URL has to be known
    before it starts. ``allowed_origins`` adds origins to the loopback pages
    this listener always recognises, for a page served to the browser by a
    front end that forwards its requests here.
    """

    def __init__(
        self,
        address: str,
        backlog: int = 8,
        token: Optional[str] = None,
        allowed_origins=(),
        visitor_handler=None,
    ):
        self._visitor_handler = visitor_handler
        self._visitor_slots = threading.BoundedSemaphore(16)
        self.host, self.port = parse_address(address)
        if not is_loopback(self.host):
            raise EigenError(
                f"the supervisor will not listen on '{self.host}': the client "
                f"protocol has no authentication of its own, so it binds loopback "
                f"only. Reach it from another machine with an SSH tunnel, e.g. "
                f"ssh -N -L {self.port}:127.0.0.1:{self.port} user@this-host", code="supervisor.transport.supervisor_will_not_listen"
            )
        # Minted here rather than taken from the environment: it is this
        # listener's for this run, and a token that outlived a run would be one
        # more thing to leak.
        self.token = token or mint_token()
        self.allowed_origins = frozenset(parse_origin(origin) for origin in allowed_origins)
        try:
            self._sock = socket.create_server(
                (self.host, self.port), family=_family_for(self.host), backlog=backlog
            )
        except OSError as e:
            raise EigenError(f"cannot listen on {self.host}:{self.port}: {e}", code="supervisor.transport.cannot_listen")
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
        # Connections accepted but not yet read, each with the moment it stops
        # being waited for, and the ones that have spoken and are waiting to be
        # read. Both belong to the doorman thread alone.
        self._unspoken: Dict[socket.socket, float] = {}
        self._spoken: List[socket.socket] = []
        # Session connections read but not yet answered, oldest first. Bounded:
        # these are clients waiting for a turn, and a page reloading in a loop
        # must pile up sockets no faster than it is told to stop.
        self._waiting: "queue.Queue[_Waiting]" = queue.Queue(maxsize=PENDING_SESSIONS)
        # Set by :meth:`close`, read by both threads. A plain assignment,
        # because close is reached from a signal handler and taking a lock
        # there is how a process stops answering anything at all.
        self._closed = False
        self._doorman = threading.Thread(
            target=self._answer_the_door, name="listener-door", daemon=True
        )
        self._doorman.start()

    @property
    def url(self) -> str:
        """What to open, token and all. The address a user is given."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}/?token={self.token}"

    def accept(self) -> Optional[Transport]:
        """Take the next connection that is going to be a session's, and answer it.

        ``None`` once the listener is closed. Everything that is not a session
        was answered by the doorman before this was ever called, so what
        arrives here is only ever a client to be attached — and it waits on
        this queue rather than in the kernel's backlog.

        The handshake happens here, at the moment the connection becomes one
        somebody is reading. A connection whose browser gave up first is
        dropped instead: it would otherwise be handshaken and attached in the
        same breath as it was found to be gone.
        """
        while not self._closed:
            try:
                waiting = self._waiting.get(timeout=ACCEPT_POLL)
            except queue.Empty:
                continue
            if waiting is _NO_MORE_CLIENTS:
                return None
            transport = self._answer(waiting)
            if transport is not None:
                return transport
        return None

    def _answer(self, waiting: _Waiting) -> Optional[Transport]:
        """Turn a waiting connection into a transport, or drop it."""
        if _has_gone(waiting.conn):
            _close(waiting.conn)
            return None
        if waiting.request is None:
            return ServerSideRemoteTransport(waiting.conn)  # a line client, unchanged
        try:
            self._respond(
                waiting.writer,
                handshake_response(waiting.request.header("sec-websocket-key")),
            )
        except OSError:
            _close(waiting.conn)
            return None
        return ServerSideWebSocketTransport(waiting.conn, waiting.reader, waiting.writer)

    # -- the door ----------------------------------------------------------

    def _answer_the_door(self) -> None:
        """Accept and read every connection, for the life of this listener.

        Runs on its own thread so that answering a request never waits on a
        session. What it reads it either answers itself — a page, a 404, a
        refusal — or hands to :meth:`accept` through the queue.

        **A connection is waited on with the others, not instead of them.** One
        page load is several requests on several connections, and a browser may
        open one it never writes to. Reading each accepted connection in turn
        would put the wait for that one in front of everything behind it, so an
        accepted connection joins the set this waits on and is read only once
        it has said something. ``SNIFF_TIMEOUT`` still bounds how long a
        connection may say nothing — it is the deadline below rather than a
        blocking read, which is the difference between dropping one silent
        connection and stalling every other request for as long as it lasts.
        """
        try:
            while not self._closed:
                while self._spoken:
                    self._read_one(self._spoken.pop(0))

                try:
                    ready, _, _ = select.select(
                        [self._sock, self._wake_in, *self._unspoken],
                        [], [], self._next_deadline(),
                    )
                except (OSError, ValueError):
                    # Closed, from here or from the signal handler. A closed
                    # socket has no descriptor to wait on, which ``select``
                    # reports as a value error rather than an OS one.
                    return
                if self._wake_in in ready:
                    return

                for conn in ready:
                    if conn is self._sock:
                        continue
                    # It has spoken, so the silence deadline is no longer its
                    # measure: it is now waiting to be read, and waits as long
                    # as the connection in front of it takes.
                    self._unspoken.pop(conn, None)
                    self._spoken.append(conn)

                if self._sock in ready:
                    try:
                        conn, _ = self._sock.accept()
                    except OSError:
                        return
                    self._unspoken[conn] = time.monotonic() + SNIFF_TIMEOUT

                self._drop_silent()
        finally:
            self._abandon()

    def _read_one(self, conn: socket.socket) -> None:
        """Read what this connection is: answer it, queue it, or drop it.

        Nothing one connection does may end this thread. It is the only one
        answering the door, so an exception escaping here stops the page being
        served, stops refusals being sent, and stops any further client being
        taken — for every client, because of one. That is why the catch is
        broad: the alternative is not a narrower failure but a closed door.
        The connection is dropped and the loop goes on to the next.
        """
        try:
            waiting = self._admit(conn)
            if waiting and waiting.request and (
                waiting.request.path.startswith("/chat/") or not waiting.request.wants_upgrade()
            ):
                self._start_visitor(waiting)
                return
        except (OSError, WebSocketError):
            waiting = None  # gone, or never spoke a protocol this serves
        except Exception:
            waiting = None
        if waiting is None:
            _close(conn)
            return
        try:
            self._waiting.put_nowait(waiting)
        except queue.Full:
            # More clients are already waiting than this server will hold. Said
            # plainly to a browser, which would otherwise sit on a socket that
            # is never going to be answered.
            if waiting.writer is not None:
                try:
                    self._respond(waiting.writer, http_response("503 Service Unavailable", _TOO_MANY))
                except OSError:
                    pass
            _close(conn)

    def _start_visitor(self, waiting: _Waiting) -> None:
        # Long polls can take 25 seconds. Keep the listener free for the
        # editor, and never queue a visitor connection as an editor session.
        if not self._visitor_slots.acquire(blocking=False):
            with waiting.conn, waiting.reader, waiting.writer:
                self._respond(waiting.writer, http_response("503 Service Unavailable", _TOO_MANY))
            return
        try:
            threading.Thread(target=self._serve_visitor, args=(waiting,), daemon=True).start()
        except RuntimeError:
            self._visitor_slots.release()
            raise

    def _serve_visitor(self, waiting: _Waiting) -> None:
        try:
            with waiting.conn, waiting.reader, waiting.writer:
                if waiting.request.wants_upgrade():
                    reply = self._visitor_handler(waiting.request, waiting.reader, waiting.conn)
                else:
                    reply = self._visitor_handler(waiting.request, waiting.reader)
                if reply is not None:
                    self._respond(waiting.writer, reply)
        except OSError:
            pass  # The tab closed or cancelled its poll.
        finally:
            self._visitor_slots.release()

    def _visitor_origin_allowed(self, request: HttpRequest) -> bool:
        # An SSH forward may change the port. Compare Origin with the
        # browser's Host, never with the server-side end of the forward.
        host = request.header("host")
        origin = request.header("origin")
        if not host or ((request.method == "POST" or request.wants_upgrade()) and not origin):
            return False
        if _VISITOR_HOST.fullmatch(host):
            return not origin or origin == "http://" + host
        candidates = ("http://" + host, "https://" + host)
        try:
            return any((not origin or origin == candidate) and
                       (parse_origin(candidate) in self.allowed_origins or self._origin_is_allowed(candidate))
                       for candidate in candidates)
        except (EigenError, ValueError):
            return False

    def _abandon(self) -> None:
        """Drop every connection still held, on the way out."""
        for conn in list(self._unspoken) + self._spoken:
            _close(conn)
        self._unspoken, self._spoken = {}, []
        while True:
            try:
                _close(self._waiting.get_nowait().conn)
            except queue.Empty:
                break
        # And a marker, so an ``accept`` already waiting on the queue hears
        # that there will be no more clients now rather than at its next poll.
        # Put here rather than by ``close``, which is reached from a signal
        # handler and must take no lock — this thread has just been told to
        # stop by that same close, and may.
        try:
            self._waiting.put_nowait(_NO_MORE_CLIENTS)
        except queue.Full:
            pass  # the queue was refilled; the poll below still ends the wait

    def _next_deadline(self) -> Optional[float]:
        """How long the wait may last: until the first silent connection is due."""
        if not self._unspoken:
            return None
        return max(0.0, min(self._unspoken.values()) - time.monotonic())

    def _drop_silent(self) -> None:
        """Close the connections that have had their chance to speak."""
        now = time.monotonic()
        for conn, deadline in list(self._unspoken.items()):
            if deadline <= now:
                del self._unspoken[conn]
                _close(conn)

    def _admit(self, conn: socket.socket) -> Optional[_Waiting]:
        """Decide what this connection is, and answer it unless it is a session.

        Peek at the first byte to distinguish HTTP GET and POST from the
        line protocol. Keep the reader with its socket for both a visitor
        request body and a WebSocket upgrade. The listener answers dashboard
        files and refusals immediately.

        Reached only once the connection has something to read, so the peek
        waits on nothing. The timeout still stands: a peer that sends half a
        request line and stops holds this thread from here until it finishes or
        that timeout ends it.
        """
        conn.settimeout(SNIFF_TIMEOUT)
        try:
            first = conn.recv(1, socket.MSG_PEEK)
        except OSError:
            return None  # including a timeout: it had its chance to speak
        if not first:
            return None
        if first not in (b"G", b"P"):
            return _Waiting(conn)

        reader = conn.makefile("rb")
        writer = conn.makefile("wb")
        request = read_http_request(reader)
        if request is None:
            return None
        if request.path.startswith("/chat/"):
            if self._visitor_handler is None:
                self._respond(writer, http_response("404 Not Found", _NOT_SERVED))
                return None
            if ((request.wants_upgrade() and not request.path.endswith("/api/visitor/call"))
                    or not self._visitor_origin_allowed(request)):
                self._respond(writer, http_response("403 Forbidden", "Invalid visitor request."))
                return None
            return _Waiting(conn, reader, writer, request)
        if _VISITOR_HOST.fullmatch(request.header("host")):
            self._respond(writer, http_response("404 Not Found", _NOT_SERVED))
            return None
        if not request.wants_upgrade():
            # A browser asking for the page rather than the socket, which is
            # how every session here begins: the page is served from this port
            # so that the socket it then opens carries an origin this listener
            # recognises. Answered now rather than queued — a stylesheet is not
            # a client waiting for a turn.
            self._respond(writer, self._page_for(request))
            return None
        refusal = self._refuse_upgrade(request)
        if refusal is not None:
            # Refused here too, and for the same reason: a tab whose token is
            # stale should hear so at once rather than queue behind a session
            # it was never going to be given.
            self._respond(writer, http_response("403 Forbidden", refusal))
            return None

        return _Waiting(conn, reader, writer, request)

    @staticmethod
    def _page_for(request: HttpRequest) -> bytes:
        """The dashboard file this request names, or a sentence saying there is none.

        No token is checked here, and that is not an omission. These files are
        static and carry no authority: the token is what admits a *session*,
        and it travels in the URL the user opened, which a page served to
        somebody else does not have. Refusing the page without one would only
        replace a readable "this link is missing its token" in the page with a
        bare 403 that says nothing about what to do next.
        """
        if request.method != "GET":
            return http_response("405 Method Not Allowed", _NOT_SERVED)
        asset = asset_for(request.path)
        if asset is None:
            return http_response("404 Not Found", _NOT_SERVED)
        body, content_type = asset
        return http_response("200 OK", body, content_type)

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
        if origin and not self._origin_is_allowed(origin):
            return f"connections from {origin} are not served"
        return None

    def _origin_is_allowed(self, origin: str) -> bool:
        """Whether an origin is a page that can hold this token.

        A local HTTP page always is. VS Code forwards a remote listener to an
        available port on the local machine, so that port need not be the
        listener's port. The token still decides who can attach; restricting
        this check to loopback prevents a page served from another host from
        using a token it somehow learned.

        Any other origin is allowed only when it was named in
        ``allowed_origins``, compared by scheme, host and port.
        """
        parsed = urlsplit(origin)
        if _VISITOR_HOST.fullmatch(parsed.hostname or ""):
            return False
        if (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.username is None
            and parsed.password is None
        ):
            return True
        if not self.allowed_origins:
            return False
        try:
            return parse_origin(origin) in self.allowed_origins
        except EigenError:
            return False

    @staticmethod
    def _respond(writer, data: bytes) -> None:
        writer.write(data)
        writer.flush()

    def close(self) -> None:
        # The wake first, so an ``accept`` already waiting learns of this even
        # though the descriptor it is waiting on is about to go.
        # The flag first, so a doorman that wakes for any other reason sees it,
        # and an ``accept`` between polls returns rather than taking another
        # client. A plain assignment and one syscall, which is what makes this
        # usable from the signal handler that stops the server.
        self._closed = True
        try:
            self._wake_out.send(b"\0")
        except OSError:
            pass
        # Only this listener's own sockets here. The connections it is holding
        # belong to the doorman, and it closes them on its way out — reaching
        # into them from a signal handler is how two threads come to close the
        # same descriptor.
        for closeable in (self._sock, self._wake_out):
            _close(closeable)
