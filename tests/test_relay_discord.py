from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import __version__  # noqa: E402
from semagentic.relay.channel_http import HttpResponse  # noqa: E402
from semagentic.relay.message import OutboundMessage  # noqa: E402
from semagentic.relay.plugins import discord as discord_mod  # noqa: E402
from semagentic.relay.plugins.discord import (  # noqa: E402
    GATEWAY_URL,
    INTENT_DIRECT_MESSAGES,
    INTENT_GUILD_MESSAGES,
    MAX_MESSAGE_CHARS,
    DiscordChannel,
    _resume_url,
    discord_chunks,
    discord_markdown,
    discord_message,
)
from semagentic.relay.registry import default_registry  # noqa: E402
from semagentic.relay.relay import ChannelContext  # noqa: E402
from semagentic.relay.spec import ChannelSpec, default_channel_spec  # noqa: E402
from semagentic.runtime.errors import ProviderError, ProviderStatusError  # noqa: E402

TOKEN = "bot-token-secret"
BOT_ID = "900"


def _dm(**overrides) -> dict:
    data = {
        "id": "555",
        "channel_id": "777",
        "type": 0,
        "content": "hello",
        "author": {"id": "123", "username": "ada", "global_name": "Ada L"},
    }
    data.update(overrides)
    return data


# -- one message ------------------------------------------------------------


def test_a_direct_message_becomes_an_inbound_message():
    message = discord_message(_dm(), bot_id=BOT_ID)

    assert message.channel == "discord"
    assert message.conversation == "777"
    assert message.sender == "123"
    assert message.sender_label == "Ada L"
    assert message.conversation_label == "Ada L"
    assert message.message_id == "555"
    assert message.text == "hello"
    assert message.reply_to == ""


def _server_message(**overrides) -> dict:
    data = {"guild_id": "42", "content": f"<@{BOT_ID}> what is the score?", "mentions": [{"id": BOT_ID}]}
    data.update(overrides)
    return _dm(**data)


def test_a_server_message_that_mentions_the_bot_becomes_an_inbound_message():
    message = discord_message(_server_message(), bot_id=BOT_ID)

    assert message.conversation == "777"
    assert message.sender == "123"
    assert message.text == "what is the score?"
    assert message.reply_to == "555"


def test_a_server_channels_conversation_is_labelled_with_the_channels_name():
    message = discord_message(_server_message(), bot_id=BOT_ID, channel_name={"777": "general"}.get)

    assert message.conversation_label == "#general"
    assert message.sender_label == "Ada L"


@pytest.mark.parametrize("channel_name", [None, lambda _channel_id: ""])
def test_a_server_channel_with_no_name_to_give_is_left_unlabelled(channel_name):
    message = discord_message(_server_message(), bot_id=BOT_ID, channel_name=channel_name)

    assert message.conversation_label == ""


def test_a_direct_message_is_labelled_with_its_sender_without_asking_for_a_name():
    asked = []

    message = discord_message(_dm(), bot_id=BOT_ID, channel_name=asked.append)

    assert message.conversation_label == "Ada L"
    assert asked == []


def test_a_reply_to_the_bot_counts_as_a_mention():
    # Discord lists the author of the message replied to among the mentions.
    data = _server_message(type=19, content="and the one before?")

    assert discord_message(data, bot_id=BOT_ID).text == "and the one before?"


def test_a_mention_is_taken_out_wherever_it_is_written():
    data = _server_message(content=f"hey <@!{BOT_ID}>, ask <@123> too")

    assert discord_message(data, bot_id=BOT_ID).text == "hey , ask <@123> too"


def test_a_mention_is_taken_out_of_a_direct_message_too():
    data = _dm(content=f"<@{BOT_ID}> is it winter yet?", mentions=[{"id": BOT_ID}])

    assert discord_message(data, bot_id=BOT_ID).text == "is it winter yet?"


@pytest.mark.parametrize("data", [
    _dm(guild_id="42"),                                                    # no mention at all
    _dm(guild_id="42", mentions=[{"id": "123"}]),                          # somebody else
    _dm(guild_id="42", mention_everyone=True, mentions=[]),                # @everyone
    _dm(guild_id="42", mention_roles=["900"], mentions=[]),                # a role, not the bot
    _dm(guild_id="42", mentions="900"),
    _server_message(author={"id": "321", "username": "other", "bot": True}),
])
def test_a_server_message_that_does_not_mention_the_bot_is_dropped(data):
    assert discord_message(data, bot_id=BOT_ID) is None


def test_no_server_message_is_taken_before_the_bot_knows_its_own_id():
    assert discord_message(_server_message(), bot_id="") is None


def test_the_username_labels_a_sender_with_no_display_name():
    assert discord_message(_dm(author={"id": "123", "username": "ada"})).sender_label == "ada"


@pytest.mark.parametrize("data", [
    _dm(author={"id": "321", "username": "other", "bot": True}),    # another bot
    _dm(author={"id": BOT_ID, "username": "me"}),                   # this bot's own message
    _dm(type=6),                                                    # a system message
    _dm(channel_id="../777"),                                       # not a channel id
    _dm(id=555),                                                    # an id that is not a string
    _dm(author="ada"),
    "not an object",
])
def test_what_is_not_a_persons_direct_message_is_dropped(data):
    assert discord_message(data, bot_id=BOT_ID) is None


def test_a_message_with_no_text_is_delivered_empty():
    assert discord_message(_dm(content=None)).text == ""


# -- tables -----------------------------------------------------------------


def test_a_table_becomes_a_code_block_with_its_columns_lined_up():
    table = "\n".join([
        "Costs:",
        "| Category | 2 travelers |",
        "|---|---:|",
        "| Flights | $2,400 |",
        "| **Planning total** | **$12,100** |",
        "",
        "Prices are estimates.",
    ])

    assert discord_markdown(table) == "\n".join([
        "Costs:",
        "```",
        "Category        2 travelers",
        "--------------  -----------",
        "Flights              $2,400",
        "Planning total      $12,100",
        "```",
        "",
        "Prices are estimates.",
    ])


def test_a_table_cell_keeps_a_footnote_star_and_an_escaped_pipe():
    table = "| a | b |\n|:-:|---|\n| x\\|y | $6,300* |"

    assert discord_markdown(table).split("\n")[1:4] == [" a   b", "---  -------", "x|y  $6,300*"]


def test_a_row_with_too_few_cells_is_filled_out():
    table = "| a | b |\n|---|---|\n| only |"

    assert discord_markdown(table).split("\n")[3] == "only"


def test_a_wide_character_counts_as_two_columns():
    table = "| city | n |\n|---|---|\n| 東京 | 1 |\n| Oslo | 2 |"

    assert discord_markdown(table).split("\n")[3:5] == ["東京  1", "Oslo  2"]


@pytest.mark.parametrize("markdown", [
    "```\n| a | b |\n|---|---|\n```",          # already in a code block
    "a | b\n---",                              # a heading underline, not a table
    "| a | b |\n|---|\n| x | y |",            # a delimiter row for another table
    "plain text\nwith | a pipe",
])
def test_what_is_not_a_table_is_sent_as_written(markdown):
    assert discord_markdown(markdown) == markdown


def test_send_posts_a_table_as_a_code_block():
    http = FakeHttp()
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    channel.send(OutboundMessage("discord", "777", "| a | b |\n|---|---|\n| 1 | 2 |"))

    assert http.calls[0]["body"]["content"] == "```\na  b\n-  -\n1  2\n```"


# -- splitting a reply ------------------------------------------------------


def test_a_short_reply_is_one_message_as_written():
    assert discord_chunks("a **bold** move") == ["a **bold** move"]


def test_whitespace_alone_is_no_message():
    assert discord_chunks("") == []
    assert discord_chunks(" \n\n ") == []


def test_a_long_reply_is_split_at_line_breaks_within_the_limit():
    lines = [f"line {i} " + "x" * 60 for i in range(100)]

    chunks = discord_chunks("\n".join(lines))

    assert len(chunks) > 1
    assert all(len(chunk) <= MAX_MESSAGE_CHARS for chunk in chunks)
    assert "\n".join(chunks).split("\n") == lines


def test_a_code_block_that_crosses_a_split_is_closed_and_reopened():
    code = [f"print({i})  # " + "x" * 60 for i in range(60)]
    text = "before\n```python\n" + "\n".join(code) + "\n```\nafter"

    chunks = discord_chunks(text)

    assert len(chunks) > 1
    assert all(len(chunk) <= MAX_MESSAGE_CHARS for chunk in chunks)
    assert all(chunk.count("```") == 2 for chunk in chunks)
    assert chunks[0].endswith("\n```")
    assert all(chunk.startswith("```python\n") for chunk in chunks[1:])
    assert chunks[-1].endswith("\n```\nafter")
    assert [line for chunk in chunks for line in chunk.split("\n") if line.startswith("print")] == code


def test_a_line_longer_than_the_limit_is_cut():
    assert [len(chunk) for chunk in discord_chunks("x" * 4500)] == [2000, 2000, 500]


def test_length_is_counted_in_utf16_units():
    chunks = discord_chunks("😀" * 1500)

    assert [len(chunk.encode("utf-16-le")) // 2 for chunk in chunks] == [2000, 1000]


def test_a_code_block_on_one_line_does_not_open_a_fence():
    assert discord_chunks("```inline``` then\ntext") == ["```inline``` then\ntext"]


# -- sending ----------------------------------------------------------------


class FakeHttp:
    def __init__(self, failures=(), body='{"id": "1"}'):
        self.calls = []
        self._failures = list(failures)
        self._body = body

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._failures:
            raise self._failures.pop(0)
        return HttpResponse(status=200, headers={}, body=self._body)


def _ctx(*, http=None, websocket=None, **overrides) -> SimpleNamespace:
    """A channel context, and what the plugin did with it."""
    seen = SimpleNamespace(delivered=[], reports=[], logs=[])
    seen.ctx = ChannelContext(
        spec=ChannelSpec(channel="discord", secret_key="DISCORD_BOT_TOKEN"),
        cursor=None,
        credential=TOKEN,
        proxy_url="",
        deliver=seen.delivered.append,
        checkpoint=lambda _cursor: None,
        http=http or FakeHttp(),
        websocket=websocket or (lambda *_args, **_kwargs: None),
        report=lambda state, detail: seen.reports.append((state, detail)),
        stopping=overrides.get("stopping") or threading.Event(),
        log=seen.logs.append,
    )
    return seen


def test_send_posts_to_the_channel_with_the_token_in_a_header():
    http = FakeHttp()
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    channel.send(OutboundMessage("discord", "777", "hello @everyone", id="m1"))

    call = http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://discord.com/api/v10/channels/777/messages"
    assert TOKEN not in call["url"]
    assert call["headers"]["Authorization"] == f"Bot {TOKEN}"
    assert call["headers"]["User-Agent"].startswith("DiscordBot (")
    assert call["headers"]["User-Agent"].endswith(f", {__version__})")
    assert call["body"] == {"content": "hello @everyone", "allowed_mentions": {"parse": []}}


def test_send_replies_to_the_message_that_asked_with_its_first_chunk_only():
    http = FakeHttp()
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    channel.send(OutboundMessage("discord", "777", "x" * 2500, reply_to="555"))

    assert http.calls[0]["body"]["message_reference"] == {"message_id": "555", "fail_if_not_exists": False}
    assert http.calls[0]["body"]["allowed_mentions"] == {"parse": []}
    assert "message_reference" not in http.calls[1]["body"]


def test_send_refuses_a_conversation_that_is_not_a_channel_id():
    http = FakeHttp()
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    with pytest.raises(ProviderError) as raised:
        channel.send(OutboundMessage("discord", "777/../../users/@me", "hello"))
    assert raised.value.code == "plugins.discord.discord_conversation_id_not"
    assert http.calls == []


def test_send_waits_out_a_short_rate_limit_once():
    http = FakeHttp([ProviderStatusError("HTTP 429", status=429, retry_after=0.01)])
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    channel.send(OutboundMessage("discord", "777", "hello"))

    assert len(http.calls) == 2


@pytest.mark.parametrize("failure", [
    ProviderStatusError("HTTP 429", status=429, retry_after=600.0),   # too long to hold the relay for
    ProviderStatusError("HTTP 429", status=429),                      # no wait named
    ProviderStatusError("HTTP 403", status=403, retry_after=0.01),    # not a rate limit
])
def test_send_fails_rather_than_wait_or_retry(failure):
    http = FakeHttp([failure])
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    with pytest.raises(ProviderStatusError):
        channel.send(OutboundMessage("discord", "777", "hello"))
    assert len(http.calls) == 1


# -- a server channel's name -------------------------------------------------


def test_a_server_channels_name_is_asked_of_discord_once():
    http = FakeHttp(body='{"id": "888", "name": "general"}')
    channel = DiscordChannel()
    channel._ctx = _ctx(http=http).ctx

    assert [channel._channel_name("888"), channel._channel_name("888")] == ["general", "general"]
    assert [(call["method"], call["url"]) for call in http.calls] == [
        ("GET", "https://discord.com/api/v10/channels/888"),
    ]
    assert http.calls[0]["headers"]["Authorization"] == f"Bot {TOKEN}"


def test_a_name_discord_does_not_give_is_asked_for_again():
    http = FakeHttp([ProviderStatusError("HTTP 403", status=403)], body='{"id": "888", "name": "general"}')
    seen = _ctx(http=http)
    channel = DiscordChannel()
    channel._ctx = seen.ctx

    assert [channel._channel_name("888"), channel._channel_name("888")] == ["", "general"]
    assert len(http.calls) == 2
    assert len(seen.logs) == 1 and "888" in seen.logs[0]
    assert not any(TOKEN in line for line in seen.logs)


# -- the gateway ------------------------------------------------------------


class FakeSocket:
    """One gateway connection: what Discord says is scripted, what the plugin sends is kept."""

    def __init__(self):
        self.sent = []
        self.close_code = None
        self.closed_with = None
        self._incoming: queue.Queue = queue.Queue()

    def say(self, payload: dict) -> None:
        self._incoming.put(json.dumps(payload))

    def end(self, code=None) -> None:
        """Discord closes the connection, with a close code or without."""
        self._incoming.put(("closed", code))

    def send_text(self, text: str) -> None:
        if self.closed_with is not None:
            raise ProviderError("connection to the channel provider failed")
        self.sent.append(json.loads(text))

    def receive_text(self):
        item = self._incoming.get(timeout=5.0)
        if isinstance(item, tuple):
            self.close_code = item[1]
            return None
        return item

    def close(self, code: int = 1000) -> None:
        if self.closed_with is None:
            self.closed_with = code
            self._incoming.put(("closed", None))


class FakeGateway:
    """Hands out the scripted connections in order, and none after the last."""

    def __init__(self, *sockets):
        self.urls = []
        self._sockets = list(sockets)

    def __call__(self, url, *, headers=None, timeout=30.0):
        self.urls.append(url)
        if not self._sockets:
            raise ProviderError("no more gateway connections in this test")
        return self._sockets.pop(0)


def _hello(interval_ms: int = 60000) -> dict:
    return {"op": 10, "d": {"heartbeat_interval": interval_ms}}


def _ready(resume="wss://gateway-us-east1-b.discord.gg") -> dict:
    return {"op": 0, "t": "READY", "s": 1, "d": {
        "user": {"id": BOT_ID}, "session_id": "sess-1", "resume_gateway_url": resume,
    }}


def _until(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the plugin never got there"
        time.sleep(0.005)


@pytest.fixture
def quiet_heartbeat(monkeypatch):
    """A first heartbeat that is a whole interval away, and reconnects that do not wait."""
    monkeypatch.setattr(discord_mod.random, "random", lambda: 1.0)
    monkeypatch.setattr(discord_mod, "_BACKOFF_START", 0.01)


def _started(seen: SimpleNamespace) -> DiscordChannel:
    channel = DiscordChannel()
    channel.start(seen.ctx)
    return channel


def _stop(channel: DiscordChannel, seen: SimpleNamespace) -> None:
    seen.ctx.stopping.set()
    channel.stop()


def test_the_bot_identifies_for_direct_and_server_messages_and_delivers_them(quiet_heartbeat):
    sock = FakeSocket()
    gateway = FakeGateway(sock)
    seen = _ctx(websocket=gateway, http=FakeHttp(body='{"id": "888", "name": "general"}'))
    sock.say(_hello())
    sock.say(_ready())
    sock.say({"op": 0, "t": "MESSAGE_CREATE", "s": 2, "d": _dm()})
    sock.say({"op": 0, "t": "MESSAGE_CREATE", "s": 3, "d": _dm(id="556", author={"id": BOT_ID})})
    sock.say({"op": 0, "t": "MESSAGE_CREATE", "s": 4, "d": _dm(id="557", guild_id="42")})
    sock.say({"op": 0, "t": "MESSAGE_CREATE", "s": 5, "d": _server_message(id="558", channel_id="888")})

    channel = _started(seen)
    try:
        _until(lambda: channel._seq == 5)
    finally:
        _stop(channel, seen)

    assert gateway.urls == [GATEWAY_URL + "/?v=10&encoding=json"]
    assert sock.sent[0]["op"] == 2
    assert sock.sent[0]["d"]["token"] == TOKEN
    assert sock.sent[0]["d"]["intents"] == INTENT_DIRECT_MESSAGES | INTENT_GUILD_MESSAGES
    assert seen.reports == [("connected", "")]
    assert [(message.message_id, message.conversation) for message in seen.delivered] == [
        ("555", "777"), ("558", "888"),
    ]
    assert [message.conversation_label for message in seen.delivered] == ["Ada L", "#general"]
    assert sock.closed_with == 1000
    assert not any(TOKEN in line for line in seen.logs)


def test_a_rejected_token_is_reported_failed_and_not_retried(quiet_heartbeat):
    sock = FakeSocket()
    gateway = FakeGateway(sock, FakeSocket())
    seen = _ctx(websocket=gateway)
    sock.say(_hello())
    sock.end(4004)

    channel = _started(seen)
    channel._thread.join(5.0)

    assert not channel._thread.is_alive()
    assert seen.reports == [("failed", "Discord rejected the bot token")]
    assert len(gateway.urls) == 1
    assert not any(TOKEN in line for line in seen.logs)


def test_a_reconnect_request_resumes_the_session_where_discord_says(quiet_heartbeat):
    first, second = FakeSocket(), FakeSocket()
    gateway = FakeGateway(first, second)
    seen = _ctx(websocket=gateway)
    first.say(_hello())
    first.say(_ready())
    first.say({"op": 7})
    second.say(_hello())
    second.say({"op": 0, "t": "RESUMED", "s": 2, "d": {}})

    channel = _started(seen)
    try:
        _until(lambda: len(seen.reports) == 2)
    finally:
        _stop(channel, seen)

    assert first.closed_with == 4000
    assert gateway.urls[1] == "wss://gateway-us-east1-b.discord.gg/?v=10&encoding=json"
    assert second.sent[0] == {"op": 6, "d": {"token": TOKEN, "session_id": "sess-1", "seq": 1}}
    assert seen.reports == [("connected", ""), ("connected", "")]


def test_a_close_that_ends_the_session_identifies_afresh(quiet_heartbeat):
    first, second = FakeSocket(), FakeSocket()
    gateway = FakeGateway(first, second)
    seen = _ctx(websocket=gateway)
    first.say(_hello())
    first.say(_ready())
    first.end(4009)
    second.say(_hello())

    channel = _started(seen)
    try:
        _until(lambda: second.sent)
    finally:
        _stop(channel, seen)

    assert gateway.urls[1] == GATEWAY_URL + "/?v=10&encoding=json"
    assert second.sent[0]["op"] == 2


def test_a_gateway_that_cannot_be_reached_is_reported_degraded_and_retried(quiet_heartbeat):
    sock = FakeSocket()
    attempts = []

    def unreachable_once(url, *, headers=None, timeout=30.0):
        attempts.append(url)
        if len(attempts) == 1:
            raise ProviderError("cannot reach channel provider gateway.discord.gg: refused")
        return sock

    seen = _ctx(websocket=unreachable_once)
    sock.say(_hello())
    sock.say(_ready())

    channel = _started(seen)
    try:
        _until(lambda: len(seen.reports) == 2)
    finally:
        _stop(channel, seen)

    assert seen.reports == [
        ("degraded", "cannot reach channel provider gateway.discord.gg: refused"),
        ("connected", ""),
    ]


def test_heartbeats_carry_the_last_sequence_number(monkeypatch):
    monkeypatch.setattr(discord_mod.random, "random", lambda: 0.0)
    sock = FakeSocket()
    seen = _ctx(websocket=FakeGateway(sock))
    sock.say(_hello(interval_ms=60000))

    channel = _started(seen)
    try:
        _until(lambda: {"op": 1, "d": None} in sock.sent)
        sock.say({"op": 0, "t": "READY", "s": 7, "d": {"user": {"id": BOT_ID}, "session_id": "s"}})
        sock.say({"op": 1})  # Discord asks for a heartbeat now
        _until(lambda: {"op": 1, "d": 7} in sock.sent)
    finally:
        _stop(channel, seen)


def test_an_unanswered_heartbeat_closes_the_connection_to_resume(monkeypatch):
    monkeypatch.setattr(discord_mod.random, "random", lambda: 0.0)
    sock = FakeSocket()
    seen = _ctx(websocket=FakeGateway(sock))
    sock.say(_hello(interval_ms=20))

    channel = _started(seen)
    try:
        _until(lambda: sock.closed_with is not None)
    finally:
        _stop(channel, seen)

    assert sock.closed_with == 4000


def test_an_invalid_session_that_cannot_resume_is_forgotten():
    stopping = threading.Event()
    stopping.set()  # so the wait Discord asks for is not sat through here
    channel = DiscordChannel()
    channel._ctx = _ctx(stopping=stopping).ctx
    channel._session_id, channel._resume_url, channel._seq = "sess-1", "wss://gateway-x.discord.gg", 9

    assert channel._handle(FakeSocket(), {"op": 9, "d": True}) is False
    assert channel._session_id == "sess-1"

    assert channel._handle(FakeSocket(), {"op": 9, "d": False}) is False
    assert (channel._session_id, channel._resume_url, channel._seq) == ("", "", None)


def test_stop_releases_a_connection_that_is_waiting_for_messages(quiet_heartbeat):
    sock = FakeSocket()
    seen = _ctx(websocket=FakeGateway(sock))
    sock.say(_hello())
    sock.say(_ready())
    channel = _started(seen)
    _until(lambda: seen.reports)
    thread = channel._thread

    _stop(channel, seen)

    assert not thread.is_alive()
    assert sock.closed_with == 1000


@pytest.mark.parametrize("named", [
    "wss://evil.example",
    "ws://gateway-us-east1-b.discord.gg",
    "wss://discord.gg.evil.example",
    "wss://gateway-us-east1-b.discord.gg/elsewhere",
    None,
])
def test_a_resume_url_outside_discords_gateway_domain_is_not_dialled(named):
    assert _resume_url(named) == GATEWAY_URL


def test_a_resume_url_on_discords_gateway_domain_is_kept():
    assert _resume_url("wss://gateway-us-east1-b.discord.gg/") == "wss://gateway-us-east1-b.discord.gg"


# -- configuration ----------------------------------------------------------


def test_discord_is_a_built_in_channel_with_its_own_secret_and_hosts():
    spec = default_channel_spec("discord")

    assert isinstance(default_registry().create("discord"), DiscordChannel)
    assert spec.secret_key == "DISCORD_BOT_TOKEN"
    assert spec.allow_from == ()
    assert spec.provider_hosts == ("discord.com", "gateway.discord.gg", "*.discord.gg")
