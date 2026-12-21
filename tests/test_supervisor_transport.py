"""Tests for the supervisor transport abstraction."""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

try:
    import pty
    import termios
except ImportError:  # pragma: no cover - not a POSIX terminal
    pty = termios = None

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from supervisor_client import SupervisorClient  # noqa: E402
from semagentic.config import AgentConfig  # noqa: E402
from semagentic.graph.envelope import read_envelopes  # noqa: E402
from semagentic.graph.layout import inbox_dir  # noqa: E402
from semagentic.logger import set_sink  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    GatewayClientError,
    ProviderError,
    SecretStoreError,
)
from semagentic.constants import AGENT_RUNTIME_IMAGE  # noqa: E402
from semagentic.runtime.server import SessionStatus  # noqa: E402
from semagentic.root import Root  # noqa: E402
from semagentic.supervisor import SandboxBackend  # noqa: E402
from semagentic.root import server  # noqa: E402
from semagentic.system_settings import (  # noqa: E402
    SystemSettings,
    set_system_settings,
)
from semagentic.supervisor.transport import (  # noqa: E402
    DEFAULT_SUPERVISOR_PORT,
    ClientSideRemoteTransport,
    ServerSideRemoteTransport,
    SupervisorListener,
    Transport,
    is_unlogged,
    parse_address,
)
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

    def needs_unlock(self, rid: int) -> bool:
        # Asked only by a client with a terminal to prompt on. Answered anyway,
        # so a suite run with one attached takes the same path as one without.
        return False

    def secret_present(self, rid: int, name: str) -> bool:
        return False

    def secrets_status(self, rid: int) -> dict:
        return {"takes_passphrase": False}

    def register_session(self, session_id: str, token: str, rid: int, proxy: str = "", **grant) -> None:
        self.sessions.append((session_id, token))

    def end_session(self, session_id, rid: int) -> None:
        self.ended += 1

    def close(self, rid: int) -> None:
        self.closed = True


class FakeRelay:
    """Stands in for the relay process the server starts beside the gateway.

    Its keychain is open, so these tests see only the gateway's lock state.
    """

    def __init__(self, command=None, on_event=None):
        self.running = False

    def start(self) -> None:
        self.running = True

    def is_running(self) -> bool:
        return self.running

    def locked(self) -> bool:
        return False

    def configure(self, specs, *, cursors, proxies) -> bool:
        return self.running

    def unlock(self, passphrase: str) -> bool:
        return self.running

    def send(self, message) -> bool:
        return self.running

    def close(self) -> None:
        self.running = False


class ScriptedTransport(Transport):
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []
        self.opened = False
        self.closed = False
        self.stamped = []

    def open(self) -> None:
        self.opened = True

    def is_open(self) -> bool:
        return self.opened and not self.closed

    def send(self, payload: dict) -> None:
        # The supervisor's reading of its own clock rides every reply
        # (``Session._dated``). Kept apart from the frame so that the tests
        # about verbs stay about verbs, and asserted on its own below.
        self.stamped.append(payload.get("now"))
        self.sent.append({k: v for k, v in payload.items() if k != "now"})

    def receive(self):
        if not self.responses:
            return None
        return self.responses.pop(0)

    def close(self) -> None:
        self.closed = True


def _inbox_text(workspace) -> str:
    """Everything waiting in a node's inbox, as one string."""
    if workspace is None:
        return ""
    said = []
    for port in sorted(p.name for p in (inbox_dir(workspace).iterdir() if inbox_dir(workspace).is_dir() else [])):
        for envelope in read_envelopes(inbox_dir(workspace, port), root=workspace):
            said.append(envelope.read_text(inbox_dir(workspace, port), workspace))
    return "\n".join(said)


class FakeBackend(SandboxBackend):
    """A sandbox that records what its node was handed, the way a runtime reads it.

    What the user typed reaches a node as a message in its inbox rather than as
    the turn's prompt, so that is what this reads. A fake that recorded the
    prompt would be recording the one channel a real node does not have.
    """

    def __init__(self):
        self.started = False
        self.stopped = False
        self.prompts = []
        self.gateway = None
        self.workspace = None
        self.hold: threading.Event | None = None

    def gateway_bind_host(self) -> str:
        return "127.0.0.1"

    def start_session(self, cfg: AgentConfig, gateway, rid: int, network=None):
        self.started = True
        self.gateway = gateway
        self.workspace = Path(cfg.working_dir) if cfg.working_dir else None

    def run_turn(self, rid: int, prompt: str):
        self.prompts.append(_inbox_text(self.workspace))
        yield {"type": "notice", "text": "turn"}
        # Held open, for a test that needs something else to reach the session
        # while a turn is running. Nothing waits when nothing is set.
        if self.hold is not None:
            self.hold.wait(10)

    def stop_session(self, rid) -> None:
        self.stopped = True

    def clear_history(self, rid: int) -> None:
        return None

    def update_config(self, cfg: AgentConfig, rid: int) -> None:
        return None

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus(
            model="fake",
            provider_kind="openai",
            history_messages=0,
            tool_names=["ReadFiles"],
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


def test_a_log_frame_is_not_itself_logged():
    """Load-bearing rather than tidy: the entry would produce another one."""
    assert is_unlogged({"method": "log", "params": {"entry": {}}}) is True


def test_a_replay_is_not_logged():
    """An ``attach`` reply is a copy of the log, not news for it.

    Every frame it carries was recorded when it was first sent. Recording them
    again writes the session's history in a second time, and again on the next
    attach — so the log would grow with how often a session is reattached to
    rather than with what happened in it.
    """
    reply = {
        "rid": 7,
        "type": "result",
        "ok": True,
        "result": {
            "events": [
                {"rid": 1, "type": "event", "event": {"type": "notice", "text": "one"}},
                {"rid": 1, "type": "event", "event": {"type": "notice", "text": "two"}},
            ],
            "next": 2,
            "started": True,
        },
    }
    assert is_unlogged(reply) is True


def test_an_ordinary_frame_is_logged():
    """The two rules are exceptions, and everything else is the record."""
    assert is_unlogged({"rid": 1, "method": "run_turn", "params": {"prompt": "hi"}}) is False
    assert is_unlogged({"rid": 1, "type": "event", "event": {"type": "notice"}}) is False
    # A result that is not a replay is an ordinary answer.
    assert is_unlogged({"rid": 1, "type": "result", "result": {"nodes": ["a"]}}) is False


def test_a_replay_is_not_logged_at_either_end():
    """Both directions ask, so neither end records what the other declined to."""
    sent: list = []
    server_sock, client_sock = socket.socketpair()
    transport = ServerSideRemoteTransport(server_sock)
    set_sink(sent.append)
    try:
        transport.send({"rid": 1, "type": "result", "result": {"events": [{"a": 1}], "next": 1}})
        transport.send({"rid": 2, "type": "result", "result": {"ok": True}})
    finally:
        set_sink(None)
        client_sock.close()
        transport.close()

    # Only the ordinary frame was written.
    assert [e["message"]["rid"] for e in sent] == [2]


def test_supervisor_serve_uses_transport_contract():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown", "params": {}},
        ]
    )
    backend = FakeBackend()

    supervisor = Root(backend, transport=transport, gateway=FakeGateway())
    code = supervisor.serve()

    assert code == 0
    assert transport.opened is True
    assert backend.started is True
    assert backend.prompts == ["hello"]
    assert backend.stopped is True
    # The status reply carries the runtime's answer plus the one fact only the
    # supervisor holds: where on this machine the node works.
    status = {
        "model": "fake", "provider_kind": "openai",
        "history_messages": 0, "tool_names": ["ReadFiles"], "node": "", "kind": "",
        "workspace": str(workspace_root() / "solo"),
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

    code = Root(backend, transport=transport, gateway=gateway).serve()

    assert code == EXIT_OK
    assert backend.stopped is True
    assert gateway.closed is True


def test_supervisor_tears_down_on_secret_store_error():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
        ]
    )
    backend = SecretFailBackend()

    code = Root(backend, transport=transport, gateway=FakeGateway()).serve()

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
        # The test's error was raised without a code.
        "code": "",
    }


def test_every_reply_carries_the_supervisors_clock():
    """A browser is on a machine of its own, and the log has one timeline.

    The supervisor writes the log, so its clock is the one every entry has to
    be dated in — and a page reports its own half of each hop from a clock
    nobody disciplined against this one. Each reply hands it a reading beside a
    moment it already has, which is the round trip the offset is drawn from.
    Every reply rather than one, because a page that arrives mid-turn, or sits
    open for hours, is measuring against a machine that has drifted since.
    """
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown", "params": {}},
        ]
    )
    Root(FakeBackend(), transport=transport, gateway=FakeGateway()).serve()

    replies = [
        stamp for stamp, frame in zip(transport.stamped, transport.sent)
        if frame.get("type") == "result"
    ]
    assert replies and all(isinstance(s, str) for s in replies)
    # In the format the log is written in — UTC, microsecond places, no
    # suffix. The page parses this in JavaScript to subtract its own reading
    # from it, so the shape is the contract rather than an implementation
    # detail of whatever produced it.
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}", s) for s in replies)

    # Events carry none: they arrive unprompted, so there is no moment of this
    # page's own to pair a reading with.
    events = [
        stamp for stamp, frame in zip(transport.stamped, transport.sent)
        if frame.get("type") == "event"
    ]
    assert events and all(s is None for s in events)


def test_supervisor_keeps_serving_after_a_recoverable_error():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown"},
        ]
    )
    backend = ProviderFailBackend()

    code = Root(backend, transport=transport, gateway=FakeGateway()).serve()

    assert code == EXIT_OK
    # The failed turn is reported without a fatal marker...
    assert transport.sent[1] == {
        "rid": 2,
        "type": "result",
        "ok": False,
        "error": "anthropic stream error: overloaded",
        "code": "",
    }
    # ...and the session survives to serve the next request.
    assert transport.sent[2]["result"] == {"bye": True}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("127.0.0.1:9001", ("127.0.0.1", 9001)),
        ("127.0.0.1", ("127.0.0.1", DEFAULT_SUPERVISOR_PORT)),
        ("tcp://localhost:8080", ("localhost", 8080)),
        ("tcp://localhost:8080/", ("localhost", 8080)),
        ("[::1]:8080", ("::1", 8080)),
        ("[::1]", ("::1", DEFAULT_SUPERVISOR_PORT)),
    ],
)
def test_a_supervisor_address_is_read_the_same_at_both_ends(text, expected):
    assert parse_address(text) == expected


@pytest.mark.parametrize("text", ["", "http://localhost:8080", "127.0.0.1:http", ":8080"])
def test_an_address_that_names_no_supervisor_is_refused(text):
    with pytest.raises(EigenError):
        parse_address(text)


def test_the_supervisor_refuses_to_listen_off_loopback():
    """The client protocol has no authentication; SSH is what supplies it.

    Binding a routable address would publish full control of the user's agents
    to anything that can reach the host, so it is refused rather than warned
    about — and the message names the tunnel that is the way in.
    """
    with pytest.raises(EigenError) as caught:
        SupervisorListener("0.0.0.0:0")

    assert "ssh -N -L" in str(caught.value)


def test_a_client_and_a_supervisor_hold_a_session_over_a_socket():
    """The same session contract, with the two ends in different processes.

    Nothing below is transport-aware: the same client and the same
    ``Supervisor.serve`` as anywhere else, with a socket a client connected to
    carrying the frames — which is what the seam claims.
    """
    listener = SupervisorListener("127.0.0.1:0")
    backend = FakeBackend()
    gateway = FakeGateway()
    served = {}

    def serve() -> None:
        transport = listener.accept()
        assert transport is not None
        served["code"] = Root(backend, transport=transport, gateway=gateway).serve()

    server = threading.Thread(target=serve, name="supervisor", daemon=True)
    server.start()
    try:
        client = SupervisorClient(
            transport=ClientSideRemoteTransport(f"127.0.0.1:{listener.port}")
        )
        # Both ends share a process here, which they never do in a real run.
        # The client installs itself as this process's log sink, so without
        # this the supervisor thread's own entries would be written to the
        # socket by whichever thread produced them, from both directions at
        # once. The protocol is what this test is about; the logging is not.
        set_sink(None)
        started = client.start(node="solo")
        assert started["model"] == "fake"
        assert started["workspace"].endswith("solo")
        assert list(client.run_turn("hello")) == [{"type": "notice", "text": "turn"}]
        client.close()
        server.join(timeout=30)
    finally:
        set_sink(None)
        listener.close()

    assert not server.is_alive()
    assert served["code"] == EXIT_OK
    assert backend.prompts == ["hello"]
    # The client leaving ends its session and the gateway that served it, the
    # same way the end of a pipe does.
    assert backend.stopped is True
    assert gateway.closed is True


def test_a_listening_supervisor_serves_clients_one_after_another(monkeypatch):
    """The server half: one listener, and a supervisor per client on it.

    A fresh supervisor each time is the property under test. The agent it
    resolves, the identity it mints and the overrides it accumulates belong to
    the client that asked for them, so the next client must not inherit them.
    """
    backends = []

    def build_backend(name: str) -> FakeBackend:
        backends.append(FakeBackend())
        return backends[-1]

    listeners = []
    real_listener = server.SupervisorListener

    def spy_listener(address, **kwargs):
        listeners.append(real_listener(address, **kwargs))
        return listeners[-1]

    monkeypatch.setattr(server, "build_backend", build_backend)
    monkeypatch.setattr(server, "GatewayProcess", FakeGateway)
    monkeypatch.setattr(server, "RelayProcess", FakeRelay)
    monkeypatch.setattr(server, "SupervisorListener", spy_listener)
    # The fake gateway listens on no port for a real proxy to reach.
    monkeypatch.setattr(server.EgressProxy, "require_gateway_reachable", lambda self: None)

    served = {}

    def run() -> None:
        served["code"] = server.serve_clients("127.0.0.1:0")

    loop = threading.Thread(target=run, name="serve_clients", daemon=True)
    loop.start()
    try:
        for _ in range(200):
            if listeners:
                break
            time.sleep(0.01)
        assert listeners, "the listener was never bound"
        port = listeners[0].port

        for prompt in ("first", "second"):
            client = SupervisorClient(transport=ClientSideRemoteTransport(f"127.0.0.1:{port}"))
            set_sink(None)
            client.start(node="solo")
            assert list(client.run_turn(prompt)) == [{"type": "notice", "text": "turn"}]
            client.close()

        # Closing the socket clients arrive on is what ends the loop, which is
        # what a signal does to a supervisor being stopped.
        listeners[0].close()
        loop.join(timeout=30)
    finally:
        set_sink(None)
        for listener in listeners:
            listener.close()

    assert not loop.is_alive()
    assert served["code"] == EXIT_OK
    assert [backend.prompts for backend in backends] == [["first"], ["second"]]
    # Each client's session was stopped when that client left, rather than at
    # the end of the process.
    assert all(backend.stopped for backend in backends)


def _serving_loop(monkeypatch, gateway_factory):
    """A ``serve_clients`` loop on an ephemeral port, and the parts to watch.

    Returns the thread, the list of listeners it bound and the list of
    gateways it built, so a test can assert how many of each there were.
    """
    gateways = []

    def build_gateway():
        gateways.append(gateway_factory())
        return gateways[-1]

    listeners = []
    real_listener = server.SupervisorListener

    def spy_listener(address, **kwargs):
        listeners.append(real_listener(address, **kwargs))
        return listeners[-1]

    monkeypatch.setattr(server, "build_backend", lambda name: FakeBackend())
    monkeypatch.setattr(server, "GatewayProcess", build_gateway)
    monkeypatch.setattr(server, "RelayProcess", FakeRelay)
    monkeypatch.setattr(server, "SupervisorListener", spy_listener)
    monkeypatch.setattr(server, "egress_proxy_for", lambda: None)
    monkeypatch.setattr(server, "gateway_bind_host_for_name", lambda name, proxy: "127.0.0.1")

    served: dict = {}

    def run() -> None:
        served["code"] = server.serve_clients("127.0.0.1:0")

    loop = threading.Thread(target=run, name="serve_clients", daemon=True)
    loop.start()
    for _ in range(200):
        if listeners:
            break
        time.sleep(0.01)
    assert listeners, "the listener was never bound"
    return loop, listeners, gateways, served


def test_the_server_downloads_images_before_it_starts_anything(monkeypatch):
    """So the first run shows the download, and not a failure at the first node."""
    built = []
    pulled = []

    def build_gateway():
        built.append(FakeGateway())
        return built[-1]

    def pull(images):
        pulled.append((list(images), [gateway.started for gateway in built]))

    monkeypatch.setattr(server, "pull_published_images", pull)
    loop, listeners, _gateways, _served = _serving_loop(monkeypatch, build_gateway)
    try:
        assert pulled == [([AGENT_RUNTIME_IMAGE], [False])]
    finally:
        for listener in listeners:
            listener.close()
        loop.join(timeout=10)


def test_the_gateway_is_the_servers_and_outlives_every_client_on_it(monkeypatch):
    """One gateway behind every session, started before the first client.

    The architecture makes the gateway install-lifetime (§3.4): a session is
    transient and the gateway is not. On a server that means one process for
    the run, so ending a session does not take the egress proxy and the secret
    store down with it, and a broken install is reported before anyone
    connects rather than once per client.
    """
    loop, listeners, gateways, served = _serving_loop(monkeypatch, FakeGateway)
    try:
        # Started before a single client existed.
        assert len(gateways) == 1, "a gateway per client, not one for the server"
        assert gateways[0].started is True
        assert gateways[0].closed is False

        port = listeners[0].port
        for prompt in ("first", "second"):
            client = SupervisorClient(transport=ClientSideRemoteTransport(f"127.0.0.1:{port}"))
            set_sink(None)
            client.start(node="solo")
            assert list(client.run_turn(prompt)) == [{"type": "notice", "text": "turn"}]
            client.close()
            # It served that client and is still there for the next one.
            assert gateways[0].closed is False, "a client leaving took the gateway with it"

        listeners[0].close()
        loop.join(timeout=30)
    finally:
        set_sink(None)
        for listener in listeners:
            listener.close()

    assert not loop.is_alive()
    assert served["code"] == EXIT_OK
    assert len(gateways) == 1
    # Both sessions registered on that one gateway, and both were revoked.
    assert len(gateways[0].sessions) == 2
    assert gateways[0].ended == 2
    # And it went when the server did.
    assert gateways[0].closed is True


def test_a_locked_keychain_is_unlocked_once_for_the_whole_server(monkeypatch):
    """The passphrase opens the store in the gateway, which outlives the client.

    So the second client is not asked again. This is the user-visible half of
    the gateway's lifetime: a per-client gateway would mean a per-client
    passphrase prompt, for a store that is already open.
    """

    class LockedGateway(FakeGateway):
        def __init__(self):
            super().__init__()
            self.unlocked = False
            self.asked = 0

        def needs_unlock(self, rid: int) -> bool:
            self.asked += 1
            return not self.unlocked

        def unlock(self, passphrase: str, rid: int) -> None:
            if passphrase != "right":
                raise EigenError("the keychain did not open with that passphrase")
            self.unlocked = True

    loop, listeners, gateways, served = _serving_loop(monkeypatch, LockedGateway)
    gateway = gateways[0]
    # The dialog's flag is what gates asking at all; a locked gateway with
    # nothing recorded as stored must not be asked either.
    set_system_settings(SystemSettings(secrets_stored=True))
    try:
        port = listeners[0].port

        # The first client finds it locked and unlocks it.
        first = SupervisorClient(transport=ClientSideRemoteTransport(f"127.0.0.1:{port}"))
        set_sink(None)
        first.transport.open()
        assert first.request("needs_unlock", {})["needed"] is True
        first.request("unlock", {"passphrase": "right"})
        first.request("start_session", {"node": "solo", "config": {}})
        first.close()

        # The second finds it already open, and is asked for nothing.
        second = SupervisorClient(transport=ClientSideRemoteTransport(f"127.0.0.1:{port}"))
        set_sink(None)
        second.transport.open()
        assert second.request("needs_unlock", {})["needed"] is False
        second.request("start_session", {"node": "solo", "config": {}})
        second.close()

        listeners[0].close()
        loop.join(timeout=30)
    finally:
        set_sink(None)
        set_system_settings(None)
        for listener in listeners:
            listener.close()

    assert not loop.is_alive()
    assert served["code"] == EXIT_OK
    assert gateway.asked == 2, "both clients asked; only the first was told yes"
    assert gateway.unlocked is True


class BlockingTurnBackend(FakeBackend):
    """A turn that holds until the test lets it finish."""

    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def run_turn(self, rid: int, prompt: str):
        self.prompts.append(prompt)
        self.entered.set()
        self.release.wait(20)
        # Several, because the first write to a departed client lands in a
        # kernel buffer and it is the next one that fails.
        for index in range(10):
            yield {"type": "notice", "text": f"event {index}"}


def _raw_client(port: int):
    """A client socket that can be dropped without ceremony."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    return sock, sock.makefile("rw", encoding="utf-8")


def _drop(sock, stream) -> None:
    """Close a raw client, descriptor and all.

    Both halves, in this order. ``makefile`` holds a reference of its own, so a
    socket closed while its file object is still open stays open — and a client
    that never actually left is not the thing these tests are about.
    """
    try:
        stream.close()
    except OSError:
        pass
    sock.close()


def _serve_one(listener, backend, gateway, served: dict):
    """Serve a single client on ``listener`` in a thread, as the loop would."""

    def serve() -> None:
        transport = listener.accept()
        served["supervisor"] = supervisor = Root(
            backend, transport=transport, gateway=gateway
        )
        served["code"] = supervisor.serve()

    thread = threading.Thread(target=serve, name="supervisor", daemon=True)
    thread.start()
    return thread


def test_a_stop_asked_for_while_idle_ends_the_session_through_its_own_teardown():
    """``request_stop`` is the whole of what a signal does to a session.

    It performs no teardown itself. It ends the wait, ``serve`` returns, and
    the teardown that has always run on the way out runs — runtime stopped,
    grant revoked, gateway closed, in that order.
    """
    listener = SupervisorListener("127.0.0.1:0")
    backend = FakeBackend()
    gateway = FakeGateway()
    served: dict = {}

    server = _serve_one(listener, backend, gateway, served)
    sock, stream = _raw_client(listener.port)
    try:
        stream.write('{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n')
        stream.flush()
        assert '"ok": true' in stream.readline()

        # The supervisor is now waiting for the next request, which is where a
        # signal usually finds it.
        served["supervisor"].request_stop()
        # The connection still carries a reason before it goes: interrupt ends
        # the read side only.
        assert json.loads(stream.readline())["type"] == "shutdown"
        server.join(timeout=30)
    finally:
        listener.close()
        _drop(sock, stream)

    assert not server.is_alive()
    assert served["code"] == EXIT_OK
    assert backend.stopped is True
    assert gateway.ended == 1
    assert gateway.closed is True


def test_a_stop_asked_for_mid_turn_waits_for_the_turn():
    """A turn in flight finishes, and its client gets all of it.

    This is the ordering the design asks for: the stop is noticed between
    requests, never inside one, so no event and no result is lost to it. Only
    then does the session end, by the same teardown as every other session.
    """
    listener = SupervisorListener("127.0.0.1:0")
    backend = BlockingTurnBackend()
    gateway = FakeGateway()
    served: dict = {}

    server = _serve_one(listener, backend, gateway, served)
    sock, stream = _raw_client(listener.port)
    try:
        stream.write('{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n')
        stream.flush()
        assert '"ok": true' in stream.readline()
        stream.write('{"rid": 2, "method": "run_turn", "params": {"prompt": "hi"}}\n')
        stream.flush()
        assert backend.entered.wait(20)

        # Asked to stop with the turn still running.
        served["supervisor"].request_stop()
        backend.release.set()

        # Every event the turn produced, then its result, then the notice.
        frames = []
        while True:
            frame = json.loads(stream.readline())
            frames.append(frame)
            if frame.get("type") == "shutdown":
                break
        server.join(timeout=30)
    finally:
        listener.close()
        _drop(sock, stream)

    assert not server.is_alive()
    assert served["code"] == EXIT_OK
    events = [f["event"]["text"] for f in frames if f.get("type") == "event"]
    assert events == [f"event {i}" for i in range(10)], "the turn was cut short"
    assert [f["type"] for f in frames[-2:]] == ["result", "shutdown"]
    # And the session ended the ordinary way.
    assert backend.stopped is True
    assert gateway.ended == 1
    assert gateway.closed is True


def test_a_client_that_dies_mid_turn_leaves_its_session_running(monkeypatch):
    """A client going away is a detach, and the work does not notice.

    A supervisor on a pipe has exactly one client and dies with it. A listening
    one keeps its session instead: the turn the departed client asked for runs
    to its end, and the next client attaches to that same session rather than
    waiting for it or starting a second one.
    """
    backends = []

    def build_backend(name: str) -> FakeBackend:
        backends.append(BlockingTurnBackend() if not backends else FakeBackend())
        return backends[-1]

    listeners = []
    real_listener = server.SupervisorListener

    def spy_listener(address, **kwargs):
        listeners.append(real_listener(address, **kwargs))
        return listeners[-1]

    monkeypatch.setattr(server, "build_backend", build_backend)
    monkeypatch.setattr(server, "GatewayProcess", FakeGateway)
    monkeypatch.setattr(server, "RelayProcess", FakeRelay)
    monkeypatch.setattr(server, "SupervisorListener", spy_listener)
    # The fake gateway listens on no port for a real proxy to reach.
    monkeypatch.setattr(server.EgressProxy, "require_gateway_reachable", lambda self: None)

    served = {}

    def run() -> None:
        served["code"] = server.serve_clients("127.0.0.1:0")

    loop = threading.Thread(target=run, name="serve_clients", daemon=True)
    loop.start()
    try:
        for _ in range(200):
            if listeners:
                break
            time.sleep(0.01)
        assert listeners, "the listener was never bound"
        port = listeners[0].port

        sock, stream = _raw_client(port)
        stream.write('{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n')
        stream.flush()
        assert '"ok": true' in stream.readline()
        stream.write('{"rid": 2, "method": "run_turn", "params": {"prompt": "doomed"}}\n')
        stream.flush()
        assert backends[0].entered.wait(20)

        # The client vanishes with a turn in flight.
        _drop(sock, stream)
        backends[0].release.set()

        # The next client reaches the supervisor at once — it is not queued
        # behind the session the departed client left running — and attaches to
        # that same session rather than being given a second one.
        client = SupervisorClient(transport=ClientSideRemoteTransport(f"127.0.0.1:{port}"))
        set_sink(None)
        client.connect()
        caught_up = client.request("attach", {"after": 0})
        assert len(backends) == 1, "the session was replaced instead of attached to"
        # The turn its first client never saw the end of is in the record this
        # one is caught up from.
        assert any(
            frame.get("type") == "event" for frame in caught_up["events"]
        ), "the turn's events were not kept for whoever attached next"
        client.close()

        listeners[0].close()
        loop.join(timeout=30)
    finally:
        set_sink(None)
        for listener in listeners:
            listener.close()

    assert not loop.is_alive()
    assert served["code"] == EXIT_OK
    # One session throughout: the second client attached to the first client's
    # rather than being given a backend, a runtime and a workspace of its own.
    assert len(backends) == 1
    # And it is torn down once, by the server on its way out, rather than by
    # either client leaving.
    assert backends[0].stopped is True


@pytest.mark.skipif(pty is None, reason="no POSIX terminal to type into")
def test_the_quit_key_stops_the_server_the_way_a_signal_does():
    """``q`` is a second way to ask, not a second way to stop.

    It reaches the same ``request_stop`` a signal reaches, so the teardown is
    the one that has always run. Typed into a real terminal, because whether
    a keystroke arrives at all is a property of the terminal's mode rather
    than of the code reading it.
    """
    primary, secondary = pty.openpty()
    asked = threading.Event()
    real_stdin = sys.stdin
    try:
        sys.stdin = os.fdopen(secondary, "r")
        before = termios.tcgetattr(sys.stdin.fileno())
        with server._QuitKey(asked.set) as key:
            assert key.armed is True, "a terminal was there and the key was not armed"
            # Echo and line buffering are off, or a single key would wait for
            # Enter and be printed into the middle of the server's output.
            during = termios.tcgetattr(sys.stdin.fileno())
            assert not during[3] & termios.ECHO
            assert not during[3] & termios.ICANON
            # And Ctrl-C still becomes a signal rather than arriving here as a
            # byte: cbreak leaves ISIG on, which is what keeps the two ways to
            # stop from taking each other away.
            assert during[3] & termios.ISIG

            os.write(primary, b"q")
            assert asked.wait(10), "the quit key was never read"

        # The terminal is handed back as it was found.
        assert termios.tcgetattr(sys.stdin.fileno()) == before
    finally:
        sys.stdin.close()
        sys.stdin = real_stdin
        os.close(primary)


@pytest.mark.skipif(pty is None, reason="no POSIX terminal to type into")
def test_the_quit_key_is_not_armed_without_a_terminal():
    """A server under a service manager has nobody to type, and SIGTERM to stop it.

    Arming anyway would read the process's input — which for a supervisor
    started with its stdin from a file is somebody else's data.
    """
    asked = threading.Event()
    real_stdin = sys.stdin
    try:
        sys.stdin = open(os.devnull, "r")
        with server._QuitKey(asked.set) as key:
            assert key.armed is False
        assert not asked.is_set()
    finally:
        sys.stdin.close()
        sys.stdin = real_stdin


def test_a_gateway_that_will_not_start_stops_the_server_before_it_serves(monkeypatch):
    """Only a departed client lets the loop go on to the next one.

    Anything else is this process saying it cannot serve — here a gateway that
    will not start, which is a broken install rather than a broken session.
    Carrying on would turn one loud failure into one failure per client, each
    looking like that client's problem.

    And it is said *before* the first client, because the gateway is the
    server's rather than the session's: no client has to connect for a broken
    install to report itself, which is the point of starting it up front.
    """

    class UnstartableGateway(FakeGateway):
        def start(self, bind_host: str = "127.0.0.1") -> None:
            raise GatewayClientError("failed to start gateway worker: no such file")

    listeners = []
    real_listener = server.SupervisorListener

    def spy_listener(address, **kwargs):
        listeners.append(real_listener(address, **kwargs))
        return listeners[-1]

    monkeypatch.setattr(server, "build_backend", lambda name: FakeBackend())
    monkeypatch.setattr(server, "GatewayProcess", UnstartableGateway)
    monkeypatch.setattr(server, "SupervisorListener", spy_listener)

    outcome: dict = {}

    def run() -> None:
        try:
            outcome["code"] = server.serve_clients("127.0.0.1:0")
        except EigenError as e:
            outcome["raised"] = str(e)

    loop = threading.Thread(target=run, name="serve_clients", daemon=True)
    loop.start()
    try:
        # No client is connected, and none needs to be: the loop is expected to
        # give up on its own, on the gateway it could not start.
        loop.join(timeout=30)
    finally:
        for listener in listeners:
            listener.close()

    assert not loop.is_alive()
    assert "code" not in outcome, "the loop swallowed a failure that was not the client's"
    assert "failed to start gateway worker" in outcome.get("raised", "")


def test_a_client_hears_where_the_supervisor_went():
    """A dropped connection is not an exit code, and must not read as one."""
    listener = SupervisorListener("127.0.0.1:0")
    transport = ClientSideRemoteTransport(f"127.0.0.1:{listener.port}")
    transport.open()
    client = SupervisorClient(transport=transport)

    # Said before the accept, because the listener waits to hear what a
    # connection is before it hands one out — every client here speaks first.
    transport.send({"rid": 1, "method": "status", "params": {}})
    accepted = listener.accept()
    assert accepted is not None
    # And then the supervisor end goes, without answering.
    accepted.close()
    listener.close()

    with pytest.raises(EigenError) as caught:
        client.request("status", {})

    assert f"127.0.0.1:{listener.port}" in str(caught.value)
    transport.close()


def test_supervisor_treats_an_unknown_error_as_fatal():
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
        ]
    )
    backend = UnknownFailBackend()

    code = Root(backend, transport=transport, gateway=FakeGateway()).serve()

    assert code == EXIT_FATAL
    assert backend.stopped is True
    assert transport.sent[1]["fatal"] is True
    assert transport.sent[1]["rid"] == 2
    assert transport.sent[1]["ok"] is False
    assert transport.sent[1]["code"] == "dispatcher.unexpected"
