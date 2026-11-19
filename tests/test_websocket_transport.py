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
import select
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# How long to wait before calling silence silence. Everything this suite
# expects a reply from answers with a local write and nothing to wait on, so a
# reply that has not arrived in this long is not coming — and the tests that
# assert nothing arrives would otherwise pay a full timeout each, which is
# where this file's running time went.
SILENCE_WAIT = 0.4

from semagentic.logger import set_sink  # noqa: E402
from semagentic.runtime.errors import EXIT_OK, EigenError, WebSocketError, error_code  # noqa: E402
from semagentic.root import Root  # noqa: E402
from semagentic.web import dashboard  # noqa: E402
from semagentic.supervisor.transport import (  # noqa: E402
    PENDING_SESSIONS,
    ServerSideWebSocketTransport,
    SupervisorListener,
    parse_origin,
)
from semagentic.supervisor.httprequest import read_http_request  # noqa: E402
from semagentic.websocket import (  # noqa: E402
    MAX_MESSAGE_BYTES,
    WebSocketConnection,
    accept_key,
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
        served["code"] = Root(backend, transport=transport, gateway=gateway).serve()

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

        client.send_json({"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}})
        started = client.read_json()
        assert started["ok"] is True
        assert started["result"]["workspace"].endswith("solo")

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
        client.send_json({"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}})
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
        stream.write('{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n')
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


def test_a_handshake_from_a_forwarded_loopback_port_is_upgraded():
    """A VS Code port forward may use a different local port than the server."""
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        client = BrowserLikeClient(
            listener.port,
            listener.token,
            origin="http://localhost:8081",
        )
        assert client.upgraded
        client.send_json({"rid": 1, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
        thread.join(timeout=30)
    finally:
        listener.close()


def test_a_handshake_from_an_allowed_origin_is_upgraded():
    """A page served by a front end that forwards here, named with --allow-origin."""
    listener, thread, _backend, _gateway, _served = _serving_listener(
        allowed_origins=["https://app.example.com:443"]
    )
    try:
        client = BrowserLikeClient(listener.port, listener.token, origin="https://app.example.com")
        assert client.upgraded, client.status
        client.send_json({"rid": 1, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
        thread.join(timeout=30)
    finally:
        listener.close()


def test_an_allowed_origin_admits_no_other_origin_and_still_needs_the_token():
    listener, thread, _backend, _gateway, _served = _serving_listener(
        allowed_origins=["https://app.example.com"]
    )
    try:
        for origin in ("http://app.example.com", "https://app.example.com:8443", "https://evil.example.com"):
            client = BrowserLikeClient(listener.port, listener.token, origin=origin)
            assert not client.upgraded, origin
            assert "403" in client.status
            client.close()
        stale = BrowserLikeClient(listener.port, "not-the-token", origin="https://app.example.com")
        assert not stale.upgraded
        stale.close()
        listener.close()
        thread.join(timeout=30)
    finally:
        listener.close()


def test_an_origin_is_a_scheme_a_host_and_a_port():
    assert parse_origin("https://App.Example.com") == ("https", "app.example.com", 443)
    assert parse_origin("http://app.example.com:8080/") == ("http", "app.example.com", 8080)
    for value in ("app.example.com", "ftp://app.example.com", "https://app.example.com/editor",
                  "https://user@app.example.com", "https://app.example.com?x=1", "https://app.example.com:99999"):
        with pytest.raises(EigenError) as raised:
            parse_origin(value)
        assert error_code(raised.value) == "supervisor.transport.not_an_origin", value
    with pytest.raises(EigenError):
        SupervisorListener("127.0.0.1:0", allowed_origins=["app.example.com"])


def _http_get(port: int, target: str, method: str = "GET") -> str:
    """One plain HTTP request on the client port, and the whole reply."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    try:
        sock.sendall(f"{method} {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii"))
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks).decode("utf-8", "replace")
    finally:
        sock.close()


def test_the_dashboard_is_served_on_the_client_port():
    """The page has to come from here, or the origin it connects with is wrong.

    The listener refuses a handshake from any origin but its own, so a page
    served from anywhere else could not open the socket it exists to open.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        reply = _http_get(listener.port, "/?token=" + listener.token)
        assert reply.startswith("HTTP/1.1 200")
        assert "text/html" in reply
        assert "/app.js" in reply

        script = _http_get(listener.port, "/app.js")
        assert script.startswith("HTTP/1.1 200")
        assert "javascript" in script

        renderer = _http_get(listener.port, "/markdown.js")
        assert renderer.startswith("HTTP/1.1 200")

        editor = _http_get(listener.port, "/workflow.js")
        assert editor.startswith("HTTP/1.1 200")

        code_editor = _http_get(listener.port, "/code-editor.js")
        assert code_editor.startswith("HTTP/1.1 200")
        assert "text/javascript" in code_editor
        assert "Generated by npm run build" in code_editor

        # Nothing here may be cached. These files are read on each request so
        # that an edit shows on a reload, and a browser reusing a response
        # without asking is what undoes that — the page then runs code from
        # before the edit, which is a bug nobody can see from either end.
        for asset in (reply, script, renderer, editor, code_editor):
            assert "Cache-Control: no-store" in asset, asset.splitlines()[0]

        # Named from the page's head and served before the stylesheet, because
        # it decides which theme the stylesheet draws in.
        assert "/theme.js" in reply
        theme = _http_get(listener.port, "/theme.js")
        assert theme.startswith("HTTP/1.1 200")

        # The page draws its own icons and loads its own faces. Both are here
        # rather than on somebody's CDN, so a client with no route to the
        # internet still renders the design it was written in.
        sprite = _http_get(listener.port, "/icons.js")
        assert sprite.startswith("HTTP/1.1 200")
        for face in ("/inter.woff2", "/jetbrains-mono.woff2"):
            font = _http_get(listener.port, face)
            assert font.startswith("HTTP/1.1 200"), face
            assert "font/woff2" in font, face
        # And nothing in the editor reaches off this host for one. Loopback is
        # not an exception to that rule: `http://localhost:…` is in there as the
        # address the page *offers* for a model served on this machine, which
        # the runtime dials and this page never fetches.
        offsite = editor.replace("http://localhost", "").replace("http://127.0.0.1", "")
        assert "http://" not in offsite and "https://" not in offsite
    finally:
        listener.close()
        thread.join(timeout=30)


def test_the_page_is_served_while_a_session_is_running():
    """A reload must not wait for the chat it is reloading.

    Answering the door and serving a session are different jobs: a session
    lasts as long as somebody is talking, and the page's files are four small
    requests. Serving both from one loop meant a stylesheet queued behind an
    hour-long chat, so a browser refreshing mid-session sat with its tab
    spinning while its own socket went on working.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        # A client takes the session and holds it, as a chatting tab does.
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}})
        assert client.read_json()["ok"] is True

        for target in ("/", "/app.css", "/app.js", "/workflow.js", "/theme.js", "/icons.js", "/markdown.js"):
            began = time.time()
            reply = _http_get(listener.port, target)
            assert reply.startswith("HTTP/1.1 200"), target
            assert time.time() - began < 5, f"{target} waited on the session"

        client.send_json({"rid": 2, "method": "shutdown", "params": {}})
        assert client.read_json()["ok"] is True
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_a_refusal_does_not_wait_for_a_session_either():
    """A tab with a stale token hears so at once.

    Queueing it would trade one hang for another: it is never going to be
    given a session, so making it wait for one says nothing true.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}})
        assert client.read_json()["ok"] is True

        began = time.time()
        stale = BrowserLikeClient(listener.port, "not-the-token")
        assert stale.status.startswith("HTTP/1.1 403")
        assert time.time() - began < 5, "a refusal queued behind the session"
        stale.close()

        client.send_json({"rid": 2, "method": "shutdown", "params": {}})
        assert client.read_json()["ok"] is True
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_a_second_client_waits_unanswered_and_is_served_when_its_turn_comes():
    """The queue replaces the backlog, and says the same thing to a browser.

    The handshake is what tells a page it is connected, so it is withheld
    until the session actually begins. A tab whose turn has not come reports
    "connecting" — not "connected", followed by silence.
    """
    listener = SupervisorListener("127.0.0.1:0")
    backend, gateway = FakeBackend(), FakeGateway()
    served: list = []

    def serve_two() -> None:
        for _ in range(2):
            transport = listener.accept()
            if transport is None:
                return
            served.append(Root(backend, transport=transport, gateway=gateway).serve())

    thread = threading.Thread(target=serve_two, name="supervisor", daemon=True)
    thread.start()
    try:
        first = BrowserLikeClient(listener.port, listener.token)
        first.send_json({"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}})
        assert first.read_json()["ok"] is True

        # The second one's handshake is read but deliberately not answered.
        second = socket.create_connection(("127.0.0.1", listener.port), timeout=30)
        second.sendall(
            (
                f"GET /?token={listener.token} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{listener.port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Origin: http://127.0.0.1:{listener.port}\r\n\r\n"
            ).encode("ascii")
        )
        # Nothing should come back. Waited on briefly rather than for seconds:
        # answering is a local write with nothing to wait on, so a doorman that
        # was going to answer would have done it before this returns.
        assert not select.select([second], [], [], SILENCE_WAIT)[0], "it was answered"

        # The first leaves, and the one that waited is taken up.
        first.send_json({"rid": 2, "method": "shutdown", "params": {}})
        assert first.read_json()["ok"] is True
        first.close()

        second.settimeout(30)
        assert second.recv(64).decode("latin-1").startswith("HTTP/1.1 101")
        second.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_more_clients_than_the_server_holds_are_told_no():
    """A page reloading in a loop must not pile up sockets without limit."""
    listener = SupervisorListener("127.0.0.1:0")
    try:
        # Nobody is calling accept, so every one of these waits its turn.
        extras = []
        for _ in range(PENDING_SESSIONS + 4):
            sock = socket.create_connection(("127.0.0.1", listener.port), timeout=10)
            sock.sendall(
                (
                    f"GET /?token={listener.token} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{listener.port}\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                    "Sec-WebSocket-Version: 13\r\n"
                    f"Origin: http://127.0.0.1:{listener.port}\r\n\r\n"
                ).encode("ascii")
            )
            extras.append(sock)

        # The refused ones answer at once and the queued ones never do, so this
        # waits once for whoever is going to speak rather than once per socket.
        refused = 0
        deadline = time.time() + SILENCE_WAIT
        pending = list(extras)
        while pending and time.time() < deadline:
            ready, _, _ = select.select(pending, [], [], deadline - time.time())
            for sock in ready:
                pending.remove(sock)
                try:
                    if "503" in sock.recv(256).decode("latin-1"):
                        refused += 1
                except OSError:
                    pass
        for sock in extras:
            sock.close()

        assert refused, "past the bound, a client should be told rather than held"
        assert pending, "every client was answered, so nothing was actually queued"
    finally:
        listener.close()


def _http_get_bytes(port: int, target: str) -> tuple:
    """One request, returning the head as text and the body as bytes."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    try:
        sock.sendall(f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii"))
        buf = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
        head, _, body = buf.partition(b"\r\n\r\n")
        return head.decode("latin-1"), body
    finally:
        sock.close()


def test_the_icon_is_served_as_the_bytes_it_is():
    """Not every file the page needs is text, and one of them must not be read as text.

    An icon read with a text decoder does not come out worse, it raises — and
    the raise is on the thread that answers every request, which would take
    the whole listener down with it. So the asset path carries bytes, and this
    holds the icon to arriving byte for byte.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        on_disk = (Path(__file__).resolve().parent.parent
                   / "semagentic" / "web" / "favicon-v3_1.ico").read_bytes()

        for target in ("/favicon-v3_1.ico", "/favicon.ico"):
            head, body = _http_get_bytes(listener.port, target)
            assert head.startswith("HTTP/1.1 200"), target
            assert "image/x-icon" in head, target
            assert body == on_disk, f"{target} did not arrive intact"

        # The page names it, so the route and the markup cannot drift apart.
        assert 'href="/favicon-v3_1.ico"' in _http_get(listener.port, "/")
    finally:
        listener.close()
        thread.join(timeout=30)


def test_an_unreadable_asset_does_not_take_the_listener_with_it(monkeypatch):
    """One bad file is a 404, not the end of the server.

    Reading a file can fail in ways that are the platform's to enumerate, and
    this runs on the one thread that answers every request — so anything that
    goes wrong reading one is reported as "no such asset" and the door stays
    open. The failure modelled here is the one that actually happened: a
    binary file read as text, which raises something that is not an ``OSError``
    and so slipped through a narrower guard and killed the thread.
    """
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        # A file that is not there, which is what reading one usually fails as.
        def missing(self):
            raise FileNotFoundError(self)

        monkeypatch.setattr(Path, "read_bytes", missing)
        assert dashboard.asset_for("/app.css") is None
        assert _http_get(listener.port, "/app.css").startswith("HTTP/1.1 404")
        monkeypatch.undo()

        # And anything else at all, which is the one that killed the thread:
        # the request is dropped, and the door stays open for the next.
        def explode(self):
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "as reading bytes as text did")

        monkeypatch.setattr(Path, "read_bytes", explode)
        _http_get(listener.port, "/app.css")
        monkeypatch.undo()

        assert _http_get(listener.port, "/app.css").startswith("HTTP/1.1 200"), (
            "one unreadable file closed the door for everybody"
        )
    finally:
        listener.close()
        thread.join(timeout=30)


def test_a_path_the_dashboard_does_not_have_says_so():
    """A browser asking for something else gets a sentence, not error frames."""
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        reply = _http_get(listener.port, "/nothing-here")
        assert reply.startswith("HTTP/1.1 404")
        assert "WebSocket" in reply
    finally:
        listener.close()
        thread.join(timeout=30)


def test_the_dashboard_serves_a_table_of_routes_rather_than_a_directory():
    """There is no path arithmetic here for a traversal to take part in."""
    listener, thread, _backend, _gateway, _served = _serving_listener()
    try:
        for target in (
            "/../transport.py",
            "/%2e%2e/transport.py",
            "/web/../../config.py",
            "/app.js/../../../etc/passwd",
        ):
            reply = _http_get(listener.port, target)
            assert reply.startswith("HTTP/1.1 404"), target
        # Nor is a method that is not a read. Spelt with a leading ``G``
        # because that first byte is what routes a connection to the HTTP side
        # at all — a ``POST`` is taken as the line protocol and never arrives
        # here.
        assert _http_get(listener.port, "/", method="GETX").startswith("HTTP/1.1 405")
    finally:
        listener.close()
        thread.join(timeout=30)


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


def test_a_ping_is_sent_and_the_pong_counts_as_hearing_from_the_peer():
    """A client that pings learns the peer is there from the pong alone."""
    conn, client = _connected_pair()
    conn.send_ping()
    assert client.recv(64)[0] & 0x0F == 0x9, "no ping was sent"

    before = conn.last_frame_at
    time.sleep(0.01)
    client.sendall(_masked(b"", opcode=0xA))              # pong
    client.sendall(_masked(b"after"))

    assert conn.receive_text() == "after"
    assert conn.last_frame_at > before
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
