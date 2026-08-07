"""Tests for the gateway-side egress proxy policy."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway.proxy import GatewayProxy, ProxyDecision  # noqa: E402
from semagentic.gateway import client as gateway_client_mod  # noqa: E402
from semagentic.runtime.providers import requester as requester_mod  # noqa: E402
from semagentic.runtime.errors import FatalError, GatewayClientError  # noqa: E402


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


def test_provider_proxy_wraps_http_requests_for_gateway_worker(monkeypatch):
    class FakeProcess:
        def __init__(self):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO('{"ok": true, "headers": {}, "body": "{}"}\n')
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

    proc = FakeProcess()

    def fake_popen(*args, **kwargs):
        return proc

    monkeypatch.setattr(requester_mod.subprocess, "Popen", fake_popen)

    proxy = requester_mod.HttpRequester()
    proxy.request(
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


def test_gateway_client_and_provider_proxy_share_worker_process(monkeypatch):
    class FakeProcess:
        def __init__(self):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO('{"id": 1, "ok": true, "result": "pong"}\n')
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

    proc = FakeProcess()
    starts = []

    def fake_popen(*args, **kwargs):
        starts.append(args)
        return proc

    monkeypatch.setattr(gateway_client_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(requester_mod.subprocess, "Popen", fake_popen)

    gateway_client_mod.shared.GATEWAY_WORKER_PROC = None

    try:
        client = gateway_client_mod.GatewayClient()
        proxy = requester_mod.HttpRequester()
        client._ensure_started()
        proxy._ensure_started()

        assert len(starts) == 1
    finally:
        gateway_client_mod.shared.GATEWAY_WORKER_PROC = None


def test_gateway_client_raises_fatal_error_for_fatal_gateway_response(monkeypatch):
    client = gateway_client_mod.GatewayClient()

    def fake_request(_payload):
        return {
            "rid": 7,
            "ok": False,
            "fatal": True,
            "error": "keychain access failed: unavailable",
        }

    monkeypatch.setattr(client, "_request", fake_request)

    try:
        client.invoke(7, "WebSearch", {"query": "x"})
    except FatalError as e:
        # The type does not survive the wire; the message does, and `fatal`
        # being a boolean is what tells this end to stop.
        assert "keychain access failed" in str(e)
        assert e.recoverable is False
    else:
        raise AssertionError("expected FatalError")


def test_gateway_client_raises_recoverable_error_for_ordinary_failure(monkeypatch):
    client = gateway_client_mod.GatewayClient()

    monkeypatch.setattr(
        client, "_request", lambda _p: {"rid": 7, "ok": False, "error": "tavily timed out"}
    )

    try:
        client.invoke(7, "WebSearch", {"query": "x"})
    except FatalError:
        raise AssertionError("an ordinary tool failure must not be fatal")
    except GatewayClientError as e:
        assert e.recoverable is True
