"""The runtime's link to a gateway it reaches over a socket.

This is the :class:`~semagentic.runtime.gateway_link.GatewayLink` a sandbox
uses. It lives in the runtime package, and that is the point: it knows how to
*connect* to a gateway and nothing about starting one. Starting, registering
and stopping belong to the supervisor, whose handle is a different object on
the other side of the boundary.

It is built from an address and a session token, both of which the supervisor
provides — as constructor arguments when the runtime is in its own process, and
in the ``start_session`` frame when it is elsewhere. §4.3 keeps them out of
the container's environment: sent in the protocol, the token stays out of
``docker inspect`` and out of anything ``Bash`` could read from ``env``. Nothing else is needed, which is what lets the
same class serve both.

The token is the whole of the runtime's claim to be a session. The gateway
cannot see which process opened the connection and would be no safer if it
could, so a link that has no token has no access.
"""

from __future__ import annotations

import json
import select
import socket
import threading
from base64 import b64encode
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from ..logger import log_message
from .errors import FatalError, GatewayClientError, RequesterError, error_code, reply_code
from .gateway_link import GatewayLink
from .types import ToolResultContent

_AGENT = "agent"
_GATEWAY = "gate"

# How much longer this end waits for a stream's next chunk than it asks the
# gateway to wait for its upstream. The gateway's timeout then expires first and
# answers with an error frame, which ends the stream in step with this end; this
# end's own timeout is the backstop for a gateway that has stopped answering.
STREAM_TIMEOUT_GRACE_SECS = 10.0


@dataclass(frozen=True)
class GatewayEndpoint:
    """Everything a runtime needs to reach its gateway, and nothing more.

    Passed to a backend rather than a live link, because a runtime in a
    container cannot be handed an object — it gets these values over its stdin
    and builds its own link from them.

    ``proxy`` is the egress proxy's address, which the runtime also puts in the
    environment so that what runs under ``Bash`` uses it. ``tunnel`` says
    whether it is the only way to this gateway too: true for a sandbox on an
    internal network, where the proxy is the one address it can reach, and
    false for a runtime sharing this machine, which connects to the gateway
    directly and uses the proxy only on its way out. Tunneling the second kind
    would send it through a container that cannot see this machine's loopback.
    """

    host: str
    port: int
    session_id: str
    token: str
    proxy: str = ""
    tunnel: bool = False

    def link(self) -> "SocketGatewayLink":
        return SocketGatewayLink(
            self.host,
            self.port,
            self.session_id,
            self.token,
            proxy=self.proxy if self.tunnel else "",
        )

    def to_wire(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "session_id": self.session_id,
            "token": self.token,
            "proxy": self.proxy,
            "tunnel": self.tunnel,
        }

    @classmethod
    def from_wire(cls, data: dict) -> "GatewayEndpoint":
        return cls(
            host=str(data.get("host", "")),
            port=int(data.get("port", 0)),
            session_id=str(data.get("session_id", "")),
            token=str(data.get("token", "")),
            proxy=str(data.get("proxy", "")),
            tunnel=bool(data.get("tunnel", False)),
        )


class LiveChannel:
    """A connection to the gateway given over to one voice model session.

    One line each way is one message to or from the model. None of them is logged:
    most are audio, and the supervisor has the transcript.
    """

    def __init__(self, sock: socket.socket, reader, writer):
        self._sock = sock
        self._reader = reader
        self._writer = writer
        self._write_lock = threading.Lock()

    def send(self, text: str) -> None:
        try:
            with self._write_lock:
                self._writer.write(text + "\n")
                self._writer.flush()
        except (OSError, ValueError) as e:
            raise GatewayClientError(f"the connection to the voice session failed: {e}", code="runtime.socket_gateway_link.live_write_failed")

    def receive(self) -> Optional[str]:
        """The next message, or ``None`` once the connection has ended."""
        try:
            return self._reader.readline() or None
        except (OSError, ValueError):
            return None

    def close(self) -> None:
        """From any thread. Shutting the socket down is what releases a blocked read."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


class SocketGatewayLink(GatewayLink):
    """A connection to the tool gateway, opened on first use.

    Calls may be made from several threads at once. The first uses this
    connection, and any made while it is busy each open one of their own.
    """

    def __init__(
        self,
        host: str,
        port: int,
        session_id: str,
        token: str,
        timeout: float = 300.0,
        proxy: str = "",
    ):
        self.host = host
        self.port = port
        self._session_id = session_id
        self._token = token
        self._timeout = timeout
        self._proxy = proxy
        self._sock: Optional[socket.socket] = None
        self._reader = None
        self._writer = None
        # A reply is matched to its request by being the next line on the
        # connection, so one caller at a time uses it. Two interleaving would
        # each read the other's answer. A call that finds it busy opens a
        # connection of its own instead (see ``_call``).
        self._lock = threading.Lock()

    # -- connection --------------------------------------------------------

    def _connect(self) -> None:
        if self._sock is not None and self._reader is not None and self._writer is not None:
            if not self._closed_by_peer():
                return
        self.close()
        if self._proxy:
            sock = self._tunnel()
        else:
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self._timeout)
            except OSError as e:
                raise GatewayClientError(
                    f"cannot reach the tool gateway at {self.host}:{self.port}: {e}", code="runtime.socket_gateway_link.cannot_reach_tool_gateway"
                )
        self._sock = sock
        self._reader = sock.makefile("r", encoding="utf-8")
        self._writer = sock.makefile("w", encoding="utf-8")

    def _closed_by_peer(self) -> bool:
        """Whether the open connection has something to read before a request is sent.

        The gateway sends only replies, so between calls there is nothing to
        read unless the far end has closed the connection: the egress proxy
        ends a tunnel left idle past its ``read_timeout``, and a gateway that
        restarted ends them all. A request written to such a connection is
        answered by end-of-file, and resending it then is unsafe, because the
        link cannot tell whether it arrived. So it is checked before sending.
        """
        try:
            readable, _, _ = select.select([self._sock], [], [], 0)
        except (OSError, ValueError):
            return True
        return bool(readable)

    def _tunnel(self) -> socket.socket:
        """Reach the gateway through the egress proxy, with ``CONNECT``.

        A containerized runtime sits on a network with no route off it but the
        proxy, so this is not an optimization — it is the only way the link
        gets made. It is also the point of the arrangement: with no second
        route, every socket the sandbox opens passes one enforcer and is
        written to one access log (§1.3), the tool channel included.

        Only the headers are read here, one byte at a time. Reading in blocks
        would risk pulling the gateway's first bytes out of the kernel buffer
        and into a string this method throws away, which would present much
        later as a protocol desync rather than as a read of the wrong length.
        """
        parsed = urlparse(self._proxy)
        host, port = parsed.hostname, parsed.port or 3128
        if not host:
            raise GatewayClientError(f"the egress proxy address is not a URL: {self._proxy}", code="runtime.socket_gateway_link.egress_proxy_address_not")

        try:
            sock = socket.create_connection((host, port), timeout=self._timeout)
        except OSError as e:
            raise GatewayClientError(f"cannot reach the egress proxy at {host}:{port}: {e}", code="runtime.socket_gateway_link.cannot_reach_egress_proxy")

        target = f"{self.host}:{self.port}"
        request = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
        if parsed.username is not None:
            credential = f"{unquote(parsed.username)}:{unquote(parsed.password or '')}"
            encoded = b64encode(credential.encode("utf-8")).decode("ascii")
            request.append(f"Proxy-Authorization: Basic {encoded}")
        request.append("\r\n")

        try:
            sock.sendall("\r\n".join(request).encode("utf-8"))
            head = self._read_head(sock)
        except OSError as e:
            sock.close()
            raise GatewayClientError(f"the egress proxy did not complete the tunnel: {e}", code="runtime.socket_gateway_link.egress_proxy_did_not")

        status = head.split("\r\n", 1)[0]
        if " 200 " not in f" {status} ":
            sock.close()
            # The proxy's own refusal, not the gateway's: a session whose run has
            # ended is refused here, and says so, rather than timing out.
            raise GatewayClientError(
                f"the egress proxy refused a tunnel to the tool gateway: {status.strip()}", code="runtime.socket_gateway_link.egress_proxy_refused_tunnel"
            )
        return sock

    def _read_head(self, sock: socket.socket) -> str:
        """Read up to the blank line ending the proxy's response, and no further."""
        head = b""
        while b"\r\n\r\n" not in head:
            byte = sock.recv(1)
            if not byte:
                raise OSError("the connection closed before the response was complete")
            head += byte
            if len(head) > 8192:
                raise OSError("the response header did not end")
        return head.decode("latin-1")

    def close(self) -> None:
        """Drop this runtime's connection.

        Not part of :class:`GatewayLink`, and deliberately: it closes a socket
        this process opened, never the gateway behind it. A session ending must
        not cost the next one its tools.
        """
        sock, self._sock = self._sock, None
        reader, self._reader = self._reader, None
        writer, self._writer = self._writer, None
        for closeable in (reader, writer, sock):
            if closeable is None:
                continue
            try:
                closeable.close()
            except OSError:
                pass

    # -- GatewayLink -------------------------------------------------------

    def describe(self, rid: int) -> List[dict]:
        resp = self._call({"rid": rid, "method": "describe"})
        self._raise_for_status(resp, "gateway describe failed")
        tools = resp.get("tools")
        if not isinstance(tools, list):
            raise GatewayClientError("gateway describe returned no tool list", code="runtime.socket_gateway_link.gateway_describe_returned_no")
        return tools

    def memory_context(self, rid: int) -> str:
        resp = self._call({"rid": rid, "method": "memory_context"})
        self._raise_for_status(resp, "gateway could not read the user's memory")
        text = resp.get("result")
        if not isinstance(text, str):
            raise GatewayClientError("gateway memory_context returned no text",
                                     code="runtime.socket_gateway_link.memory_context_no_text")
        return text

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        resp = self._call({"rid": rid, "method": "invoke", "tool": tool_name, "input": input_dict})
        self._raise_for_status(resp, "gateway invocation failed")
        content = ToolResultContent.from_wire(resp.get("content", ""))
        content.app = resp.get("app") if isinstance(resp.get("app"), dict) else None
        return content

    def http_request(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[dict] = None,
        timeout: float = 60.0,
        rid: int,
    ) -> Tuple[Dict[str, str], str]:
        payload = {
            "rid": rid,
            "method": "proxy_http",
            "payload": {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body,
                "timeout": timeout,
            },
        }
        # A provider's outbound call is a RequesterError when it fails, not a
        # GatewayClientError: the caller turns it into a ProviderError so the
        # turn fails the way any network failure does.
        try:
            resp = self._call(payload)
        except GatewayClientError as e:
            raise RequesterError(str(e), code=error_code(e)) from e
        if not resp.get("ok", False):
            if resp.get("fatal") is True:
                raise FatalError(str(resp.get("error", "gateway reported a fatal error")), code=reply_code(resp))
            raise RequesterError(str(resp.get("error", "gateway provider proxy failed")), code=reply_code(resp))
        return resp.get("headers", {}), resp.get("body", "")

    def http_stream(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[dict] = None,
        timeout: float = 600.0,
        chunk_timeout: Optional[float] = None,
        rid: int,
    ) -> Iterator[str]:
        """One outbound request, yielding the response as the gateway reads it.

        The connection carries one exchange at a time and a reply is whatever
        comes next on it, so a stream is simply the next *N* lines followed by
        one that ends it. That is why the lock is held across the whole
        iteration rather than per frame: a second caller writing a request into
        the middle of this stream would read these chunks as its own answer.

        **The stream is always drained.** A consumer that stops early — an agent
        loop abandoning a turn — leaves the remaining chunks in the socket, and
        the next call on this link would read them instead of its own reply.
        Draining in ``finally`` is what keeps that from becoming a desync
        diagnosed three calls later, and it is the reason this must not be
        rewritten as a plain generator over ``_frames``.

        ``chunk_timeout`` bounds the wait for *each* chunk rather than for the
        whole response, which is the only form of the question that makes sense
        for a stream: a model still producing tokens is healthy however long the
        turn runs, and one that has stopped producing them is not.

        The gateway is asked to wait on its upstream for the same
        ``chunk_timeout``, in place of ``timeout``, so a provider that goes
        silent is given up on at both ends together. Otherwise the gateway would
        hold the request open behind a runtime that has stopped listening, until
        its own longer timeout ran out.
        """
        payload = {
            "rid": rid,
            "method": "proxy_http_stream",
            "payload": {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body,
                "timeout": chunk_timeout or timeout,
            },
        }

        self._lock.acquire()
        drained = False
        previous: Optional[float] = None
        try:
            try:
                self._connect()
                if chunk_timeout and self._sock is not None:
                    previous = self._sock.gettimeout()
                    self._sock.settimeout(chunk_timeout + STREAM_TIMEOUT_GRACE_SECS)
                self._send(payload)
            except GatewayClientError as e:
                raise RequesterError(str(e), code=error_code(e)) from e

            while True:
                frame = self._receive()
                if "chunk" in frame:
                    yield str(frame.get("chunk", ""))
                    continue
                drained = True
                if not frame.get("ok", False):
                    if frame.get("fatal") is True:
                        raise FatalError(str(frame.get("error", "gateway reported a fatal error")), code=reply_code(frame))
                    raise RequesterError(str(frame.get("error", "gateway provider proxy failed")), code=reply_code(frame))
                return
        finally:
            if not drained:
                self._drain(rid)
            if previous is not None and self._sock is not None:
                try:
                    self._sock.settimeout(previous)
                except OSError:
                    pass
            self._lock.release()

    def _drain(self, rid: int) -> None:
        """Read to the end of an abandoned stream, so the link stays usable.

        A link that cannot be resynchronised is dropped instead. Closing it
        costs the next call a reconnection; leaving it half-read costs that call
        somebody else's answer.
        """
        try:
            while True:
                frame = self._receive()
                if "chunk" not in frame:
                    return
        except (GatewayClientError, OSError):
            self.close()

    def open_live(self, rid: int, provider: str) -> LiveChannel:
        """Ask the gateway for a session with this voice model provider, on a connection of its own."""
        link = SocketGatewayLink(self.host, self.port, self._session_id, self._token, self._timeout, self._proxy)
        try:
            with link._lock:
                link._connect()
                link._send({"rid": rid, "method": "live_open", "provider": provider})
                resp = link._receive()
            self._raise_for_status(resp, "the gateway did not open a voice session")
            # Read with no timeout from here on: a quiet call is an ordinary one.
            link._sock.settimeout(None)
        except GatewayClientError:
            link.close()
            raise
        return LiveChannel(link._sock, link._reader, link._writer)

    # -- wire --------------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: dict, default: str) -> None:
        if resp.get("ok"):
            return
        if resp.get("fatal") is True:
            raise FatalError(str(resp.get("error", "gateway reported a fatal error")), code=reply_code(resp))
        raise GatewayClientError(str(resp.get("error", default)), code=reply_code(resp))

    def _send(self, payload: dict) -> None:
        """Write one request. The caller holds the lock and has connected."""
        frame = {**payload, "session_id": self._session_id, "token": self._token}
        if self._writer is None:
            raise GatewayClientError("the tool gateway connection is not open for writing", code="runtime.socket_gateway_link.tool_gateway_connection_not")
        try:
            log_message(_AGENT, _GATEWAY, frame, "send")
            self._writer.write(json.dumps(frame, ensure_ascii=True) + "\n")
            self._writer.flush()
        except OSError as e:
            self.close()
            raise GatewayClientError(f"failed to write gateway request: {e}", code="runtime.socket_gateway_link.failed_write_gateway_request")

    def _receive(self) -> dict:
        """Read the next frame off the link. The caller holds the lock."""
        if self._reader is None:
            raise GatewayClientError("the tool gateway connection is not open for reading", code="runtime.socket_gateway_link.tool_gateway_connection_not_2")
        try:
            line = self._reader.readline()
        except OSError as e:
            self.close()
            raise GatewayClientError(f"failed to read gateway response: {e}", code="runtime.socket_gateway_link.failed_read_gateway_response")
        if not line:
            self.close()
            raise GatewayClientError("the tool gateway closed the connection", code="runtime.socket_gateway_link.tool_gateway_closed_connection")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            raise GatewayClientError("gateway returned invalid JSON", code="runtime.socket_gateway_link.gateway_returned_invalid_json")
        log_message(_GATEWAY, _AGENT, resp, "receive")
        return resp

    def _call(self, payload: dict) -> dict:
        if not self._lock.acquire(blocking=False):
            # The connection is carrying another call. This one gets a
            # connection of its own for as long as it takes, rather than
            # waiting its turn: the agent loop runs independent tool calls at
            # once, and the gateway serves each connection on its own thread.
            side = SocketGatewayLink(
                self.host, self.port, self._session_id, self._token, self._timeout, self._proxy
            )
            try:
                return side._call(payload)
            finally:
                side.close()
        try:
            self._connect()
            self._send(payload)
            resp = self._receive()
        finally:
            self._lock.release()

        if resp.get("rid") != payload.get("rid"):
            raise GatewayClientError("gateway response id mismatch", code="runtime.socket_gateway_link.gateway_response_id_mismatch")
        return resp
