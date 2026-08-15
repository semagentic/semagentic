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
import socket
import subprocess
import sys
from abc import ABC, abstractmethod
from typing import IO, Optional, Tuple

from ..logger import log_message
from ..runtime.errors import EigenError, PeerGoneError, TransportError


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
    """JSON-lines frames over one socket, for either end of the client seam.

    The two ends differ in how the socket comes to exist and in which way round
    a frame reads in the log. The framing is the same on both, so it is here
    once — and being the same is the property that lets a session behave
    identically whichever end started it.
    """

    #: Who this end is and who is on the other side of it, as the logger names
    #: them. A frame sent is ``near → far``; one received is ``far → near``.
    near = ""
    far = ""
    #: The far end in words, for a message a user reads.
    peer = ""

    def __init__(self, sock: Optional[socket.socket] = None):
        self._sock: Optional[socket.socket] = None
        self._reader: Optional[IO[str]] = None
        self._writer: Optional[IO[str]] = None
        if sock is not None:
            self._attach(sock)

    def _attach(self, sock: socket.socket) -> None:
        # Blocking, with no timeout, for the life of the connection. A read
        # here is waiting for the other end to have something to say, and on
        # the client's side that is a turn — which takes as long as the model
        # takes, and has no bound worth inventing.
        sock.settimeout(None)
        self._sock = sock
        self._reader = sock.makefile("r", encoding="utf-8")
        self._writer = sock.makefile("w", encoding="utf-8")

    def is_open(self) -> bool:
        return self._sock is not None

    def send(self, payload: dict) -> None:
        if self._writer is None:
            raise EigenError(f"the {self.peer} connection is not open")
        try:
            if not _is_log_frame(payload):
                log_message(self.near, self.far, payload, "send")
            self._writer.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self._writer.flush()
        except OSError as e:
            # Named as what it is rather than as a generic failure: the
            # supervisor serves one client after another, and "this client is
            # gone" is the end of a session where any other error is the end of
            # a process.
            raise PeerGoneError(f"failed to write to the {self.peer}: {e}")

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
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid JSON from the {self.peer}: {e}")
        if not _is_log_frame(payload):
            log_message(self.far, self.near, payload, "receive")
        return payload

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


class ClientSideRemoteTransport(_SocketTransport):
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


class ServerSideRemoteTransport(_SocketTransport):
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


class SupervisorListener:
    """The socket clients connect to, and one served connection at a time.

    Install-lifetime, like the gateway (architecture §3.4): it is bound before
    any client exists and stays bound as clients come and go. Each accepted
    connection becomes one :class:`ServerSideRemoteTransport` for one
    supervisor session, and the next client waits in the backlog until that
    session ends — the gateway registers one session at a time, so serving two
    clients at once would be a second session it would correctly refuse.

    The bind address must be loopback. The protocol has no authentication, so
    binding anywhere else would publish full control of the user's agents to
    whoever can route to the host; the way a client on another machine reaches
    this is an SSH tunnel to that loopback address.
    """

    def __init__(self, address: str, backlog: int = 8):
        self.host, self.port = parse_address(address)
        if not is_loopback(self.host):
            raise EigenError(
                f"the supervisor will not listen on '{self.host}': the client "
                f"protocol has no authentication, so it binds loopback only. "
                f"Reach it from another machine with an SSH tunnel, e.g. "
                f"ssh -N -L {self.port}:127.0.0.1:{self.port} user@this-host"
            )
        try:
            self._sock = socket.create_server(
                (self.host, self.port), family=_family_for(self.host), backlog=backlog
            )
        except OSError as e:
            raise EigenError(f"cannot listen on {self.host}:{self.port}: {e}")
        # What the OS actually gave out, which is the whole address when the
        # port asked for was 0.
        self.host, self.port = self._sock.getsockname()[:2]

    def accept(self) -> Optional[ServerSideRemoteTransport]:
        """Wait for the next client. ``None`` once the listener is closed."""
        try:
            conn, _ = self._sock.accept()
        except OSError:
            return None
        return ServerSideRemoteTransport(conn)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass