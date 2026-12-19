"""The WebSocket frame codec (RFC 6455), for either end of a connection.

Two processes speak this wire. The supervisor is the server a browser client
connects to, and ``supervisor/httprequest.py`` has that handshake. The relay is
the client of a chat service that pushes messages over a socket it holds open,
and ``relay/channel_ws.py`` has that one. The relay also reads visitor calls
as a server behind the built-in chat socket. The frames are the same at both ends
but for one rule: a client masks every frame it sends and a server masks none.

Only what those two need, and deliberately no more: text messages, the control
frames (ping, pong, close), and fragmentation. No extensions and no compression.
A binary message is refused unless the connection is told its peer sends text
that way (``binary_as_text``).

Written against the standard library because the supervisor has no third-party
dependency and this is not the place to acquire one: the whole protocol here is
a SHA-1 of a header, and a length-prefixed frame with a four-byte mask.
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct
import threading
import time
from typing import IO, Optional

from .runtime.errors import WebSocketError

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


def accept_key(key: str) -> str:
    """The ``Sec-WebSocket-Accept`` value for a client's key (RFC 6455 §4.2.2)."""
    digest = hashlib.sha1((key + _ACCEPT_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _encode(opcode: int, payload: bytes, mask: bool = False) -> bytes:
    """One frame. A client masks it and a server does not (RFC 6455 §5.1)."""
    length = len(payload)
    flag = 0x80 if mask else 0
    header = bytearray()
    header.append(0x80 | opcode)  # FIN, no reserved bits
    if length < 126:
        header.append(flag | length)
    elif length < 65536:
        header.append(flag | 126)
        header += struct.pack("!H", length)
    else:
        header.append(flag | 127)
        header += struct.pack("!Q", length)
    if not mask:
        return bytes(header) + payload
    key = os.urandom(4)
    return bytes(header) + key + _apply_mask(payload, key)


def _apply_mask(payload: bytes, key: bytes) -> bytes:
    return bytes(byte ^ key[i % 4] for i, byte in enumerate(payload))


class WebSocketConnection:
    """One connection, after the handshake. Text messages in and out.

    ``client`` says which end this is. A client masks every frame it sends and
    refuses a masked one; a server does the opposite.

    Control frames are answered here rather than surfaced: a ping is
    load-bearing to a peer that would otherwise decide the connection is
    dead, and it is nothing to the protocol above.
    """

    def __init__(self, reader: IO[bytes], writer: IO[bytes], *, client: bool = False, binary_as_text: bool = False,
                 max_message_bytes: int = MAX_MESSAGE_BYTES):
        self._reader = reader
        self._writer = writer
        self._client = client
        self._binary_as_text = binary_as_text
        self._max_message_bytes = max_message_bytes
        self._closed = False
        # A ping is answered from the thread that reads, while another thread
        # may be sending. Two frames written at once would interleave.
        self._write_lock = threading.Lock()
        # The status code of the peer's close frame, once one has arrived.
        self.close_code: Optional[int] = None
        # And what the peer said with it, which is often the only explanation there is.
        self.close_reason = ""
        # When the last frame of any kind arrived, control frames included, as
        # ``time.monotonic()``. A peer that sends nothing at all, not even a
        # pong, may be gone without the socket having noticed.
        self.last_frame_at = time.monotonic()

    # -- sending -----------------------------------------------------------

    def send_text(self, text: str) -> None:
        self._write(_encode(_OP_TEXT, text.encode("utf-8"), self._client))

    def send_ping(self) -> None:
        """Ask the peer for a pong, which :attr:`last_frame_at` will record."""
        self._write(_encode(_OP_PING, b"", self._client))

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
            self._write(_encode(_OP_CLOSE, payload, self._client))
        except (OSError, ValueError):
            # Gone, or already closed by this end. Both mean the goodbye has
            # nowhere to go, which is not a failure worth raising on the way
            # out of a connection that is ending anyway.
            pass

    def _write(self, data: bytes) -> None:
        with self._write_lock:
            self._writer.write(data)
            self._writer.flush()

    # -- receiving ---------------------------------------------------------

    def receive_text(self) -> Optional[str]:
        """The next text message, or ``None`` once the peer has gone.

        Fragments are joined here. A peer may split a large message across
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
            self.last_frame_at = time.monotonic()
            fin, opcode, payload = frame

            if opcode == _OP_CLOSE:
                if len(payload) >= 2:
                    self.close_code = struct.unpack("!H", payload[:2])[0]
                    self.close_reason = payload[2:].decode("utf-8", "replace")
                self._closed = True
                return None
            if opcode == _OP_PING:
                self._write(_encode(_OP_PONG, payload, self._client))
                continue
            if opcode == _OP_PONG:
                continue

            if opcode == _OP_BINARY and not self._binary_as_text:
                raise WebSocketError("binary messages are not part of this protocol", code="websocket.binary_messages_not_part")
            if opcode in (_OP_TEXT, _OP_BINARY):
                if started:
                    raise WebSocketError("a new message began before the last one finished", code="websocket.new_message_began_before")
                started = True
            elif opcode == _OP_CONTINUATION:
                if not started:
                    raise WebSocketError("continuation frame with nothing to continue", code="websocket.continuation_frame_nothing_continue")
            else:
                raise WebSocketError(f"unsupported opcode: {opcode}", code="websocket.unsupported_opcode")

            pending += payload
            if len(pending) > self._max_message_bytes:
                raise WebSocketError("message is larger than this end will assemble", code="websocket.message_larger_end_will")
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
            raise WebSocketError("reserved bits are set, and no extension was negotiated", code="websocket.reserved_bits_set_no")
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
                raise WebSocketError("malformed control frame", code="websocket.malformed_control_frame")
        if length > self._max_message_bytes:
            raise WebSocketError("frame is larger than this end will read", code="websocket.frame_larger_end_will")
        # Every client-to-server frame must be masked and no server-to-client
        # frame may be (RFC 6455 §5.1). The other kind is a peer that is
        # confused about which end it is.
        if self._client and masked:
            raise WebSocketError("server frames must not be masked", code="websocket.server_frames_must_not")
        if not self._client and not masked:
            raise WebSocketError("client frames must be masked", code="websocket.client_frames_must_masked")

        key = b""
        if masked:
            key = self._read_exactly(4)
            if key is None:
                return None
        payload = self._read_exactly(length) if length else b""
        if payload is None:
            return None
        return fin, opcode, _apply_mask(payload, key) if masked else payload
