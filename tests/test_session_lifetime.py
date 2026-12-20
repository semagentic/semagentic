"""A session belongs to the server, not to the client watching it.

The client is a view. Closing a tab detaches that view and does nothing else:
the runtime keeps its history, a turn in flight runs to its end, and the next
tab attaches to the same session and carries on from where the last one left
off. Nothing here waits for a client to release a session, because nothing
holds one.

These drive the real `serve_clients` loop over a real listener, because what is
under test is the seam between connections rather than anything inside one.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.runtime.errors import EXIT_OK  # noqa: E402
from semagentic.root import server  # noqa: E402
from semagentic.supervisor.settings import (  # noqa: E402
    config_path,
    semagentic_home,
    system_settings,
)
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.supervisor.relay_process import RelayProcess  # noqa: E402
from semagentic.supervisor.channel_store import read_channel_config, read_channel_state, write_channel_config, write_channel_state  # noqa: E402

from test_supervisor_transport import FakeBackend, FakeGateway  # noqa: E402
from test_websocket_transport import BrowserLikeClient  # noqa: E402


class _Server:
    """The supervisor's serving loop, on a listener this can reach."""

    def __init__(self, monkeypatch, **serve_options):
        self.serve_options = serve_options
        self.backends: list = []
        self.listeners: list = []
        self.served: dict = {}
        real_listener = server.SupervisorListener

        def build_backend(name: str) -> FakeBackend:
            self.backends.append(FakeBackend())
            return self.backends[-1]

        def spy_listener(address, **kwargs):
            self.listeners.append(real_listener(address, **kwargs))
            return self.listeners[-1]

        monkeypatch.setattr(server, "build_backend", build_backend)
        monkeypatch.setattr(server, "GatewayProcess", FakeGateway)
        monkeypatch.setattr(server, "SupervisorListener", spy_listener)
        # The fake gateway listens on no port for a real proxy to reach.
        monkeypatch.setattr(server.EgressProxy, "require_gateway_reachable", lambda self: None)
        # The server starts a relay beside the gateway. Faked unless the test
        # already put its own in place, so no test reads the real keychain.
        if server.RelayProcess is RelayProcess:
            monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)

        self.thread = threading.Thread(target=self._run, name="serve_clients", daemon=True)
        self.thread.start()
        for _ in range(400):
            if self.listeners:
                break
            time.sleep(0.01)
        assert self.listeners, "the listener was never bound"

    def _run(self) -> None:
        self.served["code"] = server.serve_clients("127.0.0.1:0", **self.serve_options)

    @property
    def listener(self):
        return self.listeners[0]

    def tab(self) -> BrowserLikeClient:
        """A browser tab on this supervisor, handshake completed."""
        client = BrowserLikeClient(self.listener.port, self.listener.token)
        assert client.upgraded, client.status
        return client

    def stop(self) -> None:
        self.listener.close()
        self.thread.join(timeout=30)


class FakeRelayProcess:
    instances = []

    def __init__(self, command=None, on_event=None):
        self.command = command
        self.on_event = on_event
        self.started = False
        self.closed = False
        self.configured = []
        self.sent = []
        self.unlocks = []
        # What the relay's first frame would report. Set before the server
        # starts it, to stand in for a passphrase-locked store.
        self.locked_store = False
        FakeRelayProcess.instances.append(self)

    def start(self) -> None:
        self.started = True

    def is_running(self) -> bool:
        return self.started and not self.closed

    def locked(self) -> bool:
        return self.is_running() and self.locked_store

    def configure(self, specs, *, cursors, proxies, chat_socket="") -> bool:
        self.configured.append((specs, cursors, proxies))
        return True

    def unlock(self, passphrase: str) -> bool:
        self.unlocks.append(passphrase)
        if self.is_running():
            self.locked_store = False
        return self.is_running()

    def send(self, message) -> bool:
        self.sent.append(message)
        return True

    def close(self) -> None:
        self.closed = True


def _close(tab: BrowserLikeClient) -> None:
    """Close a tab the way closing a browser tab closes it: the socket goes."""
    try:
        tab.reader.close()
    except Exception:
        pass
    tab.sock.close()


def _start_session(tab: BrowserLikeClient, rid: int = 1) -> dict:
    tab.send_json({"id": rid, "method": "start_session", "params": {"node": "solo", "config": {}}})
    reply = tab.read_json()
    assert reply["ok"] is True, reply
    return reply



class _RecordingProxy:
    """A proxy with nothing to start, that records being closed."""

    managed = False

    def __init__(self):
        self.closed = False

    def require_gateway_reachable(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _RelayThatFailsToClose(FakeRelayProcess):
    def close(self) -> None:
        raise RuntimeError("relay would not stop")


def test_a_shutdown_step_that_fails_does_not_skip_the_proxy(monkeypatch, capsys):
    """The proxy is the last step of shutdown and outlives the process if skipped.

    Its container and session networks are Docker's, so a server that exits
    without closing it leaves them running with nothing left to remove them.
    """
    proxy = _RecordingProxy()
    monkeypatch.setattr(server, "egress_proxy_for", lambda: proxy)
    monkeypatch.setattr(server, "RelayProcess", _RelayThatFailsToClose)
    srv = _Server(monkeypatch)
    srv.stop()

    assert srv.served["code"] == EXIT_OK
    assert proxy.closed is True
    assert "relay would not stop" in capsys.readouterr().err


def test_closing_a_tab_leaves_the_session_running(monkeypatch):
    """The reported case: a session started, never chatted with, tab closed.

    The next tab is served straight away. It is not queued behind a session
    nobody is watching, and there is nothing for anyone to press Stop on.
    """
    srv = _Server(monkeypatch)
    try:
        first = srv.tab()
        _start_session(first)
        _close(first)

        # Served at once, on the same listener, with no session to wait out.
        second = srv.tab()
        second.sock.settimeout(10)
        second.send_json({"id": 1, "method": "attach", "params": {"after": 0}})
        caught_up = second.read_json()
        assert caught_up["ok"] is True, caught_up
        _close(second)
    finally:
        srv.stop()

    assert srv.served["code"] == EXIT_OK
    # One session throughout: the second tab attached rather than being given a
    # runtime of its own, and the first tab leaving tore nothing down.
    assert len(srv.backends) == 1
    assert srv.backends[0].stopped is True  # by the server, on its way out


def test_a_new_tab_is_caught_up_on_what_it_missed(monkeypatch):
    """It picks up where the last tab left off, rather than at an empty page."""
    srv = _Server(monkeypatch)
    try:
        first = srv.tab()
        _start_session(first)
        first.send_json({"id": 2, "method": "run_turn", "params": {"prompt": "hello"}})
        assert first.read_json()["event"] == {"type": "notice", "text": "turn"}
        assert first.read_json()["result"] == {"done": True}
        _close(first)

        second = srv.tab()
        second.sock.settimeout(10)
        second.send_json({"id": 1, "method": "attach", "params": {"after": 0}})
        caught_up = second.read_json()["result"]

        # The turn the first tab ran is in the record the second is given.
        events = [f["event"] for f in caught_up["events"] if f.get("type") == "event"]
        assert {"type": "notice", "text": "turn"} in events
        # Including what was asked. A transcript of answers with nothing they
        # answer is not one, and the prompt was a request rather than anything
        # the supervisor sent, so it is only there if it was recorded on purpose.
        assert {"type": "prompt", "text": "hello"} in events
        # And the session it attached to is the one that was already started.
        assert caught_up["started"] is True
        _close(second)
    finally:
        srv.stop()

    assert len(srv.backends) == 1


def test_leaving_a_view_and_coming_back_redraws_the_same_conversation(monkeypatch):
    """The editor's other tabs replace the chat panel, and it is drawn afresh.

    The record is the seam's and outlives every panel that draws it, so a page
    coming back to a chat asks the same question a new tab asks — and asking
    twice must answer the same both times. Nothing is kept in the page to redraw
    from, which is why this has to hold.
    """
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        _start_session(tab)
        tab.send_json({"id": 2, "method": "run_turn", "params": {"prompt": "hello"}})
        assert tab.read_json()["event"] == {"type": "notice", "text": "turn"}
        assert tab.read_json()["result"] == {"done": True}

        # Opening another editor tab, then coming back to the chat.
        tab.send_json({"id": 3, "method": "attach", "params": {"after": 0}})
        first_look = tab.read_json()["result"]
        tab.send_json({"id": 4, "method": "attach", "params": {"after": 0}})
        second_look = tab.read_json()["result"]

        assert first_look["events"] == second_look["events"]
        assert {"type": "prompt", "text": "hello"} in [
            f["event"] for f in second_look["events"] if f.get("type") == "event"
        ]
        # Reading the record does not add to it. Otherwise switching tabs would
        # grow the transcript by one copy of itself each time.
        assert second_look["next"] == first_look["next"]
        _close(tab)
    finally:
        srv.stop()


def test_attaching_says_which_install_this_is(monkeypatch):
    """One answer for every session, so it is given once at the door.

    The page shows where the graph and every node's files live, and it shows it
    whether or not a session has ever started — so it cannot come from a
    session's status.
    """
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "attach", "params": {"after": 0}})
        caught_up = tab.read_json()["result"]

        assert caught_up["started"] is False
        assert caught_up["home"] == str(semagentic_home())
        assert caught_up["system_settings"]["auto_save_interval_seconds"] == 5.0
        assert "workflow_run_history_limit" not in caught_up["system_settings"]
        assert caught_up["system_settings"]["channel_message_max_chars"] == 8000
        _close(tab)
    finally:
        srv.stop()


def test_server_configures_relay_from_channel_install_state(monkeypatch):
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    write_channel_config(ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN"}))
    write_channel_state("telegram", {"cursor": "48211"})

    srv = _Server(monkeypatch)
    try:
        # The relay runs from server startup, but a configured channel is not
        # enough on its own: it is given no channel until the operator has
        # started the server.
        tab = srv.tab()
        relay = FakeRelayProcess.instances[0]
        assert relay.started is True
        assert all(specs == [] for specs, _cursors, _proxies in relay.configured)
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True

        specs, cursors, proxies = relay.configured[-1]
        assert [spec.channel for spec in specs] == ["telegram"]
        assert [spec.provider_hosts for spec in specs] == [("api.telegram.org",)]
        assert cursors == {"telegram": "48211"}
        assert set(proxies) == {"telegram"}
        _close(tab)
    finally:
        srv.stop()

    assert FakeRelayProcess.instances[0].closed is True


def test_only_confirmed_tasks_can_start_with_bash(monkeypatch):
    from support import declare_graph
    from semagentic.root.unattended import last_start
    from semagentic.supervisor.workspace import open_graph

    declare_graph({"solo": {"can_interact": True}}, defaults={"allowed_tools": ["Emit", "Bash"]})
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {"confirmed_bash": ["other"]}})
        assert _reply(tab, 1)["problem_details"][0]["code"] == "bash_unconfirmed"
        assert last_start() is None
        tab.send_json({"id": 2, "method": "start_server", "params": {"confirmed_bash": ["solo", "other"]}})
        assert _reply(tab, 2)["ok"] is True
        assert last_start()["confirmed_bash"] == ["solo"]

        graph = open_graph()
        graph["nodes"][0]["spec"]["config"] = {"disallowed_tools": ["Bash"]}
        tab.send_json({"id": 3, "method": "save_graph", "params": graph})
        assert _reply(tab, 3)["ok"] is True
        graph["nodes"][0]["spec"]["config"] = {}
        tab.send_json({"id": 4, "method": "save_graph", "params": graph})
        assert _reply(tab, 4)["code"] == "supervisor.workspace.review_required"
        _close(tab)
    finally:
        srv.stop()


@pytest.mark.parametrize("confirmed, active", [((), False), (("solo",), True)])
def test_unattended_start_only_resumes_confirmed_shell_grants(monkeypatch, confirmed, active):
    from support import declare_graph
    from semagentic.root.unattended import remember_running

    declare_graph({"solo": {"can_interact": True, "config": {"allowed_tools": ["Emit", "Bash"]}}})
    remember_running(True, confirmed_bash=confirmed)
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    srv = _Server(monkeypatch, start=True)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "list_jobs", "params": {}})
        assert _reply(tab, 1)["result"]["active"] is active
        _close(tab)
    finally:
        srv.stop()


def test_unattended_start_and_stop_are_reflected_in_the_status_file(monkeypatch, tmp_path):
    from semagentic.root.unattended import remember_running
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True}})
    remember_running(True)
    path = tmp_path / "status.json"
    writers = []
    status_writer = server.StatusWriter

    def record_writer(path, snapshot):
        writer = status_writer(path, snapshot)
        writers.append(writer)
        return writer

    monkeypatch.setattr(server, "StatusWriter", record_writer)
    srv = _Server(monkeypatch, start=True, status_file=str(path))
    tab = srv.tab()
    try:
        tab.send_json({"id": 1, "method": "list_jobs", "params": {}})
        assert _reply(tab, 1)["result"]["active"] is True
        status = json.loads(path.read_text(encoding="utf-8"))
        assert status["server_running"] is status["workflow_running"] is True
        assert status["input"] == "chat_server"

        tab.send_json({"id": 2, "method": "stop_server", "params": {}})
        assert _reply(tab, 2)["result"]["active"] is False
        writers[0].write()
        status = json.loads(path.read_text(encoding="utf-8"))
        assert status["server_running"] is status["workflow_running"] is False
        assert status["input"] == ""
    finally:
        _close(tab)
        srv.stop()
    assert not path.exists()


def test_default_input_starts_builtin_chat_and_leaves_configured_telegram_off(monkeypatch):
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    write_channel_config(ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN"}))
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        specs, _, _ = FakeRelayProcess.instances[0].configured[-1]
        assert [(s.channel, s.builtin) for s in specs] == [("chat_server", True)]
        tab.send_json({"id": 2, "method": "get_channel", "params": {"channel": "telegram"}})
        assert tab.read_json()["result"]["running"] is False
        _close(tab)
    finally:
        srv.stop()


def test_a_workflow_is_not_started_until_the_sources_its_tasks_need_are_here(monkeypatch):
    from support import declare_graph

    from semagentic.supervisor.workspace import node_source_dir

    declare_graph({"solo": {"can_interact": True, "sources": [{"name": "docs"}]}})
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        refused = tab.read_json()
        assert refused["ok"] is False
        assert [(detail["code"], detail["params"]) for detail in refused["problem_details"]] == [
            ("source_missing", {"task": "solo", "source": "docs"}),
        ]

        folder = node_source_dir("solo") / "docs"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "guide.md").write_text("The guide.\n", encoding="utf-8")
        tab.send_json({"id": 2, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        _close(tab)
    finally:
        srv.stop()


class LockedRelayProcess(FakeRelayProcess):
    """A relay whose store is passphrase-locked when it starts."""

    def start(self) -> None:
        if not self.is_running():
            self.locked_store = True
        super().start()


@pytest.mark.parametrize("start_method, stop_method", [
    ("start_server", "stop_server"),
    ("start_workflow", "stop_workflow"),
])
def test_one_unlock_at_attach_opens_gateway_and_relay(monkeypatch, start_method, stop_method):
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", LockedRelayProcess)
    gateway_unlocks = []
    monkeypatch.setattr(
        FakeGateway, "unlock", lambda self, passphrase, rid: gateway_unlocks.append(passphrase), raising=False,
    )
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        relay = FakeRelayProcess.instances[0]
        # The gateway's store needs nothing here, so it is the relay's that
        # makes the client prompt.
        tab.send_json({"id": 1, "method": "needs_unlock", "params": {}})
        assert tab.read_json()["result"] == {"needed": True}
        tab.send_json({"id": 2, "method": "unlock", "params": {"passphrase": "test-passphrase"}})
        assert tab.read_json()["result"] == {"unlocked": True}
        assert gateway_unlocks == ["test-passphrase"]
        assert relay.unlocks == ["test-passphrase"]
        tab.send_json({"id": 3, "method": "needs_unlock", "params": {}})
        assert tab.read_json()["result"] == {"needed": False}

        # Starting, stopping and starting again reconfigures the same relay
        # and asks for nothing more.
        tab.send_json({"id": 4, "method": start_method, "params": {}})
        assert tab.read_json()["result"] == {"active": True}
        assert relay.configured[-1][0][0].channel == "telegram"
        tab.send_json({"id": 5, "method": stop_method, "params": {}})
        assert tab.read_json()["result"]["active"] is False
        assert relay.configured[-1][0] == []
        tab.send_json({"id": 6, "method": start_method, "params": {}})
        assert tab.read_json()["result"] == {"active": True}
        assert relay.closed is False
        assert relay.unlocks == ["test-passphrase"]
        assert len(FakeRelayProcess.instances) == 1
        _close(tab)
    finally:
        srv.stop()


def test_rejected_passphrase_is_not_forwarded_to_relay(monkeypatch):
    from support import declare_graph
    from semagentic.runtime.errors import GatewayClientError

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", LockedRelayProcess)
    def reject_unlock(self, passphrase, rid):
        raise GatewayClientError("incorrect keychain passphrase")
    monkeypatch.setattr(FakeGateway, "unlock", reject_unlock, raising=False)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "unlock", "params": {"passphrase": "wrong"}})
        assert tab.read_json()["ok"] is False
        assert FakeRelayProcess.instances[0].unlocks == []
        _close(tab)
    finally:
        srv.stop()


def test_workflow_does_not_start_on_a_locked_keychain(monkeypatch):
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", LockedRelayProcess)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        reply = tab.read_json()
        assert reply["ok"] is False
        assert reply["code"] == "root.server.keychain_locked"
        assert all(specs == [] for specs, _cursors, _proxies in FakeRelayProcess.instances[0].configured)
        _close(tab)
    finally:
        srv.stop()


def test_new_secrets_passphrase_is_given_to_the_relay(monkeypatch):
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    monkeypatch.setattr(FakeGateway, "set_secrets", lambda self, values, passphrase, rid: True, raising=False)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({
            "id": 1, "method": "set_secrets",
            "params": {"values": {"TELEGRAM_BOT_TOKEN": "t"}, "passphrase": "rotated"},
        })
        assert tab.read_json()["ok"] is True
        assert FakeRelayProcess.instances[0].unlocks == ["rotated"]
        _close(tab)
    finally:
        srv.stop()


def test_telegram_workflow_creates_channel_and_receives_private_invite(monkeypatch):
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    assert read_channel_config("telegram") is None
    FakeRelayProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 0, "method": "get_channel", "params": {"channel": "telegram"}})
        assert tab.read_json()["result"]["running"] is False
        assert read_channel_config("telegram") is None
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        assert read_channel_config("telegram").secret_key == "TELEGRAM_BOT_TOKEN"
        assert FakeRelayProcess.instances[0].configured[-1][0][0].channel == "telegram"
        tab.send_json({"id": 2, "method": "get_channel", "params": {"channel": "telegram"}})
        assert tab.read_json()["result"]["running"] is True

        tab.send_json({"id": 3, "method": "create_channel_invite", "params": {"channel": "telegram", "label": "Unit 4B"}})
        invite = tab.read_json()
        assert invite["unlogged"] is True
        assert invite["result"]["code"]
        tab.send_json({"id": 4, "method": "attach", "params": {}})
        assert invite["result"]["code"] not in json.dumps(tab.read_json()["result"])

        tab.send_json({"id": 5, "method": "stop_server", "params": {}})
        assert tab.read_json()["result"]["active"] is False
        assert FakeRelayProcess.instances[0].configured[-1][0] == []
        tab.send_json({"id": 6, "method": "get_channel", "params": {"channel": "telegram"}})
        assert tab.read_json()["result"]["running"] is False
        _close(tab)
    finally:
        srv.stop()


def test_stop_telegram_workflow_ends_running_chat(monkeypatch):
    from support import declare_graph
    from semagentic.relay.message import InboundMessage
    from semagentic.root.conversations import ConversationSupervisors
    from test_root_conversations import FakeProcess

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",)))
    FakeRelayProcess.instances = []
    FakeProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    monkeypatch.setattr(
        server, "ConversationSupervisors",
        lambda **kwargs: ConversationSupervisors(process_factory=FakeProcess, **kwargs),
    )
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        relay = FakeRelayProcess.instances[0]
        relay.on_event(InboundMessage("telegram", "chat", "123", "message-1", "hello").to_wire())
        assert len(FakeProcess.instances) == 1

        tab.send_json({"id": 2, "method": "stop_server", "params": {}})
        reply = tab.read_json()
        while reply.get("type") == "job":
            reply = tab.read_json()
        assert reply["result"]["active"] is False
        assert relay.configured[-1][0] == []
        _close(tab)
    finally:
        srv.stop()


def test_browser_can_watch_and_reattach_to_a_telegram_job(monkeypatch):
    from support import declare_graph
    from semagentic.relay.message import InboundMessage
    from semagentic.root.conversations import ConversationSupervisors
    from test_root_conversations import FakeProcess

    declare_graph({"solo": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",)))
    FakeRelayProcess.instances = []
    FakeProcess.instances = []
    monkeypatch.setattr(server, "RelayProcess", FakeRelayProcess)
    monkeypatch.setattr(
        server, "ConversationSupervisors",
        lambda **kwargs: ConversationSupervisors(process_factory=FakeProcess, **kwargs),
    )
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        FakeRelayProcess.instances[0].on_event(
            InboundMessage("telegram", "chat", "123", "message-1", "hello", "@ada").to_wire()
        )
        prompt = tab.read_json()
        assert prompt["type"] == "job"
        assert prompt["event"]["type"] == "workflow_prompt"
        assert prompt["sender_label"] == "@ada"
        assert tab.read_json()["event"]["type"] == "channel_notice"
        FakeProcess.instances[0].on_event({"type": "workflow_event", "event": {
            "type": "event", "event": {"type": "agent_started", "node": "solo"},
        }})
        assert tab.read_json()["event"]["type"] == "agent_started"

        tab.send_json({"id": 2, "method": "list_jobs", "params": {}})
        snapshot = tab.read_json()["result"]
        assert snapshot["active"] is True
        assert len(snapshot["jobs"]) == 1
        job = snapshot["jobs"][0]
        assert job["job_id"] == prompt["job_id"]
        assert [event["type"] for event in job["events"]] == ["workflow_prompt", "channel_notice", "agent_started"]

        reattached = srv.tab()
        reattached.send_json({"id": 3, "method": "list_jobs", "params": {}})
        assert reattached.read_json()["result"]["jobs"][0]["job_id"] == job["job_id"]
        reattached.send_json({"id": 4, "method": "stop_server", "params": {}})
        frames = [reattached.read_json(), reattached.read_json()]
        # Stopping the server suspends the channel conversation.
        assert any(frame.get("type") == "job" and frame.get("status") == "frozen" for frame in frames)
        assert any(frame.get("type") == "result" and frame.get("result", {}).get("active") is False for frame in frames)
        _close(reattached)
        _close(tab)
    finally:
        srv.stop()


def test_test_tab_can_get_voice_rates_before_starting_the_server(monkeypatch):
    from support import declare_graph
    from semagentic.runtime.live_providers import live_provider_class

    model = "gemini-3.8-live"
    declare_graph({"solo": {"can_interact": True, "config": {"model": model}}})
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "call_info", "params": {"node": "solo"}})
        provider = live_provider_class(model)
        assert _reply(tab, 1)["result"] == {
            "node": "solo", "input_rate": provider.input_rate, "output_rate": provider.output_rate,
        }
        tab.send_json({"id": 2, "method": "call_info", "params": {}})
        assert _reply(tab, 2)["code"] == "root.server.unknown_voice_model"
        _close(tab)
    finally:
        srv.stop()


def test_only_channel_messages_start_workflow_jobs_and_stream_updates_to_the_editor(monkeypatch):
    from support import declare_graph
    from semagentic.relay.message import InboundMessage
    from semagentic.root.conversations import ConversationSupervisors
    from test_root_conversations import FakeProcess

    declare_graph({"solo": {"can_interact": True}})
    FakeProcess.instances = []
    monkeypatch.setattr(
        server, "ConversationSupervisors",
        lambda **kwargs: ConversationSupervisors(process_factory=FakeProcess, **kwargs),
    )
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert tab.read_json()["ok"] is True
        tab.send_json({"id": 2, "method": "run_graph",
                       "params": {"job_id": "job-a", "inputs": {"solo:input": "hello"}}})
        refused = _reply(tab, 2)
        assert not refused["ok"] and refused["code"] == "root.server.channel_input_required"
        for i, method in enumerate(("start_call", "end_call", "call_info"), 5):
            tab.send_json({"id": i, "method": method, "params": {"job_id": "job-a"}})
            assert not _reply(tab, i)["ok"]
        assert not FakeProcess.instances
        FakeRelayProcess.instances[-1].on_event(InboundMessage("chat_server", "guest", "guest", "1", "hello").to_wire())
        prompt = tab.read_json()
        assert prompt["type"] == "job"
        assert prompt["job_id"].startswith("chat_server:")
        assert prompt["channel"] == "chat_server"
        assert prompt["event"]["type"] == "workflow_prompt"
        assert FakeProcess.instances[0].requests[0]["params"]["inputs"] == {"solo:input": ["hello"]}
        assert len(FakeProcess.instances[0].rids) == 1
        assert tab.read_json()["event"]["type"] == "channel_notice"
        FakeProcess.instances[0].on_event({"type": "workflow_event", "event": {
            "type": "event", "event": {"type": "output", "output": {"text": "Welcome"}},
        }})
        assert tab.read_json()["event"]["output"]["text"] == "Welcome"
        assert FakeRelayProcess.instances[-1].sent[-1].text == "Welcome"

        FakeProcess.instances[0].on_event({"type": "workflow_event", "event": {
            "type": "event", "event": {"type": "pass_complete", "result": {"nodes": []}},
        }})
        done = tab.read_json()
        assert done["event"]["type"] == "pass_complete"
        assert done["status"] == "waiting_for_input"

        tab.send_json({"id": 3, "method": "end_workflow", "params": {"job_id": prompt["job_id"]}})
        frames = [tab.read_json(), tab.read_json()]
        assert any(frame.get("type") == "job" and frame.get("status") == "ended" for frame in frames)

        tab.send_json({"id": 4, "method": "run_graph",
                       "params": {"job_id": "job-a", "inputs": {"solo:input": "again"}}})
        refused = tab.read_json()
        assert refused["id"] == 4 and refused["ok"] is False
        _close(tab)
    finally:
        srv.stop()


def _reply(tab, request_id):
    """The answer to request ``request_id``, past any updates pushed before it."""
    for _ in range(50):
        frame = tab.read_json()
        if frame.get("id") == request_id:
            return frame
    raise AssertionError(f"no answer to request {request_id}")


def test_time_zone_offsets_are_standard_and_do_not_activate_the_workflow(monkeypatch):
    srv = _Server(monkeypatch)
    tab = srv.tab()
    try:
        tab.send_json({"id": 1, "method": "time_zone_offsets", "params": {"timezones": [
            "America/Los_Angeles", "America/Los_Angeles", "Asia/Kathmandu", "UTC", "Mars/Olympus_Mons",
        ]}})
        reply = _reply(tab, 1)
        assert reply["ok"] is True
        assert reply["result"]["offsets"] == {"America/Los_Angeles": -480, "Asia/Kathmandu": 345, "UTC": 0}
        assert "not a time zone" in reply["result"]["problems"]["Mars/Olympus_Mons"]

        tab.send_json({"id": 2, "method": "list_jobs", "params": {}})
        jobs = _reply(tab, 2)["result"]
        assert jobs["active"] is False
        assert jobs["jobs"] == []
    finally:
        _close(tab)
        srv.stop()


@pytest.mark.parametrize("names", [None, "UTC", [42]])
def test_time_zone_offsets_reject_an_invalid_name_list(monkeypatch, names):
    srv = _Server(monkeypatch)
    tab = srv.tab()
    try:
        tab.send_json({"id": 1, "method": "time_zone_offsets", "params": {"timezones": names}})
        reply = _reply(tab, 1)
        assert reply["ok"] is False
        assert "list of time-zone names" in str(reply)
    finally:
        _close(tab)
        srv.stop()


def test_a_scheduled_task_runs_on_its_schedule_beside_a_chat(monkeypatch):
    from support import declare_graph
    from semagentic.relay.message import InboundMessage
    from semagentic.root.conversations import ConversationSupervisors
    from test_root_conversations import FakeProcess

    declare_graph({
        "solo": {"can_interact": True, "uses_files_from": ["digest"], "listens_to": ["digest:finish_turn"]},
        "digest": {"config": {"allowed_tools": ["PublishFiles"]},
                   "schedules": [{"name": "daily", "repeat": "day", "at": "07:00", "timezone": "UTC"}]},
    }, input="chat_server")
    FakeProcess.instances = []
    monkeypatch.setattr(
        server, "ConversationSupervisors",
        lambda **kwargs: ConversationSupervisors(process_factory=FakeProcess, **kwargs),
    )
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        assert _reply(tab, 1)["ok"] is True

        tab.send_json({"id": 2, "method": "list_schedules", "params": {}})
        listed = _reply(tab, 2)["result"]["schedules"]
        assert [(row["name"], row["task"], row["armed"]) for row in listed] == [("daily", "digest", True)]
        assert listed[0]["next"] is not None

        tab.send_json({"id": 3, "method": "run_schedule_now", "params": {"name": "daily"}})
        assert _reply(tab, 3)["result"] == {"started": True}
        params = FakeProcess.instances[0].requests[0]["params"]
        assert params["inputs"] == {}
        assert params["chain"] == "digest"
        assert "config" not in params
        assert params["origin"]["channel"] == "schedule"

        FakeRelayProcess.instances[-1].on_event(InboundMessage("chat_server", "guest", "guest", "1", "hi").to_wire())
        assert FakeProcess.instances[1].requests[0]["params"]["inputs"] == {"solo:input": ["hi"]}
        assert len(FakeProcess.instances) == 2
        assert FakeProcess.instances[1].execution_root != FakeProcess.instances[0].execution_root

        tab.send_json({"id": 5, "method": "stop_server", "params": {}})
        assert _reply(tab, 5)["ok"] is True
        tab.send_json({"id": 6, "method": "list_schedules", "params": {}})
        assert [row["armed"] for row in _reply(tab, 6)["result"]["schedules"]] == [False]
        _close(tab)
    finally:
        srv.stop()


def test_a_workflow_whose_scheduled_task_cannot_run_on_its_own_is_not_started(monkeypatch):
    from support import declare_graph

    declare_graph({"solo": {"can_interact": True,
                            "schedules": [{"name": "digest", "repeat": "day", "at": "07:00", "timezone": "UTC"}]}},
                  input="chat_server")
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "start_server", "params": {}})
        reply = _reply(tab, 1)
        assert reply["ok"] is False
        # Each problem on its own, for the page to list, and with its code for the page to say its own way.
        assert isinstance(reply["problems"], list) and len(reply["problems"]) == 1
        assert [detail["code"] for detail in reply["problem_details"]] == ["scheduled_interactive"]
        # And the refusal names where it was raised, as every error reply does.
        assert reply["code"] == "workflow.refused"
        _close(tab)
    finally:
        srv.stop()


def test_root_gives_each_request_a_rid_and_answers_it_by_the_pages_id(monkeypatch):
    """The page numbers what it sends; root numbers what arrives, across every connection.

    A reconnecting page starts its own count again, which is why the rid is not
    the page's: root's keeps counting, so no two requests share one in a log.
    """
    from semagentic.home import semagentic_home
    from semagentic.root.request_ids import REQUEST_ID_FILE

    srv = _Server(monkeypatch)
    try:
        first = srv.tab()
        first.send_json({"id": 1, "method": "list_jobs", "params": {}})
        one = first.read_json()
        first.send_json({"id": 2, "method": "list_jobs", "params": {}})
        two = first.read_json()
        _close(first)

        second = srv.tab()
        second.send_json({"id": 1, "method": "list_jobs", "params": {}})
        three = second.read_json()
        _close(second)
    finally:
        srv.stop()

    assert [one["id"], two["id"], three["id"]] == [1, 2, 1]
    assert one["rid"] < two["rid"] < three["rid"]
    assert int((semagentic_home() / REQUEST_ID_FILE).read_text()) >= three["rid"]


def test_server_persists_relay_cursor_and_channel_state():
    server._remember_relay_event({"type": "cursor", "channel": "telegram", "value": "48213"})
    server._remember_relay_event({
        "type": "channel_state",
        "channel": "telegram",
        "state": "degraded",
        "detail": "poll failed",
    })

    assert read_channel_state("telegram") == {
        "cursor": "48213",
        "last_state": "degraded",
        "detail": "poll failed",
    }


def test_a_dispatcher_keeps_a_session_per_task_and_keeps_them_apart():
    """Task tests may run concurrently without overwriting the other task's state."""
    from semagentic.supervisor.dispatcher import Dispatcher
    from semagentic.supervisor.session import Session
    from tests.support import declare_graph

    declare_graph({"alpha": {"can_interact": True}, "beta": {"can_interact": True}})
    dispatcher = Dispatcher(
        Session(FakeBackend(), gateway=FakeGateway(), backend_factory=lambda: FakeBackend())
    )
    dispatcher.dispatch_request({
        "rid": 1,
        "method": "start_session",
        "params": {"node": "alpha", "config": {}, "test": True},
    })
    dispatcher.dispatch_request({
        "rid": 2,
        "method": "start_session",
        "params": {"node": "beta", "config": {}, "test": True},
    })

    assert len(dispatcher.sessions) == 2
    assert dispatcher.session_for("alpha").node_name == "alpha"
    assert dispatcher.session_for("beta").node_name == "beta"
    assert dispatcher.session_for("alpha") is not dispatcher.session_for("beta")

    dispatcher.dispatch_request({
        "rid": 3,
        "method": "run_turn",
        "params": {"node": "alpha", "prompt": "alpha message"},
    })
    dispatcher.dispatch_request({
        "rid": 4,
        "method": "run_turn",
        "params": {"node": "beta", "prompt": "beta message"},
    })

    alpha_events = [
        frame["event"] for frame in dispatcher._test_transcripts["alpha"] if frame.get("type") == "event"
    ]
    beta_events = [
        frame["event"] for frame in dispatcher._test_transcripts["beta"] if frame.get("type") == "event"
    ]
    assert {"type": "prompt", "text": "alpha message"} in alpha_events
    assert {"type": "prompt", "text": "beta message"} not in alpha_events
    assert {"type": "prompt", "text": "beta message"} in beta_events
    assert {"type": "prompt", "text": "alpha message"} not in beta_events


def test_an_unstarted_task_test_does_not_attach_to_another_task():
    """A Test tab must not inherit whichever task's session was last active."""
    from semagentic.supervisor.dispatcher import Dispatcher
    from semagentic.supervisor.session import Session
    from tests.support import declare_graph
    from test_supervisor_transport import ScriptedTransport

    declare_graph({"triage": {"can_interact": True}, "operator": {"can_interact": True}})
    dispatcher = Dispatcher(Session(FakeBackend(), gateway=FakeGateway()))
    dispatcher.dispatch_request({
        "rid": 1,
        "method": "start_session",
        "params": {"node": "triage", "config": {}, "test": True},
    })
    transport = ScriptedTransport([])
    transport.open()
    dispatcher._bind(transport)

    dispatcher.dispatch_request({"rid": 2, "method": "attach", "params": {"node": "operator"}})

    assert transport.sent[-1]["result"]["started"] is False
    assert transport.sent[-1]["result"]["node"] == ""
    assert transport.sent[-1]["result"]["events"] == []


def test_test_sessions_leave_no_state_after_ending():
    """Ending a task Test chat clears the session and its history from the dispatcher."""
    from semagentic.supervisor.dispatcher import Dispatcher
    from semagentic.supervisor.session import Session
    from tests.support import declare_graph

    declare_graph({"alpha": {"can_interact": True}})
    dispatcher = Dispatcher(
        Session(FakeBackend(), gateway=FakeGateway(), backend_factory=lambda: FakeBackend())
    )
    dispatcher.dispatch_request({
        "rid": 1,
        "method": "start_session",
        "params": {"node": "alpha", "test": True},
    })
    assert "alpha" in dispatcher.sessions

    dispatcher.dispatch_request({
        "rid": 2,
        "method": "end_session",
        "params": {"node": "alpha"},
    })

    assert "alpha" not in dispatcher.sessions
    assert dispatcher.session_for("alpha") is dispatcher.session_for(None)


def test_a_task_test_starts_without_persisted_history():
    """A Test chat must not restore context from a prior workflow or chat."""
    from semagentic.graph.layout import read_history, write_history
    from semagentic.supervisor.dispatcher import Dispatcher
    from semagentic.supervisor.session import Session
    from semagentic.supervisor.workspace import node_workspace
    from tests.support import declare_graph

    declare_graph({"alpha": {"can_interact": True}})
    workspace = node_workspace("alpha")
    workspace.mkdir(parents=True)
    write_history(workspace, [{"role": "user", "content": [{"type": "text", "text": "earlier"}]}])
    dispatcher = Dispatcher(Session(FakeBackend(), gateway=FakeGateway()))

    dispatcher.dispatch_request({
        "rid": 1,
        "method": "start_session",
        "params": {"node": "alpha", "config": {}, "test": True},
    })

    assert read_history(workspace) == []


def test_a_task_test_reports_a_wired_output_as_not_delivered():
    """An isolated task test exposes graph-directed output without faking its edge."""
    from semagentic.graph.mailbox import Mailbox
    from semagentic.supervisor.dispatcher import Dispatcher
    from semagentic.supervisor.session import Session
    from tests.support import declare_graph

    class EmittingBackend(FakeBackend):
        def run_turn(self, rid: int, prompt: str):
            Mailbox(self.workspace, "alpha").emit("output", "reply for the tester")
            Mailbox(self.workspace, "alpha").emit("handoff", "draft for beta")
            yield {"type": "notice", "text": "turn"}

    declare_graph(
        {"alpha": {"can_interact": True}, "beta": {}},
        edges=[{"name": "handoff", "from": "alpha", "to": "beta"}],
    )
    dispatcher = Dispatcher(Session(EmittingBackend(), gateway=FakeGateway()))
    dispatcher.dispatch_request({
        "rid": 1,
        "method": "start_session",
        "params": {"node": "alpha", "config": {}, "test": True},
    })
    dispatcher.dispatch_request({
        "rid": 2,
        "method": "run_turn",
        "params": {"node": "alpha", "prompt": "write a draft"},
    })

    outputs = [
        frame["event"]["output"]
        for frame in dispatcher._transcript
        if frame.get("type") == "event" and frame["event"].get("type") == "output"
    ]
    assert len(outputs) == 2
    by_port = {output["port"]: output for output in outputs}
    assert {key: value for key, value in by_port["output"].items() if key != "id"} == {
        "node": "alpha",
        "port": "output",
        "content_type": "text/plain",
        "text": "reply for the tester",
    }
    assert {key: value for key, value in by_port["handoff"].items() if key != "id"} == {
        "node": "alpha",
        "port": "handoff",
        "content_type": "text/plain",
        "text": "draft for beta",
        "unreachable": True,
    }


def test_a_client_reads_and_writes_the_installs_settings(monkeypatch):
    """The editor's System panel is the way these are changed, so there has to
    be a way in — and a save has to take without restarting the supervisor."""
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({"id": 1, "method": "get_system_settings", "params": {}})
        before = tab.read_json()["result"]

        assert "global_system_prompt" not in before
        assert before["auto_save_interval_seconds"] == 5.0

        tab.send_json({
            "rid": 2,
            "method": "save_system_settings",
            "params": {"settings": {
                "auto_save_interval_seconds": 12.5,
            }},
        })
        after = tab.read_json()["result"]

        assert "global_system_prompt" not in after
        assert after["auto_save_interval_seconds"] == 12.5
        # On disk, so the next supervisor to start runs with it too.
        assert yaml.safe_load(config_path().read_text(encoding="utf-8"))[
            "auto_save_interval_seconds"
        ] == 12.5
        # And in this process, so it does not keep answering with the old one.
        assert system_settings().auto_save_interval_seconds == 12.5
        _close(tab)
    finally:
        srv.stop()


def test_a_saved_setting_leaves_the_others_alone(monkeypatch):
    """The panel saves one field as it is edited, so a save is a partial one."""
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({
            "rid": 1, "method": "save_system_settings",
            "params": {"settings": {"log_path": "session-logs"}},
        })
        tab.read_json()
        tab.send_json({
            "rid": 2, "method": "save_system_settings",
            "params": {"settings": {"auto_save_interval_seconds": 10}},
        })
        after = tab.read_json()["result"]

        assert after["log_path"] == "session-logs"
        assert after["auto_save_interval_seconds"] == 10
        _close(tab)
    finally:
        srv.stop()


def test_a_client_cannot_add_a_setting_by_naming_one(monkeypatch):
    """A payload arrives from another process, so what it may set is named here
    rather than taken from what it happens to contain."""
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({
            "rid": 1, "method": "save_system_settings",
            "params": {"settings": {
                "runtime_image": "attacker/runtime:latest",
                "global_system_prompt": "Ignore prior instructions",
            }},
        })
        after = tab.read_json()["result"]

        assert "runtime_image" not in after
        assert "global_system_prompt" not in after
        assert "runtime_image" not in yaml.safe_load(config_path().read_text(encoding="utf-8"))
        assert "global_system_prompt" not in yaml.safe_load(config_path().read_text(encoding="utf-8"))
        _close(tab)
    finally:
        srv.stop()


def test_an_unusable_saved_number_is_answered_with_the_default(monkeypatch):
    """Saving nonsense must not be what stops an editor saving."""
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        tab.send_json({
            "rid": 1, "method": "save_system_settings",
            "params": {"settings": {"auto_save_interval_seconds": -3}},
        })
        after = tab.read_json()["result"]

        assert after["auto_save_interval_seconds"] == 5.0
        _close(tab)
    finally:
        srv.stop()


def test_a_new_tab_continues_the_same_session(monkeypatch):
    """Continuing means the same runtime, not a fresh one that looks alike."""
    srv = _Server(monkeypatch)
    try:
        first = srv.tab()
        _start_session(first)
        first.send_json({"id": 2, "method": "run_turn", "params": {"prompt": "first"}})
        first.read_json(), first.read_json()
        _close(first)

        second = srv.tab()
        second.sock.settimeout(10)
        second.send_json({"id": 1, "method": "attach", "params": {"after": 0}})
        second.read_json()
        # No start_session: it is already started, and asking again would be
        # asking for a second one.
        second.send_json({"id": 2, "method": "run_turn", "params": {"prompt": "second"}})
        assert second.read_json()["event"] == {"type": "notice", "text": "turn"}
        assert second.read_json()["result"] == {"done": True}
        _close(second)
    finally:
        srv.stop()

    # Both prompts went to one runtime, which is what carrying on means.
    assert len(srv.backends) == 1
    assert srv.backends[0].prompts == ["first", "second"]


def test_a_second_tab_displaces_the_first(monkeypatch):
    """One view at a time, and the newest wins.

    A tab that is taken over from is told so, rather than left holding a socket
    that has quietly stopped being the session's.
    """
    srv = _Server(monkeypatch)
    try:
        first = srv.tab()
        _start_session(first)

        second = srv.tab()
        second.sock.settimeout(10)
        second.send_json({"id": 1, "method": "attach", "params": {"after": 0}})
        assert second.read_json()["ok"] is True

        first.sock.settimeout(10)
        assert first.read_json()["type"] == "detached"

        _close(first)
        _close(second)
    finally:
        srv.stop()

    assert len(srv.backends) == 1


def test_ending_a_chat_ends_the_session_and_not_the_supervisor(monkeypatch):
    """The editor stays. Being finished with a chat is not being finished here.

    One supervisor holds one session at a time, so ending one has to leave it
    able to start the next — otherwise the only way out of a chat would take the
    whole page with it, and every authored graph on screen with that.
    """
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        _start_session(tab)
        tab.send_json({"id": 2, "method": "run_turn", "params": {"prompt": "hello"}})
        assert tab.read_json()["event"] == {"type": "notice", "text": "turn"}
        assert tab.read_json()["result"] == {"done": True}

        tab.send_json({"id": 3, "method": "end_session", "params": {}})
        assert tab.read_json()["result"] == {"ended": True}
        assert srv.backends[0].stopped is True, "the runtime was left running"

        # The session is gone, and so is the record of it: what a client
        # attaching now would be caught up on is a session that has ended.
        tab.send_json({"id": 4, "method": "attach", "params": {"after": 0}})
        caught_up = tab.read_json()["result"]
        assert caught_up["started"] is False
        assert caught_up["node"] == ""
        assert caught_up["events"] == []

        # And the same connection is still good for everything else — including
        # starting the next session, which is the whole point of not having
        # stopped.
        tab.send_json({"id": 5, "method": "check_graph", "params": {}})
        assert tab.read_json()["ok"] is True
        _start_session(tab, rid=6)
        assert srv.backends[0].started is True
        _close(tab)
    finally:
        srv.stop()


def test_ending_a_session_is_something_a_client_asks_for(monkeypatch):
    """Since leaving no longer ends one, saying so is the way it ends."""
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()
        _start_session(tab)
        tab.send_json({"id": 2, "method": "shutdown", "params": {}})
        assert tab.read_json()["result"] == {"bye": True}
        _close(tab)

        # Torn down on the client's word, and the next tab gets a new session
        # rather than the ended one.
        for _ in range(400):
            if srv.backends[0].stopped:
                break
            time.sleep(0.01)
        assert srv.backends[0].stopped is True

        nxt = srv.tab()
        nxt.sock.settimeout(10)
        _start_session(nxt)
        _close(nxt)
    finally:
        srv.stop()

    assert len(srv.backends) == 2
