"""The ready-made chat server in ``chat_serv/``, and the relay's chat server channel talking to it."""

from __future__ import annotations

import ast
import base64
import http.client
import io
import json
import platform
import sys
import threading
import time
from pathlib import Path
from socketserver import ThreadingMixIn
from types import SimpleNamespace
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest  # noqa: E402

from chat_serv.core.app import COOKIE_NAME, PROTOCOL_VERSION, check_public_url  # noqa: E402
from chat_serv.external.server import Config, make_app  # noqa: E402
from semagentic import __version__  # noqa: E402
from chat_serv.core.store import Store  # noqa: E402
from semagentic.relay.channel_http import ChannelHttp  # noqa: E402
from semagentic.relay.message import OutboundImage, OutboundMessage  # noqa: E402
from semagentic.relay.plugins import chat_server as chat_server_mod  # noqa: E402
from semagentic.relay.plugins.chat_server import ChatServerChannel  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402

VERSION = {"Semagentic-Chat-Server": PROTOCOL_VERSION}
OTHER_MAJOR = f"{int(PROTOCOL_VERSION.split('.')[0]) + 1}.0.0"
# Bytes that open the way a PNG file does, which is what the chat server checks.
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def _image(data=PNG, image_type="image/png", alt="The route from the ferry") -> dict:
    return {"type": image_type, "data": base64.b64encode(data).decode("ascii"), "alt": alt}


class ChatServer:
    """A chat server called in process, as a WSGI host calls it."""

    def __init__(self, tmp_path, **config):
        self.app = make_app(Config(database=str(tmp_path / "chats.sqlite3"), **config))
        self.token = self.app.store.make_token()

    def call(self, method, path, *, body=None, headers=None, query="", address="203.0.113.5"):
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        environ = {
            "REQUEST_METHOD": method, "SCRIPT_NAME": "", "PATH_INFO": path, "QUERY_STRING": query,
            "REMOTE_ADDR": address, "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data),
            "wsgi.errors": io.StringIO(),
        }
        for name, value in (headers or {}).items():
            environ["HTTP_" + name.upper().replace("-", "_")] = value
        seen = {}

        def start_response(status, response_headers):
            seen["status"] = int(status.split()[0])
            seen["headers"] = response_headers

        raw = b"".join(self.app(environ, start_response))
        answer = json.loads(raw) if raw and seen["headers"][0][1].startswith("application/json") else raw
        return seen["status"], seen["headers"], answer

    def relay(self, method, path, *, body=None, query="", token=None):
        headers = {**VERSION, "Authorization": "Bearer " + (token or self.token)}
        return self.call(method, "/chat/api/relay/" + path, body=body, headers=headers, query=query)

    def visitor(self, address="203.0.113.5"):
        return Visitor(self, address)


class Visitor:
    """One browser, holding the cookie the chat server gave it."""

    def __init__(self, chat_server: ChatServer, address: str):
        self.chat_server = chat_server
        self.address = address
        self.cookie = ""

    def _headers(self):
        return {**VERSION, **({"Cookie": f"{COOKIE_NAME}={self.cookie}"} if self.cookie else {})}

    def send(self, text):
        status, headers, answer = self.chat_server.call("POST", "/chat/api/visitor/messages", body={"text": text},
                                                    headers=self._headers(), address=self.address)
        for name, value in headers:
            if name == "Set-Cookie":
                self.cookie = value.split(";", 1)[0].split("=", 1)[1]
        return status, headers, answer

    def chat(self, query=""):
        return self.chat_server.call("GET", "/chat/api/visitor/chat", headers=self._headers(), query=query,
                                 address=self.address)

    def end(self, body=None):
        return self.chat_server.call("POST", "/chat/api/visitor/end", headers=self._headers(), body=body,
                                 address=self.address)


def _ids(items):
    return [int(item["id"]) for item in items]


# -- the protocol, with two visitors -------------------------------------------

def test_two_visitors_each_see_their_own_chat_and_the_relay_sees_both(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana, ben = chat_server.visitor(), chat_server.visitor("198.51.100.7")

    status, _, answer = chat_server.relay("GET", "messages")
    assert (status, answer) == (200, {"version": PROTOCOL_VERSION, "latest": "0", "messages": []})

    assert ana.send("Do you ship to Canada?")[2]["id"] == "1"
    assert ben.send("What is your return policy?")[2]["id"] == "2"
    _, _, answer = chat_server.relay("GET", "messages", query="after=0")
    ana_chat, ben_chat = (message["chat"] for message in answer["messages"])
    assert ana_chat != ben_chat
    assert [message["id"] for message in answer["messages"]] == ["1", "2"]

    chat_server.relay("POST", "replies", body={"reply_id": "r_1", "chat": ana_chat, "text": "Yes, we ship to Canada."})
    ana.send("How long does it take?")
    chat_server.relay("POST", "replies", body={"reply_id": "r_2", "chat": ben_chat, "text": "Within 30 days."})
    chat_server.relay("POST", "replies", body={"reply_id": "r_3", "chat": ana_chat, "text": "About a week."})

    _, _, answer = chat_server.relay("GET", "messages", query="after=2")
    assert [message["id"] for message in answer["messages"]] == ["4"], "the relay is never sent replies"
    assert answer["latest"] == "6"

    _, _, ana_view = ana.chat()
    _, _, ben_view = ben.chat()
    assert _ids(ana_view["items"]) == [1, 3, 4, 6]
    assert [item["from"] for item in ana_view["items"]] == ["visitor", "agent", "visitor", "agent"]
    assert _ids(ben_view["items"]) == [2, 5]
    assert _ids(ana.chat("after=4")[2]["items"]) == [6]


def test_the_cookie_is_a_secret_apart_from_the_chat_id(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana = chat_server.visitor()
    _, headers, _ = ana.send("Hello")
    cookie = dict(headers)["Set-Cookie"]

    assert {"HttpOnly", "Secure", "SameSite=Lax", "Path=/chat"} <= {part.strip() for part in cookie.split(";")}
    chat = chat_server.relay("GET", "messages", query="after=0")[2]["messages"][0]["chat"]
    assert chat not in cookie
    stranger = chat_server.visitor()
    stranger.cookie = chat
    assert stranger.chat()[2]["items"] == [], "the chat id the relay sees does not open the chat"


def test_a_browser_that_has_never_written_has_no_chat_and_none_is_made(tmp_path):
    chat_server = ChatServer(tmp_path)

    status, headers, answer = chat_server.visitor().chat()

    assert (status, answer) == (200, {"version": PROTOCOL_VERSION, "items": []})
    assert "Set-Cookie" not in dict(headers)
    assert chat_server.app.store._db().execute("SELECT COUNT(*) FROM visitors").fetchone()[0] == 0


def test_ending_a_chat_is_cookie_scoped_and_orders_the_end_before_its_next_message(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana, ben, stranger = (chat_server.visitor() for _ in range(3))
    ana.send("Hello")
    ben.send("Hi")
    ana_id, ben_id = (item["chat"] for item in chat_server.relay("GET", "messages", query="after=0")[2]["messages"])

    stranger.cookie = ana_id
    assert stranger.end({"chat": ana_id})[2]["id"] is None
    end = ana.end({"chat": ben_id})[2]["id"]
    assert end is not None
    assert ana.end()[2]["id"] == end
    assert ana.chat("after=2")[2]["items"] == [{"id": end, "type": "end"}]
    assert [item["text"] for item in ben.chat()[2]["items"]] == ["Hi"]

    late_reply = {"chat": ana_id, "text": "Late", "reply_id": "r_late"}
    status, _, error = chat_server.relay("POST", "replies", body=late_reply)
    assert (status, error["code"]) == (409, "chat_ended")

    fresh = ana.send("New question")[2]["id"]
    items = chat_server.relay("GET", "messages", query="after=2")[2]["messages"]
    assert items == [
        {"id": end, "chat": ana_id, "type": "end"},
        {"id": fresh, "chat": ana_id, "name": "", "text": "New question", "account": "", "email": ""},
    ]
    assert chat_server.relay("POST", "replies", body={**late_reply, "in_reply_to": "1"})[0] == 409
    assert chat_server.relay("POST", "replies", body={**late_reply, "in_reply_to": fresh})[0] == 200


def test_the_latest_id_never_goes_back_even_after_rows_are_deleted(tmp_path):
    chat_server = ChatServer(tmp_path)
    chat_server.visitor().send("Hello")
    chat_server.visitor().send("Hello again")
    with chat_server.app.store._write() as db:
        db.execute("DELETE FROM messages")

    assert chat_server.relay("GET", "messages")[2]["latest"] == "2"
    assert chat_server.visitor().send("A third")[2]["id"] == "3"


def test_a_reply_sent_twice_under_one_reply_id_is_written_once(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana = chat_server.visitor()
    ana.send("Hello")
    chat = chat_server.relay("GET", "messages", query="after=0")[2]["messages"][0]["chat"]

    first = chat_server.relay("POST", "replies", body={"reply_id": "r_9", "chat": chat, "text": "Hi"})
    again = chat_server.relay("POST", "replies", body={"reply_id": "r_9", "chat": chat, "text": "Hi"})

    assert first[2]["id"] == again[2]["id"]
    assert _ids(ana.chat()[2]["items"]) == [1, 2]


@pytest.mark.parametrize("body, status, code", [
    ({"reply_id": "r_1", "chat": "c_nobody", "text": "Hi"}, 404, "unknown_chat"),
    ({"reply_id": "r 1", "chat": "c_nobody", "text": "Hi"}, 400, "bad_reply_id"),
    ({"reply_id": "r_1", "chat": "../x", "text": "Hi"}, 400, "bad_chat"),
    ({"reply_id": "r_1", "chat": "c_nobody", "text": "  "}, 400, "empty_text"),
    ({"reply_id": "r_1", "chat": "c_nobody", "text": "x" * 32_001}, 413, "text_too_long"),
])
def test_a_reply_the_chat_server_cannot_file_is_refused_with_a_code(tmp_path, body, status, code):
    chat_server = ChatServer(tmp_path)

    answer = chat_server.relay("POST", "replies", body=body)

    assert (answer[0], answer[2]["code"]) == (status, code)
    assert answer[2]["error"]


def _chat_of(chat_server, visitor) -> str:
    """The chat id the relay sees for ``visitor``, who has sent one message."""
    messages = chat_server.relay("GET", "messages", query="after=0")[2]["messages"]
    return [message["chat"] for message in messages][-1]


def _load_image(chat_server, visitor, message_id, headers=None):
    cookie = {"Cookie": f"{COOKIE_NAME}={visitor.cookie}"} if visitor and visitor.cookie else {}
    return chat_server.call("GET", f"/chat/api/visitor/images/{message_id}", headers={**cookie, **(headers or {})})


def test_an_image_reply_is_named_in_the_chat_and_served_only_to_its_own_visitor(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana, ben = chat_server.visitor(), chat_server.visitor("198.51.100.7")
    ana.send("How do I get to your shop?")
    ben.send("Hello")
    chat = chat_server.relay("GET", "messages", query="after=0")[2]["messages"][0]["chat"]

    status, _, answer = chat_server.relay("POST", "replies", body={"reply_id": "r_1", "chat": chat, "image": _image()})
    assert status == 200
    image_id = answer["id"]

    item = ana.chat()[2]["items"][-1]
    assert item == {"id": image_id, "from": "agent", "text": "", "at": item["at"],
                    "image": {"alt": "The route from the ferry"}}
    status, headers, body = _load_image(chat_server, ana, image_id)
    assert (status, body) == (200, PNG)
    assert dict(headers)["Content-Type"] == "image/png"
    assert dict(headers)["X-Content-Type-Options"] == "nosniff"
    assert _load_image(chat_server, ben, image_id)[0] == 404, "another visitor cannot load it"
    assert _load_image(chat_server, None, image_id)[0] == 404, "nor a browser with no cookie"
    assert _load_image(chat_server, ana, "1")[0] == 404, "a text row is not an image"
    assert _load_image(chat_server, ana, "../1")[0] == 404


def test_an_image_reply_sent_twice_is_stored_once(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana = chat_server.visitor()
    ana.send("Hello")
    chat = _chat_of(chat_server, ana)
    reply = {"reply_id": "r_7", "chat": chat, "image": _image()}

    assert chat_server.relay("POST", "replies", body=reply)[2] == chat_server.relay("POST", "replies", body=reply)[2]
    assert _ids(ana.chat()[2]["items"]) == [1, 2]


@pytest.mark.parametrize("change, status, code", [
    ({"image": _image(image_type="image/svg+xml")}, 400, "bad_image_type"),
    ({"image": _image(data=JPEG)}, 400, "bad_image"),
    ({"image": {"type": "image/png", "data": "not base64!", "alt": ""}}, 400, "bad_image"),
    ({"image": _image(alt="x" * 2001)}, 413, "alt_too_long"),
    ({"image": _image(data=PNG + b"\x00" * (10 * 1024 * 1024))}, 413, "image_too_large"),
    ({"image": _image(), "text": "and words"}, 400, "text_and_image"),
    ({"image": "a picture"}, 400, "bad_image"),
])
def test_an_image_the_chat_server_cannot_serve_safely_is_refused(tmp_path, change, status, code):
    chat_server = ChatServer(tmp_path)
    ana = chat_server.visitor()
    ana.send("Hello")

    answer = chat_server.relay("POST", "replies", body={"reply_id": "r_1", "chat": _chat_of(chat_server, ana), **change})

    assert (answer[0], answer[2]["code"]) == (status, code)
    assert _ids(ana.chat()[2]["items"]) == [1]


def test_a_reply_may_carry_an_image_larger_than_any_visitors_message(tmp_path):
    chat_server = ChatServer(tmp_path)
    ana = chat_server.visitor()
    ana.send("Hello")

    big = _image(data=PNG + b"\x00" * (2 * 1024 * 1024))
    assert chat_server.relay("POST", "replies", body={"reply_id": "r_1", "chat": _chat_of(chat_server, ana), "image": big})[0] == 200
    status, _, answer = chat_server.call("POST", "/chat/api/visitor/messages", body={"text": "x", "pad": "y" * 300_000},
                                     headers={**VERSION, "Cookie": f"{COOKIE_NAME}={ana.cookie}"})
    assert (status, answer["code"]) == (413, "body_too_large")


def test_a_reply_is_accepted_for_a_signed_in_chat_that_has_written(tmp_path):
    chat_server = ChatServer(tmp_path)
    chat_server.app.store.add_message("account:1234", "Where is my order?", name="Ana")

    answer = chat_server.relay("GET", "messages", query="after=0")[2]
    assert answer["messages"][0] == {"id": "1", "chat": "account:1234", "name": "Ana", "text": "Where is my order?",
                                     "account": "", "email": ""}
    assert chat_server.relay("POST", "replies", body={"reply_id": "r_1", "chat": "account:1234", "text": "On its way."})[0] == 200


# -- who may call what ----------------------------------------------------------

@pytest.mark.parametrize("headers, code", [
    ({}, "version"),
    ({"Semagentic-Chat-Server": OTHER_MAJOR}, "incompatible_version"),
])
@pytest.mark.parametrize("method, path", [
    ("GET", "/chat/api/relay/messages"),
    ("POST", "/chat/api/relay/replies"),
    ("POST", "/chat/api/visitor/messages"),
    ("POST", "/chat/api/visitor/end"),
    ("GET", "/chat/api/visitor/chat"),
])
def test_every_endpoint_needs_the_protocol_version(tmp_path, method, path, headers, code):
    chat_server = ChatServer(tmp_path)

    headers = {**headers, "Authorization": "Bearer " + chat_server.token}
    status, _, answer = chat_server.call(method, path, headers=headers,
                                         body={"text": "Hi"} if method == "POST" else None)

    assert (status, answer["code"]) == (400, code)
    assert answer["version"] == PROTOCOL_VERSION, "a refusal says which version the chat server speaks"


@pytest.mark.parametrize("caller, status, code", [
    ("0.1.0", 200, None),
    ("0.0.1", 200, None),
    ("0.2.0", 200, None),
    ("0.1.1", 200, None),
    ("0.1.0rc2", 200, None),
    ("0.1.0+build.7", 200, None),
    ("1.0.0", 400, "incompatible_version"),
    ("12.4.1", 400, "incompatible_version"),
    ("1", 400, "version"),
    ("0.1", 400, "version"),
    ("latest", 400, "version"),
])
def test_external_server_requires_a_matching_major_version(tmp_path, caller, status, code, monkeypatch):
    monkeypatch.setattr("chat_serv.core.app.PROTOCOL_VERSION", "0.1.0")
    chat_server = ChatServer(tmp_path)

    headers = {"Semagentic-Chat-Server": caller, "Authorization": "Bearer " + chat_server.token}
    actual, _, answer = chat_server.call("GET", "/chat/api/relay/messages", headers=headers)

    assert actual == status
    assert answer["version"] == "0.1.0"
    assert answer.get("code") == code


def test_the_chat_server_and_its_page_speak_the_protocol_of_the_semagentic_release_they_ship_in(tmp_path):
    server = ChatServer(tmp_path)
    status, _, page = server.call("GET", "/chat/semagentic-chat.js")

    assert status == 200
    assert f'"Semagentic-Chat-Server": "{__version__}"'.encode() in page
    assert server.relay("GET", "messages")[2]["version"] == __version__


def test_the_relay_endpoints_need_the_current_chat_server_token(tmp_path):
    chat_server = ChatServer(tmp_path)
    old = chat_server.token

    assert chat_server.relay("GET", "messages", token="wrong")[0] == 401
    new = chat_server.app.store.make_token()
    assert chat_server.relay("GET", "messages", token=old)[2]["code"] == "token_refused"
    assert chat_server.relay("GET", "messages", token=new)[0] == 200
    assert chat_server.call("GET", "/chat/api/relay/messages", headers=VERSION)[0] == 401


def test_no_answer_lets_another_site_call_the_chat_server(tmp_path):
    chat_server = ChatServer(tmp_path)
    answers = [
        chat_server.visitor().send("Hello"),
        chat_server.relay("GET", "messages"),
        chat_server.call("OPTIONS", "/chat/api/visitor/messages", headers={"Origin": "https://evil.example"}),
    ]

    for _, headers, _ in answers:
        assert not [name for name, _ in headers if name.lower().startswith("access-control-")]
    assert answers[2][0] == 405


def test_paths_outside_the_chat_server_are_not_found(tmp_path):
    chat_server = ChatServer(tmp_path)

    assert chat_server.call("GET", "/elsewhere/api/relay/messages", headers=VERSION)[0] == 404
    assert chat_server.call("GET", "/chat/api/nothing", headers=VERSION)[0] == 404
    assert chat_server.call("GET", "/chat/demo")[0] == 404, "the demo page is served only when asked for"
    status, headers, body = chat_server.call("GET", "/chat/semagentic-chat.js")
    assert status == 200 and dict(headers)["Content-Type"].startswith("text/javascript")
    assert b"renderMarkdown" in body


# -- limits --------------------------------------------------------------------

def test_a_visitors_message_must_have_text_within_the_installs_limit(tmp_path):
    visitor = ChatServer(tmp_path).visitor()

    assert visitor.send("   ")[0] == 400
    assert visitor.send("x" * 8001)[2]["code"] == "text_too_long"
    assert visitor.send("x" * 8000)[0] == 200


def test_a_visitor_sending_too_fast_is_told_how_long_to_wait(tmp_path):
    visitor = ChatServer(tmp_path, messages_per_minute=3).visitor()
    for _ in range(3):
        assert visitor.send("Hello")[0] == 200

    status, headers, answer = visitor.send("Hello")

    assert (status, answer["code"]) == (429, "too_many_messages")
    assert 1 <= int(dict(headers)["Retry-After"]) <= 61


def test_one_address_may_open_only_so_many_new_chats(tmp_path):
    chat_server = ChatServer(tmp_path, new_chats_per_hour=2)

    assert [chat_server.visitor().send("Hi")[0] for _ in range(3)] == [200, 200, 429]
    assert chat_server.visitor("198.51.100.7").send("Hi")[0] == 200


def test_the_forwarded_address_is_used_only_when_the_chat_server_is_told_to_trust_it(tmp_path):
    def opened(trust):
        chat_server = ChatServer(tmp_path / str(trust), new_chats_per_hour=1, trust_forwarded_for=trust)
        results = []
        for forwarded in ("198.51.100.1", "198.51.100.2"):
            status, _, _ = chat_server.call("POST", "/chat/api/visitor/messages", body={"text": "Hi"},
                                        headers={**VERSION, "X-Forwarded-For": f"10.0.0.9, {forwarded}"})
            results.append(status)
        return results

    (tmp_path / "True").mkdir()
    (tmp_path / "False").mkdir()
    assert opened(True) == [200, 200]
    assert opened(False) == [200, 429]


def test_a_request_held_open_returns_as_soon_as_a_message_arrives(tmp_path):
    chat_server = ChatServer(tmp_path)
    chat_server.visitor().send("first")
    answers = []
    asking = threading.Thread(target=lambda: answers.append(
        chat_server.relay("GET", "messages", query="after=1&wait=5")))
    started = time.monotonic()
    asking.start()
    time.sleep(0.3)
    chat_server.visitor("198.51.100.7").send("second")
    asking.join(timeout=5)

    assert time.monotonic() - started < 3
    assert [message["text"] for message in answers[0][2]["messages"]] == ["second"]


def _an_install_takes(address: str) -> bool:
    spec = ChannelSpec.from_dict({"channel": "chat_server", "secret_key": "CHAT_SERVER_TOKEN", "service_url": address})
    return spec.service_url == address


def test_make_token_prints_the_token_alone_and_the_chat_server_address_an_install_takes(tmp_path, capsys):
    from chat_serv.__main__ import main

    assert main(["make-token", "--database", str(tmp_path / "chats.sqlite3"),
                 "--prefix", "/help/chat/", "--public-url", "https://Chat.Example.net/"]) == 0

    printed = capsys.readouterr()
    token = printed.out.strip()
    assert Store(str(tmp_path / "chats.sqlite3")).token_matches(token)
    address = next(word for word in printed.err.split() if word.startswith("https://"))
    assert address == "https://chat.example.net/help/chat/api"
    assert _an_install_takes(address)


def test_without_a_public_address_no_chat_server_address_is_printed(tmp_path, capsys):
    from chat_serv.__main__ import main

    assert main(["make-token", "--database", str(tmp_path / "chats.sqlite3")]) == 0

    assert "http" not in capsys.readouterr().err


@pytest.mark.parametrize("url", [
    "http://chat.example.net", "https://localhost", "https://127.0.0.1", "https://[::1]",
    "https://chat.example.net:8443", "https://chat.example.net/chat", "https://user@chat.example.net",
])
def test_a_public_address_an_install_would_refuse_is_refused(tmp_path, url):
    from chat_serv.__main__ import main

    with pytest.raises(ValueError):
        check_public_url(url)
    with pytest.raises(SystemExit):
        main(["make-token", "--database", str(tmp_path / "chats.sqlite3"), "--public-url", url])


def test_the_demo_page_names_the_chat_server_address_an_install_takes(tmp_path):
    chat_server = ChatServer(tmp_path, demo=True, public_url="https://chat.example.net", prefix="/help")

    status, _, page = chat_server.call("GET", "/help/demo")

    assert status == 200
    assert b"<code>https://chat.example.net/help/api</code>" in page
    assert _an_install_takes("https://chat.example.net/help/api")
    _, _, page = ChatServer(tmp_path / "none", demo=True).call("GET", "/chat/demo")
    assert b"No chat server address yet" in page and b"https://" not in page


# -- the quick tunnel for --demo ----------------------------------------------------

CLOUDFLARED_BANNER = """
2026-11-27T10:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...
2026-11-27T10:00:02Z INF +--------------------------------------------------------------------------------------------+
2026-11-27T10:00:02Z INF |  Your quick Tunnel has been created! Visit it at (it may take some time to be reachable):  |
2026-11-27T10:00:02Z INF |  https://random-words-here.trycloudflare.com                                               |
2026-11-27T10:00:02Z INF +--------------------------------------------------------------------------------------------+
"""


def _fake_cloudflared(tmp_path, body: str) -> list:
    script = tmp_path / "fake_cloudflared.py"
    script.write_text(body, encoding="utf-8")
    return [sys.executable, str(script)]


def test_a_quick_tunnel_gives_the_address_cloudflared_prints_and_is_stopped_on_close(tmp_path):
    from chat_serv.sharing.tunnel import open_tunnel

    command = _fake_cloudflared(tmp_path, f"import sys, time\nsys.stderr.write({CLOUDFLARED_BANNER!r})\n"
                                          "sys.stderr.flush()\ntime.sleep(60)\n")
    tunnel = open_tunnel(8090, command=command, timeout=10)
    try:
        assert tunnel.url == "https://random-words-here.trycloudflare.com"
        assert check_public_url(tunnel.url) == tunnel.url, "an install takes the chat server address made from it"
    finally:
        tunnel.close()
    assert tunnel.process.poll() is not None


@pytest.mark.parametrize("body, why", [
    ("import sys\nsys.stderr.write('failed to request quick Tunnel\\n')\nsys.exit(1)\n", "it stopped"),
    ("import time\ntime.sleep(60)\n", "no address after"),
])
def test_a_tunnel_that_gives_no_address_says_why_and_leaves_nothing_running(tmp_path, body, why):
    from chat_serv.sharing.tunnel import TunnelError, open_tunnel

    with pytest.raises(TunnelError, match=why):
        open_tunnel(8090, command=_fake_cloudflared(tmp_path, body), timeout=1)


@pytest.mark.parametrize("system, machine, asset", [
    ("Linux", "x86_64", "cloudflared-linux-amd64"),
    ("Linux", "aarch64", "cloudflared-linux-arm64"),
    ("Linux", "riscv64", None),
    ("Darwin", "x86_64", None),
])
def test_a_missing_cloudflared_is_refused_with_how_to_get_it(tmp_path, monkeypatch, system, machine, asset):
    from chat_serv.sharing import tunnel

    monkeypatch.setattr(tunnel.shutil, "which", lambda name: None)
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    releases = "https://github.com/cloudflare/cloudflared/releases"

    for given in ("", str(tmp_path / "no-such-cloudflared")):
        with pytest.raises(tunnel.TunnelError, match="install cloudflared") as error:
            tunnel.cloudflared_path(given)
        message = str(error.value)
        assert releases in message
        if asset:
            assert f"{releases}/latest/download/{asset}" in message
        else:
            assert "/latest/download/" not in message


def test_serve_stops_when_the_demo_tunnel_cannot_start_and_makes_no_token_it_could_not_show(tmp_path, capsys):
    from chat_serv.__main__ import main

    database = tmp_path / "chats.sqlite3"
    serve = ["serve", "--database", str(database), "--port", "0", "--demo",
             "--cloudflared", str(tmp_path / "no-such-cloudflared")]

    assert main(serve) == 1
    assert "install cloudflared" in capsys.readouterr().err
    assert not Store(str(database)).has_token(), "a token is made only on a start that shows it"


@pytest.mark.parametrize("public_url, prefix, demo_url", [
    ("", "/chat", "https://random-words-here.trycloudflare.com/chat/demo"),
    ("https://Chat.Example.net/", "/help/chat/", "https://chat.example.net/help/chat/demo"),
])
def test_serve_prints_the_public_demo_page_url(tmp_path, capsys, monkeypatch, public_url, prefix, demo_url):
    from chat_serv.external import server as cli

    monkeypatch.setattr(cli._ThreadingServer, "serve_forever", lambda self: None)
    monkeypatch.setattr(cli, "open_tunnel", lambda port, cloudflared: SimpleNamespace(
        url="https://random-words-here.trycloudflare.com", close=lambda: None,
    ))
    serve = ["serve", "--database", str(tmp_path / "chats.sqlite3"), "--port", "0", "--demo",
             "--prefix", prefix]
    if public_url:
        serve.extend(["--public-url", public_url])

    assert cli.main(serve) == 0
    assert f"demo page: {demo_url}" in capsys.readouterr().err.splitlines()


def test_a_public_address_found_after_the_start_is_the_one_the_demo_page_names(tmp_path):
    chat_server = ChatServer(tmp_path, demo=True)

    chat_server.app.set_public_url("https://random-words-here.trycloudflare.com")

    assert b"<code>https://random-words-here.trycloudflare.com/chat/api</code>" in chat_server.call("GET", "/chat/demo")[2]


def test_the_database_folder_is_made_when_there_is_none(tmp_path):
    path = tmp_path / "not" / "yet" / "chats.sqlite3"

    Store(str(path)).make_token()

    assert path.is_file()


def test_old_chats_are_deleted_after_the_retention_period(tmp_path):
    store = Store(str(tmp_path / "chats.sqlite3"), retention_days=30)
    _, chat = store.new_visitor()
    old = store.add_message(chat, "a month and more ago")
    store.add_message(chat, "today")
    with store._write() as db:
        db.execute("UPDATE messages SET created_at = '2020-01-01T00:00:00Z' WHERE id = ?", (old,))
        db.execute("UPDATE visitors SET created_at = '2020-01-01T00:00:00Z'")
    _, gone = store.new_visitor()
    with store._write() as db:
        db.execute("UPDATE visitors SET created_at = '2020-01-01T00:00:00Z' WHERE chat = ?", (gone,))

    store.delete_old()

    assert [row.text for row in store.chat_recent(chat, 50)] == ["today"]
    assert store.chat_exists(chat), "a visitor who still has messages keeps their chat"
    assert not store.chat_exists(gone)


# -- the two sides stay apart ------------------------------------------------------

def _imports(folder: Path) -> set:
    found = set()
    for path in folder.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                found.add(node.module.split(".")[0])
    return found


def test_a_shop_can_run_the_chat_server_without_semagentic(tmp_path):
    from zipfile import ZipFile
    from sh.build.chat_server import build

    with ZipFile(build(tmp_path)) as archive:
        archive.extractall(tmp_path)
    assert "semagentic" not in _imports(tmp_path / "chat_serv")
    assert "chat_serv" not in _imports(REPO / "semagentic" / "relay")


# -- the relay's channel against a running chat server -----------------------------------

class _Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def _http(port, method, path, *, body=None, cookie=""):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {**VERSION, "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
    connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    response = connection.getresponse()
    answer = json.loads(response.read())
    set_cookie = response.getheader("Set-Cookie") or ""
    connection.close()
    return answer, set_cookie.split(";", 1)[0]


def _until(condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("visitor_version, server_version, relay_version", [
    (PROTOCOL_VERSION, PROTOCOL_VERSION, PROTOCOL_VERSION),
    ("1.2.0", "1.3.0", "1.4.0"),
])
def test_the_relay_channel_and_the_chat_server_carry_a_visitors_message_and_its_reply(
    tmp_path, monkeypatch, visitor_version, server_version, relay_version,
):
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(chat_server_mod, "MIN_POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setitem(VERSION, "Semagentic-Chat-Server", visitor_version)
    monkeypatch.setattr("chat_serv.core.app.PROTOCOL_VERSION", server_version)
    monkeypatch.setattr(chat_server_mod, "PROTOCOL_VERSION", relay_version)
    app = make_app(Config(database=str(tmp_path / "chats.sqlite3"), max_wait=1))
    token = app.store.make_token()
    server = make_server("127.0.0.1", 0, app, server_class=_Server, handler_class=_Quiet)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    port = server.server_address[1]
    events = SimpleNamespace(delivered=[], checkpoints=[], states=[])
    stopping = threading.Event()
    # Built directly: an install takes only an HTTPS address on port 443 that
    # is not this machine's, and this test talks to the chat server on loopback.
    spec = ChannelSpec(channel="chat_server", secret_key="CHAT_SERVER_TOKEN", provider_hosts=("127.0.0.1",),
                       service_url=f"http://127.0.0.1:{port}/chat/api")
    ctx = SimpleNamespace(
        spec=spec, cursor=None, credential=token, proxy_url="", secrets={}, websocket=None,
        deliver=events.delivered.append, checkpoint=events.checkpoints.append,
        report=lambda state, detail: events.states.append((state, detail)),
        http=ChannelHttp("").request, stopping=stopping, log=lambda line: None,
    )
    plugin = ChatServerChannel()
    try:
        plugin.start(ctx)
        assert _until(lambda: events.checkpoints == ["0"])

        sent, cookie = _http(port, "POST", "/chat/api/visitor/messages", body={"text": "Do you ship to Canada?"})
        assert _until(lambda: events.delivered)
        message = events.delivered[0]
        assert (message.message_id, message.text) == (sent["id"], "Do you ship to Canada?")
        assert events.states[0] == ("connected", "")

        plugin.send(OutboundMessage(channel="chat_server", conversation=message.conversation, text="Yes, we do.",
                                    images=(OutboundImage("image/png", base64.b64encode(PNG).decode("ascii"),
                                                          "Our shipping map"),)))
        chat, _ = _http(port, "GET", "/chat/api/visitor/chat", cookie=cookie)
        assert [(item["from"], item["text"], item.get("image")) for item in chat["items"]] == [
            ("visitor", "Do you ship to Canada?", None), ("agent", "Yes, we do.", None),
            ("agent", "", {"alt": "Our shipping map"}),
        ]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", "/chat/api/visitor/images/" + chat["items"][-1]["id"], headers={"Cookie": cookie})
        response = connection.getresponse()
        assert (response.status, response.getheader("Content-Type"), response.read()) == (200, "image/png", PNG)
        connection.close()

        ended, _ = _http(port, "POST", "/chat/api/visitor/end", cookie=cookie)
        assert _until(lambda: len(events.delivered) == 2 and events.checkpoints[-1] == ended["id"])
        end = events.delivered[1].to_wire()
        assert (end["type"], end["conversation"], end["text"]) == ("chat_end", message.conversation, "")
    finally:
        stopping.set()
        plugin.stop()
        server.shutdown()
        server.server_close()
