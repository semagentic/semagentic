"""The WebSocket wire, and a session carried over it.

A browser is the client this exists for, and a browser cannot be run in a test
suite — so the tests speak the protocol as one does: a real handshake with a
real ``Sec-WebSocket-Key``, masked client frames, control frames interleaved,
and the framing checked against the values RFC 6455 fixes rather than against
this implementation's own idea of them.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.logger import set_sink  # noqa: E402
from semagentic.runtime.errors import EXIT_OK, WebSocketError  # noqa: E402
from semagentic.supervisor import Supervisor  # noqa: E402
from semagentic.supervisor.transport import (  # noqa: E402
    ServerSideWebSocketTransport,
    SupervisorListener,
)
from semagentic.supervisor.websocket import (  # noqa: E402
    MAX_MESSAGE_BYTES,
    WebSocketConnection,
    accept_key,
    read_http_request,
)

from test_supervisor_transport import FakeBackend, FakeGateway  # noqa: E402


# -- a client that speaks the wire ------------------------------------------


class BrowserLikeClient:
    """The client half of RFC 6455, as a browser performs it.

    Masks every frame it sends, because a client must; and reads the server's
    frames unmasked, because a server must not. Both are enforced by the
    implementation under test, so a client that got either wrong would be
    testing nothing.
    """

    def __init__(self, port: int, token: str, origin: str = None, path: str = "/"):
        self.key = base64.b64encode(os.urandom(16)).decode("ascii")
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=20)
        target = f"{path}?token={token}" if token is not None else path
        lines = [
            f"GET {target} HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {self.key}",
            "Sec-WebSocket-Version: 13",
        ]
        if origin is not None:
            lines.append(f"Origin: {origin}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        self.reader = self.sock.makefile("rb")
        self.status, self.headers = self._read_response()

    def _read_response(self):
        status = self.reader.readline().decode("latin-1").strip()
        headers = {}
        while True:
            raw = self.reader.readline()
            if not raw or raw in (b"\r\n", b"\n"):
                return status, headers
            name, _, value = raw.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()

    @property
    def upgraded(self) -> bool:
        return self.status.endswith("101 Switching Protocols")

    def body(self) -> str:
        length = int(self.headers.get("content-length", "0"))
        return self.reader.read(length).decode("utf-8") if length else ""

    # -- frames ------------------------------------------------------------

    def send(self, text: str, opcode: int = 0x1, fin: bool = True) -> None:
        payload = text.encode("utf-8") if isinstance(text, str) else text
        mask = os.urandom(4)
        header = bytearray([(0x80 if fin else 0x00) | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", length)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_json(self, payload: dict) -> None:
        self.send(json.dumps(payload))

    def read_frame(self):
        """One frame from the server: ``(opcode, payload)``, or ``None`` at the end."""
        head = self.reader.read(2)
        if not head or len(head) < 2:
            return None
        opcode = head[0] & 0x0F
        assert not (head[1] & 0x80), "a server must never mask a frame"
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self.reader.read(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self.reader.read(8))[0]
        payload = self.reader.read(length) if length else b""
        return opcode, payload

    def read_json(self) -> dict:
        while True:
            frame = self.read_frame()
            assert frame is not None, "the server closed while a reply was expected"
            opcode, payload = frame
            if opcode == 0x1:
                return json.loads(payload.decode("utf-8"))

    def close(self) -> None:
        try:
            self.reader.close()
        except OSError:
            pass
        self.sock.close()


def _serving_listener(**kwargs):
    listener = SupervisorListener("127.0.0.1:0", **kwargs)
    backend, gateway = FakeBackend(), FakeGateway()
    served: dict = {}

    def serve() -> None:
        transport = listener.accept()
        served["transport"] = transport
        if transport is None:
            return
        served["code"] = Supervisor(backend, transport=transport, gateway=gateway).serve()

    thread = threading.Thread(target=serve, name="supervisor", daemon=True)
    thread.start()
    return listener, thread, backend, gateway, served


# -- the handshake ----------------------------------------------------------


def test_the_accept_key_is_the_one_rfc_6455_specifies():
    """The example from §1.3, so this is checked against the spec, not itself."""
    assert accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_a_browser_handshake_is_upgraded_and_carries_a_session():
    listener, thread, backend, gateway, served = _serving_listener()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        assert client.upgraded, client.status
        assert client.headers["sec-websocket-accept"] == accept_key(client.key)

        client.send_json({"rid": 1, "method": "start_session", "params": {"config": {}}})
        started = client.read_json()
        assert started["ok"] is True
        assert started["result"]["agent_id"]

        client.send_json({"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}})
        assert client.read_json()["event"] == {"type": "notice", "text": "turn"}
        assert client.read_json()["result"] == {"done": True}

        client.send_json({"rid": 3, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        # Then it goes, which is what a client does once it has been told
        # goodbye — the supervisor reads the end of the connection and stops.
        client.close()
        thread.join(timeout=30)
    finally:
        client.close()
        listener.close()

    assert served["code"] == EXIT_OK
    assert backend.prompts == ["hello"]
    assert backend.stopped is True
    assert gateway.closed is True


def test_a_client_that_says_goodbye_and_lingers_does_not_hold_the_session():
    """A browser tab is not obliged to close its socket, and cannot be trusted to.

    The teardown drains the client's last log entries by reading to the end of
    the input. If that end only came when the client closed, a page that asked
    to stop and then sat there would hold the session open — and hold it in the
    one place a signal cannot reach, since the supervisor is past its request
    loop by then.
    """
    listener, thread, backend, gateway, served = _serving_listener()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        assert client.upgraded
        client.send_json({"rid": 1, "method": "start_session", "params": {"config": {}}})
        assert client.read_json()["ok"] is True

        client.send_json({"rid": 2, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}

        # And now it does nothing at all — no close, no further frames.
        thread.join(timeout=20)
    finally:
        client.close()
        listener.close()

    assert not thread.is_alive(), "the session waited on a client that had been answered"
    assert served["code"] == EXIT_OK
    assert backend.stopped is True
    assert gateway.closed is True


def test_a_line_client_is_still_served_on_the_same_port():
    """The browser did not displace the terminal: the first byte decides."""
    listener, thread, backend, _gateway, served = _serving_listener()
    try:
        sock = socket.create_connection(("127.0.0.1", listener.port), timeout=20)
        stream = sock.makefile("rw", encoding="utf-8")
        stream.write('{"rid": 1, "method": "start_session", "params": {"config": {}}}\n')
        stream.flush()
        assert '"ok": true' in stream.readline()
        stream.write('{"rid": 2, "method": "shutdown", "params": {}}\n')
        stream.flush()
        assert '"bye": true' in stream.readline()
        stream.close()
        sock.close()
        thread.join(timeout=30)
    finally:
        stream.close()
        sock.close()
        listener.close()

    assert served["code"] == EXIT_OK
    assert backend.stopped is True


# -- who is allowed in ------------------------------------------------------


def test_a_handshake_without_the_token_is_refused():
    """The token is what separates the user's client from any other program.

    A browser puts this port within reach of every page the user has open, so
    a connection that cannot produce the token the supervisor printed does not
    get a session.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        client = BrowserLikeClient(listener.port, token="not-the-token")
        assert not client.upgraded
        assert "403" in client.status
        assert "token" in client.body()
        client.close()

        # And the listener is still there for the client that does have it.
        good = BrowserLikeClient(listener.port, listener.token)
        assert good.upgraded
        good.send_json({"rid": 1, "method": "shutdown", "params": {}})
        assert good.read_json()["result"] == {"bye": True}
        good.close()
        thread.join(timeout=30)
    finally:
        listener.close()


def test_a_handshake_from_another_origin_is_refused():
    """Browsers make this connection and then leave the judgement to us.

    WebSocket has no preflight, so a page on any site can open one to a
    loopback port. The browser does send ``Origin`` and does not let a page
    forge it, which is what makes refusing it here effective.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        client = BrowserLikeClient(
            listener.port, listener.token, origin="https://evil.example.com"
        )
        assert not client.upgraded
        assert "403" in client.status
        assert "evil.example.com" in client.body()
        client.close()
        listener.close()
        thread.join(timeout=30)
    finally:
        listener.close()


def test_the_page_this_port_does_not_serve_says_so():
    """A browser pointed here gets a sentence, not a stream of error frames."""
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        sock = socket.create_connection(("127.0.0.1", listener.port), timeout=20)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        reply = sock.recv(4096).decode("utf-8", "replace")
        assert reply.startswith("HTTP/1.1 404")
        assert "WebSocket" in reply
        sock.close()
        listener.close()
        thread.join(timeout=30)
    finally:
        listener.close()


# -- the framing ------------------------------------------------------------


def _connected_pair():
    """A ``WebSocketConnection`` and the raw socket on the other side of it."""
    server_sock, client_sock = socket.socketpair()
    conn = WebSocketConnection(server_sock.makefile("rb"), server_sock.makefile("wb"))
    return conn, client_sock


def _masked(payload: bytes, opcode: int = 0x1, fin: bool = True) -> bytes:
    mask = os.urandom(4)
    header = bytearray([(0x80 if fin else 0x00) | opcode, 0x80 | len(payload)])
    header += mask
    return bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def test_a_message_split_across_frames_is_reassembled():
    """Browsers may fragment a large message, so one frame is not one message."""
    conn, client = _connected_pair()
    client.sendall(_masked(b'{"a": 1', opcode=0x1, fin=False))
    client.sendall(_masked(b', "b": 2}', opcode=0x0, fin=True))
    assert json.loads(conn.receive_text()) == {"a": 1, "b": 2}
    client.close()


def test_a_ping_between_fragments_is_answered_without_disturbing_the_message():
    """A browser's keepalive must not become part of what it was sending."""
    conn, client = _connected_pair()
    client.sendall(_masked(b"half ", opcode=0x1, fin=False))
    client.sendall(_masked(b"beat", opcode=0x9))          # ping, mid-message
    client.sendall(_masked(b"a message", opcode=0x0, fin=True))

    assert conn.receive_text() == "half a message"
    reply = client.recv(64)
    assert reply[0] & 0x0F == 0xA, "the ping was not answered with a pong"
    assert reply[2:] == b"beat", "the pong did not echo the ping's payload"
    client.close()


def test_an_unmasked_client_frame_is_refused():
    """Masking is required of clients (§5.1), and a server that accepted an
    unmasked frame would be reading something that is not a client."""
    conn, client = _connected_pair()
    client.sendall(bytes([0x81, len(b"hello")]) + b"hello")
    with pytest.raises(WebSocketError) as caught:
        conn.receive_text()
    assert "masked" in str(caught.value)
    client.close()


def test_a_frame_larger_than_this_end_will_read_is_refused():
    """The length is the peer's claim, and memory is this process's to spend."""
    conn, client = _connected_pair()
    header = bytearray([0x81, 0x80 | 127])
    header += struct.pack("!Q", MAX_MESSAGE_BYTES + 1)
    header += b"\x00\x00\x00\x00"
    client.sendall(bytes(header))
    with pytest.raises(WebSocketError) as caught:
        conn.receive_text()
    assert "larger" in str(caught.value)
    client.close()


def test_a_close_frame_ends_the_conversation():
    conn, client = _connected_pair()
    client.sendall(_masked(struct.pack("!H", 1000), opcode=0x8))
    assert conn.receive_text() is None
    client.close()


def test_a_peer_that_vanishes_reads_as_the_end():
    conn, client = _connected_pair()
    client.close()
    assert conn.receive_text() is None


def test_a_malformed_frame_ends_the_conversation_and_says_why():
    """A bad frame is the end, where a bad JSON line is not.

    A line is delimited from outside, so a reader can skip one and continue. A
    frame is delimited by a length inside the part that was not understood, so
    there is nothing to skip to — reporting it as the end is what stops a
    caller answering the error and reading forever.
    """
    server_sock, client_sock = socket.socketpair()
    transport = ServerSideWebSocketTransport(server_sock)
    client_sock.sendall(bytes([0x81, len(b"unmasked")]) + b"unmasked")

    assert transport.receive() is None
    assert "could not read" in transport.disconnect_reason()
    assert "masked" in transport.disconnect_reason()
    client_sock.close()
    transport.close()


def test_the_request_line_and_headers_are_bounded():
    """Nothing here has proved who it is yet, so nothing here is unbounded."""
    server_sock, client_sock = socket.socketpair()
    reader = server_sock.makefile("rb")
    client_sock.sendall(b"GET / HTTP/1.1\r\n" + b"X-Pad: v\r\n" * 200 + b"\r\n")
    with pytest.raises(WebSocketError) as caught:
        read_http_request(reader)
    assert "too many" in str(caught.value)
    client_sock.close()
