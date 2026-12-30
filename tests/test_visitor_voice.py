"""Visitor calls stay with their admitted chat and current browser session."""

import base64
from dataclasses import replace
import json
from queue import Queue
import socket
import tempfile
import threading
from unittest.mock import Mock

import pytest

from chat_serv.core.app import Config
from chat_serv.builtin.server import BuiltinServer, BuiltinStore, _Handler, _Server, public_app, relay_app
from semagentic.relay.message import InboundMessage
from semagentic.relay.spec import default_channel_spec
from semagentic.relay.voice import VisitorCalls
from semagentic.root.conversations import ConversationSupervisors
from semagentic.root.memory import memory_settings
from semagentic.supervisor.channel_driver import ChannelDriver
from semagentic.supervisor.channel_store import (
    consent_revision, create_invite, read_chats, set_channel_admission, set_channel_memory,
)
from semagentic.websocket import WebSocketConnection, accept_key
from support import declare_graph
from test_root_conversations import FakeProcess


def caller(number, marker="1", account=""):
    chat = f"~c_{number:016x}"
    config = memory_settings()
    return InboundMessage("chat_server", chat, chat, marker, "Voice call", reply_to=marker,
                          starts_call=True, user_account=account,
                          memory_consent=consent_revision(config) if account and config else "")


def workflow():
    declare_graph({"desk": {"can_interact": True, "config": {"model": "gpt-live-1"},
                            "memory_instructions": "Remember the visitor's time zone."}}, input="chat_server")
    FakeProcess.instances = []
    relay = Mock()
    editor = []
    root = ConversationSupervisors(service=lambda *args: {}, relay=relay, process_factory=FakeProcess,
                                   on_job_event=editor.append)
    spec = default_channel_spec("chat_server")
    return ChannelDriver(relay, {spec.key: spec}, conversations=root), root, relay, editor


def test_visitor_call_requires_builtin_voice_admission_and_capacity():
    driver, root, relay, _ = workflow()
    spec = driver.specs["chat_server"]
    for number, settings in enumerate([{"builtin": False}, {"admission": "invited"}]):
        driver.specs["chat_server"] = replace(spec, **settings)
        driver.on_event(caller(number).to_wire())
        refused = relay.send_call.call_args
        assert refused.args[0].conversation == caller(number).conversation
        assert refused.kwargs["ended"] and refused.kwargs["code"] == "supervisor.channel_driver.call_refused"
        assert not FakeProcess.instances and not read_chats("chat_server")

    driver.specs["chat_server"] = replace(spec, max_open_chats=1)
    driver.on_event(replace(caller(3), starts_call=False).to_wire())
    reply = relay.send.call_args.args[0]
    assert reply.conversation == caller(3).conversation and reply.reply_to == caller(3).reply_to
    assert reply.text and not FakeProcess.instances and not read_chats("chat_server")

    request = caller(3, "2")
    driver.on_event(request.to_wire())
    driver.on_event(request.to_wire())
    driver.on_event(caller(4).to_wire())
    refused = relay.send_call.call_args
    assert refused.args[0].conversation == caller(4).conversation
    assert refused.kwargs["ended"] and refused.kwargs["code"] == "supervisor.channel_driver.call_refused"
    child, = FakeProcess.instances
    assert len(child.requests) == 1
    assert child.requests[0]["params"]["origin"]["conversation"] == request.conversation
    assert [chat["conversation"] for chat in read_chats("chat_server")] == [request.conversation]
    root.close()


def test_an_invite_admits_only_the_chat_that_redeemed_it():
    driver, root, relay, _ = workflow()
    set_channel_admission("chat_server", "invited")
    code, _ = create_invite("chat_server")
    for number in (1, 2):
        invite = replace(caller(number), starts_call=False, text=f"/invite {code}")
        driver.on_event(invite.to_wire())
        driver.on_event(caller(number, "2").to_wire())
    child, = FakeProcess.instances
    assert child.requests[0]["params"]["origin"]["conversation"] == caller(1).conversation
    assert relay.send_call.call_args.args[0].conversation == caller(2).conversation
    assert relay.send_call.call_args.kwargs["ended"]
    root.close()


@pytest.mark.parametrize("stop", ["invited", "worker_exit"])
def test_visitor_call_stops_when_admission_or_worker_is_lost(stop):
    driver, root, relay, _ = workflow()
    set_channel_admission("chat_server", "anyone")
    request = caller(1)
    driver.on_event(request.to_wire())
    child, = FakeProcess.instances
    child.call_frame = Mock()
    child.on_event({"type": "workflow_event", "event": {"event": {"type": "call_started", "node": "desk"}}})
    if stop == "invited":
        set_channel_admission("chat_server", "invited")
    else:
        child.close()
    root.visitor_call_frame({"type": "visitor_audio", "conversation": request.conversation,
                             "message_id": request.message_id, "data": "AAAAAA=="})
    relay.send_call.assert_called_with(request, ended=True)
    child.call_frame.assert_called_once_with({"method": "call_end"})
    root.close()


def test_audio_and_typed_input_follow_only_the_live_caller_and_transcripts_do_not_echo():
    driver, root, relay, editor = workflow()
    set_channel_memory("chat_server", {"enabled": True})
    one, two = caller(1, "1", "\0builtin:A"), caller(2, "2", "\0builtin:B")
    for visitor in (one, two):
        driver.on_event(visitor.to_wire())
        child = FakeProcess.instances[-1]
        child.call_frame = Mock()
        child.on_event({"type": "workflow_event", "event": {"event": {"type": "call_started", "node": "desk"}}})
    first, second = FakeProcess.instances
    assert first.service.keywords["memory"].user_id != second.service.keywords["memory"].user_id
    assert "builtin:A" not in str(first.requests)
    frame = {"type": "visitor_audio", "conversation": one.conversation, "message_id": "1", "data": "AAAAAA=="}
    root.visitor_call_frame({**frame, "message_id": "2"})
    root.visitor_call_frame({**frame, "conversation": two.conversation})
    first.call_frame.assert_not_called()
    second.call_frame.assert_not_called()
    root.visitor_call_frame(frame)
    first.call_frame.assert_called_once_with({"method": "call_audio", "params": {"data": frame["data"]}, "unlogged": True})
    first.on_event({"type": "call_audio", "clear": True, "private": "not for the page"})
    relay.send_call.assert_called_with(one, clear=True)
    assert not any(event["type"] == "call_audio" for event in editor)
    assert "AAAAAA==" not in str(root.jobs())

    assert not root.typed_into_call(replace(one, memory_consent="", text="hello"))
    assert not root.typed_into_call(replace(one, user_account=two.user_account, text="hello"))
    root.visitor_call_frame({**frame, "type": "visitor_hangup"})
    first.call_frame.assert_called_with({"method": "call_end"})
    assert not root.typed_into_call(one)
    second.call_frame.assert_not_called()
    root.end("chat_server", two.conversation)
    relay.send_call.assert_called_with(two, ended=True)
    root.close()


@pytest.mark.parametrize("stop", ["revoke", "end", "undersize", "oversize", "malformed"])
def test_public_voice_socket_checks_origin_signin_revocation_and_live_marker(tmp_path, stop):
    store = BuiltinStore(str(tmp_path / "chat.db"))
    app = BuiltinServer(Config(database=store.path), store, voice={"input_rate": 16000, "output_rate": 24000})
    app.public = "https://chat.example"
    app.require_signin = True
    store.issue("ana", "code", remote=True)
    session = store.redeem("code", remote=True)
    cookie, chat = store.new_visitor("ana")
    key = "dGhlIHNhbXBsZSBub25jZQ=="

    with tempfile.TemporaryDirectory(dir="/tmp") as links, \
            _Server(links + "/public", _Handler) as public, _Server(links + "/relay", _Handler) as private:
        for server, role, handler in [(public, "public", public_app), (private, "relay", relay_app)]:
            server.set_app(handler(app))
            server.calls, server.role = app.calls, role
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()

        def connect(origin=app.public, token=session, version="13"):
            sock = socket.socket(socket.AF_UNIX)
            sock.settimeout(3)
            sock.connect(links + "/public")
            sock.sendall((f"GET /chat/api/visitor/call HTTP/1.1\r\nHost: chat.example\r\nOrigin: {origin}\r\n"
                          f"Cookie: semagentic_chat={cookie}; semagentic_session={token}\r\n"
                          f"Sec-WebSocket-Version: {version}\r\n"
                          f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n\r\n").encode())
            return sock

        events = Queue()
        calls = VisitorCalls(links + "/relay", events.put)
        try:
            for invalid in ({"origin": ""}, {"origin": "https://other.example"}, {"token": ""}, {"version": "8"}):
                with connect(**invalid) as sock:
                    assert not sock.recv(1)
            assert not store.latest()
            with connect() as sock, sock.makefile("rb") as reader:
                with store.changed:
                    assert store.changed.wait_for(lambda: store.latest() > 0, timeout=2)
                marker = str(store.latest())
                request = InboundMessage("chat_server", "~" + chat, "~" + chat, marker, starts_call=True)
                calls.open(replace(request, message_id="0"))
                assert events.empty()
                calls.open(request)
                assert events.get(timeout=2) == request.to_wire()
                assert b"101 Switching Protocols" in reader.readline()
                headers = [reader.readline() for _ in range(3)]
                assert reader.readline() == b"\r\n"
                assert f"Sec-WebSocket-Accept: {accept_key(key)}\r\n".encode() in headers
                wire = WebSocketConnection(reader, sock.makefile("wb"), client=True)
                with connect() as duplicate:
                    assert not duplicate.recv(1)
                assert str(store.latest()) == marker
                calls.send({**request.to_wire(), "frame": {"started": True}})
                assert json.loads(wire.receive_text()) == {"started": True}
                audio = base64.b64encode(bytes(16000 * 2 // 25)).decode()
                wire.send_text(audio)
                frame = events.get(timeout=2)
                assert frame["unlogged"] and frame["data"] == audio
                if stop == "revoke":
                    store.revoke_account("ana")
                elif stop == "end":
                    store.end_chat(chat)
                else:
                    wire.send_text({"undersize": "AAAAAA==", "oversize": audio * 2, "malformed": "{bad}"}[stop])
                assert events.get(timeout=2)["type"] == "visitor_hangup"
                calls.open(request)
                assert events.empty()
        finally:
            calls.close()
            public.shutdown()
            private.shutdown()
