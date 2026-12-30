"""The chat server's sign-in notes, and the account and email a relay item carries (docs/design/memory.md §3)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from chat_serv.builtin.server import BuiltinServer, BuiltinStore, public_app
from chat_serv.core.app import Config, read_identity_note
from chat_serv.core.store import Store
from semagentic.relay.plugins.chat_server import MAX_ACCOUNT_CHARS, chat_server_message
from test_chat_server import ChatServer, Visitor


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def signed_note(secret: str, account: str, email: str = "", expires: float = 0.0) -> str:
    """A note signed as a store's server signs one."""
    payload = _base64url(json.dumps({"sub": account, "email": email,
                                     "exp": expires or time.time() + 3600}).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    return payload + "." + _base64url(signature)


class SignedVisitor(Visitor):
    """A browser on a page that may carry a sign-in note."""

    def __init__(self, chat_server, note=""):
        super().__init__(chat_server, "203.0.113.5")
        self.note = note

    def choose(self, token, allowed, **extra):
        return self.chat_server.call("POST", "/chat/api/visitor/memory", headers=self._headers(),
                                     body={"token": token, "allowed": allowed, **extra})

    def _headers(self):
        return {**super()._headers(), **({"Semagentic-Identity": self.note} if self.note else {})}


@pytest.fixture
def chat_server(tmp_path):
    chat_server = ChatServer(tmp_path)
    chat_server.secret = chat_server.app.store.make_identity_secret()
    return chat_server


def _messages(chat_server):
    return chat_server.relay("GET", "messages", query="after=0")[2]["messages"]


def test_memory_choices_are_per_account_and_notice_and_cannot_be_forged(chat_server):
    ana = SignedVisitor(chat_server, signed_note(chat_server.secret, "ana"))
    second = SignedVisitor(chat_server, signed_note(chat_server.secret, "ana", "new@example.com"))
    ben = SignedVisitor(chat_server, signed_note(chat_server.secret, "ben"))
    guest = SignedVisitor(chat_server)
    assert "memory" not in ana.chat()[2]
    policy = {"revision": "a" * 32, "message": "Remember your travel plans?"}
    assert chat_server.relay("POST", "memory", token="wrong", body=policy)[0] in (401, 403)
    assert chat_server.relay("POST", "memory", body=policy)[0] == 200
    notice = ana.chat()[2]["memory"]
    assert notice["message"] == policy["message"] and notice["allowed"] is None
    assert "memory" not in guest.chat()[2]
    assert guest.choose(notice["token"], True)[0] == 403
    assert ben.choose(notice["token"], True)[0] == 409
    assert ana.choose(notice["token"], "yes")[0] == 400
    assert ana.send("before deciding")[2]["code"] == "memory_choice_required"
    assert not _messages(chat_server)
    denied = ana.choose(notice["token"], False)[2]["memory"]
    assert second.chat()[2]["memory"]["allowed"] is False
    assert second.choose(notice["token"], True)[0] == 409
    assert second.send("without memory")[0] == 200
    assert "memory_consent" not in _messages(chat_server)[0]
    assert second.chat()[2]["items"][0]["text"] == "without memory"
    assert ana.choose(denied["token"], True)[0] == 200
    assert second.chat()[2]["items"][-1]["type"] == "end"
    assert second.send("with memory")[0] == 200
    assert chat_server_message(_messages(chat_server)[-1]).memory_consent == policy["revision"]
    assert ben.chat()[2]["memory"]["allowed"] is None
    assert guest.send("anonymous")[0] == 200
    assert "memory_consent" not in _messages(chat_server)[-1]
    approved = ana.chat()[2]["memory"]
    chat_server.relay("POST", "memory", body={"revision": "", "message": ""})
    assert "memory" not in ana.chat()[2]
    chat_server.relay("POST", "memory", body=policy)
    assert ana.chat()[2]["memory"] == approved
    chat_server.relay("POST", "memory", body={"revision": "b" * 32, "message": "New terms?"})
    assert second.chat()[2]["memory"]["allowed"] is None
    assert ana.choose(approved["token"], True)[0] == 409


@pytest.mark.parametrize("forget", [False, True])
def test_withdrawal_stops_all_of_one_accounts_chats_and_preserves_chat_records(chat_server, forget):
    policy = {"revision": "a" * 32, "message": "Remember your travel plans?"}
    chat_server.relay("POST", "memory", body=policy)
    ana, second, ben = [SignedVisitor(chat_server, signed_note(chat_server.secret, account))
                        for account in ("ana", "ana", "ben")]
    for visitor in (ana, ben):
        assert visitor.choose(visitor.chat()[2]["memory"]["token"], True)[0] == 200
    for visitor in (ana, second, ben):
        assert visitor.send("hello")[0] == 200
    assert second.choose(second.chat()[2]["memory"]["token"], False, forget=forget)[0] == 200
    items = _messages(chat_server)
    assert ["memory_consent" in row for row in items[:3]] == [False, False, True]
    assert [row["type"] for row in items[3:5]] == ["end", "end"]
    control = chat_server_message(items[5]).to_wire()
    assert control["type"] == ("memory_forget" if forget else "memory_off")
    assert control["user_account"] == "ana" and control["memory_consent"] == policy["revision"]
    assert ana.chat()[2]["memory"]["allowed"] is False
    assert ana.chat()[2]["items"][0]["text"] == "hello"
    assert ben.chat()[2]["memory"]["allowed"] is True
    assert ana.send("new conversation")[0] == 200
    assert "memory_consent" not in _messages(chat_server)[-1]


@pytest.mark.parametrize("builtin", [True, False], ids=["viewer", "bubble"])
def test_memory_prompt_and_chat_settings_in_a_browser(tmp_path, builtin):
    playwright = pytest.importorskip("playwright.sync_api")
    server = ChatServer(tmp_path, max_wait=0)
    origin = "https://chat.test"
    if builtin:
        store = BuiltinStore(str(tmp_path / "builtin.db"))
        app = BuiltinServer(Config(database=store.path, max_wait=0), store)
        app.public, app.require_signin = origin, True
        store.issue("ana", "personal", remote=True)
        server.app = public_app(app)
    else:
        store = server.app.store
        note = signed_note(store.make_identity_secret(), "ana")

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if url.path == "/" and not builtin:
            return route.fulfill(content_type="text/html", body=(
                f'<script src="/chat/semagentic-chat.js" data-api="/chat/api" data-identity="{note}" defer></script>'))
        status, headers, body = server.call(request.method, url.path, query=url.query,
                                            headers={**request.all_headers(), "Host": "chat.test"},
                                            body=request.post_data_json)
        route.fulfill(status=status, headers=dict(headers), body=body if isinstance(body, bytes) else json.dumps(body))

    store.configure_memory("a" * 32, "Remember my <travel> preferences? Change this in Chat settings.")
    with playwright.sync_playwright() as api:
        if not Path(api.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
        with api.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 360, "height": 640})
            page.set_default_timeout(5000)
            page.route(origin + "/**", serve)
            page.goto(origin + ("/chat/#signin=personal" if builtin else "/"))

            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            if not builtin:
                click("Open chat")
            page.get_by_role("heading", name="May the assistant remember your preferences across chats?").wait_for()
            page.get_by_text("Remember my <travel> preferences?").wait_for()
            assert page.get_by_role("textbox").count() == 0
            link = page.get_by_role("link", name="Chat settings")
            url = page.url
            link.press("Enter")
            settings = page.get_by_role("dialog", name="Chat settings")
            settings.wait_for()
            if builtin:
                assert settings.get_by_role("combobox", name="Appearance").is_visible()
            settings.get_by_role("button", name="Done").click()
            assert page.url == url and link.is_visible()
            assert store.memory_for("ana")["allowed"] is None
            click("No")
            page.get_by_role("textbox").fill("hello")
            assert store.memory_for("ana")["allowed"] is False
            page.reload()
            if not builtin:
                click("Open chat")
            page.get_by_role("textbox").wait_for()
            click("Chat settings")
            if builtin:
                click("Memory is off")
            link.click()
            settings.wait_for()
            page.keyboard.press("Escape")
            assert store.memory_for("ana")["allowed"] is False
            click("Yes, continue")
            page.get_by_role("textbox").wait_for()
            assert store.memory_for("ana")["allowed"] is True
            click("Chat settings")
            if builtin:
                label = settings.get_by_role("heading", name="Preferences across chats").bounding_box()
                button = settings.get_by_role("button", name="Memory is on").bounding_box()
                assert button["x"] >= label["x"] + label["width"]
                assert label["y"] <= button["y"] + button["height"] / 2 <= label["y"] + label["height"]
                click("Memory is on")
            assert not page.get_by_role("checkbox").is_checked()
            click("Turn off memory")
            page.get_by_role("textbox").wait_for()
            assert store.memory_for("ana")["allowed"] is False


# -- reading a note ------------------------------------------------------------------

def test_a_good_note_names_its_account_and_email():
    note = signed_note("s3cret", "acct-1", "ana@example.com")
    identity = read_identity_note(note, "s3cret", time.time())
    assert (identity.account, identity.email) == ("acct-1", "ana@example.com")


@pytest.mark.parametrize("note, secret, code", [
    (signed_note("s3cret", "acct-1"), "other", "identity_refused"),
    (signed_note("s3cret", "acct-1")[:-2], "s3cret", "identity_refused"),
    (signed_note("s3cret", "acct-1", expires=time.time() - 1), "s3cret", "identity_expired"),
    (signed_note("s3cret", ""), "s3cret", "identity_refused"),
    (signed_note("s3cret", "x" * (MAX_ACCOUNT_CHARS + 1)), "s3cret", "identity_refused"),
    (signed_note("s3cret", "acct\n1"), "s3cret", "identity_refused"),
    ("not-a-note", "s3cret", "identity_refused"),
    (signed_note("s3cret", "acct-1"), None, "no_identity_secret"),
])
def test_a_bad_note_is_refused(note, secret, code):
    from chat_serv.core.app import HttpError

    with pytest.raises(HttpError) as refused:
        read_identity_note(note, secret, time.time())
    assert (refused.value.status, refused.value.code) == (403, code)


def test_a_new_secret_replaces_the_old_one(tmp_path):
    store = Store(str(tmp_path / "chats.sqlite3"))
    first = store.make_identity_secret()
    second = store.make_identity_secret()
    assert first != second
    assert store.identity_secret() == second


# -- one identity per chat -----------------------------------------------------------

def test_a_signed_in_message_carries_its_account_and_email(chat_server):
    SignedVisitor(chat_server, signed_note(chat_server.secret, "acct-1", "ana@example.com")).send("Hello")

    [item] = _messages(chat_server)
    assert (item["account"], item["email"]) == ("acct-1", "ana@example.com")


def test_no_note_is_an_anonymous_chat(chat_server):
    SignedVisitor(chat_server).send("Hello")

    [item] = _messages(chat_server)
    assert (item["account"], item["email"]) == ("", "")


def test_a_refused_note_sends_nothing(chat_server):
    visitor = SignedVisitor(chat_server, signed_note("wrong", "acct-1"))
    status, _, answer = visitor.send("Hello")

    assert (status, answer["code"]) == (403, "identity_refused")
    assert _messages(chat_server) == []


@pytest.mark.parametrize("before, after", [
    ("", "acct-1"),         # logging in
    ("acct-1", ""),         # logging out
    ("acct-1", "acct-2"),   # switching accounts
])
def test_a_change_of_identity_starts_a_new_chat(chat_server, before, after):
    visitor = SignedVisitor(chat_server, signed_note(chat_server.secret, before) if before else "")
    visitor.send("First")
    first_chat = _messages(chat_server)[0]["chat"]

    visitor.note = signed_note(chat_server.secret, after) if after else ""
    visitor.send("Second")

    items = _messages(chat_server)
    assert [item.get("type", "message") for item in items] == ["message", "end", "message"]
    assert items[1]["chat"] == first_chat
    assert items[2]["chat"] != first_chat
    assert items[2]["account"] == after


def test_the_same_identity_keeps_its_chat(chat_server):
    visitor = SignedVisitor(chat_server, signed_note(chat_server.secret, "acct-1"))
    visitor.send("First")
    visitor.note = signed_note(chat_server.secret, "acct-1", "new@example.com")
    visitor.send("Second")

    items = _messages(chat_server)
    assert len({item["chat"] for item in items}) == 1
    assert "end" not in [item.get("type") for item in items]


# -- the relay's reading of an item ------------------------------------------------

def _item(**fields):
    return {"id": "7", "chat": "c_" + "a" * 32, "name": "", "text": "Hello", **fields}


def test_the_relay_reads_an_items_account_and_email():
    message = chat_server_message(_item(account="acct-1", email="ana@example.com"))
    assert (message.user_account, message.user_email) == ("acct-1", "ana@example.com")
    anonymous = chat_server_message(_item())
    assert (anonymous.user_account, anonymous.user_email) == ("", "")


@pytest.mark.parametrize("fields", [
    {"account": 7},
    {"account": "x" * (MAX_ACCOUNT_CHARS + 1)},
    {"account": "acct\x00"},
    {"email": "ana@example.com"},
    {"account": "acct-1", "email": ["ana@example.com"]},
])
def test_the_relay_refuses_a_malformed_identity(fields):
    assert chat_server_message(_item(**fields)) is None
