"""Tests for the gateway-side egress proxy policy."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.gateway.proxy import GatewayProxy, ProxyDecision  # noqa: E402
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
from semagentic.supervisor.gateway_link import SubprocessGatewayLink  # noqa: E402


def test_rejects_unallowlisted_host():
    proxy = GatewayProxy(allowlist={"api.anthropic.com"})

    decision = proxy.enforce("https://example.com/health")

    assert isinstance(decision, ProxyDecision)
    assert decision.allowed is False
    assert "example.com" in decision.reason


def test_injects_provider_auth_header_for_allowlisted_hosts():
    proxy = GatewayProxy(
        allowlist={"api.anthropic.com"},
        provider_headers={"api.anthropic.com": {"x-api-key": "anthropic-key"}},
    )

    decision = proxy.enforce("https://api.anthropic.com/v1/messages", headers={"Accept": "text/event-stream"})

    assert decision.allowed is True
    assert decision.headers["x-api-key"] == "anthropic-key"
    assert decision.headers["Accept"] == "text/event-stream"


def test_supports_wildcard_entries_for_allowlisted_hosts():
    proxy = GatewayProxy(allowlist={"*.example.com"})

    decision = proxy.enforce("https://foo.example.com/resource")

    assert decision.allowed is True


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


def _link_over(proc) -> SubprocessGatewayLink:
    """A link wrapped around a canned process, already past registration."""
    link = SubprocessGatewayLink()
    link._proc = proc
    link._session_id = "s1"
    link._token = "t1"
    return link


def test_provider_egress_is_wrapped_for_the_gateway_worker():
    proc = FakeProcess('{"rid": 9, "ok": true, "headers": {}, "body": "{}"}\n')
    link = _link_over(proc)

    link.http_request(
        method="POST",
        url="https://api.openai.com/v1/responses",
        headers={"Accept": "text/event-stream"},
        body={"foo": "bar"},
        timeout=12,
        rid=9,
    )

    written = json.loads(proc.stdin.getvalue())
    assert written["rid"] == 9
    assert written["method"] == "proxy_http"
    assert written["payload"]["method"] == "POST"
    assert written["payload"]["url"].endswith("/responses")
    # Egress is the runtime spending the user's LLM key, so it is labelled and
    # credentialed as a runtime call, not as supervisor lifecycle traffic.
    assert written["src"] == "agent"
    assert written["token"] == "t1"


def test_every_frame_names_its_sender():
    """``src`` is required on the wire, so the sender fills it every time.

    Which caller a frame came from is knowable at the sending end and only
    guessable at the receiving one. Saying it outright means the log never has
    to infer it, and never has to be re-taught when a method is added.
    """
    cases = [
        ("ping", lambda link: link.ping(), "super", '{"rid": null, "ok": true, "result": "pong"}\n'),
        (
            "register_session",
            lambda link: link.register_session("s1", "t1", rid=0),
            "super",
            '{"rid": 0, "ok": true}\n',
        ),
        ("end_session", lambda link: link.end_session(rid=0), "super", '{"rid": 0, "ok": true}\n'),
        ("describe", lambda link: link.describe(rid=0), "agent", '{"rid": 0, "ok": true, "tools": []}\n'),
        (
            "invoke",
            lambda link: link.invoke(0, "WebSearch", {}),
            "agent",
            '{"rid": 0, "ok": true, "content": ""}\n',
        ),
        (
            "proxy_http",
            lambda link: link.http_request(method="GET", url="https://x.test", headers={}, rid=0),
            "agent",
            '{"rid": 0, "ok": true, "headers": {}, "body": ""}\n',
        ),
    ]

    for method, drive, expected_src, reply in cases:
        proc = FakeProcess(reply)
        link = _link_over(proc)
        drive(link)

        frame = json.loads(proc.stdin.getvalue())
        assert frame["src"] == expected_src, f"{method} was sent as {frame['src']!r}"


def test_the_gateway_rejects_a_frame_that_does_not_name_its_sender(monkeypatch):
    # Required means enforced. Defaulting a missing sender would put this end
    # back to guessing, and a wrong guess in a log is worse than a gap.
    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "ping"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod, "gateway_default", lambda: ToolRegistry())
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is False
    assert "src" in reply["error"]


def test_the_sender_label_cannot_stand_in_for_a_session_token(monkeypatch):
    """``src`` is trusted for the log and for nothing else.

    Taking the sender's word about who it is only stays safe while that word
    decides nothing. A frame that calls itself the supervisor must still be
    refused without a registered token, or the label would be an authorization
    bypass wearing a logging field's clothes.
    """

    class NeverCalled:
        name = "WebSearch"

        def call_multimodal(self, _input):
            raise AssertionError("a tool ran for an unauthorized frame")

    registry = ToolRegistry()
    registry.register(NeverCalled())

    fake_in = io.StringIO(
        json.dumps({"rid": 1, "method": "invoke", "tool": "WebSearch", "input": {}, "src": "super"})
        + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod, "gateway_default", lambda: registry)
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is False
    assert "no session is registered" in reply["error"]


def test_the_requester_holds_no_process_and_starts_nothing():
    # The provider half of the runtime must not be able to spawn a gateway:
    # inside the sandbox there is nothing there to spawn, and outside it a
    # private gateway would be a second place the user's keys get loaded.
    assert not hasattr(requester_mod, "subprocess")
    assert not hasattr(requester_mod.HttpRequester(), "_proc")


def test_the_requester_uses_whichever_link_the_process_is_bound_to():
    # One runtime process, one gateway: the tool path and the provider path are
    # the same connection, not two that happen to agree.
    proc = FakeProcess('{"rid": 4, "ok": true, "headers": {}, "body": "{}"}\n')
    link = _link_over(proc)
    gateway_link.bind(link)
    try:
        requester_mod.HttpRequester().request(
            method="GET", url="https://api.openai.com/v1/models", headers={}, rid=4
        )
    finally:
        gateway_link.unbind()

    assert json.loads(proc.stdin.getvalue())["method"] == "proxy_http"


def test_an_unbound_runtime_cannot_reach_a_gateway_at_all():
    gateway_link.unbind()
    with pytest.raises(GatewayLinkError):
        requester_mod.HttpRequester().request(
            method="GET", url="https://api.openai.com/v1/models", headers={}, rid=1
        )


def test_gateway_link_raises_fatal_error_for_fatal_gateway_response(monkeypatch):
    link = SubprocessGatewayLink()

    monkeypatch.setattr(
        link,
        "_call",
        lambda _src, _payload: {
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
    link = SubprocessGatewayLink()

    monkeypatch.setattr(
        link, "_call", lambda _src, _p: {"rid": 7, "ok": False, "error": "tavily timed out"}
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
    link = SubprocessGatewayLink()

    def dead(_src, _payload):
        raise GatewayClientError("gateway worker stopped unexpectedly (exit=1)")

    monkeypatch.setattr(link, "_call", dead)

    with pytest.raises(RequesterError):
        link.http_request(method="GET", url="https://api.anthropic.com/v1/models", headers={}, rid=1)
