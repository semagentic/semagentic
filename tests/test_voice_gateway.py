"""The gateway's half of a voice call, against a fake Gemini on a loopback socket."""

from __future__ import annotations

import json
import socket
from dataclasses import replace
import threading
import time

import pytest

from semagentic.gateway import live as live_mod, worker as worker_mod
from semagentic.gateway.worker import ToolChannel, _Sessions
from semagentic.runtime.errors import GatewayClientError
from semagentic.runtime.socket_gateway_link import SocketGatewayLink
from semagentic.supervisor.httprequest import handshake_response, read_http_request
from semagentic.websocket import _OP_BINARY, WebSocketConnection, _encode

KEY = "the-key/with+symbols"


class FakeGemini:
    """Answers one upgrade, then runs ``serve`` on the connection."""

    def __init__(self, serve, status=None):
        self.requests: list = []
        self.closed = threading.Event()
        self._serve = serve
        self._status = status
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            with connection:
                reader, writer = connection.makefile("rb"), connection.makefile("wb")
                request = read_http_request(reader)
                self.requests.append(request)
                if self._status:
                    writer.write(f"HTTP/1.1 {self._status} No\r\nContent-Length: 0\r\n\r\n".encode())
                    writer.flush()
                    continue
                writer.write(handshake_response(request.header("sec-websocket-key")))
                writer.flush()
                self._serve(WebSocketConnection(reader, writer))
                self.closed.set()


class Rig:
    def __init__(self, monkeypatch, gemini, key=KEY):
        endpoint = replace(live_mod._ENDPOINTS["gemini"], scheme="ws", host=f"127.0.0.1:{gemini.port}")
        monkeypatch.setitem(live_mod._ENDPOINTS, "gemini", endpoint)
        monkeypatch.setattr(worker_mod, "get_secret", lambda name: key)
        self.gemini = gemini
        self.sessions = _Sessions()
        self.sessions.register("s1", "t1")
        self.channel = ToolChannel(None, self.sessions)
        self.channel.start()
        self.link = SocketGatewayLink(self.channel.host, self.channel.port, "s1", "t1")


def _echo(conn):
    while True:
        text = conn.receive_text()
        if text is None:
            return
        conn.send_text("echo:" + text)


def test_a_session_granted_one_provider_cannot_open_another(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "other")
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "gemini")
    assert raised.value.code == "gateway.live.not_granted"
    assert rig.gemini.requests == []


def test_a_provider_with_no_endpoint_is_refused(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "nowhere.example")
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "nowhere.example")
    assert raised.value.code == "gateway.live.not_granted"


def test_a_session_not_granted_voice_is_refused(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "gemini")
    assert raised.value.code == "gateway.live.not_granted"
    assert rig.gemini.requests == []


def test_a_wrong_token_is_refused(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "gemini")
    link = SocketGatewayLink(rig.channel.host, rig.channel.port, "s1", "wrong")
    with pytest.raises(GatewayClientError) as raised:
        link.open_live(1, "gemini")
    assert raised.value.code == "gateway.worker.session_token_not_valid"


def test_no_key_is_said_before_anything_is_dialled(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo), key="")
    rig.sessions.grant_voice("s1", "gemini")
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "gemini")
    assert raised.value.code == "gateway.live.no_key"
    assert rig.gemini.requests == []


def test_messages_go_both_ways_and_only_the_upgrade_carries_the_key(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "gemini")
    channel = rig.link.open_live(1, "gemini")
    channel.send('{"setup": {}}')
    assert channel.receive().strip() == 'echo:{"setup": {}}'
    channel.close()

    assert rig.gemini.closed.wait(5)
    target = rig.gemini.requests[0].target
    assert target.endswith("?key=the-key%2Fwith%2Bsymbols")
    assert "BidiGenerateContent" in target


def test_gemini_sending_json_as_binary_frames_is_carried_as_text(monkeypatch):
    def serve(conn):
        conn._write(_encode(_OP_BINARY, b'{"setupComplete":\n{}}'))
        conn.receive_text()

    rig = Rig(monkeypatch, FakeGemini(serve))
    rig.sessions.grant_voice("s1", "gemini")
    channel = rig.link.open_live(1, "gemini")
    # One message is one line, whatever whitespace the JSON had.
    assert channel.receive() == '{"setupComplete": {}}\n'
    channel.close()


def test_ending_the_session_closes_the_socket(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "gemini")
    channel = rig.link.open_live(1, "gemini")
    channel.send("hello")
    channel.receive()

    rig.sessions.end("s1")

    assert rig.gemini.closed.wait(5)
    # The runtime is told it ended, and its read is released.
    assert "liveClosed" in channel.receive()
    assert channel.receive() is None


def test_why_gemini_closed_reaches_the_runtime(monkeypatch):
    def serve(conn):
        conn.receive_text()
        conn.send_close(1008, "API key not valid")

    rig = Rig(monkeypatch, FakeGemini(serve))
    rig.sessions.grant_voice("s1", "gemini")
    channel = rig.link.open_live(1, "gemini")
    channel.send("{}")
    closed = json.loads(channel.receive())["liveClosed"]
    assert closed["status"] == 1008
    assert closed["reason"] == "API key not valid"


def test_a_refusal_from_gemini_does_not_repeat_the_key(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo, status=403))
    rig.sessions.grant_voice("s1", "gemini")
    with pytest.raises(GatewayClientError) as raised:
        rig.link.open_live(1, "gemini")
    assert "key" not in str(raised.value).lower().replace("voice", "")
    assert KEY not in str(raised.value)


def test_the_gateway_goes_on_serving_after_a_call(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "gemini")
    channel = rig.link.open_live(1, "gemini")
    channel.close()
    time.sleep(0.05)
    second = rig.link.open_live(2, "gemini")
    second.send("again")
    assert second.receive().strip() == "echo:again"
    second.close()


def test_the_voice_grant_goes_with_the_session(monkeypatch):
    rig = Rig(monkeypatch, FakeGemini(_echo))
    rig.sessions.grant_voice("s1", "gemini")
    assert rig.sessions.may_use_voice("s1", "gemini")
    rig.sessions.end("s1")
    assert not rig.sessions.may_use_voice("s1", "gemini")
    rig.sessions.register("s1", "t1")
    assert not rig.sessions.may_use_voice("s1", "gemini")
