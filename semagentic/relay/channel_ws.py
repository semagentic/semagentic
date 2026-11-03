"""WebSockets opened by channel plugins through their scoped proxy identity.

A chat service that pushes messages does it over a socket the relay dials and
holds open. This module is the client's half of that: a tunnel through the
channel's proxy, TLS, and the HTTP request that turns the connection into a
WebSocket. The frames that follow are ``semagentic/websocket.py``'s.

The proxy checks the destination once, when the tunnel is opened. Ending the
channel's proxy session afterwards does not cut a socket that is already open,
so a plugin closes its own in ``stop``.
"""

from __future__ import annotations

import base64
import os
import socket
import ssl
import threading
import time
from typing import Mapping, Optional
from urllib.parse import SplitResult, unquote, urlsplit

from ..runtime.errors import ProviderError, WebSocketError
from ..websocket import WebSocketConnection, accept_key


# The most one HTTP response head may be: a proxy's answer to CONNECT, or a
# provider's answer to the upgrade.
_MAX_HEAD_BYTES = 16 * 1024
_MAX_HEADERS = 64


class ChannelSocket:
    """One open WebSocket to a channel provider. Text messages in and out."""

    def __init__(self, sock: socket.socket, conn: WebSocketConnection):
        self._sock = sock
        self._conn = conn
        self._close_lock = threading.Lock()
        self._closed = False

    @property
    def close_code(self) -> Optional[int]:
        """The status code the provider closed with, if it sent one."""
        return self._conn.close_code

    @property
    def close_reason(self) -> str:
        """What the provider said when it closed, if it said anything."""
        return self._conn.close_reason

    def send_text(self, text: str) -> None:
        try:
            self._conn.send_text(text)
        except (OSError, ValueError) as e:
            raise ProviderError(f"connection to the channel provider failed: {e}", code="relay.channel_ws.connection_channel_provider_failed") from e

    def ping(self) -> None:
        """Send a WebSocket ping. The provider's pong shows in :attr:`quiet_seconds`."""
        try:
            self._conn.send_ping()
        except (OSError, ValueError) as e:
            raise ProviderError(f"connection to the channel provider failed: {e}", code="relay.channel_ws.ping_channel_provider_failed") from e

    @property
    def quiet_seconds(self) -> float:
        """Seconds since the provider last sent a frame of any kind, a pong included."""
        return time.monotonic() - self._conn.last_frame_at

    def receive_text(self) -> Optional[str]:
        """The next message, or ``None`` once the connection has ended.

        Ended covers the provider closing it, the network dropping it, and
        :meth:`close` on another thread, which is how a blocked reader is
        released.
        """
        try:
            return self._conn.receive_text()
        except (OSError, ValueError):
            return None
        except WebSocketError as e:
            raise ProviderError(f"the channel provider sent a frame this end could not read: {e}", code="relay.channel_ws.channel_provider_sent_frame") from e

    def close(self, code: int = 1000) -> None:
        """Close the connection, once, from any thread."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._conn.send_close(code)
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already gone, which is what this was asking for
        self._sock.close()


class ChannelWebSocket:
    """Opens WebSockets for one channel."""

    def __init__(self, proxy_url: str = ""):
        self.proxy_url = proxy_url

    def connect(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: float = 30.0,
        binary_as_text: bool = False,
    ) -> ChannelSocket:
        target = urlsplit(url)
        if target.scheme not in ("ws", "wss") or not target.hostname:
            raise ProviderError("a channel WebSocket needs a ws:// or wss:// URL", code="relay.channel_ws.channel_websocket_needs_ws")
        secure = target.scheme == "wss"
        host = target.hostname
        port = target.port or (443 if secure else 80)
        try:
            if self.proxy_url:
                sock = _tunnel(self.proxy_url, host, port, timeout)
            else:
                sock = socket.create_connection((host, port), timeout=timeout)
            try:
                if secure:
                    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
                reader, writer = sock.makefile("rb"), sock.makefile("wb")
                _upgrade(reader, writer, target, headers or {})
                # Read with no timeout from here on: a quiet connection is
                # normal, and the plugin's own heartbeat decides when it is dead.
                sock.settimeout(None)
            except (OSError, ProviderError):
                sock.close()
                raise
        except OSError as e:
            raise ProviderError(f"cannot reach channel provider {host}: {e}", code="relay.channel_ws.cannot_reach_channel_provider") from e
        return ChannelSocket(sock, WebSocketConnection(reader, writer, client=True, binary_as_text=binary_as_text))


def _tunnel(proxy_url: str, host: str, port: int, timeout: float) -> socket.socket:
    """A connection to ``host:port`` through the proxy, as this channel's identity."""
    proxy = urlsplit(proxy_url)
    if not proxy.hostname:
        raise ProviderError("the channel's proxy URL has no host", code="relay.channel_ws.channel_proxy_url_no")
    sock = socket.create_connection((proxy.hostname, proxy.port or 3128), timeout=timeout)
    try:
        lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
        if proxy.username is not None:
            login = f"{unquote(proxy.username)}:{unquote(proxy.password or '')}"
            lines.append("Proxy-Authorization: Basic " + base64.b64encode(login.encode("utf-8")).decode("ascii"))
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        status = _status(_read_head(sock))
        if status != 200:
            raise ProviderError(f"the egress proxy refused the connection to {host} (HTTP {status})", code="relay.channel_ws.egress_proxy_refused_connection")
    except (OSError, ProviderError):
        sock.close()
        raise
    return sock


def _read_head(sock: socket.socket) -> bytes:
    """The proxy's response head, and not one byte after it.

    Read a byte at a time, because what follows the blank line belongs to the
    TLS handshake that starts next on this same socket.
    """
    head = bytearray()
    while not head.endswith(b"\r\n\r\n"):
        if len(head) >= _MAX_HEAD_BYTES:
            raise ProviderError("the egress proxy's response was too large", code="relay.channel_ws.egress_proxy_response_too")
        byte = sock.recv(1)
        if not byte:
            raise ProviderError("the egress proxy closed the connection", code="relay.channel_ws.egress_proxy_closed_connection")
        head += byte
    return bytes(head)


def _status(head: bytes) -> int:
    parts = head.split(b"\r\n", 1)[0].split(b" ")
    try:
        return int(parts[1])
    except (IndexError, ValueError):
        return 0


def _upgrade(reader, writer, target: SplitResult, headers: Mapping[str, str]) -> None:
    """Ask the provider to switch this connection to WebSocket, and check that it did."""
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    path = (target.path or "/") + ("?" + target.query if target.query else "")
    default_port = 443 if target.scheme == "wss" else 80
    host = target.hostname if (target.port or default_port) == default_port else f"{target.hostname}:{target.port}"
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    lines += [f"{name}: {value}" for name, value in headers.items()]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    writer.flush()

    status = _status(reader.readline(_MAX_HEAD_BYTES))
    accepted = ""
    for _ in range(_MAX_HEADERS):
        raw = reader.readline(_MAX_HEAD_BYTES)
        if not raw or raw in (b"\r\n", b"\n"):
            break
        name, _, value = raw.decode("latin-1").partition(":")
        if name.strip().lower() == "sec-websocket-accept":
            accepted = value.strip()
    else:
        raise ProviderError("the channel provider sent too many response headers", code="relay.channel_ws.channel_provider_sent_too")
    if status != 101:
        raise ProviderError(f"the channel provider refused the WebSocket (HTTP {status})", code="relay.channel_ws.channel_provider_refused_websocket")
    if accepted != accept_key(key):
        raise ProviderError("the channel provider's WebSocket handshake did not match the request", code="relay.channel_ws.channel_provider_websocket_handshake")
