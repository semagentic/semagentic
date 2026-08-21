"""The WebSocket wire, so a browser can be a client.

The client seam carries JSON lines. A terminal client can take them over a
pipe or a socket, but a browser cannot open a socket at all — page JavaScript
reaches a server over HTTP or WebSocket and nothing else. This module is the
second of those: the handshake that turns an HTTP connection into a WebSocket,
and the frame codec that carries the same JSON messages over it.

Only what the seam needs, and deliberately no more: text messages, the control
frames a browser will actually send (ping, pong, close), and the fragmentation
a browser may use for a large message. No extensions, no compression, no
client role — this end is always the server.

Written against the standard library because the supervisor has no third-party
dependency and this is not the place to acquire one: the whole protocol here is
a SHA-1 of a header, and a length-prefixed frame with a four-byte mask.
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct
from dataclasses import dataclass, field
from typing import IO, Dict, Optional, Union

from ..runtime.errors import WebSocketError

# RFC 6455 §1.3. Concatenated with the client's key and hashed, it proves the
# answer came from something that understood the request rather than from a
# cache or a confused HTTP server.
_ACCEPT_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_OP_CONTINUATION = 0x0
_OP_TEXT = 0x1
_OP_BINARY = 0x2
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA

# A ceiling on one message, so a length field cannot ask this process for more
# memory than it has. Far above any frame the protocol sends: the largest are
# tool results, and a result that big is a bug rather than a session.
MAX_MESSAGE_BYTES = 16 * 1024 * 1024

# What a control frame may carry (RFC 6455 §5.5), and it may not be fragmented.
_MAX_CONTROL_BYTES = 125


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
        raise WebSocketError("malformed request line")

    request = HttpRequest(method=parts[0].upper(), target=parts[1])
    for _ in range(max_headers):
        raw = reader.readline(8192)
        if not raw or raw in (b"\r\n", b"\n"):
            return request
        name, sep, value = raw.decode("latin-1").partition(":")
        if not sep:
            continue
        request.headers[name.strip().lower()] = value.strip()
    raise WebSocketError("too many request headers")


def accept_key(key: str) -> str:
    """The ``Sec-WebSocket-Accept`` value for a client's key (RFC 6455 §4.2.2)."""
    digest = hashlib.sha1((key + _ACCEPT_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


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
    head = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(payload)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    return head.encode("ascii") + payload


def _encode(opcode: int, payload: bytes) -> bytes:
    """One unmasked frame. The server never masks (RFC 6455 §5.1)."""
    length = len(payload)
    header = bytearray()
    header.append(0x80 | opcode)  # FIN, no reserved bits
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header += struct.pack("!H", length)
    else:
        header.append(127)
        header += struct.pack("!Q", length)
    return bytes(header) + payload


class WebSocketConnection:
    """One connection, after the handshake. Text messages in and out.

    Control frames are answered here rather than surfaced: a ping is
    load-bearing to a browser that would otherwise decide the connection is
    dead, and it is nothing to the protocol above.
    """

    def __init__(self, reader: IO[bytes], writer: IO[bytes]):
        self._reader = reader
        self._writer = writer
        self._closed = False

    # -- sending -----------------------------------------------------------

    def send_text(self, text: str) -> None:
        self._write(_encode(_OP_TEXT, text.encode("utf-8")))

    def send_close(self, code: int = 1000, reason: str = "") -> None:
        """Say goodbye, once, and never raise for it.

        A close frame is a courtesy to the peer. A connection that is already
        gone is exactly when this is called and exactly when it fails, so a
        failure here means the thing it was announcing has already happened.
        """
        if self._closed:
            return
        self._closed = True
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
        try:
            self._write(_encode(_OP_CLOSE, payload))
        except (OSError, ValueError):
            # Gone, or already closed by this end. Both mean the goodbye has
            # nowhere to go, which is not a failure worth raising on the way
            # out of a connection that is ending anyway.
            pass

    def _write(self, data: bytes) -> None:
        self._writer.write(data)
        self._writer.flush()

    # -- receiving ---------------------------------------------------------

    def receive_text(self) -> Optional[str]:
        """The next text message, or ``None`` once the peer has gone.

        Fragments are joined here. A browser may split a large message across
        frames, and may interleave control frames while doing it, so this
        loops until the final fragment rather than assuming one frame is one
        message.
        """
        pending = bytearray()
        started = False

        while True:
            frame = self._read_frame()
            if frame is None:
                return None
            fin, opcode, payload = frame

            if opcode == _OP_CLOSE:
                self._closed = True
                return None
            if opcode == _OP_PING:
                self._write(_encode(_OP_PONG, payload))
                continue
            if opcode == _OP_PONG:
                continue

            if opcode == _OP_BINARY:
                raise WebSocketError("binary messages are not part of this protocol")
            if opcode == _OP_TEXT:
                if started:
                    raise WebSocketError("a new message began before the last one finished")
                started = True
            elif opcode == _OP_CONTINUATION:
                if not started:
                    raise WebSocketError("continuation frame with nothing to continue")
            else:
                raise WebSocketError(f"unsupported opcode: {opcode}")

            pending += payload
            if len(pending) > MAX_MESSAGE_BYTES:
                raise WebSocketError("message is larger than this end will assemble")
            if fin:
                return pending.decode("utf-8", "replace")

    def _read_exactly(self, count: int) -> Optional[bytes]:
        data = self._reader.read(count)
        if data is None or len(data) < count:
            return None
        return data

    def _read_frame(self):
        head = self._read_exactly(2)
        if head is None:
            return None
        first, second = head[0], head[1]
        fin = bool(first & 0x80)
        if first & 0x70:
            raise WebSocketError("reserved bits are set, and no extension was negotiated")
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F

        if length == 126:
            extended = self._read_exactly(2)
            if extended is None:
                return None
            length = struct.unpack("!H", extended)[0]
        elif length == 127:
            extended = self._read_exactly(8)
            if extended is None:
                return None
            length = struct.unpack("!Q", extended)[0]

        if opcode >= 0x8:
            # Control frames are small and never fragmented, and a peer that
            # says otherwise is not speaking this protocol.
            if not fin or length > _MAX_CONTROL_BYTES:
                raise WebSocketError("malformed control frame")
        if length > MAX_MESSAGE_BYTES:
            raise WebSocketError("frame is larger than this end will read")
        if not masked:
            # Every client-to-server frame must be masked (RFC 6455 §5.1). An
            # unmasked one is a client that is confused about which end it is.
            raise WebSocketError("client frames must be masked")

        mask = self._read_exactly(4)
        if mask is None:
            return None
        payload = self._read_exactly(length) if length else b""
        if payload is None:
            return None
        return fin, opcode, bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))


def mint_token() -> str:
    """A token for one supervisor's lifetime.

    The whole of what tells a permitted client from any other program on the
    machine, so it is unguessable rather than merely unique — a browser puts
    the loopback port within reach of every page the user has open, and a
    page that could guess this could drive their agents.
    """
    return os.urandom(32).hex()
