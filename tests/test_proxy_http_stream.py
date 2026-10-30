"""The streamed egress path, and the desync it must not cause.

``proxy_http`` answers with one frame holding the whole body.
``proxy_http_stream`` answers with a frame per line and then one that ends the
stream, so a provider sees a token while the model is still producing the next.

The connection carries one exchange at a time and a reply is whatever comes next
on it, which is what makes the second shape delicate: a consumer that stops
reading part-way leaves frames in the socket, and the next call on that link
would read them as its own answer. That is the property most of this file is
about.
"""

from __future__ import annotations

import http.client
import io
import json
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.runtime.errors import RequesterError  # noqa: E402
from semagentic.runtime.socket_gateway_link import SocketGatewayLink  # noqa: E402

SESSION = "sid"
TOKEN = "tok"


class FakeGatewaySocket:
    """A gateway that answers frames from a script, on a real socket."""

    def __init__(self, respond):
        self._respond = respond
        self.seen: list = []
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self.host, self.port = self._sock.getsockname()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        with conn, conn.makefile("r") as reader, conn.makefile("w") as writer:
            for line in reader:
                req = json.loads(line)
                self.seen.append(req)
                for frame in self._respond(req):
                    writer.write(json.dumps(frame) + "\n")
                    writer.flush()

    def link(self) -> SocketGatewayLink:
        return SocketGatewayLink(self.host, self.port, SESSION, TOKEN, timeout=5.0)

    def close(self):
        self._sock.close()


def _chunks(rid, lines, ok=True, error=None):
    for line in lines:
        yield {"rid": rid, "chunk": line}
    end = {"rid": rid, "ok": ok, "done": True}
    if error is not None:
        end["error"] = error
    yield end


@pytest.fixture
def gateway():
    def respond(req):
        rid = req.get("rid")
        if req.get("method") == "proxy_http_stream":
            return _chunks(rid, ["data: one\n", "data: two\n", "data: three\n"])
        return [{"rid": rid, "ok": True, "tools": [{"name": "WebSearch"}]}]

    gw = FakeGatewaySocket(respond)
    yield gw
    gw.close()


def _stream(link, rid=1):
    return link.http_stream(method="POST", url="https://api.example.com/v1", headers={}, rid=rid)


def test_chunks_arrive_one_at_a_time_rather_than_as_one_body(gateway):
    """The whole point: the caller sees a line before the last one is written."""
    link = gateway.link()
    assert list(_stream(link)) == ["data: one\n", "data: two\n", "data: three\n"]


def test_an_abandoned_stream_does_not_hand_its_leftovers_to_the_next_call(gateway):
    """The desync this design has to avoid, stated as a test.

    Stopping after one chunk leaves two more and a terminator in the socket. If
    they were left there, the ``describe`` below would read ``data: two`` as its
    own reply — a failure that surfaces in a caller that did nothing wrong.
    """
    link = gateway.link()
    stream = _stream(link)
    assert next(stream) == "data: one\n"
    stream.close()  # the agent loop stopping mid-turn

    assert link.describe(rid=2) == [{"name": "WebSearch"}]


def test_an_abandoned_stream_is_drained_when_it_is_collected(gateway):
    """Dropping the reference has to be as safe as closing it explicitly."""
    link = gateway.link()
    stream = _stream(link)
    assert next(stream) == "data: one\n"
    del stream

    assert link.describe(rid=3) == [{"name": "WebSearch"}]


def test_a_stream_that_fails_before_its_first_chunk_raises():
    gw = FakeGatewaySocket(
        lambda req: [{"rid": req.get("rid"), "ok": False, "error": "egress proxy blocked it"}]
    )
    try:
        with pytest.raises(RequesterError, match="egress proxy blocked it"):
            list(_stream(gw.link()))
    finally:
        gw.close()


def test_a_failed_request_does_not_poison_the_next_stream():
    def respond(req):
        rid = req.get("rid")
        if req.get("method") == "proxy_http":
            return [{"rid": rid, "ok": False, "error": "egress proxy blocked it"}]
        return _chunks(rid, ["data: recovered\n"])

    gw = FakeGatewaySocket(respond)
    try:
        link = gw.link()
        with pytest.raises(RequesterError, match="egress proxy blocked it"):
            link.http_request(method="GET", url="https://blocked.example", headers={}, rid=1)

        assert list(_stream(link, rid=2)) == ["data: recovered\n"]
    finally:
        gw.close()


def test_a_stream_that_fails_after_chunks_reports_it_on_the_terminating_frame():
    """The stream is closed by exactly one frame, whichever way it ended."""
    gw = FakeGatewaySocket(
        lambda req: _chunks(req.get("rid"), ["data: one\n"], ok=False, error="upstream hung up")
    )
    try:
        link = gw.link()
        stream = _stream(link)
        assert next(stream) == "data: one\n"
        with pytest.raises(RequesterError, match="upstream hung up"):
            next(stream)
    finally:
        gw.close()


def test_the_stream_is_asked_for_by_its_own_method(gateway):
    """Not ``proxy_http``: the buffered path stays exactly as it was."""
    list(_stream(gateway.link()))
    assert gateway.seen[0]["method"] == "proxy_http_stream"
    assert gateway.seen[0]["session_id"] == SESSION
    assert gateway.seen[0]["token"] == TOKEN


def test_two_callers_do_not_interleave_on_one_link(gateway):
    """A call made while a stream holds the link does not read the stream's frames.

    A stream holds its connection for the whole of its iteration, so a second
    thread's request written into it would have each reading the other's
    frames. The second call opens a connection of its own instead, and is
    answered while the stream is still open.
    """
    link = gateway.link()
    seen: list = []

    def read_describe():
        seen.append(link.describe(rid=9))

    stream = _stream(link)
    assert next(stream) == "data: one\n"
    other = threading.Thread(target=read_describe)
    other.start()
    other.join(timeout=5)
    assert seen == [[{"name": "WebSearch"}]]
    assert list(stream) == ["data: two\n", "data: three\n"]


# -- a provider that goes silent ----------------------------------------------

def test_the_gateway_is_asked_to_wait_as_long_as_the_runtime_does(gateway):
    """A stall is given up on at both ends together, not left open at the gateway."""
    link = gateway.link()
    list(link.http_stream(method="POST", url="https://api.example.com/v1", headers={},
                          timeout=600.0, chunk_timeout=7.0, rid=1))
    list(link.http_stream(method="POST", url="https://api.example.com/v1", headers={},
                          timeout=600.0, rid=2))

    assert gateway.seen[0]["payload"]["timeout"] == 7.0
    assert gateway.seen[1]["payload"]["timeout"] == 600.0


def test_the_gateways_timeout_reaches_the_runtime_before_its_own():
    """The gateway answers first, so the stream ends cleanly and the link lives on."""
    def respond(req):
        rid = req.get("rid")
        if req.get("method") == "proxy_http_stream":
            time.sleep(req["payload"]["timeout"])
            return [{"rid": rid, "ok": False, "error": "no response from https://api.example.com/v1 in 0.2 s"}]
        return [{"rid": rid, "ok": True, "tools": [{"name": "WebSearch"}]}]

    gw = FakeGatewaySocket(respond)
    try:
        link = gw.link()
        with pytest.raises(RequesterError, match="no response from"):
            list(link.http_stream(method="POST", url="https://api.example.com/v1", headers={},
                                  chunk_timeout=0.2, rid=1))
        assert link.describe(rid=2) == [{"name": "WebSearch"}]
    finally:
        gw.close()


class _SilentUpstream:
    """An upstream response that yields ``lines`` and then goes quiet."""

    def __init__(self, lines):
        self.headers = {}
        self._lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        yield from self._lines
        raise TimeoutError("timed out")

    def read(self):
        raise TimeoutError("timed out")


def _silent_gateway(monkeypatch, lines=()):
    from semagentic.gateway import worker

    monkeypatch.setattr(worker, "_open_upstream", lambda payload: (object(), 0.5, "https://api.example.com/v1"))
    monkeypatch.setattr(worker, "egress_urlopen", lambda req, timeout: _SilentUpstream(lines))
    return worker


def test_an_upstream_silent_from_the_start_is_an_ordinary_error(monkeypatch):
    from semagentic.runtime.errors import ProviderError

    worker = _silent_gateway(monkeypatch)
    with pytest.raises(ProviderError, match=r"no response from https://api.example.com/v1 in 0.5 s") as e:
        worker._stream_http_request({}, 1, io.StringIO(), lambda: True)
    assert e.value.recoverable


def test_an_upstream_that_goes_silent_mid_stream_ends_it_on_the_terminating_frame(monkeypatch):
    worker = _silent_gateway(monkeypatch, [b"data: one\n"])
    out = io.StringIO()
    worker._stream_http_request({}, 1, out, lambda: True)

    frames = [json.loads(line) for line in out.getvalue().splitlines()]
    assert frames == [
        {"rid": 1, "chunk": "data: one\n"},
        {"rid": 1, "ok": False, "done": True, "error": "no response from https://api.example.com/v1 in 0.5 s",
         "code": "gateway.worker.stream_failed"},
    ]


class _OpenUpstream:
    """An upstream response with more to send, which records being closed."""

    def __init__(self, lines):
        self.headers = {}
        self.read_lines = 0
        self.closed = False
        self._lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def __iter__(self):
        for line in self._lines:
            self.read_lines += 1
            yield line


def test_a_stream_whose_session_ends_stops_reading_upstream(monkeypatch):
    """A node torn down mid-stream must not leave its model request running.

    The session is ended when the node is torn down. A sandbox whose container
    is removed may never reset its connection, so the writes below would keep
    succeeding; it is the session, not the socket, that says nobody is reading.
    """
    from semagentic.gateway import worker

    upstream = _OpenUpstream([b"data: one\n", b"data: two\n", b"data: three\n"])
    monkeypatch.setattr(worker, "_open_upstream", lambda payload: (object(), 0.5, "https://api.example.com/v1"))
    monkeypatch.setattr(worker, "egress_urlopen", lambda req, timeout: upstream)
    sessions = worker._Sessions()
    sessions.register("s1", "t1")

    out = io.StringIO()
    real_emit = worker._emit

    def emit_then_end(payload, peer, writer=None):
        real_emit(payload, peer, writer)
        if "chunk" in payload:
            sessions.end("s1")

    monkeypatch.setattr(worker, "_emit", emit_then_end)
    worker._stream_http_request({}, 1, out, lambda: sessions.holds("s1"))

    frames = [json.loads(line) for line in out.getvalue().splitlines()]
    assert frames == [
        {"rid": 1, "chunk": "data: one\n"},
        {"rid": 1, "ok": False, "done": True, "error": "the session this stream was for has ended",
         "code": "gateway.worker.stream_failed"},
    ]
    assert upstream.closed
    assert upstream.read_lines == 2


class _DroppingUpstream:
    """A model server that accepted the connection and closed it without a reply."""

    def __enter__(self):
        raise http.client.RemoteDisconnected("Remote end closed connection without response")

    def __exit__(self, *exc):
        return False


def _dropping_gateway(monkeypatch):
    from semagentic.gateway import worker

    monkeypatch.setattr(worker, "_open_upstream", lambda payload: (object(), 0.5, "http://localhost:8000/v1"))
    monkeypatch.setattr(worker, "egress_urlopen", lambda req, timeout: _DroppingUpstream())
    return worker


def test_a_connection_the_model_server_drops_is_an_ordinary_error(monkeypatch):
    from semagentic.runtime.errors import ProviderError

    worker = _dropping_gateway(monkeypatch)
    with pytest.raises(ProviderError, match="the connection to http://localhost:8000/v1 failed") as e:
        worker._stream_http_request({}, 1, io.StringIO(), lambda: True)
    assert e.value.recoverable


def test_a_connection_dropped_on_the_buffered_path_is_an_ordinary_error(monkeypatch):
    from semagentic.runtime.errors import ProviderError

    worker = _dropping_gateway(monkeypatch)
    with pytest.raises(ProviderError, match="RemoteDisconnected") as e:
        worker._handle_http_request({})
    assert e.value.recoverable


def test_a_silent_upstream_on_the_buffered_path_is_an_ordinary_error(monkeypatch):
    from semagentic.runtime.errors import ProviderError

    worker = _silent_gateway(monkeypatch)
    with pytest.raises(ProviderError, match="no response from"):
        worker._handle_http_request({})


def test_calls_made_at_once_each_get_a_connection():
    """A call that finds the link busy opens its own connection instead of waiting.

    The server answers each request after a delay and serves each connection
    on its own thread, as the gateway does. Three calls made at once finish in
    about one delay, and each gets its own answer.
    """
    server = socket.create_server(("127.0.0.1", 0))
    accepted = []

    def serve(conn):
        stream = conn.makefile("rw", encoding="utf-8")
        for line in stream:
            request = json.loads(line)
            time.sleep(0.3)
            stream.write(json.dumps({"rid": request["rid"], "ok": True, "content": request["input"]["n"]}) + "\n")
            stream.flush()

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            accepted.append(conn)
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    link = SocketGatewayLink("127.0.0.1", server.getsockname()[1], "session", "token")
    answers = {}

    def call(n):
        answers[n] = link.invoke(1, "Search", {"n": str(n)}).to_text()

    try:
        started = time.monotonic()
        threads = [threading.Thread(target=call, args=(n,)) for n in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        elapsed = time.monotonic() - started
    finally:
        link.close()
        server.close()

    assert answers == {0: "0", 1: "1", 2: "2"}
    assert len(accepted) == 3
    assert elapsed < 0.8
