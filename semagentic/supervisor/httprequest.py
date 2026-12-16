"""The HTTP request a browser opens the client port with, and the answers to it.

The client seam carries JSON lines. A terminal client can take them over a
pipe or a socket, but a browser cannot open a socket at all — page JavaScript
reaches a server over HTTP or WebSocket and nothing else. Every browser
connection therefore starts as an HTTP request. This module reads it, and
writes the two answers: an ordinary response, for one of the page's files, or
the response that turns the connection into a WebSocket. The frames that
follow that one are ``semagentic/websocket.py``'s.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import IO, Dict, Optional, Union

from ..runtime.errors import WebSocketError
from ..websocket import accept_key


@dataclass
class HttpRequest:
    """The request line and headers a client opened the connection with."""

    method: str
    target: str
    headers: Dict[str, str] = field(default_factory=dict)

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")

    @property
    def path(self) -> str:
        return self.target.split("?", 1)[0]

    @property
    def query(self) -> Dict[str, str]:
        _, _, raw = self.target.partition("?")
        out: Dict[str, str] = {}
        for pair in raw.split("&"):
            if not pair:
                continue
            key, _, value = pair.partition("=")
            out[_percent_decode(key)] = _percent_decode(value)
        return out

    def wants_upgrade(self) -> bool:
        """Whether this is a WebSocket handshake rather than an ordinary GET.

        ``Connection`` is a comma-separated list and may name more than the
        upgrade, so it is searched rather than compared.
        """
        return (
            self.method == "GET"
            and self.header("upgrade").lower() == "websocket"
            and "upgrade" in self.header("connection").lower()
            and bool(self.header("sec-websocket-key"))
        )


def _percent_decode(text: str) -> str:
    """``%xx`` and ``+`` in a query string, without importing a URL parser."""
    text = text.replace("+", " ")
    if "%" not in text:
        return text
    out = bytearray()
    i = 0
    raw = text.encode("utf-8", "replace")
    while i < len(raw):
        if raw[i : i + 1] == b"%" and i + 2 < len(raw):
            try:
                out.append(int(raw[i + 1 : i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        out.append(raw[i])
        i += 1
    return out.decode("utf-8", "replace")


def read_http_request(reader: IO[bytes], max_headers: int = 64) -> Optional[HttpRequest]:
    """Read one request line and its headers. ``None`` if the peer said nothing.

    Bounded on both counts. This runs before anything has proved who is
    calling, so a peer that opens a connection and streams header lines
    forever must not be able to grow this process's memory while doing it.
    """
    line = reader.readline(8192)
    if not line:
        return None
    # latin-1 maps every byte, so the decode cannot fail — which is why it is
    # used here rather than utf-8: a request line is not to be trusted yet.
    parts = line.decode("latin-1").rstrip("\r\n").split(" ")
    if len(parts) < 2:
        raise WebSocketError("malformed request line", code="supervisor.httprequest.malformed_request_line")

    request = HttpRequest(method=parts[0].upper(), target=parts[1])
    for _ in range(max_headers):
        raw = reader.readline(8192)
        if not raw or raw in (b"\r\n", b"\n"):
            return request
        name, sep, value = raw.decode("latin-1").partition(":")
        if not sep:
            continue
        request.headers[name.strip().lower()] = value.strip()
    raise WebSocketError("too many request headers", code="supervisor.httprequest.too_many_request_headers")


def handshake_response(key: str) -> bytes:
    return (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept_key(key)}\r\n"
        "\r\n"
    ).encode("ascii")


def http_response(
    status: str,
    body: Union[str, bytes],
    content_type: str = "text/plain; charset=utf-8",
    *, headers: tuple[tuple[str, str], ...] = (),
) -> bytes:
    """A complete, closing HTTP response.

    Closing because this server has no use for keep-alive: a connection either
    becomes a WebSocket or is answered once and dropped.

    The body may be bytes, because not everything this server hands out is
    text: an icon is a file of bytes, and encoding one as UTF-8 is not a
    smaller version of it but a failure.

    **Never cached.** ``dashboard.asset_for`` reads each file on the request so
    that a change to the page shows on a reload — which a browser undoes if it
    is left to guess. With no ``Cache-Control`` and no validator it may reuse a
    response without asking, and the page that comes back is the one from before
    the edit: a stylesheet, or a script writing a settings key that nothing
    reads any more. Everything here is a few kilobytes off loopback, so there is
    nothing to save by caching and a stale editor to lose.
    """
    payload = body.encode("utf-8") if isinstance(body, str) else body
    extra = "".join(f"{name}: {value}\r\n" for name, value in headers)
    head = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(payload)}\r\n"
        "Cache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\n"
        f"{extra}"
        "Connection: close\r\n"
        "\r\n"
    )
    return head.encode("ascii") + payload


def mint_token() -> str:
    """A token for one supervisor's lifetime.

    The whole of what tells a permitted client from any other program on the
    machine, so it is unguessable rather than merely unique — a browser puts
    the loopback port within reach of every page the user has open, and a
    page that could guess this could drive their agents.
    """
    return os.urandom(32).hex()
