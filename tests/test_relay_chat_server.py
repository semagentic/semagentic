"""The chat server relay channel and its settings, without a network."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.relay.channel_http import HttpResponse  # noqa: E402
from semagentic.relay.message import OutboundImage, OutboundMessage  # noqa: E402
from semagentic.relay.plugins import chat_server as chat_server_mod  # noqa: E402
from semagentic import __version__  # noqa: E402
from semagentic.relay.plugins.chat_server import (  # noqa: E402
    PROTOCOL_VERSION,
    protocol_major,
    MAX_ALT_CHARS,
    MAX_MESSAGES_PER_ANSWER,
    MAX_REPLY_CHARS,
    ChatServerChannel,
    chat_server_chunks,
    chat_server_message,
)
from semagentic.relay.registry import default_registry  # noqa: E402
from semagentic.relay.spec import ChannelSpec, default_channel_spec  # noqa: E402
from semagentic.runtime.errors import EigenError, ProviderError, ProviderRefused, ProviderStatusError  # noqa: E402

ADDRESS = "https://shop.example/chat/api"
OTHER_MAJOR = f"{int(PROTOCOL_VERSION.split('.')[0]) + 1}.0.0"


def _spec(**changes) -> ChannelSpec:
    return ChannelSpec.from_dict({"channel": "chat_server", "secret_key": "CHAT_SERVER_TOKEN", "service_url": ADDRESS, **changes})


class FakeChatServer:
    """Answers the relay's requests from a script, and records what it was asked."""

    def __init__(self, answers, stopping: threading.Event):
        self.answers = list(answers)
        self.calls = []
        self.stopping = stopping

    def __call__(self, **request):
        if not self.answers:
            # Past the script: the channel is stopped, and an answer that
            # arrives after a stop is not handled.
            self.stopping.set()
            return HttpResponse(200, {}, json.dumps({"version": PROTOCOL_VERSION, "latest": "99999999", "messages": []}))
        self.calls.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _answer(**body) -> HttpResponse:
    return HttpResponse(200, {}, json.dumps({"version": PROTOCOL_VERSION, **body}))


def _status(status: int, retry_after=None) -> ProviderStatusError:
    return ProviderStatusError(f"HTTP {status}", status=status, retry_after=retry_after, code="test.status")


def _context(chat_server, *, cursor=None, spec=None, stopping=None):
    events = SimpleNamespace(delivered=[], checkpoints=[], states=[], logs=[])
    ctx = SimpleNamespace(
        spec=spec or _spec(),
        cursor=cursor,
        credential="secret-token",
        proxy_url="",
        deliver=events.delivered.append,
        checkpoint=events.checkpoints.append,
        http=chat_server,
        websocket=None,
        report=lambda state, detail: events.states.append((state, detail)),
        stopping=stopping or threading.Event(),
        log=events.logs.append,
        secrets={},
    )
    return ctx, events


def _poll(answers, *, cursor=None, spec=None, memory_revision=None, monkeypatch):
    """Run the poll loop over ``answers`` and return what it did."""
    monkeypatch.setattr(chat_server_mod, "MIN_POLL_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(chat_server_mod, "BACKOFF_START_SECONDS", 0.0)
    stopping = threading.Event()
    chat_server = FakeChatServer(answers, stopping)
    ctx, events = _context(chat_server, cursor=cursor, spec=spec, stopping=stopping)
    ctx.memory_revision = memory_revision
    plugin = ChatServerChannel()
    plugin._ctx = ctx
    plugin._poll_loop()
    return chat_server, events


def _visitor(message_id: str, chat: str = "c_ana", text: str = "Do you ship to Canada?", name: str = "") -> dict:
    return {"id": message_id, "chat": chat, "name": name, "text": text}


# -- asking for messages ------------------------------------------------------

def test_builtin_checks_for_pending_messages_before_long_polling(monkeypatch):
    chat_server, events = _poll([
        _answer(latest="1", messages=[_visitor("1")]),
        _answer(latest="1", messages=[]),
    ], cursor="0", spec=default_channel_spec("chat_server"), monkeypatch=monkeypatch)

    assert [parse_qs(urlsplit(call["url"]).query) for call in chat_server.calls] == [
        {"after": ["0"], "wait": ["0"]}, {"after": ["1"], "wait": ["25"]},
    ]
    assert events.states == [("connected", "")]
    assert events.checkpoints == ["1"]
    assert [message.message_id for message in events.delivered] == ["1"]


def test_builtin_poll_interrupted_by_shutdown_stays_quiet():
    stopping = threading.Event()

    def disconnect(**request):
        stopping.set()
        raise ProviderError("cannot reach built-in chat server", code="relay.channel_http.builtin_unavailable")

    plugin = ChatServerChannel()
    plugin._ctx, events = _context(disconnect, cursor="0", spec=default_channel_spec("chat_server"), stopping=stopping)
    plugin._poll_loop()

    assert events.logs == []
    assert events.states == []


def test_builtin_disconnect_while_running_is_logged_and_retried(monkeypatch):
    _, events = _poll([
        ProviderError("cannot reach built-in chat server", code="relay.channel_http.builtin_unavailable"),
        _answer(latest="0", messages=[]),
    ], cursor="0", spec=default_channel_spec("chat_server"), monkeypatch=monkeypatch)

    assert events.logs == ["chat_server: cannot reach built-in chat server"]
    assert [state for state, _ in events.states] == ["degraded", "connected"]


def test_external_memory_notice_and_subsequent_withdrawal_use_the_relay(monkeypatch):
    spec = _spec(memory={"enabled": True, "consent_message": "Remember your plans?"})
    revision = "a" * 32
    chat_server, events = _poll([
        _answer(latest="40", messages=[]), _answer(),
        _answer(latest="42", messages=[
            {**_visitor("41"), "account": "ana", "memory_consent": revision},
            {"id": "42", "chat": "memory_abc", "account": "ana", "type": "memory_off", "revision": revision},
        ]),
    ], spec=spec, memory_revision=revision, monkeypatch=monkeypatch)
    request = chat_server.calls[1]
    assert request["method"] == "POST" and request["url"] == ADDRESS + "/relay/memory"
    assert request["body"] == {"revision": revision, "message": "Remember your plans?"}
    message, revoked = events.delivered
    assert message.to_wire()["memory_consent"] == revision
    assert revoked.to_wire()["type"] == "memory_off"
    assert events.checkpoints == ["40", "41", "42"]


def test_a_legacy_website_is_usable_only_without_memory(monkeypatch):
    _, failed = _poll([_status(404)], cursor="10", spec=_spec(memory={"enabled": True}),
                      memory_revision="a" * 32, monkeypatch=monkeypatch)
    assert failed.states[-1][0] == "failed"
    assert "Update the website chat server" in failed.states[-1][1]
    _, off = _poll([_status(404), _answer(latest="11", messages=[_visitor("11")])],
                   cursor="10", memory_revision="", monkeypatch=monkeypatch)
    assert [message.message_id for message in off.delivered] == ["11"]


def test_the_first_request_starts_from_the_latest_id_and_hands_on_no_old_chats(monkeypatch):
    chat_server, events = _poll([_answer(latest="40", messages=[_visitor("12")])], monkeypatch=monkeypatch)

    first = chat_server.calls[0]
    assert urlsplit(first["url"]).path == "/chat/api/relay/messages"
    assert urlsplit(first["url"]).query == ""
    assert first["headers"]["Semagentic-Chat-Server"] == __version__
    assert first["headers"]["Authorization"] == "Bearer secret-token"
    assert events.checkpoints == ["40"]
    assert events.delivered == []
    assert events.states[0] == ("connected", "")


def test_messages_from_every_chat_are_handed_on_in_order_and_each_is_recorded_as_read(monkeypatch):
    chat_server, events = _poll([_answer(latest="44", messages=[
        _visitor("41", "c_ana"), _visitor("42", "c_ben", "What is your return policy?"), _visitor("44", "c_ana"),
    ])], cursor="40", monkeypatch=monkeypatch)

    query = parse_qs(urlsplit(chat_server.calls[0]["url"]).query)
    assert query == {"after": ["40"], "wait": ["25"]}
    assert [(m.conversation, m.sender, m.message_id) for m in events.delivered] == [
        ("c_ana", "c_ana", "41"), ("c_ben", "c_ben", "42"), ("c_ana", "c_ana", "44"),
    ]
    assert events.checkpoints == ["41", "42", "44"]


def test_the_next_request_asks_after_the_last_message_handed_on(monkeypatch):
    chat_server, events = _poll([
        _answer(latest="41", messages=[_visitor("41")]),
        _answer(latest="41", messages=[]),
    ], cursor="40", monkeypatch=monkeypatch)

    assert parse_qs(urlsplit(chat_server.calls[1]["url"]).query)["after"] == ["41"]


def test_a_message_already_read_is_not_handed_on_again(monkeypatch):
    _, events = _poll([_answer(latest="42", messages=[_visitor("40"), _visitor("42")])],
                      cursor="41", monkeypatch=monkeypatch)

    assert [m.message_id for m in events.delivered] == ["42"]


def test_a_message_with_a_bad_chat_id_is_dropped_but_still_read_past(monkeypatch):
    _, events = _poll([_answer(latest="42", messages=[
        _visitor("41", chat="../../etc"), _visitor("42"),
    ])], cursor="40", monkeypatch=monkeypatch)

    assert [m.message_id for m in events.delivered] == ["42"]
    assert events.checkpoints == ["41", "42"]
    assert any("41" in line for line in events.logs)


def test_a_full_answer_is_followed_at_once_by_a_request_for_the_rest(monkeypatch):
    first = [_visitor(str(100 + i)) for i in range(MAX_MESSAGES_PER_ANSWER + 5)]
    chat_server, events = _poll([
        _answer(latest="300", messages=first),
        _answer(latest="300", messages=[]),
    ], cursor="99", monkeypatch=monkeypatch)

    assert len(events.delivered) == MAX_MESSAGES_PER_ANSWER
    assert parse_qs(urlsplit(chat_server.calls[1]["url"]).query)["after"] == [str(99 + MAX_MESSAGES_PER_ANSWER)]


@pytest.mark.parametrize("answer, code", [
    (_status(401), "plugins.chat_server.token_refused"),
    (_status(403), "plugins.chat_server.token_refused"),
    (_status(404), "plugins.chat_server.messages_not_found"),
    (_status(400), "plugins.chat_server.request_refused"),
    (HttpResponse(200, {}, json.dumps({"version": OTHER_MAJOR, "latest": "50", "messages": []})),
     "plugins.chat_server.incompatible_version"),
    (HttpResponse(200, {}, json.dumps({"latest": "50", "messages": []})), "plugins.chat_server.no_version"),
    (HttpResponse(200, {}, json.dumps({"version": 1, "latest": "50", "messages": []})), "plugins.chat_server.no_version"),
    (HttpResponse(200, {}, json.dumps({"version": PROTOCOL_VERSION, "messages": []})), "plugins.chat_server.no_latest"),
    (HttpResponse(200, {}, json.dumps({"version": PROTOCOL_VERSION, "latest": "3", "messages": []})),
     "plugins.chat_server.ids_went_back"),
    (HttpResponse(200, {}, json.dumps({"version": PROTOCOL_VERSION, "latest": "50", "messages": {}})),
     "plugins.chat_server.messages_not_list"),
])
def test_an_answer_retrying_cannot_fix_stops_the_channel(answer, code, monkeypatch):
    chat_server, events = _poll([answer, _answer(latest="50", messages=[])], cursor="40", monkeypatch=monkeypatch)

    assert len(chat_server.calls) == 1, "the channel stops rather than asking again"
    assert events.states[-1][0] == "failed"
    assert events.delivered == []


@pytest.mark.parametrize("version, code", [
    ("0.1.0", None),
    ("0.0.1", None),
    ("0.2.0", None),
    ("0.1.1", None),
    ("0.1.0rc2", None),
    ("0.1.0+build.7", None),
    ("1.0.0", "plugins.chat_server.incompatible_version"),
    ("1", "plugins.chat_server.no_version"),
    (1, "plugins.chat_server.no_version"),
    ("0.1.0 ", "plugins.chat_server.no_version"),
    (None, "plugins.chat_server.no_version"),
])
def test_external_chat_server_must_match_the_relay_major_version(version, code, monkeypatch):
    monkeypatch.setattr(chat_server_mod, "PROTOCOL_VERSION", "0.1.0")
    body = {"latest": "50", "messages": [], **({"version": version} if version is not None else {})}
    plugin, _ = _plugin(Replies([HttpResponse(200, {}, json.dumps(body))]))

    if code is None:
        assert plugin._get_messages("40").latest == "50"
        return
    with pytest.raises(ProviderRefused) as raised:
        plugin._get_messages("40")
    assert raised.value.code == code
    if code == "plugins.chat_server.incompatible_version":
        assert "0.1.0" in str(raised.value) and version in str(raised.value)


def test_the_relay_speaks_the_protocol_of_the_semagentic_release_it_ships_in():
    assert PROTOCOL_VERSION == __version__
    assert protocol_major(PROTOCOL_VERSION) == int(__version__.split(".")[0])


def test_a_major_version_mismatch_stops_polling_before_delivery_or_checkpoint(monkeypatch):
    _, events = _poll([
        _answer(version=OTHER_MAJOR, latest="41", messages=[_visitor("41")]),
        _answer(latest="41", messages=[_visitor("41")]),
    ], cursor="40", monkeypatch=monkeypatch)

    assert [state for state, _ in events.states] == ["failed"]
    assert not events.delivered and not events.checkpoints


def test_the_relay_retries_through_a_failure_it_can_recover_from(monkeypatch):
    _, events = _poll([
        _status(503),
        ProviderError("cannot reach channel provider", code="test.unreachable"),
        HttpResponse(200, {}, "<html>gateway error</html>"),
        _answer(latest="41", messages=[_visitor("41")]),
    ], cursor="40", monkeypatch=monkeypatch)

    assert [state for state, _ in events.states] == ["degraded", "degraded", "degraded", "connected"]
    assert [m.message_id for m in events.delivered] == ["41"]


def test_a_rate_limit_is_waited_out_for_as_long_as_the_chat_server_asks(monkeypatch):
    waits = []
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: waits.append(timeout) or self.is_set())
    _poll([_status(429, retry_after=7), _answer(latest="40", messages=[])], cursor="40", monkeypatch=monkeypatch)

    assert waits[0] == 7


def test_a_message_from_the_chat_server_becomes_a_bounded_inbound_message():
    message = chat_server_message({"id": "42", "chat": "account:1234", "name": " Ana\x07 Lee ", "text": "Hi"})

    assert message.channel == "chat_server"
    assert (message.conversation, message.sender, message.message_id) == ("account:1234", "account:1234", "42")
    assert message.sender_label == message.conversation_label == "Ana Lee"
    assert chat_server_message({"id": "42", "chat": "c_9f3a71d2e0b84c55", "text": "Hi"}).sender_label == "Visitor 4c55"
    assert chat_server_message({"id": "42", "chat": "c_1", "name": "x" * 500, "text": "Hi"}).sender_label == "x" * 120


@pytest.mark.parametrize("raw", [
    {"id": "4a", "chat": "c_1", "text": "Hi"},
    {"id": 42, "chat": "c_1", "text": "Hi"},
    {"id": "42", "chat": "c 1", "text": "Hi"},
    {"id": "42", "chat": "c" * 129, "text": "Hi"},
    {"id": "42", "chat": "c_1", "text": ["Hi"]},
    "not an object",
])
def test_what_is_not_a_visitor_message_is_not_one(raw):
    assert chat_server_message(raw) is None


# -- posting replies --------------------------------------------------------

class Replies:
    def __init__(self, answers=()):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, **request):
        self.calls.append(request)
        answer = self.answers.pop(0) if self.answers else _answer(id="43")
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _plugin(replies) -> tuple:
    ctx, events = _context(replies)
    plugin = ChatServerChannel()
    plugin._ctx = ctx
    return plugin, events


def test_a_reply_is_posted_to_its_chat_with_the_token_and_the_version():
    replies = Replies()
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="Yes, we ship to Canada."))

    call = replies.calls[0]
    assert call["method"] == "POST"
    assert urlsplit(call["url"]).path == "/chat/api/relay/replies"
    assert call["headers"]["Authorization"] == "Bearer secret-token"
    assert call["headers"]["Semagentic-Chat-Server"] == __version__
    assert call["body"]["chat"] == "c_ana"
    assert call["body"]["text"] == "Yes, we ship to Canada."
    assert call["body"]["reply_id"]


def test_a_reply_acknowledged_by_a_different_major_version_is_refused_without_retry():
    replies = Replies([_answer(version=OTHER_MAJOR, id="43")])
    plugin, _ = _plugin(replies)

    with pytest.raises(ProviderRefused) as raised:
        plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="Hello"))
    assert raised.value.code == "plugins.chat_server.incompatible_version"
    assert len(replies.calls) == 1


def test_a_reply_sent_again_after_no_answer_keeps_its_reply_id():
    replies = Replies([ProviderError("connection to the channel provider failed", code="test.lost"), _answer(id="43")])
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="About a week."))

    assert len(replies.calls) == 2
    assert replies.calls[0]["body"]["reply_id"] == replies.calls[1]["body"]["reply_id"]


def test_a_reply_that_fails_twice_is_reported_failed():
    lost = ProviderError("connection to the channel provider failed", code="test.lost")
    plugin, _ = _plugin(Replies([lost, lost]))

    with pytest.raises(ProviderError):
        plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="About a week."))


def test_a_short_rate_limit_on_a_reply_is_waited_out_once(monkeypatch):
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: False)
    replies = Replies([_status(429, retry_after=3), _answer(id="43")])
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="About a week."))

    assert len(replies.calls) == 2

    plugin, _ = _plugin(Replies([_status(429, retry_after=30)]))
    with pytest.raises(ProviderStatusError):
        plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="About a week."))


def test_a_reply_to_a_chat_the_chat_server_does_not_have_fails_by_name():
    plugin, _ = _plugin(Replies([_status(404)]))

    with pytest.raises(ProviderError) as raised:
        plugin.send(OutboundMessage(channel="chat_server", conversation="c_nobody", text="Hello?"))
    assert raised.value.code == "plugins.chat_server.unknown_chat"


def test_a_reply_is_refused_for_a_conversation_that_is_not_a_chat_id():
    replies = Replies()
    plugin, _ = _plugin(replies)

    with pytest.raises(ProviderError):
        plugin.send(OutboundMessage(channel="chat_server", conversation="../relay", text="Hello"))
    assert replies.calls == []


def test_a_long_reply_is_split_at_line_breaks_and_each_part_gets_its_own_reply_id():
    replies = Replies()
    plugin, _ = _plugin(replies)
    text = ("a" * 9000 + "\n") * 3

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text=text))

    parts = [call["body"]["text"] for call in replies.calls]
    assert all(len(part) <= MAX_REPLY_CHARS for part in parts)
    assert "".join(parts).replace("\n", "") == "a" * 27000
    assert len({call["body"]["reply_id"] for call in replies.calls}) == len(parts)


def test_a_replys_images_follow_its_text_each_posted_on_its_own():
    replies = Replies()
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="Here is the route.", images=(
        OutboundImage("image/png", "iVBORw0KGgo=", "The route from the ferry"),
        OutboundImage("image/jpeg", "/9j/4A==", ""),
    )))

    bodies = [call["body"] for call in replies.calls]
    assert [{key: value for key, value in body.items() if key != "reply_id"} for body in bodies] == [
        {"chat": "c_ana", "text": "Here is the route."},
        {"chat": "c_ana", "image": {"type": "image/png", "data": "iVBORw0KGgo=", "alt": "The route from the ferry"}},
        {"chat": "c_ana", "image": {"type": "image/jpeg", "data": "/9j/4A==", "alt": ""}},
    ]
    assert len({body["reply_id"] for body in bodies}) == 3
    assert replies.calls[1]["timeout"] > replies.calls[0]["timeout"], "an image is given longer to go"


def test_a_reply_of_images_alone_posts_no_text():
    replies = Replies()
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text=" ",
                                images=(OutboundImage("image/gif", "R0lGODlh"),)))

    assert [list(call["body"]) for call in replies.calls] == [["reply_id", "chat", "image"]]


def test_an_image_of_a_type_the_web_chat_does_not_send_is_left_out_and_logged():
    replies = Replies()
    plugin, events = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="",
                                images=(OutboundImage("image/svg+xml", "PHN2Zz4="),)))

    assert replies.calls == []
    assert events.logs


def test_an_images_description_is_cut_to_what_the_chat_server_accepts():
    replies = Replies()
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="",
                                images=(OutboundImage("image/png", "iVBORw0KGgo=", "x" * 5000),)))

    assert replies.calls[0]["body"]["image"]["alt"] == "x" * MAX_ALT_CHARS


def test_an_image_sent_again_after_no_answer_keeps_its_reply_id():
    replies = Replies([ProviderError("connection to the channel provider failed", code="test.lost"), _answer(id="44")])
    plugin, _ = _plugin(replies)

    plugin.send(OutboundMessage(channel="chat_server", conversation="c_ana", text="",
                                images=(OutboundImage("image/png", "iVBORw0KGgo="),)))

    assert len(replies.calls) == 2
    assert replies.calls[0]["body"] == replies.calls[1]["body"]


def test_chunks_leave_out_whitespace_and_cut_a_line_with_no_break():
    assert chat_server_chunks("  \n ") == []
    assert chat_server_chunks("short") == ["short"]
    assert [len(part) for part in chat_server_chunks("b" * (MAX_REPLY_CHARS + 10))] == [MAX_REPLY_CHARS, 10]


def test_external_channel_does_not_start_without_a_chat_server_address():
    from dataclasses import replace
    ctx, _ = _context(Replies(), spec=replace(default_channel_spec("chat_server"), builtin=False))

    with pytest.raises(ProviderError):
        ChatServerChannel().start(ctx)


def test_the_relay_has_the_web_chat_built_in():
    assert isinstance(default_registry().create("chat_server"), ChatServerChannel)


# -- the channel's settings -------------------------------------------------

def test_the_web_chat_reaches_the_host_of_its_address_and_no_other():
    spec = _spec(provider_hosts=["evil.example"])

    assert spec.service_url == ADDRESS
    assert spec.provider_hosts == ("shop.example",)
    assert ChannelSpec.from_dict(spec.to_dict()) == spec


def test_a_web_chat_with_no_address_yet_reaches_no_host():
    spec = default_channel_spec("chat_server")

    assert spec.service_url == ""
    assert spec.provider_hosts == ()
    assert spec.admission == "anyone"
    assert spec.max_open_chats == 100


@pytest.mark.parametrize("url, normalized", [
    ("https://Shop.Example/chat/api/", "https://shop.example/chat/api"),
    ("https://shop.example:443/chat/api", "https://shop.example/chat/api"),
    ("https://shop.example", "https://shop.example"),
])
def test_an_address_is_stored_the_one_way(url, normalized):
    assert _spec(service_url=url).service_url == normalized


@pytest.mark.parametrize("url, code", [
    ("http://shop.example/chat/api", "relay.spec.service_url_scheme"),
    ("https://shop.example:8443/chat/api", "relay.spec.service_url_port"),
    ("https://user:pw@shop.example/chat/api", "relay.spec.service_url_userinfo"),
    ("https://shop.example/chat/api?x=1", "relay.spec.service_url_query"),
    ("https://shop.example/chat/api#top", "relay.spec.service_url_query"),
    ("https://shop.example/web chat", "relay.spec.service_url_malformed"),
    ("shop.example/chat/api", "relay.spec.service_url_scheme"),
    ("http://192.168.1.5:8090/chat/api", "relay.spec.service_url_scheme"),
    ("http://localhost:8090/chat/api", "relay.spec.service_url_scheme"),
    ("https://localhost/chat/api", "relay.spec.service_url_local"),
    ("https://127.0.0.1/chat/api", "relay.spec.service_url_local"),
    ("https://[::1]/chat/api", "relay.spec.service_url_local"),
])
def test_an_address_the_relay_cannot_use_is_refused(url, code):
    with pytest.raises(EigenError) as raised:
        _spec(service_url=url)
    assert raised.value.code == code


def test_only_the_web_chat_takes_an_address_and_only_builtin_chat_can_show_maps():
    with pytest.raises(EigenError):
        ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN", "service_url": ADDRESS})
    with pytest.raises(EigenError):
        _spec(rendering="html")
    assert _spec(rendering="html", builtin=True).rendering == "html"


@pytest.mark.parametrize("value", [-1, 1001, 0.0, 2.5, "10", True, False, None])
def test_a_cap_on_open_chats_is_a_whole_number_in_range(value):
    with pytest.raises(EigenError):
        _spec(max_open_chats=value)


@pytest.mark.parametrize("channel", ["chat_server", "telegram", "discord", "slack"])
def test_channels_share_a_default_cap_and_store_only_overrides(channel):
    spec = default_channel_spec(channel)
    assert spec.max_open_chats == 100
    assert "max_open_chats" not in spec.to_dict()
    assert ChannelSpec.from_dict(spec.to_dict()) == spec
    assert ChannelSpec.from_dict({**spec.to_dict(), "max_open_chats": 0}) == spec
    for limit in (1, 10, 1000):
        custom = ChannelSpec.from_dict({**spec.to_dict(), "max_open_chats": limit})
        assert custom.to_dict()["max_open_chats"] == limit
