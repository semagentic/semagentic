"""The relay's WebSocket client, against the server role of the same codec.

Nothing here reaches a network. The provider is a loopback listener that speaks
the server's half of the wire, and the egress proxy is one that tunnels to it.
"""

from __future__ import annotations

import base64
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.channel_ws import ChannelWebSocket  # noqa: E402
from semagentic.runtime.errors import ProviderError, WebSocketError  # noqa: E402
from semagentic.supervisor.httprequest import handshake_response, read_http_request  # noqa: E402
from semagentic.websocket import WebSocketConnection  # noqa: E402


class Provider:
    """A loopback WebSocket server that hands each connection to ``serve``."""

    def __init__(self, serve, *, upgrade=None):
        self.requests = []
        self._serve = serve
        self._upgrade = upgrade or (lambda request: handshake_response(request.header("sec-websocket-key")))
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/gateway?v=10"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with self._listener:
            connection, _ = self._listener.accept()
        with connection:
            reader, writer = connection.makefile("rb"), connection.makefile("wb")
            request = read_http_request(reader)
            self.requests.append(request)
            writer.write(self._upgrade(request))
            writer.flush()
            self._serve(WebSocketConnection(reader, writer))


def _echo(conn: WebSocketConnection) -> None:
    while True:
        text = conn.receive_text()
        if text is None:
            return
        conn.send_text("echo:" + text)


def test_text_goes_both_ways_and_the_request_carries_its_path_and_headers():
    provider = Provider(_echo)

    sock = ChannelWebSocket().connect(provider.url, headers={"User-Agent": "test-agent"}, timeout=5.0)
    try:
        sock.send_text("héllo")
        assert sock.receive_text() == "echo:héllo"
        # Longer than one length byte can say, and longer than two.
        for size in (200, 70000):
            sock.send_text("x" * size)
            assert sock.receive_text() == "echo:" + "x" * size
    finally:
        sock.close()

    request = provider.requests[0]
    assert request.target == "/gateway?v=10"
    assert request.header("host") == f"127.0.0.1:{provider.port}"
    assert request.header("user-agent") == "test-agent"
    assert request.header("sec-websocket-version") == "13"


def test_the_providers_close_code_is_kept():
    def close_with_a_code(conn: WebSocketConnection) -> None:
        conn.send_close(4004, "Authentication failed.")

    sock = ChannelWebSocket().connect(Provider(close_with_a_code).url, timeout=5.0)

    assert sock.receive_text() is None
    assert sock.close_code == 4004
    sock.close()


def test_a_ping_is_answered_while_waiting_for_a_message():
    ponged = threading.Event()

    def ping_then_speak(conn: WebSocketConnection) -> None:
        conn._write(b"\x89\x02hi")  # an unmasked ping, as a server sends one
        fin, opcode, payload = conn._read_frame()
        if (fin, opcode, payload) == (True, 0xA, b"hi"):
            ponged.set()
        conn.send_text("after")

    sock = ChannelWebSocket().connect(Provider(ping_then_speak).url, timeout=5.0)
    try:
        assert sock.receive_text() == "after"
        assert ponged.is_set()
    finally:
        sock.close()


def test_closing_from_another_thread_releases_a_blocked_reader():
    held = threading.Event()
    sock = ChannelWebSocket().connect(Provider(lambda conn: held.wait(5.0)).url, timeout=5.0)
    received = []
    reader = threading.Thread(target=lambda: received.append(sock.receive_text()), daemon=True)
    reader.start()

    sock.close(4000)
    reader.join(5.0)
    held.set()

    assert received == [None]
    sock.close()  # a second close does nothing


def test_a_masked_frame_from_the_provider_is_refused():
    def send_masked(conn: WebSocketConnection) -> None:
        conn._write(b"\x81\x82" + b"\x00\x00\x00\x00" + b"hi")

    sock = ChannelWebSocket().connect(Provider(send_masked).url, timeout=5.0)
    try:
        with pytest.raises(ProviderError) as raised:
            sock.receive_text()
        assert raised.value.code == "relay.channel_ws.channel_provider_sent_frame"
    finally:
        sock.close()


def test_the_server_role_still_refuses_an_unmasked_frame():
    near, far = socket.socketpair()
    with near, far:
        conn = WebSocketConnection(near.makefile("rb"), near.makefile("wb"))
        far.sendall(b"\x81\x02hi")
        with pytest.raises(WebSocketError) as raised:
            conn.receive_text()
        assert raised.value.code == "websocket.client_frames_must_masked"


def test_an_upgrade_the_provider_refuses_is_a_provider_error():
    refuse = lambda request: b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"  # noqa: E731

    with pytest.raises(ProviderError, match="403") as raised:
        ChannelWebSocket().connect(Provider(lambda conn: None, upgrade=refuse).url, timeout=5.0)
    assert raised.value.code == "relay.channel_ws.channel_provider_refused_websocket"


def test_an_accept_key_that_does_not_match_is_a_provider_error():
    wrong = lambda request: handshake_response("bm90IHRoZSBrZXkgeW91IHNlbnQ=")  # noqa: E731

    with pytest.raises(ProviderError) as raised:
        ChannelWebSocket().connect(Provider(lambda conn: None, upgrade=wrong).url, timeout=5.0)
    assert raised.value.code == "relay.channel_ws.channel_provider_websocket_handshake"


def test_a_provider_that_cannot_be_reached_is_a_provider_error():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]

    with pytest.raises(ProviderError) as raised:
        ChannelWebSocket().connect(f"ws://127.0.0.1:{port}/", timeout=2.0)
    assert raised.value.code == "relay.channel_ws.cannot_reach_channel_provider"


def test_only_websocket_urls_are_dialled():
    with pytest.raises(ProviderError) as raised:
        ChannelWebSocket().connect("https://discord.com/")
    assert raised.value.code == "relay.channel_ws.channel_websocket_needs_ws"


# -- through the egress proxy -----------------------------------------------


class Proxy:
    """A loopback CONNECT proxy: one tunnel, or one refusal."""

    def __init__(self, *, status: str = "200 Connection established"):
        self.head = b""
        self._status = status
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with self._listener:
            client, _ = self._listener.accept()
        with client:
            while not self.head.endswith(b"\r\n\r\n"):
                self.head += client.recv(1)
            client.sendall(f"HTTP/1.1 {self._status}\r\n\r\n".encode("ascii"))
            if not self._status.startswith("200"):
                return
            host, _, port = self.head.split(b" ")[1].decode("ascii").partition(":")
            with socket.create_connection((host, int(port)), timeout=5.0) as upstream:
                pump = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
                pump.start()
                _pump(client, upstream)
                pump.join(5.0)


def _pump(source: socket.socket, sink: socket.socket) -> None:
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    try:
        sink.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def test_the_socket_is_tunnelled_through_the_proxy_as_the_channels_identity():
    provider = Provider(_echo)
    proxy = Proxy()

    sock = ChannelWebSocket(f"http://relay%2Fdiscord:tok@127.0.0.1:{proxy.port}").connect(provider.url, timeout=5.0)
    try:
        sock.send_text("through")
        assert sock.receive_text() == "echo:through"
    finally:
        sock.close()

    lines = proxy.head.decode("latin-1").split("\r\n")
    assert lines[0] == f"CONNECT 127.0.0.1:{provider.port} HTTP/1.1"
    login = base64.b64encode(b"relay/discord:tok").decode("ascii")
    assert f"Proxy-Authorization: Basic {login}" in lines


def test_a_destination_the_proxy_refuses_is_a_provider_error():
    proxy = Proxy(status="403 Forbidden")

    with pytest.raises(ProviderError, match=r"gateway\.discord\.gg.*403") as raised:
        ChannelWebSocket(f"http://relay%2Fdiscord:tok@127.0.0.1:{proxy.port}").connect(
            "wss://gateway.discord.gg/?v=10&encoding=json", timeout=5.0
        )
    assert raised.value.code == "relay.channel_ws.egress_proxy_refused_connection"


def test_a_client_frame_is_masked_on_the_wire():
    near, far = socket.socketpair()
    with near, far:
        WebSocketConnection(near.makefile("rb"), near.makefile("wb"), client=True).send_text("hi")
        frame = far.recv(64)

    assert frame[0] == 0x81
    assert frame[1] == 0x80 | 2
    key, masked = frame[2:6], frame[6:8]
    assert bytes(byte ^ key[i % 4] for i, byte in enumerate(masked)) == b"hi"
