"""Tests for the out-of-process gateway worker and the link that owns it."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.runtime.errors import GatewayClientError, SecretStoreError  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.supervisor.gateway_link import SubprocessGatewayLink  # noqa: E402


def _started_link() -> SubprocessGatewayLink:
    """A running gateway with one session registered, as the supervisor does."""
    link = SubprocessGatewayLink()
    link.start()
    link.register_session("session-under-test", "token-under-test", rid=0)
    return link


def test_gateway_worker_ping_and_shutdown():
    link = SubprocessGatewayLink()
    link.start()
    try:
        assert link.ping() is True
        assert link.is_running() is True
        # This proves gateway handling is out-of-process.
        assert link.pid != os.getpid()
    finally:
        link.close(rid=0)


def test_gateway_worker_invoke_unknown_tool_errors():
    link = _started_link()
    try:
        first_pid = link.pid

        try:
            link.invoke(1, "DoesNotExist", {})
        except Exception as e:
            assert "unknown tool" in str(e)
        else:
            raise AssertionError("expected unknown-tool error")

        # Same worker process services follow-up requests.
        assert link.is_running() is True
        assert link.pid == first_pid
    finally:
        link.close(rid=0)


def test_gateway_worker_describe_serves_the_credentialed_catalog():
    link = _started_link()
    try:
        rows = link.describe(rid=1)
        assert [row["name"] for row in rows] == ["WebSearch", "WebFetch"]
        for row in rows:
            assert row["description"]
            assert row["input_schema"]["type"] == "object"
            assert row["requires_approval"] is False
            assert row["parallelizable"] is True
    finally:
        link.close(rid=0)


# -- session registration ---------------------------------------------------

def test_credentialed_calls_are_refused_before_a_session_is_registered():
    # The ordering rule from architecture §3.5: registration precedes any call.
    # Without it the first tool call of a session races the gateway, and the
    # refusal reads like a permissions bug rather than a startup bug.
    link = SubprocessGatewayLink()
    link.start()
    try:
        with pytest.raises(GatewayClientError) as excinfo:
            link.describe(rid=1)
        assert "no session is registered" in str(excinfo.value)
    finally:
        link.close(rid=0)


def test_a_stale_token_cannot_spend_credentials():
    link = _started_link()
    try:
        assert link.describe(rid=1)  # the live session works
        link.end_session(rid=2)

        with pytest.raises(GatewayClientError) as excinfo:
            link.describe(rid=3)
        assert "no session is registered" in str(excinfo.value)
    finally:
        link.close(rid=0)


def test_a_forged_token_is_refused_while_a_session_is_live():
    # Registration is not a switch that opens the gateway to everyone: the
    # gateway checks the token it issued, not merely that some session exists.
    link = _started_link()
    try:
        link._token = "not-the-registered-token"

        with pytest.raises(GatewayClientError) as excinfo:
            link.describe(rid=1)
        assert "not valid" in str(excinfo.value)
    finally:
        link.close(rid=0)


def test_ping_needs_no_session_because_it_spends_nothing():
    # Liveness has to be answerable before a session exists, or the supervisor
    # could never check that the gateway came up.
    link = SubprocessGatewayLink()
    link.start()
    try:
        assert link.ping() is True
    finally:
        link.close(rid=0)


def test_the_link_refuses_to_talk_to_a_gateway_it_has_not_started():
    # Lazily spawning on first use is exactly what the supervisor took over;
    # a link that quietly started one would give the runtime a private gateway.
    link = SubprocessGatewayLink()
    with pytest.raises(GatewayClientError) as excinfo:
        link.describe(rid=1)
    assert "not running" in str(excinfo.value)


# -- worker internals -------------------------------------------------------

def test_gateway_worker_uses_secrets_without_env_reads(monkeypatch):
    calls = []

    def fake_get_secret(secret_name):
        calls.append(secret_name)
        return "secret-from-keyring"

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(worker_mod, "get_secret", fake_get_secret)

    proxy = worker_mod._build_gateway_proxy()

    assert proxy.provider_headers["api.anthropic.com"]["x-api-key"] == "secret-from-keyring"
    assert proxy.provider_headers["api.openai.com"]["Authorization"] == "Bearer secret-from-keyring"
    assert calls == ["anthropic_api_key", "openai_api_key"]


def test_gateway_worker_secret_store_failure_is_fatal(monkeypatch):
    def raising_get_secret(_secret_name):
        raise SecretStoreError("keychain access failed: unavailable")

    monkeypatch.setattr(worker_mod, "get_secret", raising_get_secret)

    with pytest.raises(SecretStoreError):
        worker_mod._build_gateway_proxy()


def test_gateway_worker_stays_alive_after_secret_store_fatal(monkeypatch):
    class FailingTool:
        name = "WebSearch"

        def call_multimodal(self, _input):
            raise SecretStoreError("keychain access failed: unavailable")

    registry = ToolRegistry()
    registry.register(FailingTool())

    session = {"session_id": "s1", "token": "t1"}
    payloads = [
        {"rid": 0, "method": "register_session", "src": "super", **session},
        {"rid": 1, "method": "invoke", "tool": "WebSearch", "input": {}, "src": "agent", **session},
        {"rid": 2, "method": "ping", "src": "super"},
        {"rid": 3, "method": "shutdown", "src": "super"},
    ]
    fake_in = io.StringIO("".join(json.dumps(p) + "\n" for p in payloads))
    fake_out = io.StringIO()

    monkeypatch.setattr(worker_mod, "gateway_default", lambda: registry)
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    code = worker_mod.main()
    lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]

    assert code == 0
    assert lines[0] == {"rid": 0, "ok": True, "result": "registered"}
    assert lines[1] == {
        "rid": 1,
        "ok": False,
        "fatal": True,
        "error": "keychain access failed: unavailable",
    }
    assert lines[2] == {"rid": 2, "ok": True, "result": "pong"}
    assert lines[3] == {"rid": 3, "ok": True, "result": "bye"}
