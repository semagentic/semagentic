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

import json
import socket
import sys
import threading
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
    """A stream holds the link for the whole of its iteration.

    Without that, a second thread's request would be written into the middle of
    the first's stream and each would read the other's frames.
    """
    link = gateway.link()
    seen: list = []

    def read_describe():
        seen.append(link.describe(rid=9))

    stream = _stream(link)
    assert next(stream) == "data: one\n"
    other = threading.Thread(target=read_describe)
    other.start()
    other.join(timeout=0.3)
    # Still blocked: the stream has not finished, so the link is not free.
    assert seen == []
    list(stream)
    other.join(timeout=5)
    assert seen == [[{"name": "WebSearch"}]]
