"""Tests for gateway-side outbound request preparation."""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.gateway.request_preparer import GatewayRequest  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.runtime import gateway_link  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.providers import requester as requester_mod  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    FatalError,
    GatewayClientError,
    GatewayLinkError,
    RequesterError,
)
from semagentic.runtime.socket_gateway_link import SocketGatewayLink  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402


def test_injects_provider_auth_header_for_matching_hosts():
    preparer = GatewayRequest(
        provider_headers={"api.anthropic.com": {"x-api-key": "anthropic-key"}},
    )

    prepared = preparer.prepare("https://api.anthropic.com/v1/messages", headers={"Accept": "text/event-stream"})

    assert prepared.valid is True
    assert prepared.headers["x-api-key"] == "anthropic-key"
    assert prepared.headers["Accept"] == "text/event-stream"


def test_supports_wildcard_entries_for_provider_headers():
    preparer = GatewayRequest(provider_headers={"*.example.com": {"x-api-key": "key"}})

    prepared = preparer.prepare("https://foo.example.com/resource")

    assert prepared.valid is True
    assert prepared.headers["x-api-key"] == "key"


class FakeProcess:
    def __init__(self, reply: str):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(reply)
        self.stderr = io.StringIO()
        self._poll = None

    def poll(self):
        return self._poll

    def terminate(self):
        self._poll = 0

    def wait(self, timeout=None):
        return None

    def kill(self):
        self._poll = 0


def _process_over(proc) -> GatewayProcess:
    """The supervisor's handle, wrapped around a canned child process."""
    process = GatewayProcess()
    process._proc = proc
    process._session_id = "s1"
    return process


class _FakeSocket:
    """A connection whose far end is open and silent, as a live gateway's is between calls."""

    def __init__(self):
        self._near, self._far = socket.socketpair()

    def fileno(self):
        return self._near.fileno()

    def close(self):
        self._near.close()
        self._far.close()


def _link_over(reply: str) -> SocketGatewayLink:
    """A runtime's link, wrapped around a canned connection.

    Set up past ``_connect`` so the frame can be asserted without a listening
    gateway: what these tests are about is what goes on the wire.
    """
    link = SocketGatewayLink("127.0.0.1", 0, "s1", "t1")
    link._sock = _FakeSocket()
    link._reader = io.StringIO(reply)
    link._writer = io.StringIO()
    return link


def test_provider_egress_is_wrapped_for_the_gateway_worker():
    link = _link_over('{"rid": 9, "ok": true, "headers": {}, "body": "{}"}\n')

    link.http_request(
        method="POST",
        url="https://api.openai.com/v1/responses",
        headers={"Accept": "text/event-stream"},
        body={"foo": "bar"},
        timeout=12,
        rid=9,
    )

    written = json.loads(link._writer.getvalue())
    assert written["rid"] == 9
    assert written["method"] == "proxy_http"
    assert written["payload"]["method"] == "POST"
    assert written["payload"]["url"].endswith("/responses")
    # Egress is the runtime spending the user's LLM key, so it is credentialed
    # as a runtime call rather than riding the supervisor's lifecycle channel.
    assert written["token"] == "t1"


def test_no_frame_declares_who_sent_it():
    """The route already answers it, and more reliably.

    A name the sender writes into the frame can be wrong and nothing checks it.
    The pipe has one writer and the socket serves one kind of caller, so the
    receiving end derives the label instead. What a tool frame *does* carry is
    the session token, which is the part that proves something.
    """
    control = [
        ("ping", lambda p: p.ping(), '{"rid": null, "ok": true, "result": "pong"}\n'),
        (
            "register_session",
            lambda p: p.register_session("s1", "t1", rid=0),
            '{"rid": 0, "ok": true}\n',
        ),
        (
            # Noted as live first, because a session this end never issued is
            # not one it will ask the gateway to revoke. Set directly rather
            # than by registering, so this case still puts one frame on the wire
            # and the assertion below is about that frame.
            "end_session",
            lambda p: (p._sessions.add("s1"), p.end_session("s1", rid=0)),
            '{"rid": 0, "ok": true}\n',
        ),
    ]
    tools = [
        ("describe", lambda link: link.describe(rid=0), '{"rid": 0, "ok": true, "tools": []}\n'),
        (
            "invoke",
            lambda link: link.invoke(0, "WebSearch", {}),
            '{"rid": 0, "ok": true, "content": ""}\n',
        ),
        (
            "proxy_http",
            lambda link: link.http_request(method="GET", url="https://x.test", headers={}, rid=0),
            '{"rid": 0, "ok": true, "headers": {}, "body": ""}\n',
        ),
    ]

    for method, drive, reply in control:
        proc = FakeProcess(reply)
        drive(_process_over(proc))
        frame = json.loads(proc.stdin.getvalue())
        assert "src" not in frame, f"{method} declared a sender"
        assert "token" not in frame or method == "register_session"

    for method, drive, reply in tools:
        link = _link_over(reply)
        drive(link)
        frame = json.loads(link._writer.getvalue())
        assert "src" not in frame, f"{method} declared a sender"
        assert frame["token"] == "t1", f"{method} did not present the session token"


def test_the_control_channel_serves_no_tool_at_all(monkeypatch):
    """The other half of the same guarantee.

    Even a frame that reaches the supervisor's own pipe cannot spend a
    credential there, so a bug that let something write that pipe would not
    also hand it the tools.
    """

    class NeverCalled:
        name = "WebSearch"

        def call_multimodal(self, _input):
            raise AssertionError("a tool ran on the control channel")

    registry = ToolRegistry()
    registry.register(NeverCalled())

    fake_in = io.StringIO(
        json.dumps({"rid": 1, "method": "invoke", "tool": "WebSearch", "input": {}})
        + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod, "gateway_default", lambda: registry)
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is False
    assert reply["code"] == "gateway.worker.not_served_control_channel"


def test_the_requester_holds_no_process_and_starts_nothing():
    # The provider half of the runtime must not be able to spawn a gateway:
    # inside the sandbox there is nothing there to spawn, and outside it a
    # private gateway would be a second place the user's keys get loaded.
    assert not hasattr(requester_mod, "subprocess")
    assert not hasattr(requester_mod.HttpRequester(), "_proc")


def test_the_requester_uses_whichever_link_the_process_is_bound_to():
    # One runtime process, one gateway: the tool path and the provider path are
    # the same connection, not two that happen to agree.
    link = _link_over('{"rid": 4, "ok": true, "headers": {}, "body": "{}"}\n')
    gateway_link.bind(link)
    try:
        requester_mod.HttpRequester().request(
            method="GET", url="https://api.openai.com/v1/models", headers={}, rid=4
        )
    finally:
        gateway_link.unbind()

    assert json.loads(link._writer.getvalue())["method"] == "proxy_http"


def test_an_unbound_runtime_cannot_reach_a_gateway_at_all():
    gateway_link.unbind()
    with pytest.raises(GatewayLinkError):
        requester_mod.HttpRequester().request(
            method="GET", url="https://api.openai.com/v1/models", headers={}, rid=1
        )


def test_gateway_link_raises_fatal_error_for_fatal_gateway_response(monkeypatch):
    link = SocketGatewayLink("127.0.0.1", 0, "s1", "t1")

    monkeypatch.setattr(
        link,
        "_call",
        lambda _payload: {
            "rid": 7,
            "ok": False,
            "fatal": True,
            "error": "keychain access failed: unavailable",
        },
    )

    try:
        link.invoke(7, "WebSearch", {"query": "x"})
    except FatalError as e:
        # The type does not survive the wire; the message does, and `fatal`
        # being a boolean is what tells this end to stop.
        assert "keychain access failed" in str(e)
        assert e.recoverable is False
    else:
        raise AssertionError("expected FatalError")


def test_gateway_link_raises_recoverable_error_for_ordinary_failure(monkeypatch):
    link = SocketGatewayLink("127.0.0.1", 0, "s1", "t1")

    monkeypatch.setattr(
        link, "_call", lambda _p: {"rid": 7, "ok": False, "error": "tavily timed out"}
    )

    try:
        link.invoke(7, "WebSearch", {"query": "x"})
    except FatalError:
        raise AssertionError("an ordinary tool failure must not be fatal")
    except GatewayClientError as e:
        assert e.recoverable is True


def test_a_failed_provider_call_is_a_requester_error_not_a_gateway_error(monkeypatch):
    # Providers translate RequesterError into ProviderError, which is how a
    # failed LLM call fails the turn instead of the session.
    link = SocketGatewayLink("127.0.0.1", 0, "s1", "t1")

    def dead(_payload):
        raise GatewayClientError("gateway worker stopped unexpectedly (exit=1)")

    monkeypatch.setattr(link, "_call", dead)

    with pytest.raises(RequesterError):
        link.http_request(method="GET", url="https://api.anthropic.com/v1/models", headers={}, rid=1)


def test_a_connection_the_gateway_side_closed_between_calls_is_reopened():
    # Each connection answers one request and is then closed by the far end, as
    # the egress proxy closes a tunnel that sat idle past its read timeout.
    server = socket.create_server(("127.0.0.1", 0))
    connections = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            connections.append(conn)
            with conn, conn.makefile("r", encoding="utf-8") as reader:
                request = json.loads(reader.readline())
                conn.sendall((json.dumps({"rid": request["rid"], "ok": True, "tools": []}) + "\n").encode())

    threading.Thread(target=serve, daemon=True).start()
    link = SocketGatewayLink("127.0.0.1", server.getsockname()[1], "s1", "t1")
    try:
        assert link.describe(rid=1) == []
        deadline = time.monotonic() + 5
        while connections and connections[0].fileno() != -1 and time.monotonic() < deadline:
            time.sleep(0.01)

        assert link.describe(rid=2) == []
        assert len(connections) == 2
    finally:
        link.close()
        server.close()
