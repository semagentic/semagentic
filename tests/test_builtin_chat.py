"""Integration between the managed server, its browser client and the ordinary chat relay."""

import base64
import http.client
import json
from email.message import Message
from io import BytesIO
import sys
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from unittest.mock import Mock
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

import pytest

from chat_serv.builtin.server import BuiltinServer, BuiltinStore, public_app
from chat_serv.core.app import Config, HttpError, PROTOCOL_VERSION
from chat_serv.core.store import _hash
from chat_serv.sharing import cloudflare
from semagentic.constants import AGENT_RUNTIME_IMAGE
from semagentic.home import semagentic_home
from semagentic.memory.files import FactFields, fact_path, save_fact, user_folder
from semagentic.memory.users import list_users, resolve_user
from semagentic.supervisor.relay_process import RelayProcess
from semagentic.root import server
from semagentic.root.chat import hosting as builtin_chat
from semagentic.root.chat.hosting import BuiltinChat
from semagentic.root.chat.preview import ChatPreview
from semagentic.root.chat.sharing import sharing_provider
from semagentic.root.scheduler import COMPACTION_SCHEDULE
from semagentic.root.conversations import ConversationSupervisors
from semagentic.runtime.errors import EigenError
from semagentic.supervisor.httprequest import HttpRequest
from semagentic.supervisor.transport import SupervisorListener
from semagentic.supervisor.channel_store import (
    ensure_channel, read_channel_state, read_chats, record_chat, set_channel_service_url,
    set_channel_rendering, set_chat_hosting, write_channel_state,
)
from test_memory_flow import declare
from test_root_conversations import FakeProcess
from test_session_lifetime import _Server, _close, _reply


def test_external_and_builtin_keep_separate_queues_and_event_subscribers():
    assert ensure_channel("chat_server").builtin
    assert set_channel_rendering("chat_server", "html").rendering == "html"
    record_chat("chat_server", "~local", "local")
    write_channel_state("chat_server", {"cursor": "15"})
    set_channel_service_url("chat_server", "https://shop.example/chat/api")
    assert not ensure_channel("chat_server").builtin
    assert ensure_channel("chat_server").rendering == "static"
    with pytest.raises(EigenError) as raised:
        set_channel_rendering("chat_server", "html")
    assert raised.value.code == "relay.spec.chat_server_rendering"
    assert not read_chats("chat_server")
    assert not read_channel_state("chat_server")
    write_channel_state("chat_server", {"cursor": "7"})
    local = set_chat_hosting(True)
    assert not local.provider_hosts
    assert read_channel_state("chat_server") == {"cursor": "15"}
    assert read_chats("chat_server")[0]["conversation"] == "~local"
    set_channel_rendering("chat_server", "html")
    assert set_chat_hosting(False).provider_hosts == ("shop.example",)
    assert ensure_channel("chat_server").rendering == "static"
    assert read_channel_state("chat_server") == {"cursor": "7"}


def test_editor_can_review_and_edit_saved_users_while_stopped(monkeypatch):
    user_id = resolve_user("\0builtin:ana", "", "~one")
    folder = user_folder(user_id)
    fact = save_fact(folder, FactFields("Likes trains.", "Travel"), max_facts=10, source_conv="~one")
    path = fact_path(folder, fact.id)
    source = path.read_text().replace("category: Travel", "category: 'Travel' # train journeys")
    path.write_text(source)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()

        def request(rid, method, **params):
            tab.send_json({"id": rid, "method": method, "params": params, "unlogged": True})
            reply = tab.read_json()
            assert reply["ok"] and reply["unlogged"]
            return reply["result"]

        listing = request(1, "list_memory_users")
        assert not listing["active"]
        assert [user["account_label"] for user in listing["users"]] == ["ana"]
        opened = request(2, "get_user_memory", user_id=user_id)
        request(3, "set_user_memory_profile", user_id=user_id, profile="Likes trains.",
                profile_revision=opened["profile_revision"])
        assert request(4, "get_user_memory", user_id=user_id)["profile"] == "Likes trains.\n"
        raw = request(5, "read_user_memory_fact", user_id=user_id, fact_id=fact.id)
        assert raw["text"] == source
        assert request(6, "has_visitor_memory") == {"has_memory": True}
        tab.send_json({"id": 7, "method": "delete_user_memory_fact", "unlogged": True,
                       "params": {"user_id": user_id, "fact_id": fact.id}})
        reply = tab.read_json()
        assert not reply["ok"] and reply["code"] == "dispatcher.unknown_method"
        assert path.read_text() == source
        assert request(8, "forget_user_memory", user_id=user_id)["users"] == []
        assert request(9, "has_visitor_memory") == {"has_memory": False}
        _close(tab)
    finally:
        srv.stop()


def test_managed_links_allow_return_visits_and_independent_sessions(tmp_path, monkeypatch):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    start = time.time()
    monkeypatch.setattr(time, "time", lambda: start)
    store.issue("ana", "personal")
    first = store.redeem("personal")
    second = store.redeem("personal")
    assert first != second
    store.revoke(first)
    assert not store.account(first)
    assert store.account(second) == "ana"
    monkeypatch.setattr(time, "time", lambda: start + 86400 - 1)
    reopened = BuiltinStore(store.path)
    last = reopened.redeem("personal")
    monkeypatch.setattr(time, "time", lambda: start + 86400)
    assert not reopened.account(second)
    assert reopened.account(last) == "ana"
    with pytest.raises(HttpError):
        reopened.redeem("personal")


@pytest.mark.parametrize("hours", [24, 48, 72])
def test_link_lifetime_is_independent_of_browser_sessions(tmp_path, monkeypatch, hours):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    store.issue("alex", "personal", remote=True, link_hours=hours)
    session = store.redeem("personal", remote=True)
    expires = now + hours * 3600
    if hours > 24:
        now += 24 * 3600
        assert not store.account(session)
    now = expires - 1
    last = store.redeem("personal", remote=True)
    now = expires
    assert not store.account(session)
    with pytest.raises(HttpError) as raised:
        store.redeem("personal", remote=True)
    assert raised.value.code == "invalid_signin"
    assert store.account(last) == "alex"


@pytest.mark.parametrize("hours", [None, True, "24", 24.0, -1, 0, 25, 96])
def test_invalid_link_lifetime_cannot_issue_or_replace_a_link(monkeypatch, hours):
    chat = BuiltinChat(sharing_provider())
    monkeypatch.setattr(chat, "_login", Mock())
    with pytest.raises(EigenError) as raised:
        chat.signin_link("alex", link_hours=hours)
    assert raised.value.code == "supervisor.builtin_chat.invalid_link_hours"
    chat._login.assert_not_called()
    with pytest.raises(EigenError) as raised:
        chat.publish("temporary", link_hours=hours)
    assert raised.value.code == "supervisor.builtin_chat.invalid_link_hours"
    assert chat.remote is None


def test_replacement_and_revocation_are_scoped_to_one_account(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    store.issue("ana", "first")
    store.issue("ben", "other")
    other = store.redeem("other")
    store.issue("ana", "second")
    with pytest.raises(HttpError):
        store.redeem("first")
    sessions = [store.redeem("second"), store.redeem("second")]
    store.revoke_account("ana")
    with pytest.raises(HttpError):
        store.redeem("second")
    assert not any(store.account(token) for token in sessions)
    assert store.account(other) == store.account(store.redeem("other")) == "ben"


def test_visitor_signin_follows_the_selected_connection(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    store.issue("ana", "local")
    with pytest.raises(HttpError) as raised:
        store.redeem("local", remote=True)
    assert raised.value.code == "invalid_signin"
    session = store.redeem("local")
    store.issue("ana", "shared", remote=True)
    with pytest.raises(HttpError) as raised:
        store.redeem("local")
    assert raised.value.code == "invalid_signin"
    with pytest.raises(HttpError) as raised:
        store.redeem("shared")
    assert raised.value.code == "invalid_signin"
    assert store.account(session) == store.account(store.redeem("shared", remote=True)) == "ana"


def test_existing_one_use_link_cannot_be_reused_after_upgrade(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    store._db().execute("INSERT INTO logins VALUES (?, 'ana', 'link', ?)", (_hash("once"), time.time() + 900))
    assert store.account(store.redeem("once")) == "ana"
    with pytest.raises(HttpError):
        store.redeem("once")


def test_activity_is_local_to_one_live_chat_and_does_not_advance_the_message_cursor(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    app = BuiltinServer(Config(database=store.path), store)
    cookie, chat = store.new_visitor("")
    other, _ = store.new_visitor("")
    marker = store.add_message(chat, "route")

    def poll(session, query):
        reply = app._get_chat({"HTTP_COOKIE": f"semagentic_chat={session}", "QUERY_STRING": query})
        return json.loads(reply.body)

    store.set_activity(chat, marker, "Using mapbox")
    update = poll(cookie, f"after={marker}&activity=&wait=10")
    assert update["activity"] == "Using mapbox" and update["items"] == []
    assert poll(other, "activity=")["activity"] == ""
    assert "activity" not in poll(cookie, "")
    store.set_activity(chat, marker, "")
    cleared = poll(cookie, f"after={marker}&activity={update['activity_id']}&wait=10")
    assert cleared["activity"] == "" and cleared["items"] == []
    store.set_activity(chat, marker, "another call")
    store.end_chat(chat)
    store.add_message(chat, "new chat")
    store.set_activity(chat, marker, "late update")
    assert poll(cookie, "activity=")["activity"] == ""


def test_revocation_blocks_a_reply_waiting_in_an_open_browser(tmp_path, monkeypatch):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    app = BuiltinServer(Config(database=store.path), store)
    store.issue("ana", "personal")
    token = store.redeem("personal")
    cookie, chat = store.new_visitor("ana")

    def during_poll(query, look, *, changed):
        store.revoke_account("ana")
        marker = store.add_message(chat, "private")
        store.set_activity(chat, marker, "private update")
        assert changed()
        return look()

    monkeypatch.setattr(app, "_held_open", during_poll)
    with pytest.raises(HttpError) as refused:
        app._get_chat({"HTTP_COOKIE": f"semagentic_session={token}; semagentic_chat={cookie}",
                       "QUERY_STRING": "after=0&wait=25&activity="})
    assert refused.value.code == "identity_expired"


def test_memory_requires_signin_before_accepting_visitor_messages(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    app = BuiltinServer(Config(database=store.path), store)
    app.require_signin = True
    data = b'{"text":"hello"}'
    with pytest.raises(HttpError) as refused:
        app._send_message({"wsgi.input": BytesIO(data), "CONTENT_TYPE": "application/json",
                           "CONTENT_LENGTH": str(len(data))})
    assert refused.value.status == 403 and refused.value.code == "signin_required"
    with pytest.raises(HttpError) as raised:
        app._get_chat({})
    assert raised.value.code == "signin_required"


def test_voice_marker_obeys_the_current_choice_even_after_call_preparation(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    store.configure_memory("a" * 32, "Remember your plans?")
    _, chat = store.new_visitor("ana")
    assert store.add_message(chat, "Voice call", kind="call") is None
    store.choose_memory("ana", store.memory_for("ana")["token"], False, False)
    store.add_message(chat, "Voice call", kind="call")
    store.choose_memory("ana", store.memory_for("ana")["token"], True, False)
    store.add_message(chat, "Voice call", kind="call")
    rows = store.visitor_messages_after(0, 10)
    assert [row.memory_consent for row in rows if row.kind == "call"] == ["", "a" * 32]
    assert rows[1].ended


def test_message_volume_in_other_chats_does_not_block_a_new_visitor(tmp_path):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    for i in range(1000):
        store.add_message(f"chat_{i}", "hello")
    assert store.add_message("another", "hello") == 1001


def test_preview_uses_forwarded_editor_port_and_scoped_launch_cookie():
    preview = ChatPreview("/chat/project", "/unused")
    listener = SupervisorListener("127.0.0.1:0", visitor_handler=preview.response)
    forwarded = "localhost:18080"

    def request(path, cookie="", method="GET", origin="", host=forwarded):
        client = http.client.HTTPConnection("127.0.0.1", listener.port, timeout=3)
        try:
            headers = {"Host": host, "Cookie": cookie}
            if origin:
                headers["Origin"] = origin
            client.request(method, path, headers=headers)
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    try:
        assert request(preview.url, host="foreign.example")[0] == 403
        assert request(preview.prefix + "/")[0] == 403
        status, headers, _ = request(preview.url)
        assert status == 303
        assert headers["Location"] == preview.prefix + "/"
        assert "HttpOnly" in headers["Set-Cookie"]
        assert "Path=/chat/project/" in headers["Set-Cookie"]
        cookie = headers["Set-Cookie"].split(";")[0]
        status, headers, page = request(preview.prefix + "/", cookie)
        assert status == 200
        assert headers["Referrer-Policy"] == "no-referrer"
        assert b"semagentic-chat.js" in page and listener.token.encode() not in page
        assert request(preview.prefix + "/api/relay/messages", cookie)[0] == 404
        assert request("/chat/other/", cookie)[0] == 404
        path = preview.prefix + "/api/visitor/messages"
        for origin in ("", "https://foreign.example", "http://localhost:9999"):
            assert request(path, cookie, "POST", origin)[0] == 403
        assert request(preview.prefix + "/", cookie, "POST", "http://" + forwarded)[0] == 404
        preview = ChatPreview(preview.prefix, "/unused")
        listener._visitor_handler = preview.response
        assert request(preview.prefix + "/", cookie)[0] == 403
    finally:
        listener.close()


def test_preview_filters_container_responses_and_editor_headers(monkeypatch):
    preview = ChatPreview("/chat/project", "/private/visitor.sock")
    connection = Mock()
    monkeypatch.setattr("semagentic.root.chat.preview.ChatSocket", lambda *a, **kw: connection)
    answer = connection.getresponse.return_value
    answer.status = 200
    answer.headers = Message()
    answer.headers["Content-Type"] = "text/html"
    answer.read.return_value = b"{}"
    request = HttpRequest("GET", preview.prefix + "/api/visitor/chat", {
        "cookie": f"semagentic_access={preview.access}; other=private; semagentic_chat=abc",
        "authorization": "private", "referer": "http://localhost/?token=private",
    })
    assert preview.response(request, None).startswith(b"HTTP/1.1 502")
    forwarded = connection.request.call_args.args[-1]
    assert forwarded["Cookie"] == "semagentic_chat=abc"
    assert "private" not in str(forwarded)
    answer.headers.replace_header("Content-Type", "application/json")
    answer.headers["Set-Cookie"] = "unrelated=value; Max-Age=3600; Path=/"
    answer.headers["Set-Cookie"] = "semagentic_session=abc; Max-Age=1000; Path=/"
    reply = preview.response(request, None)
    assert reply.startswith(b"HTTP/1.1 200")
    assert b"unrelated" not in reply
    assert b"semagentic_session=abc; Path=/chat/project/;" in reply


@pytest.mark.parametrize("path, host, status", [
    ("/favicon.ico", "chat.example", 404),
    ("/chat/project/", "other.example", 403),
])
def test_public_page_keeps_its_body_after_an_empty_response(path, host, status):
    app = Mock(prefix="/chat/project", public="https://chat.example")
    with make_server("127.0.0.1", 0, public_app(app)) as server:
        def get(path, host="chat.example"):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                client.request("GET", path, headers={"Host": host})
                server.handle_request()
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()

        page = get("/chat/project/")
        assert page[0] == 200 and b"semagentic-chat.js" in page[1]
        assert get(path, host) == (status, b"")
        assert get("/chat/project/") == page


@pytest.fixture
def docker_chat():
    if not shutil.which("docker") or subprocess.run(
            ["docker", "image", "inspect", AGENT_RUNTIME_IMAGE], capture_output=True).returncode:
        pytest.skip("requires Docker and the local Semagentic runtime image")
    (semagentic_home() / "instance.json").write_text('{"id":"pytest-chat","port":null}')


@pytest.mark.parametrize("ending", [b"\n", b"!"], ids=["complete", "malformed"])
def test_chat_control_waits_for_the_complete_acknowledgement(ending):
    # Separate datagrams force read boundaries without relying on Docker timing.
    receiver, sender = socket.socketpair(type=socket.SOCK_DGRAM)
    with receiver, sender, receiver.makefile("rb") as replies:
        chat = BuiltinChat(sharing_provider())
        chat.process = Mock(stdin=BytesIO(), stdout=replies)
        chat.process.poll.return_value = None
        sender.send(b"ready")
        sender.send(ending)
        if ending == b"\n":
            chat.revoke_signin("ana")
        else:
            with pytest.raises(EigenError) as failed:
                chat.revoke_signin("ana")
            assert failed.value.code == "supervisor.builtin_chat.no_response"


def test_viewer_about_shows_the_host_version_and_preserves_the_draft(docker_chat, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    version = "1.2.3rc4"
    monkeypatch.setattr(builtin_chat, "__version__", version)
    chat = BuiltinChat(sharing_provider())
    listener = SupervisorListener("127.0.0.1:0", visitor_handler=chat.visitor_response)
    try:
        chat.start()
        with playwright.sync_playwright() as api:
            if not Path(api.chromium.executable_path).exists():
                pytest.skip("Chromium is not installed")
            with api.chromium.launch() as browser:
                page = browser.new_page(viewport={"width": 360, "height": 640})
                page.set_default_timeout(5000)
                page.goto(f"http://127.0.0.1:{listener.port}" + chat.url)
                draft = page.get_by_role("textbox", name="Message")
                draft.fill("Keep this draft")
                settings = page.get_by_role("button", name="Chat settings")
                settings.click()
                dialog = page.get_by_role("dialog", name="Chat settings")
                about = dialog.get_by_role("region", name="About")
                assert version in about.inner_text()
                dialog.get_by_role("combobox", name="Appearance").select_option("dark")
                dialog.get_by_role("button", name="Reset settings").click()
                assert version in about.inner_text()
                page.keyboard.press("Escape")
                assert not dialog.is_visible()
                assert settings.evaluate("button => button.matches(':focus')")
                assert draft.input_value() == "Keep this draft"
    finally:
        listener.close()
        chat.close()


def test_local_chat_is_anonymous_without_signing_out_another_tab(docker_chat):
    playwright = pytest.importorskip("playwright.sync_api")
    chat = BuiltinChat(sharing_provider())
    listener = SupervisorListener("127.0.0.1:0", visitor_handler=chat.visitor_response)
    try:
        chat.start()
        origin = f"http://127.0.0.1:{listener.port}"
        with playwright.sync_playwright() as api:
            if not Path(api.chromium.executable_path).exists():
                pytest.skip("Chromium is not installed")
            with api.chromium.launch() as browser:
                context = browser.new_context()
                context.set_default_timeout(5000)
                signed = context.new_page()
                signed.goto(origin + chat.signin_link("alex"))
                signed.get_by_text("Sign out").wait_for()
                guest = context.new_page()
                guest.goto(origin + chat.url)
                guest.get_by_role("textbox", name="Message").wait_for()
                assert guest.get_by_role("button", name="Call", exact=True).count() == 0
                assert guest.get_by_text("Sign out").count() == 0
                guest.get_by_role("textbox", name="Message").fill("anonymous hello")
                guest.get_by_role("button", name="Send message").click()
                guest.get_by_text("anonymous hello").wait_for()
                signed.reload()
                signed.get_by_text("Sign out").wait_for()
                assert signed.get_by_text("anonymous hello").count() == 0
    finally:
        listener.close()
        chat.close()


@pytest.mark.parametrize(("method", "params"), [
    ("unpublish_chat", {}),
    ("set_chat_hosting", {"builtin": False}),
    ("set_channel_memory", {"memory": {"enabled": False}}),
    ("set_channel_memory", {"memory": {"enabled": True}}),
    ("reset_project", {}),
])
def test_cancel_prepared_sharing_while_stopped(monkeypatch, method, params):
    declare(memory=not params.get("memory", {}).get("enabled"))
    monkeypatch.setattr(builtin_chat, "instance_id", lambda: "pytest-chat")
    tunnel = Mock(url="https://test.trycloudflare.com")
    tunnel.process.poll.return_value = None
    monkeypatch.setattr(cloudflare, "open_tunnel", Mock(return_value=tunnel))
    srv = _Server(monkeypatch)
    try:
        monkeypatch.setattr(server.GatewayProcess, "set_memory_embedding", Mock(), raising=False)
        tab = srv.tab()

        def request(method, **data):
            tab.send_json({"id": 1, "method": method, "params": {"channel": "chat_server", **data}})
            return tab.read_json()

        prepared = request("publish_chat", mode="temporary")["result"]["sharing"]
        assert prepared["public_url"]
        assert request("open_chat")["code"] == "root.server.chat_not_running"
        assert request("chat_signin", account="alex", connection="local")["code"] == "supervisor.builtin_chat.local_stopped"
        _close(tab)
        tab = srv.tab()
        assert request("get_channel")["result"]["sharing"] == prepared
        assert request(method, **params)["ok"]
        tunnel.close.assert_called_once()
        if method == "set_chat_hosting":
            assert request("publish_chat", mode="temporary")["code"] == "root.server.chat_not_builtin"
        _close(tab)
    finally:
        srv.stop()


@pytest.mark.parametrize("memory", [False, True])
def test_prepare_remote_links_before_workflow_start(docker_chat, monkeypatch, memory):
    declare(memory=memory)
    tunnel = Mock(url="https://test.trycloudflare.com")
    tunnel.process.poll.return_value = None
    launch = Mock(return_value=tunnel)
    monkeypatch.setattr(cloudflare, "open_tunnel", launch)
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()

        def request(method, **params):
            tab.send_json({"id": 1, "method": method, "params": {"channel": "chat_server", **params}})
            for _ in range(10):
                reply = tab.read_json()
                if reply["type"] == "result":
                    assert reply["ok"], reply
                    if method == "chat_signin":
                        assert reply["unlogged"]
                    return reply["result"]
            pytest.fail("No reply for " + method)

        settings = request("get_channel")
        assert settings["builtin"] and not settings["running"] and not settings["sharing"]["public_url"]
        sharing = request("publish_chat", mode="temporary", link_hours=48)["sharing"]
        url, port = sharing["public_url"], sharing["port"]
        assert url.startswith(tunnel.url + "/chat/")
        if memory:
            assert not sharing.get("expires_at")
        else:
            assert sharing["expires_at"] == pytest.approx(time.time() + 48 * 3600, abs=5)
        assert request("publish_chat", mode="temporary")["sharing"] == sharing
        if memory:
            def link(account):
                return request("chat_signin", account=account, connection="remote", link_hours=72)["url"]

            revoked = link("pat")
            request("revoke_chat_signin", account="pat")
            replaced = link("alex")
            current = link("alex")
            assert current.startswith(url + "#signin=")
            store = BuiltinStore(str(semagentic_home() / "channels/chat_server/builtin/data/chats.sqlite3"))
            code = urlsplit(current).fragment.removeprefix("signin=")
            expires, = store._db().execute("SELECT expires FROM logins WHERE digest=?", (_hash(code),)).fetchone()
            assert expires == pytest.approx(time.time() + 72 * 3600, abs=15)

        def visit(signin=""):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                path = urlsplit(url).path
                headers = {"Host": urlsplit(url).hostname, "Origin": tunnel.url,
                           "Content-Type": "application/json", "Semagentic-Chat-Server": PROTOCOL_VERSION}
                if signin:
                    code = urlsplit(signin).fragment.removeprefix("signin=")
                    client.request("POST", path + "api/visitor/session", json.dumps({"code": code}), headers)
                else:
                    client.request("GET", path, headers=headers)
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()

        assert visit()[0] == 503
        if memory:
            assert visit(current)[0] == 503
        assert not request("get_channel")["running"]
        assert request("start_server")["active"]
        assert request("get_channel")["sharing"] == sharing
        launch.assert_called_once()
        assert visit()[0] == 200
        if memory:
            assert visit(revoked)[0] == visit(replaced)[0] == 403
            assert visit(current)[0] == 200
        assert not request("stop_server")["active"]
        tunnel.close.assert_called_once()
        assert not request("get_channel")["sharing"]["public_url"]
        with pytest.raises(OSError):
            visit()
        _close(tab)
    finally:
        srv.stop()


def test_local_signin_works_while_a_tunnel_is_active(docker_chat, monkeypatch):
    chat = BuiltinChat(sharing_provider())
    tunnel = Mock(url="https://test.trycloudflare.com")
    tunnel.process.poll.return_value = None
    monkeypatch.setattr(cloudflare, "open_tunnel", Mock(return_value=tunnel))
    try:
        chat.start(require_signin=True)
        with pytest.raises(EigenError) as raised:
            chat.signin_link("alex", connection="remote")
        assert raised.value.code == "supervisor.builtin_chat.sharing_stopped"
        with pytest.raises(EigenError) as raised:
            chat.signin_link("alex", connection="other")
        assert raised.value.code == "supervisor.builtin_chat.invalid_connection"
        chat.publish("temporary", require_signin=True)
        assert chat.status()["expires_at"] is None

        def public_signin(link):
            code = urlsplit(link).fragment.removeprefix("signin=")
            client = http.client.HTTPConnection("127.0.0.1", chat.remote.port, timeout=3)
            try:
                client.request("POST", chat.prefix + "/api/visitor/session", json.dumps({"code": code}),
                               {"Host": urlsplit(tunnel.url).hostname, "Origin": tunnel.url,
                                "Content-Type": "application/json", "Semagentic-Chat-Server": PROTOCOL_VERSION})
                return client.getresponse().status
            finally:
                client.close()

        local = chat.signin_link("alex", connection="local")
        assert local.startswith(chat.preview.url + "#signin=")
        assert public_signin(local) == 403
        remote = chat.signin_link("alex", connection="remote", link_hours=48)
        assert remote.startswith(chat.public_url + "#signin=")
        assert public_signin(remote) == 200
        chat.signin_link("alex", connection="local")
        assert public_signin(remote) == 403
        tunnel.close.assert_not_called()
    finally:
        chat.close()


@pytest.mark.parametrize("hours", [24, 48, 72])
def test_anonymous_sharing_expires_even_without_a_server_or_editor(monkeypatch, hours):
    chat = BuiltinChat(sharing_provider())
    clock = Mock()
    clock.time.return_value = 1000
    monkeypatch.setattr(builtin_chat, "time", clock)
    monkeypatch.setattr(builtin_chat, "instance_id", lambda: "pytest-chat")
    tunnel = Mock(url="https://test.trycloudflare.com")
    tunnel.process.poll.return_value = None
    launch = Mock(return_value=tunnel)
    monkeypatch.setattr(cloudflare, "open_tunnel", launch)
    try:
        chat.publish("temporary", **({} if hours == 24 else {"link_hours": hours}))
        sharing = chat.status()
        assert sharing["expires_at"] == 1000 + hours * 3600
        clock.time.return_value = sharing["expires_at"] - 1
        chat.publish("temporary")
        assert chat.status() == sharing
        launch.assert_called_once()
        clock.time.return_value += 1
        # Nothing polls the editor API while the address expires.
        for _ in range(100):
            if tunnel.close.called:
                break
            time.sleep(0.02)
        tunnel.close.assert_called_once()
        assert not chat.status()["public_url"]
        assert chat.remote is None
    finally:
        chat.close()


def test_open_stream_stops_forwarding_at_the_sharing_deadline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    listener = builtin_chat._Listener(Mock())
    try:
        with socket.socket(socket.AF_UNIX) as server:
            server.bind("public.sock")
            server.listen()
            server.settimeout(3)
            listener.path = "public.sock"
            with socket.create_connection(listener.server_address, timeout=3) as visitor:
                with server.accept()[0] as peer:
                    peer.settimeout(3)
                    visitor.sendall(b"a")
                    assert peer.recv(1) == b"a"
                    listener.expires_at = time.time()
                    visitor.sendall(b"b")
                    assert peer.recv(1) == b""
    finally:
        listener.close()


def test_permanent_host_opens_only_the_public_viewer(docker_chat):
    from chat_serv.sharing.provider import SharingStatus

    provider = Mock()
    provider.status.return_value = SharingStatus("Alternate", "chat.example.com", True)
    provider.start.return_value = "https://chat.example.com"
    chat = BuiltinChat(provider)
    try:
        chat.start(require_signin=True)
        chat.publish("permanent", hostname="chat.example.com", require_signin=True)
        assert not chat.status()["expires_at"]
        signin = chat.signin_link("alex", connection="remote", link_hours=24)
        assert signin.startswith(chat.public_url + "#signin=")

        def get(path, host="chat.example.com"):
            client = http.client.HTTPConnection("127.0.0.1", chat.remote.port, timeout=3)
            try:
                client.request("GET", path, headers={"Host": host})
                response = client.getresponse()
                return response.status, response.getheader("Location")
            finally:
                client.close()

        assert get("/") == (303, chat.prefix + "/")
        assert get("/", "another.example.com")[0] == 403
        assert get(chat.prefix + "/")[0] == 200
        assert get(chat.prefix + "/api/relay/messages")[0] == 404
        assert get("/workflow.js")[0] == 404
        chat.unpublish()
        provider.stop.assert_called_once()
        assert chat.running and chat.url and not chat.status()["public_url"]
    finally:
        chat.close()


def test_publish_only_forwards_visitor_routes_and_stops(docker_chat, monkeypatch):
    chat = BuiltinChat(sharing_provider())
    try:
        chat.start()
        assert chat.status()["public_url"] == ""
        assert chat.remote is None
        tunnel = Mock(url="https://test.trycloudflare.com")
        tunnel.process.poll.return_value = None
        open_tunnel = Mock(return_value=tunnel)
        monkeypatch.setattr(cloudflare, "open_tunnel", open_tunnel)
        with pytest.raises(EigenError) as raised:
            chat.publish("proxy")
        assert raised.value.code == "supervisor.builtin_chat.invalid_publish"
        assert chat.remote is None
        open_tunnel.assert_not_called()
        chat.publish("temporary")
        assert chat.status()["expires_at"] == pytest.approx(time.time() + 24 * 3600, abs=5)
        port = chat.remote.port
        for _ in range(2):
            assert chat.status()["public_url"] == tunnel.url + chat.prefix + "/"
        open_tunnel.assert_called_once()
        host = urlsplit(chat.public_url).hostname
        def status(path, host=host):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                client.request("GET", chat.prefix + path, headers={"Host": host})
                return client.getresponse().status
            finally:
                client.close()
        assert status("/") == 200
        for origin in ("https://malicious.example", ""):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            client.request("POST", chat.prefix + "/api/visitor/messages", body=b"{}",
                           headers={"Host": host, "Origin": origin})
            assert client.getresponse().status == 403
            client.close()
        assert status("/", "other.example") == 403
        assert status("/api/relay/messages") == 404
        assert status("/api/relay/replies") == 404
        tunnel.process.poll.return_value = 1
        assert chat.status()["public_url"] == ""
        open_tunnel.assert_called_once()
        tunnel.close.assert_called_once()
        with pytest.raises(OSError):
            status("/")
        tunnel.process.poll.return_value = None
        chat.publish("temporary", link_hours=72)
        clock = Mock(wraps=time)
        clock.time.return_value = chat.status()["expires_at"]
        monkeypatch.setattr(builtin_chat, "time", clock)
        assert not chat.status()["public_url"]
        assert chat.running and chat.url
        assert chat.signin_link("alex", connection="local").startswith(chat.preview.url)
        open_tunnel.side_effect = cloudflare.TunnelError("Tunnel unavailable")
        with pytest.raises(EigenError) as raised:
            chat.publish("temporary")
        assert raised.value.code == "supervisor.builtin_chat.publish_failed"
        assert chat.remote is None
        assert chat.status()["public_url"] == ""
    finally:
        chat.close()


@pytest.fixture
def local_relay(monkeypatch):
    class LocalRelay(RelayProcess):
        def __init__(self, **kwargs):
            # Real child process and wire protocol, without opening the developer's keychain.
            script = """
from semagentic.relay import relay, __main__
from semagentic import logger
logger.set_output_type("none")
relay.secret_store_needs_passphrase = lambda: False
raise SystemExit(__main__.main())
"""
            super().__init__(command=[sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr(server, "RelayProcess", LocalRelay)
    monkeypatch.setattr(server, "ConversationSupervisors",
                        lambda **kwargs: ConversationSupervisors(process_factory=FakeProcess, **kwargs))


def _wait_for_turn(visitor=0, turn=0):
    """Wait for delivery through the relay to the visitor's supervisor."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if len(FakeProcess.instances) > visitor:
            child = FakeProcess.instances[visitor]
            if len(child.requests) > turn:
                return child
        time.sleep(0.01)
    pytest.fail(f"visitor {visitor} did not reach turn {turn}")



@pytest.mark.parametrize("model,rate,desktop", [("gemini-3.8-live", 16000, False), ("gpt-live-1", 24000, True)])
def test_visitor_call_with_a_real_microphone_worklet_and_relay(docker_chat, monkeypatch, local_relay, model, rate, desktop):
    from support import declare_graph

    playwright = pytest.importorskip("playwright.sync_api")
    declare_graph({"desk": {"can_interact": True, "config": {"model": model}}}, input="chat_server")
    if desktop:
        monkeypatch.setattr(builtin_chat, "_desktop_sockets", lambda: True)
    FakeProcess.instances = []
    frames = []
    monkeypatch.setattr(FakeProcess, "call_frame", lambda self, frame: frames.append(frame), raising=False)

    def wait_for(method):
        for _ in range(200):
            for frame in frames.copy():
                if frame["method"] == method:
                    return frame
            time.sleep(0.03)
        pytest.fail(f"no {method} from the browser")

    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        srv = _Server(monkeypatch)
        try:
            tab = srv.tab()
            tab.send_json({"id": 1, "method": "start_server", "params": {}})
            while (answer := tab.read_json())["type"] != "result":
                pass
            assert answer["ok"], answer
            tab.send_json({"id": 2, "method": "open_chat", "params": {"channel": "chat_server"}})
            while (answer := tab.read_json())["type"] != "result":
                pass
            url = f"http://127.0.0.1:{srv.listener.port}" + answer["result"]["url"]
            with api.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]) as browser:
                page = browser.new_page(viewport={"width": 320 if desktop else 1440, "height": 800},
                                        color_scheme="dark" if desktop else "light")
                page.set_default_timeout(8000)
                page.add_init_script("""
                    const play = AudioBufferSourceNode.prototype.start;
                    AudioBufferSourceNode.prototype.start = function (...args) {
                      document.body.dataset.played = this.buffer.sampleRate;
                      return play.apply(this, args);
                    };
                    const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
                    navigator.mediaDevices.getUserMedia = async options => {
                      if (!window.allowed) throw new DOMException("Denied", "NotAllowedError");
                      return window.mic = await open(options);
                    };
                """)
                page.goto(url)
                call = page.get_by_role("button", name="Call", exact=True)
                call.wait_for()
                assert page.locator("footer button").all_text_contents() == ["Call"]
                assert not FakeProcess.instances
                message = page.get_by_role("textbox", name="Message")
                message.fill("And in Paris?")
                page.get_by_role("button", name="Send message").click()
                assert message.input_value() == "And in Paris?"
                call.click()
                call.wait_for()
                assert not FakeProcess.instances
                page.evaluate("window.allowed = true")
                call.click()
                child = _wait_for_turn()
                assert FakeProcess.instances == [child]
                params = child.requests[0]["params"]
                assert params["call"] == "desk" and params["inputs"] == {}
                assert params["origin"]["conversation"].startswith("~c_")

                def event(kind, **detail):
                    child.on_event({"type": "workflow_event", "event": {
                        "event": {"type": kind, "node": "desk", **detail},
                    }})

                event("call_started")
                audio = wait_for("call_audio")
                assert audio["unlogged"] and len(base64.b64decode(audio["params"]["data"])) == rate * 2 // 25
                child.on_event({"type": "call_audio", "data": "AAAAAA==", "unlogged": True})
                page.locator("body[data-played='24000']").wait_for(state="attached")
                event("call_said", role="user", text="What time is it?")
                activity = page.locator(".activity")
                assert activity.is_hidden()
                log_height = page.locator(".log").bounding_box()["height"]
                event("tool_call", name="mcp__mapbox__directions_tool", input={"private": "argument"})
                child.on_event({"type": "call_audio", "data": "AAAAAA==", "unlogged": True})
                activity.wait_for()
                assert activity.text_content() == "Using mapbox…"
                assert page.locator(".log").bounding_box()["height"] == log_height
                event("tool_result", name="mcp__mapbox__directions_tool", output="private result")
                event("tool_call", name="mcp__mapbox__render_map_tool")
                child.on_event({"type": "call_audio", "data": "AAD/Pw==", "unlogged": True})
                activity.wait_for(state="hidden")
                event("call_said", role="model", text="Noon.")
                activity.wait_for(state="hidden")
                page.locator(".visitor").filter(has_text="What time is it?").wait_for()
                page.get_by_text("Noon.", exact=True).wait_for()
                assert not any(f["method"] == "call_input" for f in frames)
                page.get_by_role("button", name="Send message").click()
                assert wait_for("call_input")["params"]["text"] == "And in Paris?"
                activity.filter(has_text="Working…").wait_for()
                event("tool_call", name="mcp__mapbox__search_and_geocode_tool")
                activity.filter(has_text="Using mapbox…").wait_for()
                message.fill("unfinished draft")
                assert page.locator("footer button").all_text_contents() == ["Hang up"]
                page.get_by_role("button", name="Hang up").click()
                assert page.evaluate("window.mic.getTracks().every(track => track.readyState === 'ended')")
                page.get_by_text("Chat ended. Press Call to start a new one.").wait_for()
                assert activity.is_hidden() and not message.input_value()
                assert not page.locator(".msg").count()
                page.reload()
                page.get_by_text("new", exact=True).wait_for()
                assert not page.locator(".msg").count()
                assert len(child.requests) == 1
                page.evaluate("window.allowed = true")
                call.click()
                previous = child
                child = _wait_for_turn(visitor=1)
                assert child.execution_root != previous.execution_root
                assert len(child.requests) == 1
                event("call_started")
                page.get_by_text("on a call", exact=True).wait_for()
                # A failed end request must leave a way to retry without reopening the mic.
                page.route("**/api/visitor/end", lambda route: route.abort(), times=1)
                page.get_by_role("button", name="Hang up").click()
                retry = page.get_by_role("button", name="Retry ending chat")
                retry.wait_for()
                assert page.evaluate("window.mic.getTracks().every(track => track.readyState === 'ended')")
                retry.click()
                page.get_by_text("Chat ended. Press Call to start a new one.").wait_for()
                assert page.evaluate("window.mic.getTracks().every(track => track.readyState === 'ended')")
                assert call.is_visible()
            _close(tab)
        finally:
            srv.stop()


@pytest.mark.parametrize("desktop", [False, True] if hasattr(os, "O_PATH") and not builtin_chat._desktop_sockets() else [True])
def test_workflow_receives_a_signed_in_browser_message_and_replies(docker_chat, monkeypatch, desktop, capsys, local_relay):
    monkeypatch.setattr(builtin_chat, "_desktop_sockets", lambda: desktop)
    playwright = pytest.importorskip("playwright.sync_api")
    declare()
    other = resolve_user("ana", "", "external")
    FakeProcess.instances = []

    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        srv = _Server(monkeypatch)
        try:
            tab = srv.tab()
            tab.send_json({"id": 1, "method": "start_server", "params": {}})
            # Status reaches the editor even with an empty queue, before
            # anyone opens the Chat viewer or asks for a manual refresh.
            startup = [tab.read_json() for _ in range(4)]
            [schedules] = [f["schedules"] for f in startup if f["type"] == "schedules"]
            assert [(row["name"], row["armed"]) for row in schedules] == [(COMPACTION_SCHEDULE, True)]
            assert [f["ok"] for f in startup if f["type"] == "result"] == [True]
            assert [(f["channel"], f["state"]) for f in startup if f["type"] == "channel_state"] == [
                ("chat_server", "connecting"), ("chat_server", "connected"),
            ]
            tab.send_json({"id": 4, "method": "open_chat", "params": {"channel": "chat_server"}})
            launch = _reply(tab, 4)
            assert launch["ok"], launch.get("code")
            assert launch["unlogged"]
            assert launch["result"]["url"].startswith("/chat/")
            origin = f"http://127.0.0.1:{srv.listener.port}"
            tab.send_json({"id": 2, "method": "chat_signin",
                           "params": {"channel": "chat_server", "account": "ana", "connection": "local"}})
            frame = _reply(tab, 2)
            assert frame["ok"], frame.get("code")
            assert frame["unlogged"]
            with api.chromium.launch() as browser:
                page = browser.new_page()
                page.set_default_timeout(8000)
                page.goto(origin + launch["result"]["url"])
                page.locator("textarea:disabled").wait_for()
                assert "/open/" not in page.url
                assert srv.listener.token not in page.url
                # Follow the link from another site, as a visitor opening it
                # from a message would. The redirect must still work.
                page.route("http://editor.test/", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body>editor</body></html>"))
                page.goto("http://editor.test/")
                page.evaluate("url => location.replace(url)", origin + frame["result"]["url"])
                page.get_by_text("Sign out").wait_for()
                page.get_by_role("link", name="Chat settings").click()
                page.get_by_role("dialog", name="Chat settings").get_by_role("button", name="Done").click()
                page.get_by_role("button", name="Yes, continue").click()
                message = page.get_by_role("textbox", name="Message")
                end = page.get_by_role("button", name="End this chat")
                assert end.is_disabled()
                message.fill("hello")
                page.get_by_role("button", name="Send message").click()
                child = _wait_for_turn()
                assert not page.url.endswith(frame["result"]["url"].split("#")[-1])
                users = list_users()
                assert len(users) == 2
                assert [u.to_dict()["account_label"] for u in users if u.user_id != other] == ["ana"]
                assert FakeProcess.instances == [child]
                assert child.requests[0]["params"]["inputs"] == {"assistant:input": ["hello"]}
                child.on_event({"type": "workflow_event", "event": {
                    "type": "event", "event": {"type": "output", "output": {"text": "answer"}},
                }})
                page.get_by_text("answer", exact=True).wait_for()
                assert end.is_enabled()
                page.evaluate("navigator.clipboard.writeText = async text => { window.copied = text; }")
                page.get_by_role("button", name="Copy text to clipboard").click()
                copied = page.evaluate("window.copied")
                assert "hello" in copied and "answer" in copied and "ana" not in copied
                assert "assistant" in copied

                # A new turn after withdrawal must start without the old supervisor's grant.
                page.get_by_role("button", name="Chat settings").click()
                page.get_by_role("button", name="Memory is on").click()
                page.get_by_role("button", name="Turn off memory").click()
                message.fill("another question")
                page.get_by_role("button", name="Send message").click()
                next_child = _wait_for_turn(visitor=1)
                assert next_child.requests[0]["params"]["inputs"] == {"assistant:input": ["another question"]}
                assert not getattr(next_child.service, "keywords", {}).get("memory")
                assert [u.consent for u in list_users() if u.user_id != other] == [""]
                page.get_by_text("Sign out").click()
                page.get_by_text("Sign out").wait_for(state="detached")
                page.get_by_text("answer", exact=True).wait_for(state="detached")
                assert page.get_by_role("button", name="Copy text to clipboard").is_hidden()
                # A shared link can be opened in the same tab after signing out.
                fragment = urlsplit(frame["result"]["url"]).fragment
                page.goto(page.url + "#" + fragment)
                page.get_by_text("Sign out").wait_for()
                assert not urlsplit(page.url).fragment
                tab.send_json({"id": 5, "method": "revoke_chat_signin", "unlogged": True,
                               "params": {"channel": "chat_server", "account": "ana"}})
                revoked = _reply(tab, 5)
                assert revoked["ok"], revoked.get("code")
                page.reload()
                page.locator("textarea:disabled").wait_for()
                assert page.get_by_role("textbox", name="Message").is_disabled()
                assert page.get_by_text("Sign out").count() == 0
                page.goto(origin + frame["result"]["url"])
                page.locator("textarea:disabled").wait_for()
                assert page.get_by_text("Sign out").count() == 0
                assert not urlsplit(page.url).fragment
                assert len(list_users()) == 2
            tab.send_json({"id": 3, "method": "stop_server", "params": {}})
            stopped = _reply(tab, 3)
            assert stopped["ok"], stopped.get("code")
            _close(tab)
        finally:
            srv.stop()
        assert "[relay] chat_server: cannot reach built-in chat server" not in capsys.readouterr().err


def test_scheduled_event_reaches_each_builtin_visitor_without_another_prompt(docker_chat, monkeypatch, local_relay):
    from support import declare_graph

    playwright = pytest.importorskip("playwright.sync_api")
    declare_graph({
        "announcer": {"can_interact": True, "listens_to": ["publisher:finish_turn"]},
        "publisher": {"schedules": [{"name": "news", "repeat": "day", "at": "07:00",
                                     "timezone": "UTC", "enabled": False}]},
    })
    FakeProcess.instances = []

    def emit(child, kind, **values):
        child.on_event({"type": "workflow_event", "event": {
            "type": "event", "event": {"type": kind, **values},
        }})

    def finish(child, node):
        emit(child, "pass_complete", result={"nodes": [{"node": node, "status": "ok", "detail": ""}]})

    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        srv = _Server(monkeypatch)
        tab = srv.tab()
        try:
            tab.send_json({"id": 1, "method": "start_server", "params": {}})
            assert _reply(tab, 1)["ok"]
            with api.chromium.launch() as browser:
                pages = []
                for number in (2, 3):
                    tab.send_json({"id": number, "method": "open_chat", "params": {"channel": "chat_server"}})
                    url = _reply(tab, number)["result"]["url"]
                    page = browser.new_page()
                    pages.append(page)
                    page.set_default_timeout(10000)
                    page.goto(f"http://127.0.0.1:{srv.listener.port}" + url)
                    message = page.get_by_role("textbox", name="Message")
                    message.fill("Hello")
                    message.press("Enter")
                    child = _wait_for_turn(visitor=len(pages) - 1)
                    emit(child, "output", output={"text": "Welcome"})
                    finish(child, "announcer")
                    page.get_by_text("Welcome", exact=True).wait_for()
                first, second = FakeProcess.instances
                tab.send_json({"id": 4, "method": "run_schedule_now", "params": {"name": "news"}})
                assert _reply(tab, 4)["result"]["started"]
                publisher = FakeProcess.instances[2]
                assert publisher.requests[0]["params"]["chain"] == "publisher"
                finish(publisher, "publisher")
                deadline = time.monotonic() + 5
                while min(len(first.requests), len(second.requests)) < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                for child, label in ((first, "Ana"), (second, "Ben")):
                    assert len(child.requests) == 2
                    params = child.requests[1]["params"]
                    assert params["wake"] == ["announcer"] and "publisher:finish_turn" in params["opening"]
                    emit(child, "output", output={"text": f"News for {label}"})
                    finish(child, "announcer")
                for page, own, other in ((pages[0], "Ana", "Ben"), (pages[1], "Ben", "Ana")):
                    page.get_by_text(f"News for {own}", exact=True).wait_for()
                    assert not page.get_by_text(f"News for {other}", exact=True).count()
                assert len(FakeProcess.instances) == 3
        finally:
            _close(tab)
            srv.stop()


@pytest.mark.parametrize("invite_only", [False, True], ids=["default", "invite-only"])
def test_map_playbook_in_the_chat_viewer(docker_chat, monkeypatch, local_relay, invite_only):
    from semagentic.graph.workflow_config import write_workflow
    from semagentic.mcp import mapbox
    from semagentic.mcp.apps import MAPBOX_APP_URI, app_context
    from semagentic.mcp.spec import normalize_tools, tools_hash
    from semagentic.mcp.store import approve_server, write_server
    from semagentic.root.project_file import load_project_file
    from semagentic.supervisor.channel_store import create_invite, set_channel_admission
    from semagentic.supervisor.gateway_process import GatewayClientError
    from semagentic.supervisor.workspace import graph_file
    from test_mapbox_viewer import PARAMS, ROUTE, SECRET, route_request
    from test_mcp_apps import MAP_TOOL
    from test_supervisor_transport import FakeGateway

    playwright = pytest.importorskip("playwright.sync_api")
    project = load_project_file(Path(__file__).parents[1] / "playbook/map_nav/map_nav.yaml")
    write_workflow(project.graph, graph_file())
    settings = project.channels["chat_server"]
    assert settings.builtin and settings.admission == "anyone" and settings.rendering == "html"
    set_channel_admission("chat_server", "invited" if invite_only else settings.admission)
    set_channel_rendering("chat_server", settings.rendering)
    if invite_only:
        code, _ = create_invite("chat_server")
    spec, = project.mcp_servers
    write_server(spec)
    # The visitor exercises the interactive map, but the playbook also grants
    # the navigator these six tools for finding places and preparing routes.
    tools, _ = normalize_tools("mapbox", [MAP_TOOL, *(
        {"name": name, "description": name, "inputSchema": {"type": "object"}}
        for name in ("directions_tool", "ground_location_tool", "place_details_tool",
                     "reverse_geocode_tool", "search_and_geocode_tool", "static_map_image_tool")
    )])
    approve_server(spec, tools)
    fingerprint = tools_hash(tools)
    tool = "mcp__mapbox__render_map_tool"
    app = {"tool": tool, "hash": fingerprint, "uri": MAPBOX_APP_URI,
           "context": app_context(spec.to_dict(), fingerprint), **route_request(PARAMS)}
    reads, tiles = [], []
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")

    def get(request, **options):
        assert urlsplit(request.full_url).hostname == "api.mapbox.com"
        assert SECRET in request.full_url and options["follow_redirects"] is False
        if "/tiles/" in request.full_url:
            return BytesIO(png)
        return BytesIO(json.dumps({"routes": [ROUTE]}).encode())

    monkeypatch.setattr(mapbox, "egress_urlopen", get)

    def read(self, source, name, approval, rid, *, visitor, proxy, map_request):
        if "tile" in map_request:
            tiles.append(map_request["tile"])
        else:
            reads.append((source, name, approval, visitor))
            if len(reads) == 1:
                raise GatewayClientError("private diagnostic", code="mcp.mapbox.access")
        return mapbox.render(map_request, SECRET)

    monkeypatch.setattr(FakeGateway, "read_mcp_app", read, raising=False)
    FakeProcess.instances = []
    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        srv = _Server(monkeypatch)
        try:
            tab = srv.tab()

            def command(method, params):
                tab.send_json({"id": 1, "method": method, "params": params})
                for _ in range(40):
                    reply = tab.read_json()
                    if reply["type"] in ("result", "error"):
                        assert reply.get("ok"), reply
                        return reply.get("result")
                pytest.fail(method)

            command("start_server", {})
            url = command("open_chat", {"channel": "chat_server"})["url"]
            origin = f"http://127.0.0.1:{srv.listener.port}"
            with api.chromium.launch() as browser:
                page = browser.new_page()
                network_leaks = []
                page.on("request", lambda request: network_leaks.append(True) if
                        "mapbox.com" in request.url or SECRET in request.url else None)
                page.set_default_timeout(10000)
                page.goto(origin + url)
                assert urlsplit(page.url).hostname.endswith(".localhost")
                assert page.evaluate("fetch('/').then(r => r.status)") == 404
                preferences = page.get_by_role("button", name="Chat settings")
                maps = page.get_by_role("combobox", name="Interactive maps")
                preferences.click()
                assert maps.input_value() == "auto"
                maps.select_option(label="Open on click")
                page.get_by_role("button", name="Done").click()
                message = page.get_by_role("textbox", name="Message")
                if invite_only:
                    message.fill("hey")
                    page.get_by_label("Send message").click()
                    page.get_by_text("/invite CODE", exact=True).wait_for()
                    assert not FakeProcess.instances
                    message.fill("/invite " + code)
                    page.get_by_label("Send message").click()
                    page.get_by_text("You're connected.", exact=False).wait_for()
                message.fill("Directions from A to B")
                page.get_by_label("Send message").click()
                child = _wait_for_turn()
                assert FakeProcess.instances == [child]
                assert child.requests[0]["params"]["inputs"] == {"navigator:input": ["Directions from A to B"]}

                def publish(event):
                    child.on_event({"type": "workflow_event", "event": {
                        "type": "event", "event": {"node": "navigator", **event}}})

                activity = page.locator(".activity")
                activity.filter(has_text="Working…").wait_for()
                publish({"type": "thinking_chunk", "text": "Looking up "})
                publish({"type": "thinking_chunk", "text": "<stops>"})
                activity.filter(has_text="Thinking…").wait_for()
                assert activity.text_content() == "Thinking…"
                publish({"type": "tool_call", "name": tool, "id": "call", "input": {"token": SECRET}})
                activity.filter(has_text="Using mapbox…").wait_for()
                assert activity.text_content() == "Using mapbox…"
                page.evaluate("navigator.clipboard.writeText = async text => { window.copied = text; }")
                page.get_by_role("button", name="Copy text to clipboard").click()
                copied = page.evaluate("window.copied")
                assert "Directions from A to B" in copied and "Working on your request." not in copied
                assert tool not in copied and "Looking up" not in copied and "Using mapbox" not in copied
                publish({"type": "tool_result", "name": tool, "id": "call", "app": app})
                publish({"type": "tool_result", "name": tool, "id": "alternate", "app": app})
                publish({"type": "output", "output": {"node": "navigator", "port": "output", "text": "12 miles"}})
                cards = page.locator(".msg.map")
                button = cards.first.get_by_role("button", name="Open interactive map")
                alternate = cards.nth(1).get_by_role("button", name="Open interactive map")
                alternate.wait_for()
                assert activity.is_hidden()
                labels = page.locator(".msg.agent .msg-label")
                assert set(labels.all_text_contents()) == {"navigator"}
                page.get_by_role("button", name="Copy text to clipboard").click()
                copied = page.evaluate("window.copied")
                assert "navigator" in copied and "mapbox://" not in copied and SECRET not in copied
                assert reads == []
                history = page.evaluate("""version => fetch('api/visitor/chat',
                    {headers: {'Semagentic-Chat-Server': version}}).then(r => r.json())""", PROTOCOL_VERSION)
                assert "mapbox://" not in json.dumps(history)
                assert tool not in json.dumps(history) and "Looking up" not in json.dumps(history)
                key = history["items"][-1]["content"]["id"]

                def lookup(tab, path):
                    return tab.evaluate("""([key, version]) => fetch('api/visitor/content/' + key,
                        {headers: {'Semagentic-Chat-Server': version}}).then(r => r.status)""", [path, PROTOCOL_VERSION])

                other = browser.new_page()
                other.goto(origin + url)
                assert lookup(other, key) == 404
                assert lookup(other, key + "/tiles/streets/1/0/0") == 404
                other.close()
                pane = page.get_by_role("region", name="Interactive map")
                divider = page.get_by_role("separator", name="Resize viewer")
                assert not pane.count()
                message.fill("Can we stop along the way?")
                button.click()
                page.get_by_text("MAPBOX_API_KEY", exact=False).wait_for()
                assert not page.get_by_text("private diagnostic", exact=False).count()
                assert not pane.count() and not divider.count() and not page.locator("iframe").count()
                button.click()
                view = pane.frame_locator("iframe")
                view.locator(".leaflet-tile-loaded").first.wait_for()
                assert not page.locator(".log iframe").count()
                assert message.input_value() == "Can we stop along the way?"
                assert tiles and tiles[0].startswith("streets/")
                view.locator("path.leaflet-interactive").last.wait_for()
                assert page.locator("iframe").get_attribute("sandbox") == "allow-scripts"
                view.get_by_role("button", name="Zoom in").click()
                page.get_by_role("button", name="Fit map").click()
                with page.expect_response(lambda response: "/tiles/satellite/" in response.url and response.ok):
                    page.get_by_label("Map style").select_option("satellite")
                view.locator(".leaflet-tile-loaded").first.wait_for()
                assert any(tile.startswith("satellite/") for tile in tiles)
                page.get_by_role("button", name="Fullscreen").click()
                page.get_by_role("button", name="Exit fullscreen").click()
                page.get_by_role("button", name="Fullscreen").wait_for()
                assert not network_leaks
                assert reads == [(spec, tool, fingerprint, True)] * 2
                first_frame = pane.locator("iframe").element_handle()
                alternate.click()
                view.locator(".map-pin.start").wait_for()
                assert button.is_visible() and page.locator("iframe").count() == 1
                assert not first_frame.evaluate("frame => frame.isConnected")
                assert message.input_value() == "Can we stop along the way?"
                page.get_by_role("button", name="Close viewer").click()
                assert not page.locator("iframe").count() and not divider.count()
                assert message.input_value() == "Can we stop along the way?"
                page.reload()
                preferences.click()
                assert maps.input_value() == "manual"
                page.get_by_role("button", name="Reset settings").click()
                assert maps.input_value() == "auto"
                page.get_by_role("button", name="Done").click()
                button.click()
                view.locator(".map-pin.end").wait_for()
                assert set(labels.all_text_contents()) == {"navigator"}
                page.get_by_role("button", name="End this chat").click()
                page.locator("iframe").wait_for(state="detached")
                assert lookup(page, key) == 404
                assert lookup(page, key + "/tiles/streets/1/0/0") == 404
                assert len(reads) == 4
            command("stop_server", {})
            _close(tab)
        finally:
            srv.stop()
