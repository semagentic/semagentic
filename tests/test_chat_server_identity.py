"""The chat server's sign-in notes, and the account and email a relay item carries (docs/design/memory.md §3)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from chat_serv.core.app import read_identity_note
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

    def _headers(self):
        return {**super()._headers(), **({"Semagentic-Identity": self.note} if self.note else {})}


@pytest.fixture
def chat_server(tmp_path):
    chat_server = ChatServer(tmp_path)
    chat_server.secret = chat_server.app.store.make_identity_secret()
    return chat_server


def _messages(chat_server):
    return chat_server.relay("GET", "messages", query="after=0")[2]["messages"]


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
