"""Tests for the out-of-process gateway worker client."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway.client import GatewayClient  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.runtime.errors import SecretStoreError  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402


def test_gateway_worker_ping_and_shutdown():
    client = GatewayClient()
    try:
        assert client.ping() is True
        assert client._proc is not None
        assert client._proc.poll() is None
        # This proves gateway handling is out-of-process.
        assert client._proc.pid != os.getpid()
    finally:
        client.close()


def test_gateway_worker_invoke_unknown_tool_errors():
    client = GatewayClient()
    try:
        assert client.ping() is True
        assert client._proc is not None
        first_pid = client._proc.pid

        try:
            client.invoke(1, "DoesNotExist", {})
        except Exception as e:
            assert "unknown tool" in str(e)
        else:
            raise AssertionError("expected unknown-tool error")

        assert client._proc is not None
        # Same worker process services follow-up requests.
        assert client._proc.pid == first_pid
    finally:
        client.close()


def test_gateway_worker_describe_serves_the_credentialed_catalog():
    client = GatewayClient()
    try:
        rows = client.describe()
        assert [row["name"] for row in rows] == ["WebSearch", "WebFetch"]
        for row in rows:
            assert row["description"]
            assert row["input_schema"]["type"] == "object"
            assert row["requires_approval"] is False
            assert row["parallelizable"] is True
    finally:
        client.close()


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

    payloads = [
        {"rid": 1, "method": "invoke", "tool": "WebSearch", "input": {}},
        {"rid": 2, "method": "ping"},
        {"rid": 3, "method": "shutdown"},
    ]
    fake_in = io.StringIO("".join(json.dumps(p) + "\n" for p in payloads))
    fake_out = io.StringIO()

    monkeypatch.setattr(worker_mod, "gateway_default", lambda: registry)
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    code = worker_mod.main()
    lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]

    assert code == 0
    assert lines[0] == {
        "rid": 1,
        "ok": False,
        "fatal": "secret_store",
        "error": "keychain access failed: unavailable",
    }
    assert lines[1] == {"rid": 2, "ok": True, "result": "pong"}
    assert lines[2] == {"rid": 3, "ok": True, "result": "bye"}


if __name__ == "__main__":
    test_gateway_worker_ping_and_shutdown()
    test_gateway_worker_invoke_unknown_tool_errors()
    test_gateway_worker_describe_serves_the_credentialed_catalog()
    print("all tests passed")
