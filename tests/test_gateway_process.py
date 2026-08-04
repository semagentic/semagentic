"""Tests for the out-of-process gateway worker client."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway.client import GatewayClient  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402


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


if __name__ == "__main__":
    test_gateway_worker_ping_and_shutdown()
    test_gateway_worker_invoke_unknown_tool_errors()
    print("all tests passed")
