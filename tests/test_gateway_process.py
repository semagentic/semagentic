"""Tests for the out-of-process gateway worker and the link that owns it."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import conversation_log  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    FatalError,
    GatewayClientError,
    SecretStoreError,
)
from semagentic.runtime.socket_gateway_link import SocketGatewayLink  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402
from support import RunningGateway, log_into  # noqa: E402


def test_gateway_worker_ping_and_shutdown():
    link = GatewayProcess()
    link.start()
    try:
        assert link.ping() is True
        assert link.is_running() is True
        # This proves gateway handling is out-of-process.
        assert link.pid != os.getpid()
    finally:
        link.close(rid=0)


def test_gateway_worker_invoke_unknown_tool_errors():
    gw = RunningGateway()
    try:
        first_pid = gw.process.pid

        with pytest.raises(GatewayClientError) as excinfo:
            gw.link.invoke(1, "DoesNotExist", {})
        assert excinfo.value.code == "gateway.worker.unknown_tool"

        # Same worker process services follow-up requests.
        assert gw.process.is_running() is True
        assert gw.process.pid == first_pid
    finally:
        gw.close(rid=0)


def test_gateway_worker_describe_serves_the_credentialed_catalog():
    gw = RunningGateway()
    try:
        rows = gw.link.describe(rid=1)
        assert sorted(row["name"] for row in rows) == ["WebFetch", "WebSearch"]
        for row in rows:
            assert row["description"]
            assert row["input_schema"]["type"] == "object"
            assert row["parallelizable"] is True
    finally:
        gw.close(rid=0)


# -- session registration ---------------------------------------------------

def test_credentialed_calls_are_refused_before_a_session_is_registered():
    # The ordering rule from architecture §3.5: registration precedes any call.
    # Without it the first tool call of a session races the gateway, and the
    # refusal reads like a permissions bug rather than a startup bug.
    gw = RunningGateway(register=False)
    try:
        with pytest.raises(GatewayClientError) as excinfo:
            gw.link.describe(rid=1)
        assert excinfo.value.code == "gateway.worker.no_session_registered_gateway"
    finally:
        gw.close(rid=0)


def test_a_stale_token_cannot_spend_credentials():
    gw = RunningGateway()
    try:
        assert gw.link.describe(rid=1)  # the live session works
        gw.process.end_session(gw.session_id, rid=2)

        with pytest.raises(GatewayClientError) as excinfo:
            gw.link.describe(rid=3)
        assert excinfo.value.code == "gateway.worker.no_session_registered_gateway"
    finally:
        gw.close(rid=0)


# -- several sessions at once -----------------------------------------------
#
# A graph run schedules every node whose dependencies are met, so independent
# nodes are independent sandboxes calling this process at the same time. Each
# grant is keyed on its own session, which is what lets the gateway tell one
# node's calls from another's.

def test_two_sessions_are_live_at_the_same_time():
    gw = RunningGateway("first", "token-first")
    try:
        gw.process.register_session("second", "token-second", rid=1)
        second = gw.link_with("second", "token-second")
        try:
            assert gw.link.describe(rid=2)     # the first still works …
            assert second.describe(rid=3)      # … and so does the second
        finally:
            second.close()
    finally:
        gw.close(rid=0)


def test_a_session_token_is_no_good_for_another_session():
    """The token proves which session is calling, not that some session is."""
    gw = RunningGateway("first", "token-first")
    try:
        gw.process.register_session("second", "token-second", rid=1)
        borrowed = gw.link_with("second", "token-first")
        try:
            with pytest.raises(GatewayClientError) as excinfo:
                borrowed.describe(rid=2)
            assert excinfo.value.code == "gateway.worker.session_token_not_valid"
        finally:
            borrowed.close()
    finally:
        gw.close(rid=0)


def test_ending_one_session_leaves_the_others_alone():
    """A node that finished revokes its own grant and nobody else's.

    Holding one grant for the whole process would mean the node that finished
    first cut off every node still running.
    """
    gw = RunningGateway("first", "token-first")
    try:
        gw.process.register_session("second", "token-second", rid=1)
        second = gw.link_with("second", "token-second")
        try:
            gw.process.end_session("first", rid=2)

            with pytest.raises(GatewayClientError):
                gw.link.describe(rid=3)
            assert second.describe(rid=4)
        finally:
            second.close()
    finally:
        gw.close(rid=0)


def test_registering_a_second_session_does_not_displace_the_first():
    """One node starting must not invalidate a node already running.

    A grant held singly would be overwritten by the next registration, and the
    node holding it would meet the refusal part-way through its turn.
    """
    sessions = worker_mod._Sessions()
    sessions.register("first", "token-first")
    sessions.register("second", "token-second")

    assert sessions.live() == 2
    sessions.authorize({"session_id": "first", "token": "token-first"})
    sessions.authorize({"session_id": "second", "token": "token-second"})


def test_a_forged_token_is_refused_while_a_session_is_live():
    # Registration is not a switch that opens the gateway to everyone: the
    # gateway checks the token it issued, not merely that some session exists.
    gw = RunningGateway()
    forged = gw.link_with(gw.session_id, "not-the-registered-token")
    try:
        with pytest.raises(GatewayClientError) as excinfo:
            forged.describe(rid=1)
        assert excinfo.value.code == "gateway.worker.session_token_not_valid"
    finally:
        forged.close()
        gw.close(rid=0)


def test_ping_needs_no_session_because_it_spends_nothing():
    # Liveness has to be answerable before a session exists, or the supervisor
    # could never check that the gateway came up.
    link = GatewayProcess()
    link.start()
    try:
        assert link.ping() is True
    finally:
        link.close(rid=0)


def test_the_handle_refuses_to_talk_to_a_gateway_it_has_not_started():
    # Lazily spawning on first use is exactly what the supervisor took over;
    # a handle that quietly started one would give the runtime a private gateway.
    process = GatewayProcess()
    with pytest.raises(GatewayClientError) as excinfo:
        process.ping()
    assert excinfo.value.code == "supervisor.gateway_process.tool_gateway_not_running"


def test_a_runtime_link_cannot_reach_a_gateway_that_is_not_listening():
    link = SocketGatewayLink("127.0.0.1", 1, "s", "t", timeout=2.0)
    with pytest.raises(GatewayClientError) as excinfo:
        link.describe(rid=1)
    assert excinfo.value.code == "runtime.socket_gateway_link.cannot_reach_tool_gateway"


# -- worker internals -------------------------------------------------------

def test_gateway_worker_uses_secrets_without_env_reads(monkeypatch):
    calls = []

    def fake_get_secret(secret_name):
        calls.append(secret_name)
        return "secret-from-keyring"

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(worker_mod, "get_secret", fake_get_secret)

    gateway_request = worker_mod._build_gateway_request()

    assert gateway_request.provider_headers["api.anthropic.com"]["x-api-key"] == "secret-from-keyring"
    assert gateway_request.provider_headers["api.openai.com"]["Authorization"] == "Bearer secret-from-keyring"
    assert gateway_request.provider_headers["generativelanguage.googleapis.com"]["x-goog-api-key"] == "secret-from-keyring"
    assert gateway_request.provider_headers["api.fireworks.ai"]["Authorization"] == "Bearer secret-from-keyring"
    assert gateway_request.provider_headers["api.mistral.ai"]["Authorization"] == "Bearer secret-from-keyring"
    assert calls == ["anthropic_api_key", "openai_api_key", "gemini_api_key", "fireworks_api_key", "mistral_api_key"]


def test_gateway_worker_secret_store_failure_is_fatal(monkeypatch):
    def raising_get_secret(_secret_name):
        raise SecretStoreError("keychain access failed: unavailable")

    monkeypatch.setattr(worker_mod, "get_secret", raising_get_secret)

    with pytest.raises(SecretStoreError):
        worker_mod._build_gateway_request()


def test_the_tool_channel_stays_alive_after_a_secret_store_fatal():
    """A tool's fatal is the tool's, not the gateway's.

    The worker keeps serving and lets its creator decide what happens next —
    otherwise one broken keychain read would take down the process every later
    session depends on.
    """
    class FailingTool:
        name = "WebSearch"

        def call_multimodal(self, _input):
            raise SecretStoreError("keychain access failed: unavailable", code="test.keychain_unavailable")

    registry = ToolRegistry()
    registry.register(FailingTool())

    sessions = worker_mod._Sessions()
    sessions.register("s1", "t1")
    channel = worker_mod.ToolChannel(registry, sessions)
    channel.start()

    link = SocketGatewayLink(channel.host, channel.port, "s1", "t1")
    try:
        with pytest.raises(FatalError) as excinfo:
            link.invoke(1, "WebSearch", {})
        assert excinfo.value.code == "test.keychain_unavailable"

        # Still serving, on the same connection.
        with pytest.raises(GatewayClientError) as excinfo:
            link.invoke(2, "DoesNotExist", {})
        assert excinfo.value.code == "gateway.worker.unknown_tool"
    finally:
        link.close()


def test_a_tool_raising_something_unexpected_does_not_end_the_session():
    """A defect in one tool fails one call, not the conversation.

    What reaches a tool is in part what a model chose to send, so an exception a
    tool did not describe has to come back as an error the turn can carry on
    from. Made fatal, any such bug lets a malformed tool argument end a
    conversation — which is how a `WebFetch` on a URL holding a non-ASCII
    character used to take a whole run down with it.
    """
    class BrokenTool:
        name = "WebSearch"

        def call_multimodal(self, _input):
            raise RuntimeError("something this tool never described")

    registry = ToolRegistry()
    registry.register(BrokenTool())

    sessions = worker_mod._Sessions()
    sessions.register("s1", "t1")
    channel = worker_mod.ToolChannel(registry, sessions)
    channel.start()

    link = SocketGatewayLink(channel.host, channel.port, "s1", "t1")
    try:
        with pytest.raises(GatewayClientError) as excinfo:
            link.invoke(1, "WebSearch", {})
        # GatewayClientError rather than FatalError is the claim: the two are
        # separate types, so this raises only if the frame came back non-fatal.
        assert "RuntimeError" in str(excinfo.value), "the repr is what names the defect"

        # The session is still good for the next call, which is the whole point.
        with pytest.raises(GatewayClientError) as excinfo:
            link.invoke(2, "DoesNotExist", {})
        assert excinfo.value.code == "gateway.worker.unknown_tool"
    finally:
        link.close()


def test_the_gateway_labels_each_hop_by_the_channel_it_arrived_on(monkeypatch, tmp_path):
    """What replaces the sender name the frames used to carry.

    The worker writes ``super -> gate`` for what reaches its pipe and
    ``agent -> gate`` for what reaches its socket, deriving both from the route
    rather than from anything the sender said about itself.
    """
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    gw = RunningGateway()
    try:
        gw.process.ping()          # the pipe
        gw.link.describe(rid=2)    # the socket
    finally:
        gw.close(rid=3)

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    received = {(e["from"], e["to"]) for e in entries if e["status"] == "receive"}

    # Both written by the worker, which was told neither.
    assert ("super", "gate") in received
    assert ("agent", "gate") in received
    assert all("src" not in (e["message"] or {}) for e in entries)


def test_the_gateway_reports_whether_its_store_wants_a_passphrase(monkeypatch):
    """The client asks rather than working it out, and this is the answer.

    Deciding locally would mean importing the secret store into the client,
    which is the process the §4.2 table says must never see one.
    """
    monkeypatch.setattr(worker_mod, "secret_store_needs_passphrase", lambda: True)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "needs_unlock"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is True
    assert reply["result"] == {"needed": True}


def test_the_gateway_unlocks_its_keychain_from_the_control_channel(monkeypatch):
    """The passphrase is collected where there is a terminal and spent here.

    The gateway reads the keychain, so it is the process that must hold the
    key to it — but it runs on a pipe and has nowhere to ask.
    """
    seen = []
    monkeypatch.setattr(worker_mod, "unlock_secret_store", lambda p: seen.append(p))
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(
        json.dumps({"rid": 1, "method": "unlock", "passphrase": "open sesame"}) + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is True
    assert reply["result"] == "unlocked"
    assert seen == ["open sesame"]


def test_a_rejected_passphrase_is_answered_not_fatal(monkeypatch):
    """A typo must leave the gateway serving, so the client can ask again."""
    def refuse(_passphrase):
        raise SecretStoreError("keychain access failed: Incorrect Password")

    monkeypatch.setattr(worker_mod, "unlock_secret_store", refuse)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(
        json.dumps({"rid": 1, "method": "unlock", "passphrase": "wrong"}) + "\n"
        + json.dumps({"rid": 2, "method": "ping"}) + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    first, second = [json.loads(line) for line in fake_out.getvalue().splitlines()]
    assert first["ok"] is False
    assert "Incorrect Password" in first["error"]
    # Still answering on the same process, which is what makes a retry possible.
    assert second["ok"] is True and second["result"] == "pong"


@pytest.mark.parametrize("locked, present", [(False, True), (True, False)])
def test_the_gateway_reports_secret_presence_without_reading_a_locked_store(monkeypatch, locked, present):
    """The "Manage secrets" dialog asks this before it draws anything."""
    groups = [{"label": "Models", "fields": ["ANTHROPIC_API_KEY"]}]
    monkeypatch.setattr(worker_mod, "known_secret_groups", lambda: groups)
    monkeypatch.setattr(worker_mod, "secret_store_takes_passphrase", lambda: True)
    monkeypatch.setattr(worker_mod, "secret_store_needs_passphrase", lambda: locked)

    def read_secrets():
        assert not locked
        return {"ANTHROPIC_API_KEY": "stored-key"}

    monkeypatch.setattr(worker_mod, "get_secrets", read_secrets)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "secrets_status"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is True
    assert reply["result"] == {
        "groups": groups, "takes_passphrase": True, "has_stored": present,
    }


@pytest.mark.parametrize("present", [False, True])
def test_secret_present_reports_presence_without_the_value(monkeypatch, present):
    def token_present(name):
        assert name == "telegram_bot_token"
        return present

    monkeypatch.setattr(worker_mod, "has_secret", token_present)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)
    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "secret_present", "name": "TELEGRAM_BOT_TOKEN"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["result"] == {"present": present}


def test_secret_present_refuses_a_name_no_secret_can_have(monkeypatch):
    monkeypatch.setattr(worker_mod, "has_secret", lambda name: pytest.fail("the store was asked"))
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)
    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "secret_present", "name": "home dir"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is False
    assert "home dir" in reply["error"]


def test_secret_present_reports_a_custom_secret_by_the_entry_it_is_stored_under(monkeypatch):
    asked = []
    monkeypatch.setattr(worker_mod, "has_secret", lambda name: asked.append(name) or True)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)
    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "secret_present", "name": "ACME_API_KEY"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    assert json.loads(fake_out.getvalue().strip())["result"] == {"present": True}
    assert asked == ["custom_acme_api_key"]


def test_the_gateway_reads_back_every_known_secrets_value(monkeypatch):
    """Read only once the dialog has unlocked the store, or it takes none."""
    monkeypatch.setattr(worker_mod, "get_secrets", lambda: {"ANTHROPIC_API_KEY": "sk-1"})
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(json.dumps({"rid": 1, "method": "get_secrets"}) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is True
    assert reply["result"] == {"values": {"ANTHROPIC_API_KEY": "sk-1"}}


def test_the_gateway_writes_a_full_set_of_secrets_from_the_control_channel(monkeypatch):
    """The dialog's OK button, forwarded whole: values and passphrase together."""
    seen = []
    monkeypatch.setattr(
        worker_mod,
        "set_secrets",
        lambda values, passphrase: seen.append((values, passphrase)) or True,
    )
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(
        json.dumps(
            {
                "rid": 1,
                "method": "set_secrets",
                "values": {"ANTHROPIC_API_KEY": "sk-1"},
                "passphrase": "open sesame",
            }
        )
        + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    reply = json.loads(fake_out.getvalue().strip())
    assert reply["ok"] is True
    assert reply["result"] == {"secrets_stored": True}
    assert seen == [({"ANTHROPIC_API_KEY": "sk-1"}, "open sesame")]


def test_a_failed_set_secrets_is_answered_not_fatal(monkeypatch):
    """A wrong passphrase must leave every secret untouched and the gateway serving."""
    def refuse(values, passphrase):
        raise SecretStoreError("the keychain did not open with that passphrase", code="test.unlock_failed")

    monkeypatch.setattr(worker_mod, "set_secrets", refuse)
    monkeypatch.setattr(worker_mod, "gateway_default", ToolRegistry)

    fake_in = io.StringIO(
        json.dumps({"rid": 1, "method": "set_secrets", "values": {}, "passphrase": "wrong"}) + "\n"
        + json.dumps({"rid": 2, "method": "ping"}) + "\n"
    )
    fake_out = io.StringIO()
    monkeypatch.setattr(worker_mod.sys, "stdin", fake_in)
    monkeypatch.setattr(worker_mod.sys, "stdout", fake_out)

    worker_mod.main()

    first, second = [json.loads(line) for line in fake_out.getvalue().splitlines()]
    assert first["ok"] is False
    assert first["code"] == "test.unlock_failed"
    assert second["ok"] is True and second["result"] == "pong"


@pytest.mark.parametrize("method", [
    "register_session", "end_session", "grant_voice", "set_memory_embedding", "take_mcp_app",
    "unlock", "get_secrets", "set_secrets", "secret_present", "shutdown",
])
def test_a_live_tool_session_cannot_use_control_methods(method):
    """Only the control pipe can change grants, access secrets or shut down the gateway."""
    gateway = RunningGateway()
    try:
        with socket.create_connection((gateway.link.host, gateway.link.port), timeout=5) as conn:
            auth = {"session_id": gateway.session_id, "token": gateway.token}
            frame = {"rid": 1, "method": method, **auth}
            if method == "unlock":
                frame["passphrase"] = "test passphrase"
            conn.sendall((json.dumps(frame) + "\n").encode("utf-8"))
            with conn.makefile("r", encoding="utf-8") as reader:
                reply = json.loads(reader.readline())
                assert reply["ok"] is False
                assert reply["rid"] == 1
                assert reply["code"] == "gateway.worker.not_served_tool_channel"
                assert "result" not in reply
                conn.sendall((json.dumps({"rid": 2, "method": "describe", **auth}) + "\n").encode("utf-8"))
                follow_up = json.loads(reader.readline())
                assert follow_up["rid"] == 2 and follow_up["ok"] is True
    finally:
        gateway.close(rid=3)


def test_the_tool_channel_cannot_create_its_own_first_session():
    gateway = RunningGateway(register=False)
    try:
        with socket.create_connection((gateway.link.host, gateway.link.port), timeout=5) as conn:
            frame = {"rid": 1, "method": "register_session", "session_id": gateway.session_id, "token": gateway.token}
            conn.sendall((json.dumps(frame) + "\n").encode("utf-8"))
            with conn.makefile("r", encoding="utf-8") as reader:
                assert json.loads(reader.readline())["code"] == "gateway.worker.not_served_tool_channel"
        with pytest.raises(GatewayClientError) as refused:
            gateway.link.describe(rid=2)
        assert refused.value.code == "gateway.worker.no_session_registered_gateway"
    finally:
        gateway.close(rid=3)


def test_the_tool_channel_tags_entries_from_the_session_not_the_frame(monkeypatch):
    """Which conversation's log a sandbox's traffic can reach.

    One gateway serves every conversation, and root files the entries it
    streams by the tag on them. Taking that tag from the frame would let a
    sandbox write into another conversation's log by naming it; the session it
    presents was registered over the pipe, which only the supervisor writes.
    """
    tagged = []
    monkeypatch.setattr(
        worker_mod,
        "log_message",
        lambda _s, _r, _m, _status, tag="": tagged.append(tag),
    )

    sessions = worker_mod._Sessions()
    sessions.register("s1", "t1", "", "conv-a")
    channel = worker_mod.ToolChannel(ToolRegistry(), sessions)
    channel.start()

    with socket.create_connection((channel.host, channel.port), timeout=5) as conn:
        frame = {"rid": 1, "method": "describe", "session_id": "s1", "token": "t1",
                 "log_tag": "conv-b"}
        conn.sendall((json.dumps(frame) + "\n").encode("utf-8"))
        reply = json.loads(conn.makefile("r", encoding="utf-8").readline())

    assert reply["ok"] is True
    assert tagged and set(tagged) == {"conv-a"}


def test_an_unregistered_caller_tags_nothing(monkeypatch):
    """No session, no conversation -- so the entry falls to root's own log.

    The alternative is inventing a conversation for a frame that named none,
    which would file an unauthenticated caller's traffic in somebody's log.
    """
    tagged = []
    monkeypatch.setattr(
        worker_mod,
        "log_message",
        lambda _s, _r, _m, _status, tag="": tagged.append(tag),
    )

    sessions = worker_mod._Sessions()
    channel = worker_mod.ToolChannel(ToolRegistry(), sessions)
    channel.start()

    with socket.create_connection((channel.host, channel.port), timeout=5) as conn:
        frame = {"rid": 1, "method": "describe", "session_id": "nope", "token": "nope",
                 "log_tag": "conv-a"}
        conn.sendall((json.dumps(frame) + "\n").encode("utf-8"))
        reply = json.loads(conn.makefile("r", encoding="utf-8").readline())

    assert reply["ok"] is False
    assert tagged and set(tagged) == {""}


def test_a_conversations_gateway_traffic_lands_in_its_own_audit_log(monkeypatch, tmp_path):
    """The whole route, with the real worker in its own process.

    Root names the conversation it is serving, the frame carries that name to
    the worker, the worker stamps it on what it streams back, and the drain --
    which runs on a thread with no caller above it -- files the result. The rid
    is deliberately the same one root's own log would use: nothing here routes
    on it.
    """
    log_into(monkeypatch, str(tmp_path), name="root_log.jsonl")
    conversation = tmp_path / "conv-a_log.jsonl"
    conversation_log.register("conv-a", conversation)

    gw = RunningGateway(register=False)
    try:
        with conversation_log.serving("conv-a"):
            gw.process.set_log_writer(conversation_log.write_conversation_entry)
            gw.process.register_session(gw.session_id, gw.token, rid=1)
            gw.link.describe(rid=1)
    finally:
        gw.close(rid=1)
        conversation_log.forget("conv-a")

    entries = [json.loads(line) for line in conversation.read_text(encoding="utf-8").splitlines()]
    hops = {(e["from"], e["to"], e["status"]) for e in entries}

    # Written by root on the calling thread...
    assert ("super", "gate", "send") in hops
    # ...and by the worker, reaching root over the shared stderr pipe.
    assert ("gate", "agent", "send") in hops
    assert ("agent", "gate", "receive") in hops
    assert all(e["tag"] == "conv-a" for e in entries)
