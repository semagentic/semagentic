"""Integration between the managed server, its browser client and the ordinary chat relay."""

import http.client
from email.message import Message
import sys
import os
from pathlib import Path
import shutil
import subprocess
import time
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from chat_serv.app import HttpError
from chat_serv.builtin import BuiltinStore
from semagentic.constants import AGENT_RUNTIME_IMAGE
from semagentic.home import semagentic_home
from semagentic.memory.users import list_users, resolve_user
from semagentic.supervisor.relay_process import RelayProcess
from semagentic.root import server
from semagentic.root.scheduler import COMPACTION_SCHEDULE
from semagentic.root.conversations import ConversationSupervisors
from semagentic.runtime.errors import EigenError
from semagentic.supervisor import builtin_chat
from semagentic.supervisor.builtin_chat import BuiltinChat
from semagentic.supervisor.chat_preview import ChatPreview
from semagentic.supervisor.httprequest import HttpRequest
from semagentic.supervisor.transport import SupervisorListener
from semagentic.supervisor.channel_store import (
    ensure_channel, read_channel_state, read_chats, record_chat, set_channel_service_url,
    set_chat_hosting, write_channel_state,
)
from test_memory_flow import declare
from test_root_conversations import FakeProcess
from test_session_lifetime import _Server, _close


def test_external_and_builtin_keep_separate_queues_and_event_subscribers():
    assert ensure_channel("chat_server").builtin
    record_chat("chat_server", "~local", "local")
    write_channel_state("chat_server", {"cursor": "15"})
    set_channel_service_url("chat_server", "https://shop.example/chat/api")
    assert not ensure_channel("chat_server").builtin
    assert not read_chats("chat_server")
    assert not read_channel_state("chat_server")
    write_channel_state("chat_server", {"cursor": "7"})
    local = set_chat_hosting(True)
    assert not local.provider_hosts
    assert read_channel_state("chat_server") == {"cursor": "15"}
    assert read_chats("chat_server")[0]["conversation"] == "~local"
    assert set_chat_hosting(False).provider_hosts == ("shop.example",)
    assert read_channel_state("chat_server") == {"cursor": "7"}


def test_managed_links_are_single_use_expire_and_can_be_revoked(tmp_path, monkeypatch):
    store = BuiltinStore(str(tmp_path / "chats.db"))
    store.issue("ana", "first")
    store.issue("ana", "second")
    with pytest.raises(HttpError):
        store.redeem("first")
    token = store.redeem("second")
    assert store.account(token) == "ana"
    with pytest.raises(HttpError):
        store.redeem("second")
    store.revoke(token)
    assert not store.account(token)
    store.issue("ana", "third")
    future = time.time() + 1000
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(HttpError):
        store.redeem("third")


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
    monkeypatch.setattr("semagentic.supervisor.chat_preview.ChatSocket", lambda *a, **kw: connection)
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


@pytest.fixture
def docker_chat():
    if not shutil.which("docker") or subprocess.run(
            ["docker", "image", "inspect", AGENT_RUNTIME_IMAGE], capture_output=True).returncode:
        pytest.skip("requires Docker and the local Semagentic runtime image")
    (semagentic_home() / "instance.json").write_text('{"id":"pytest-chat","port":null}')


def test_publish_only_forwards_visitor_routes_and_stops(docker_chat, monkeypatch):
    chat = BuiltinChat()
    try:
        chat.start()
        assert chat.status()["public_url"] == ""
        assert chat.remote is None
        with pytest.raises(EigenError):
            chat.publish("proxy", "http://shop.example", 8108)
        assert chat.remote is None
        tunnel = Mock(url="https://test.trycloudflare.com")
        tunnel.process.poll.return_value = None
        monkeypatch.setattr(builtin_chat, "open_tunnel", lambda port, program: tunnel)
        chat.publish("temporary", "", None)
        port = chat.remote.port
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
        chat.unpublish()
        tunnel.close.assert_called_once()
        with pytest.raises(OSError):
            status("/")
        chat.publish("proxy", "https://chat.example", port)
        assert status("/", "chat.example") == 200
        assert status("/") == 403
        assert chat.status() == {"public_url": chat.public_url, "port": port, "temporary": False}
    finally:
        chat.close()


@pytest.mark.parametrize("desktop", [False, True] if hasattr(os, "O_PATH") and not builtin_chat._desktop_sockets() else [True])
def test_workflow_receives_a_signed_in_browser_message_and_replies(docker_chat, monkeypatch, desktop):
    monkeypatch.setattr(builtin_chat, "_desktop_sockets", lambda: desktop)
    playwright = pytest.importorskip("playwright.sync_api")
    declare()
    other = resolve_user("ana", "", "external")
    FakeProcess.instances = []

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
    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        srv = _Server(monkeypatch)
        try:
            tab = srv.tab()
            tab.send_json({"id": 1, "method": "start_server", "params": {}})
            # Status reaches the editor even with an empty queue, before
            # anyone opens the visitor page or asks for a manual refresh.
            startup = [tab.read_json() for _ in range(4)]
            [schedules] = [f["schedules"] for f in startup if f["type"] == "schedules"]
            assert [(row["name"], row["armed"]) for row in schedules] == [(COMPACTION_SCHEDULE, True)]
            assert [f["ok"] for f in startup if f["type"] == "result"] == [True]
            assert [(f["channel"], f["state"]) for f in startup if f["type"] == "channel_state"] == [
                ("chat_server", "connecting"), ("chat_server", "connected"),
            ]
            tab.send_json({"id": 4, "method": "open_chat", "params": {"channel": "chat_server"}})
            launch = tab.read_json()
            assert launch["unlogged"]
            assert launch["result"]["url"].startswith("/chat/")
            origin = f"http://127.0.0.1:{srv.listener.port}"
            tab.send_json({"id": 2, "method": "chat_signin", "params": {"channel": "chat_server", "account": "ana"}})
            frame = tab.read_json()
            assert frame["unlogged"]
            with api.chromium.launch() as browser:
                page = browser.new_page()
                page.set_default_timeout(8000)
                page.goto(origin + launch["result"]["url"])
                page.locator("textarea").wait_for()
                assert "/open/" not in page.url
                assert srv.listener.token not in page.url
                # Follow the link from another site, as a visitor opening it
                # from a message would. The redirect must still work.
                page.route("http://editor.test/", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body>editor</body></html>"))
                page.goto("http://editor.test/")
                page.evaluate("url => location.replace(url)", origin + frame["result"]["url"])
                page.get_by_text("Sign out").wait_for()
                page.locator("textarea").fill("hello")
                page.get_by_text("Send", exact=True).click()
                page.get_by_text("Working on your request.").wait_for()
                assert not page.url.endswith(frame["result"]["url"].split("#")[-1])
                users = list_users()
                assert len(users) == 2
                assert [u.to_dict()["account_label"] for u in users if u.user_id != other] == ["ana"]
                child, = FakeProcess.instances
                assert child.requests[0]["params"]["inputs"] == {"assistant:input": ["hello"]}
                child.on_event({"type": "workflow_event", "event": {
                    "type": "event", "event": {"type": "output", "output": {"text": "answer"}},
                }})
                page.get_by_text("answer", exact=True).wait_for()
                page.get_by_text("Sign out").click()
                page.get_by_text("Sign out").wait_for(state="detached")
                page.get_by_text("answer", exact=True).wait_for(state="detached")
            tab.send_json({"id": 3, "method": "stop_server", "params": {}})
            for _ in range(20):
                if tab.read_json().get("type") == "result":
                    break
            else:
                pytest.fail("the chat server did not stop")
            _close(tab)
        finally:
            srv.stop()
