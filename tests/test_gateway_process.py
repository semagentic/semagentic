"""Tests for the out-of-process gateway worker client."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.tools.gateway.client import GatewayClient  # noqa: E402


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
            client.invoke("DoesNotExist", {})
        except Exception as e:
            assert "unknown tool" in str(e)
        else:
            raise AssertionError("expected unknown-tool error")

        assert client._proc is not None
        # Same worker process services follow-up requests.
        assert client._proc.pid == first_pid
    finally:
        client.close()


if __name__ == "__main__":
    test_gateway_worker_ping_and_shutdown()
    test_gateway_worker_invoke_unknown_tool_errors()
    print("all tests passed")
