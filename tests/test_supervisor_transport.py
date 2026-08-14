"""Tests for the supervisor transport abstraction."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.client.cli import SupervisorClient  # noqa: E402
from semagentic.config import AgentConfig  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    ProviderError,
    SecretStoreError,
)
from semagentic.runtime.server import SessionStatus  # noqa: E402
from semagentic.supervisor import SandboxBackend, Supervisor  # noqa: E402
from semagentic.supervisor.transport import Transport  # noqa: E402
from semagentic.supervisor.workspace import workspace_root  # noqa: E402


class FakeGateway:
    """Stands in for the gateway process the supervisor owns.

    These tests are about the client/supervisor protocol, so the gateway is
    faked — but its lifecycle is recorded, because "the supervisor starts it
    before serving and stops it on the way out" is part of that protocol's
    contract now.
    """

    def __init__(self):
        self.started = False
        self.closed = False
        self.sessions = []
        self.ended = 0

    def start(self, bind_host: str = "127.0.0.1") -> None:
        self.started = True
        self.bind_host = bind_host

    def get_endpoint(self, rid: int):
        # No socket behind it: these tests never make a tool call, and the
        # supervisor only needs an address to hand the runtime.
        return ("127.0.0.1", 0)

    def register_session(self, session_id: str, token: str, rid: int) -> None:
        self.sessions.append((session_id, token))

    def end_session(self, rid: int) -> None:
        self.ended += 1

    def close(self, rid: int) -> None:
        self.closed = True


class ScriptedTransport(Transport):
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []
        self.opened = False
        self.closed = False

    def open(self) -> None:
        self.opened = True

    def is_open(self) -> bool:
        return self.opened and not self.closed

    def send(self, payload: dict) -> None:
        self.sent.append(payload)

    def receive(self):
        if not self.responses:
            return None
        return self.responses.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeBackend(SandboxBackend):
    def __init__(self):
        self.started = False
        self.stopped = False
        self.prompts = []
        self.gateway = None

    def start_session(self, cfg: AgentConfig, approver, gateway, rid: int):
        self.started = True
        self.gateway = gateway

    def run_turn(self, rid: int, prompt: str):
        self.prompts.append(prompt)
        yield {"type": "notice", "text": "turn"}

    def stop_session(self, rid) -> None:
        self.stopped = True

    def clear_history(self, rid: int) -> None:
        return None

    def update_config(self, cfg: AgentConfig, rid: int) -> None:
        return None

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus(
            model="fake",
            permissions="ask",
            provider_kind="openai",
            history_messages=0,
            tool_names=["Read"],
        )

    def list_models(self, rid: int) -> list[str]:
        return ["fake"]


class SecretFailBackend(FakeBackend):
    def run_turn(self, rid: int, prompt: str):
        raise SecretStoreError("keychain access failed: unavailable")
        yield  # pragma: no cover


class ProviderFailBackend(FakeBackend):
    def run_turn(self, rid: int, prompt: str):
        raise ProviderError("anthropic stream error: overloaded")
        yield  # pragma: no cover


class UnknownFailBackend(FakeBackend):
    def run_turn(self, rid: int, prompt: str):
        raise RuntimeError("something nobody declared")
        yield  # pragma: no cover


def test_supervisor_client_uses_transport_contract():
    transport = ScriptedTransport(
        [
            {"rid": 1, "type": "result", "ok": True, "result": {"model": "fake"}},
            {"rid": 2, "type": "event", "event": {"type": "notice", "text": "hello"}},
            {"rid": 2, "type": "result", "ok": True, "result": {"done": True}},
            {"rid": 3, "type": "result", "ok": True, "result": {"bye": True}},
        ]
    )
    client = SupervisorClient(transport=transport)

    cfg = AgentConfig.load()
    assert client.start(cfg) == {"model": "fake"}
    events = list(client.run_turn("hi"))
    assert events == [{"type": "notice", "text": "hello"}]
    client.close()

    assert transport.opened is True
    assert transport.closed is True
    assert [msg["method"] for msg in transport.sent] == ["start_session", "run_turn", "shutdown"]


def test_supervisor_client_close_does_not_require_log_clear(monkeypatch):
    transport = ScriptedTransport(
        [
            {"rid": 1, "type": "result", "ok": True, "result": {"model": "fake"}},
            {"rid": 2, "type": "result", "ok": True, "result": {"bye": True}},
        ]
    )

    client = SupervisorClient(transport=transport)
    cfg = AgentConfig.load()
    client.start(cfg)
    client.close()


def test_supervisor_serve_uses_transport_contract():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown", "params": {}},
        ]
    )
    backend = FakeBackend()

    supervisor = Supervisor(backend, transport=transport, gateway=FakeGateway())
    code = supervisor.serve()

    assert code == 0
    assert transport.opened is True
    assert backend.started is True
    assert backend.prompts == ["hello"]
    assert backend.stopped is True
    # The status reply carries the runtime's answer plus the two facts only the
    # supervisor holds: which agent this is and where it works.
    status = {
        "model": "fake", "permissions": "ask", "provider_kind": "openai",
        "history_messages": 0, "tool_names": ["Read"],
        "agent_id": supervisor.agent_id(),
        "workspace": str(workspace_root() / supervisor.agent_id()),
    }
    assert transport.sent == [
        {"rid": 1, "type": "result", "ok": True, "result": status},
        {"rid": 2, "type": "event", "event": {"type": "notice", "text": "turn"}},
        {"rid": 2, "type": "result", "ok": True, "result": {"done": True}},
        {"rid": 3, "type": "result", "ok": True, "result": {"bye": True}},
    ]


def test_a_client_that_says_nothing_still_tears_down_cleanly():
    """Teardown reads the rid of the last request, and there may not be one.

    A client that dies during startup used to take the supervisor with it —
    ``NameError`` out of the ``finally``, instead of the orderly shutdown that
    path exists to guarantee.
    """
    transport = ScriptedTransport([])  # EOF on the first receive
    gateway = FakeGateway()
    backend = FakeBackend()

    code = Supervisor(backend, transport=transport, gateway=gateway).serve()

    assert code == EXIT_OK
    assert backend.stopped is True
    assert gateway.closed is True


def test_supervisor_client_raises_on_transport_eof():
    transport = ScriptedTransport([])
    client = SupervisorClient(transport=transport)
    transport.open()

    try:
        client.request("status", {})
    except EigenError as e:
        assert "supervisor exited unexpectedly" in str(e)
    else:
        raise AssertionError("expected request failure on EOF")


def test_supervisor_tears_down_on_secret_store_error():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
        ]
    )
    backend = SecretFailBackend()

    code = Supervisor(backend, transport=transport, gateway=FakeGateway()).serve()

    assert code == EXIT_FATAL
    assert backend.started is True
    # Torn down before the client was told, so no orphan gateway worker.
    assert backend.stopped is True
    assert transport.sent[0]["ok"] is True
    assert transport.sent[1] == {
        "rid": 2,
        "type": "result",
        "ok": False,
        "fatal": True,
        "error": "keychain access failed: unavailable",
    }


def test_supervisor_keeps_serving_after_a_recoverable_error():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown"},
        ]
    )
    backend = ProviderFailBackend()

    code = Supervisor(backend, transport=transport, gateway=FakeGateway()).serve()

    assert code == EXIT_OK
    # The failed turn is reported without a fatal marker...
    assert transport.sent[1] == {
        "rid": 2,
        "type": "result",
        "ok": False,
        "error": "anthropic stream error: overloaded",
    }
    # ...and the session survives to serve the next request.
    assert transport.sent[2]["result"] == {"bye": True}


def test_supervisor_treats_an_unknown_error_as_fatal():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
        ]
    )
    backend = UnknownFailBackend()

    code = Supervisor(backend, transport=transport, gateway=FakeGateway()).serve()

    assert code == EXIT_FATAL
    assert backend.stopped is True
    assert transport.sent[1]["fatal"] is True
    # The text names it as unknown rather than dressing it as a known type.
    assert "unknown" in transport.sent[1]["error"]
