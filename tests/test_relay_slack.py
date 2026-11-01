from __future__ import annotations

import base64
import json
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay import relay as relay_mod  # noqa: E402
from semagentic.relay.channel_http import HttpResponse  # noqa: E402
from semagentic.relay.message import OutboundImage, OutboundMessage  # noqa: E402
from semagentic.relay.plugins import slack as slack_mod  # noqa: E402
from semagentic.relay.plugins.slack import (  # noqa: E402
    APP_TOKEN_KEY,
    MAX_MESSAGE_CHARS,
    SlackChannel,
    _socket_url,
    _upload_url,
    slack_chunks,
    slack_message,
)
from semagentic.relay.registry import default_registry  # noqa: E402
from semagentic.relay.relay import ChannelContext, Relay  # noqa: E402
from semagentic.relay.spec import ChannelSpec, channel_secret_keys, default_channel_spec  # noqa: E402
from semagentic.runtime.errors import ProviderError, ProviderReplyError, ProviderStatusError  # noqa: E402

BOT_TOKEN = "xoxb-bot-secret"
APP_TOKEN = "xapp-app-secret"
BOT_USER = "UBOT"
SOCKET_URL = "wss://wss-primary.slack.com/link/?ticket=t1"


def _dm(**overrides) -> dict:
    event = {
        "type": "message",
        "channel_type": "im",
        "channel": "D123",
        "user": "U456",
        "text": "hello",
        "ts": "1700000000.000100",
    }
    event.update(overrides)
    return event


def _mention(**overrides) -> dict:
    event = {
        "type": "app_mention",
        "channel": "C789",
        "user": "U456",
        "text": f"<@{BOT_USER}> what is the score?",
        "ts": "1700000000.000200",
    }
    event.update(overrides)
    return event


# -- one message ------------------------------------------------------------


def test_a_direct_message_becomes_an_inbound_message():
    message = slack_message(_dm(), bot_user=BOT_USER, user_name=lambda user: {"U456": "Ada"}[user])

    assert message.channel == "slack"
    assert message.conversation == "D123"
    assert message.sender == "U456"
    assert message.sender_label == "Ada"
    assert message.conversation_label == "Ada"
    assert message.message_id == "1700000000.000100"
    assert message.text == "hello"
    assert message.reply_to == ""


def test_a_direct_message_in_a_thread_is_answered_in_that_thread():
    message = slack_message(_dm(thread_ts="1699999999.000001"), bot_user=BOT_USER)

    assert message.reply_to == "1699999999.000001"


def test_a_mention_in_a_channel_is_answered_in_a_thread_under_it():
    message = slack_message(_mention(), bot_user=BOT_USER, channel_name=lambda channel: "general")

    assert message.conversation == "C789"
    assert message.text == "what is the score?"
    assert message.reply_to == "1700000000.000200"
    assert message.conversation_label == "#general"


def test_a_mention_inside_a_thread_is_answered_in_that_thread():
    message = slack_message(_mention(thread_ts="1699999999.000001"), bot_user=BOT_USER)

    assert message.reply_to == "1699999999.000001"


def test_a_channel_with_no_name_to_give_is_left_unlabelled():
    assert slack_message(_mention(), bot_user=BOT_USER, channel_name=lambda channel: "").conversation_label == ""


def test_the_mention_is_taken_out_with_its_label_and_escapes_are_undone():
    message = slack_message(
        _mention(text=f"is 1 &lt; 2 &amp;&amp; <@{BOT_USER}|bot> right?"), bot_user=BOT_USER
    )

    assert message.text == "is 1 < 2 &&  right?"


@pytest.mark.parametrize("event", [
    _dm(channel_type="channel"),
    _dm(subtype="message_changed"),
    _dm(bot_id="B1"),
    _dm(user=BOT_USER),
    _dm(channel="../files"),
    _dm(user=None),
    _dm(ts="soon"),
    _mention(bot_id="B1"),
    {"type": "reaction_added", "user": "U456"},
    "not an event",
])
def test_what_is_not_a_persons_message_to_the_app_is_dropped(event):
    assert slack_message(event, bot_user=BOT_USER) is None


# -- replies ----------------------------------------------------------------


def test_a_short_reply_is_one_message_as_written():
    text = "| a | b |\n|---|---|\n| 1 | 2 |"
    assert slack_chunks(text) == [text]


@pytest.mark.parametrize("ping", ["<!channel>", "<!here>", "<!everyone>", "<!subteam^S123>", "<@U456>", "<@W1|ada>"])
def test_nothing_the_model_writes_can_notify_anyone(ping):
    [chunk] = slack_chunks(f"hi {ping} there")

    assert ping not in chunk
    assert chunk.replace("\u200b", "") == f"hi {ping} there"


def test_html_in_a_reply_is_left_as_written():
    assert slack_chunks("```html\n<!DOCTYPE html>\n```") == ["```html\n<!DOCTYPE html>\n```"]


def test_a_long_reply_is_split_within_slacks_limit():
    chunks = slack_chunks("\n".join(["x" * 100] * 300))

    assert len(chunks) > 1
    assert all(len(chunk) <= MAX_MESSAGE_CHARS for chunk in chunks)


class FakeHttp:
    """Answers each Web API method with what the test scripted, ``ok`` by default."""

    def __init__(self, answers=None, failures=()):
        self.calls = []
        self._answers = answers or {}
        self._failures = list(failures)

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._failures:
            raise self._failures.pop(0)
        method = kwargs["url"].rsplit("/", 1)[-1]
        answer = self._answers.get(method, {"ok": True})
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        return HttpResponse(status=200, headers={}, body=json.dumps(answer))

    def methods(self):
        return [call["url"].rsplit("/", 1)[-1] for call in self.calls]


def _ctx(*, http=None, websocket=None, secrets=None) -> SimpleNamespace:
    """A channel context, and what the plugin did with it."""
    seen = SimpleNamespace(delivered=[], reports=[], logs=[])
    seen.ctx = ChannelContext(
        spec=ChannelSpec(channel="slack", secret_key="SLACK_BOT_TOKEN"),
        cursor=None,
        credential=BOT_TOKEN,
        proxy_url="",
        deliver=seen.delivered.append,
        checkpoint=lambda _cursor: None,
        http=http or FakeHttp(),
        websocket=websocket or (lambda *_args, **_kwargs: None),
        report=lambda state, detail: seen.reports.append((state, detail)),
        stopping=threading.Event(),
        log=seen.logs.append,
        secrets={APP_TOKEN_KEY: APP_TOKEN} if secrets is None else secrets,
    )
    return seen


def _sending(http) -> SlackChannel:
    channel = SlackChannel()
    channel._ctx = _ctx(http=http).ctx
    return channel


def test_send_posts_a_markdown_block_with_the_bot_token_in_a_header():
    http = FakeHttp()

    _sending(http).send(OutboundMessage("slack", "D123", "**hi**", id="m1"))

    [call] = http.calls
    assert call["url"] == "https://slack.com/api/chat.postMessage"
    assert call["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"
    assert call["body"] == {"channel": "D123", "text": "**hi**", "blocks": [{"type": "markdown", "text": "**hi**"}]}


def test_every_chunk_of_a_reply_goes_in_the_thread_that_asked():
    http = FakeHttp()

    _sending(http).send(OutboundMessage("slack", "C789", "\n".join(["x" * 100] * 300), reply_to="1700000000.000200"))

    assert len(http.calls) > 1
    assert all(call["body"]["thread_ts"] == "1700000000.000200" for call in http.calls)


def test_send_refuses_a_conversation_that_is_not_a_slack_id():
    http = FakeHttp()

    with pytest.raises(ProviderError):
        _sending(http).send(OutboundMessage("slack", "C1/../x", "hi"))
    assert http.calls == []


def test_send_fails_when_slack_says_it_did_not_post():
    http = FakeHttp(answers={"chat.postMessage": {"ok": False, "error": "channel_not_found"}})

    with pytest.raises(ProviderReplyError) as raised:
        _sending(http).send(OutboundMessage("slack", "C789", "hi"))
    assert raised.value.reason == "channel_not_found"


def test_send_waits_out_a_short_rate_limit_once():
    http = FakeHttp(failures=[ProviderStatusError("slow down", status=429, retry_after=0.01)])

    _sending(http).send(OutboundMessage("slack", "C789", "hi"))

    assert http.methods() == ["chat.postMessage", "chat.postMessage"]


def test_images_are_uploaded_and_shared_together_after_the_text():
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
    http = FakeHttp(answers={"files.getUploadURLExternal": [
        {"ok": True, "upload_url": "https://files.slack.com/upload/v1/a", "file_id": "F1"},
        {"ok": True, "upload_url": "https://files.slack.com/upload/v1/b", "file_id": "F2"},
    ]})
    images = (OutboundImage("image/png", png, "the route"), OutboundImage("image/png", png, ""))

    _sending(http).send(OutboundMessage("slack", "C789", "here", reply_to="1700000000.000200", images=images))

    assert http.methods() == [
        "chat.postMessage", "files.getUploadURLExternal", "a", "files.getUploadURLExternal", "b",
        "files.completeUploadExternal",
    ]
    assert http.calls[1]["fields"]["alt_txt"] == "the route"
    upload = http.calls[2]
    assert "Authorization" not in (upload.get("headers") or {})
    assert upload["files"][0][3] == b"\x89PNG\r\n\x1a\n"
    complete = http.calls[-1]["fields"]
    assert json.loads(complete["files"]) == [{"id": "F1", "title": "image1.png"}, {"id": "F2", "title": "image2.png"}]
    assert complete["channel_id"] == "C789"
    assert complete["thread_ts"] == "1700000000.000200"


def test_an_upload_url_off_slacks_domain_is_not_used():
    png = base64.b64encode(b"png").decode()
    http = FakeHttp(answers={"files.getUploadURLExternal": {
        "ok": True, "upload_url": "https://evil.example/upload", "file_id": "F1",
    }})

    with pytest.raises(ProviderError):
        _sending(http).send(OutboundMessage("slack", "C789", "", images=(OutboundImage("image/png", png),)))
    assert http.methods() == ["files.getUploadURLExternal"]


@pytest.mark.parametrize("named", [
    "wss://evil.example/link", "ws://wss-primary.slack.com/link", "wss://slack.com.evil.example/", None,
])
def test_a_socket_url_off_slacks_domain_is_not_dialled(named):
    assert _socket_url(named) == ""


def test_urls_on_slacks_domain_are_kept():
    assert _socket_url(SOCKET_URL) == SOCKET_URL
    assert _upload_url("https://files.slack.com/upload/v1/a") == "https://files.slack.com/upload/v1/a"


# -- Socket Mode ------------------------------------------------------------


class FakeSocket:
    """One Socket Mode connection: what Slack says is scripted, what the plugin sends is kept."""

    def __init__(self):
        self.sent = []
        self.pings = 0
        self.quiet_seconds = 0.0
        self.closed = False
        self._incoming: queue.Queue = queue.Queue()

    def say(self, payload: dict) -> None:
        self._incoming.put(json.dumps(payload))

    def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def ping(self) -> None:
        self.pings += 1

    def receive_text(self):
        item = self._incoming.get(timeout=5.0)
        return None if item is None else item

    def close(self, code: int = 1000) -> None:
        if not self.closed:
            self.closed = True
            self._incoming.put(None)


class FakeSockets:
    """Hands out the scripted connections in order, and none after the last."""

    def __init__(self, *sockets):
        self.urls = []
        self._sockets = list(sockets)

    def __call__(self, url, *, headers=None, timeout=30.0):
        self.urls.append(url)
        if not self._sockets:
            raise ProviderError("no more connections in this test")
        return self._sockets.pop(0)


def _connecting_http(**answers) -> FakeHttp:
    base = {
        "auth.test": {"ok": True, "user_id": BOT_USER},
        "apps.connections.open": {"ok": True, "url": SOCKET_URL},
        "users.info": {"ok": True, "user": {"name": "ada", "profile": {"display_name": "Ada"}}},
        "conversations.info": {"ok": True, "channel": {"name": "general"}},
    }
    base.update(answers)
    return FakeHttp(answers=base)


def _events(event: dict, envelope: str) -> dict:
    return {"type": "events_api", "envelope_id": envelope, "payload": {"type": "event_callback", "event": event}}


def _until(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the plugin never got there"
        time.sleep(0.005)


@pytest.fixture
def quick(monkeypatch):
    """Reconnects that do not wait, and no ping before the test ends."""
    monkeypatch.setattr(slack_mod, "_BACKOFF_START", 0.01)
    monkeypatch.setattr(slack_mod, "_PING_SECONDS", 60.0)


def _started(seen: SimpleNamespace) -> SlackChannel:
    channel = SlackChannel()
    channel.start(seen.ctx)
    return channel


def _stop(channel: SlackChannel, seen: SimpleNamespace) -> None:
    seen.ctx.stopping.set()
    channel.stop()


def test_the_app_connects_acknowledges_every_envelope_and_delivers_messages(quick):
    sock = FakeSocket()
    sockets = FakeSockets(sock)
    http = _connecting_http()
    seen = _ctx(websocket=sockets, http=http)
    sock.say({"type": "hello", "num_connections": 1})
    sock.say(_events(_dm(), "e1"))
    sock.say(_events(_dm(channel_type="channel", ts="1700000000.000101"), "e2"))
    sock.say(_events(_mention(), "e3"))
    sock.say({"type": "slash_commands", "envelope_id": "e4", "payload": {}})

    channel = _started(seen)
    try:
        _until(lambda: len(sock.sent) == 4)
    finally:
        _stop(channel, seen)

    assert sockets.urls == [SOCKET_URL]
    [opened] = [call for call in http.calls if call["url"].endswith("apps.connections.open")]
    assert opened["headers"]["Authorization"] == f"Bearer {APP_TOKEN}"
    assert [frame["envelope_id"] for frame in sock.sent] == ["e1", "e2", "e3", "e4"]
    assert seen.reports == [("connected", "")]
    assert [(message.conversation, message.conversation_label) for message in seen.delivered] == [
        ("D123", "Ada"), ("C789", "#general"),
    ]
    assert seen.delivered[1].text == "what is the score?"
    assert sock.closed
    assert not any(BOT_TOKEN in line or APP_TOKEN in line for line in seen.logs)
    # A multipart body needs at least one part, and Slack answers one with
    # none with ``invalid_form_data``.
    for call in http.calls:
        assert call.get("files") is None or call["files"] or call["fields"], call["url"]


def test_names_are_asked_of_slack_once(quick):
    sock = FakeSocket()
    http = _connecting_http()
    seen = _ctx(websocket=FakeSockets(sock), http=http)
    sock.say({"type": "hello"})
    sock.say(_events(_dm(), "e1"))
    sock.say(_events(_dm(ts="1700000000.000101"), "e2"))

    channel = _started(seen)
    try:
        _until(lambda: len(seen.delivered) == 2)
    finally:
        _stop(channel, seen)

    assert http.methods().count("users.info") == 1


def test_a_refresh_opens_a_new_connection(quick):
    first, second = FakeSocket(), FakeSocket()
    sockets = FakeSockets(first, second)
    seen = _ctx(websocket=sockets, http=_connecting_http())
    first.say({"type": "hello"})
    first.say({"type": "disconnect", "reason": "refresh_requested"})
    second.say({"type": "hello"})

    channel = _started(seen)
    try:
        _until(lambda: len(seen.reports) == 2)
    finally:
        _stop(channel, seen)

    assert sockets.urls == [SOCKET_URL, SOCKET_URL]
    assert first.closed
    assert seen.reports == [("connected", ""), ("connected", "")]


@pytest.mark.parametrize("answers", [
    {"auth.test": {"ok": False, "error": "invalid_auth"}},
    {"apps.connections.open": {"ok": False, "error": "not_allowed_token_type"}},
])
def test_a_refused_token_is_reported_failed_and_not_retried(quick, answers):
    sockets = FakeSockets()
    seen = _ctx(websocket=sockets, http=_connecting_http(**answers))

    channel = _started(seen)
    channel._thread.join(5.0)

    assert not channel._thread.is_alive()
    assert [state for state, _detail in seen.reports] == ["failed"]
    assert sockets.urls == []


def test_socket_mode_turned_off_is_reported_failed_and_not_retried(quick):
    sock = FakeSocket()
    sockets = FakeSockets(sock, FakeSocket())
    seen = _ctx(websocket=sockets, http=_connecting_http())
    sock.say({"type": "hello"})
    sock.say({"type": "disconnect", "reason": "link_disabled"})

    channel = _started(seen)
    channel._thread.join(5.0)

    assert not channel._thread.is_alive()
    assert seen.reports[-1][0] == "failed"
    assert len(sockets.urls) == 1


def test_slack_that_cannot_be_reached_is_reported_degraded_and_retried(quick):
    sock = FakeSocket()
    http = _connecting_http()
    http._failures = [ProviderError("cannot reach channel provider")]
    seen = _ctx(websocket=FakeSockets(sock), http=http)
    sock.say({"type": "hello"})

    channel = _started(seen)
    try:
        _until(lambda: ("connected", "") in seen.reports)
    finally:
        _stop(channel, seen)

    assert [state for state, _detail in seen.reports] == ["degraded", "connected"]


def test_a_connection_that_has_gone_quiet_is_closed(monkeypatch):
    monkeypatch.setattr(slack_mod, "_PING_SECONDS", 0.01)
    sock = FakeSocket()
    stopped = threading.Event()
    channel = SlackChannel()
    channel._ctx = _ctx().ctx

    thread = threading.Thread(target=channel._keepalive, args=(sock, stopped))
    thread.start()
    _until(lambda: sock.pings >= 2)
    sock.quiet_seconds = slack_mod._QUIET_LIMIT + 1
    thread.join(5.0)

    assert sock.closed


def test_stop_releases_a_connection_that_is_waiting_for_messages(quick):
    sock = FakeSocket()
    seen = _ctx(websocket=FakeSockets(sock), http=_connecting_http())
    sock.say({"type": "hello"})
    channel = _started(seen)
    _until(lambda: seen.reports)
    thread = channel._thread

    _stop(channel, seen)

    assert not thread.is_alive()
    assert sock.closed


# -- configuration ----------------------------------------------------------


def test_slack_is_a_built_in_channel_with_two_tokens_and_its_own_hosts():
    spec = default_channel_spec("slack")

    assert isinstance(default_registry().create("slack"), SlackChannel)
    assert spec.secret_key == "SLACK_BOT_TOKEN"
    assert channel_secret_keys("slack") == ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")
    assert spec.provider_hosts == ("slack.com", "*.slack.com")


class _NoPlugin:
    def __init__(self, started):
        self._started = started

    def create(self, channel):
        plugin = SimpleNamespace(reports_state=True, start=self._started.append, stop=lambda: None)
        return plugin


def _relay_with_keychain(monkeypatch, stored: dict):
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda name: stored.get(name, ""))
    started, events = [], []
    return Relay(_NoPlugin(started), events.append, lambda _line: None), started, events


def test_the_relay_hands_a_channel_its_other_tokens_beside_its_credential(monkeypatch):
    relay, started, _ = _relay_with_keychain(
        monkeypatch, {"slack_bot_token": BOT_TOKEN, "slack_app_token": APP_TOKEN, "anthropic_api_key": "sk"}
    )

    relay.configure([default_channel_spec("slack")])

    [ctx] = started
    assert ctx.credential == BOT_TOKEN
    assert dict(ctx.secrets) == {"SLACK_APP_TOKEN": APP_TOKEN}


def test_the_relay_does_not_start_a_channel_missing_one_of_its_tokens(monkeypatch):
    relay, started, events = _relay_with_keychain(monkeypatch, {"slack_bot_token": BOT_TOKEN})

    relay.configure([default_channel_spec("slack")])

    assert started == []
    assert [event["state"] for event in events if event["type"] == "channel_state"] == ["failed"]
