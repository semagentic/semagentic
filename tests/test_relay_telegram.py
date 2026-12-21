"""Telegram relay channel behavior, without a network."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.relay.channel_http import HttpResponse  # noqa: E402
from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.relay.plugins.telegram import (  # noqa: E402
    MAX_MESSAGE_CHARS,
    TELEGRAM_HOST,
    TelegramChannel,
    telegram_chunks,
    telegram_message,
)
from semagentic.relay.protocol import decode_frame, encode_frame  # noqa: E402
from semagentic.relay import relay as relay_mod  # noqa: E402
from semagentic.relay.relay import ChannelContext, ChannelPlugin, ChannelStatus, Relay  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.secrets import secret_name_from_env  # noqa: E402


def test_relay_frames_round_trip_as_jsonl():
    frame = {"type": "message", "channel": "telegram"}

    encoded = encode_frame(frame)

    assert encoded.endswith("\n")
    assert decode_frame(encoded) == frame


def test_relay_frame_decoder_rejects_non_objects():
    with pytest.raises(EigenError):
        decode_frame("[]")


def test_channel_spec_uses_env_style_credential_name():
    spec = ChannelSpec.from_dict({
        "channel": "telegram",
        "secret_key": "TELEGRAM_BOT_TOKEN",
        "allow_from": [123],
        "provider_hosts": [TELEGRAM_HOST],
    })

    assert spec.key == "telegram"
    assert spec.secret_key == "TELEGRAM_BOT_TOKEN"
    assert spec.allow_from == ("123",)
    assert secret_name_from_env(spec.secret_key) == "telegram_bot_token"


def test_telegram_update_decodes_to_internal_message():
    message = telegram_message(
        {
            "update_id": 44,
            "message": {
                "message_id": 9,
                "chat": {"id": -1001},
                "from": {"id": 123, "username": "ada"},
                "text": "hello",
            },
        },
        "telegram",
    )

    assert message == InboundMessage(
        channel="telegram",
        conversation="-1001",
        sender="123",
        sender_label="@ada",
        message_id="9",
        reply_to="9",
        text="hello",
    )


def _update(chat: dict) -> dict:
    return {"update_id": 44, "message": {
        "message_id": 9, "chat": chat, "from": {"id": 123, "username": "ada"}, "text": "hello",
    }}


def test_a_private_telegram_chat_is_labelled_with_its_sender():
    message = telegram_message(_update({"id": 123, "type": "private"}))

    assert message.conversation_label == "@ada"


def test_a_telegram_group_is_labelled_with_its_title():
    message = telegram_message(_update({"id": -1001, "type": "supergroup", "title": "Game Night"}))

    assert message.conversation_label == "Game Night"
    assert message.sender_label == "@ada"


def test_telegram_update_ignores_unusable_payloads():
    assert telegram_message({"message": {"text": "missing ids"}}) is None
    assert telegram_message({"edited_message": {}}) is None


def test_telegram_chunks_carry_markdown_as_entities():
    [(text, entities)] = telegram_chunks(
        "**Hurts** threw `3 TD`, see [recap](https://example.com/a_b).\n\n```py\nprint(1)\n```"
    )

    assert text == "Hurts threw 3 TD, see recap.\n\nprint(1)"
    assert entities == [
        {"type": "bold", "offset": 0, "length": 5},
        {"type": "code", "offset": 12, "length": 4},
        {"type": "text_link", "offset": 22, "length": 5, "url": "https://example.com/a_b"},
        {"type": "pre", "offset": 30, "length": 8, "language": "py"},
    ]


def test_telegram_chunks_leave_characters_markdownv2_would_need_escaped():
    [(text, entities)] = telegram_chunks("Score: 24-17 (final). Next: #1 seed!")

    assert text == "Score: 24-17 (final). Next: #1 seed!"
    assert entities == []


def test_telegram_chunks_split_at_the_limit_in_utf16_units():
    # Each emoji is two UTF-16 code units, so this is over the limit in
    # Telegram's count while under it in Python's.
    text = "first paragraph\n\n" + "\U0001F3C8" * (MAX_MESSAGE_CHARS // 2)

    chunks = telegram_chunks(text)

    assert chunks[0][0].strip() == "first paragraph"
    assert all(len(chunk.encode("utf-16-le")) // 2 <= MAX_MESSAGE_CHARS for chunk, _ in chunks)
    assert "".join(chunk for chunk, _ in chunks).count("\U0001F3C8") == MAX_MESSAGE_CHARS // 2


def test_telegram_chunks_send_nothing_for_blank_text():
    assert telegram_chunks("  \n ") == []


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return HttpResponse(200, {}, '{"ok": true, "result": {}}')


def _ctx(http) -> ChannelContext:
    return ChannelContext(
        spec=ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"),
        cursor=None,
        credential="123:secret",
        proxy_url="http://relay:token@127.0.0.1:3128",
        deliver=lambda _message: None,
        checkpoint=lambda _cursor: None,
        http=http,
        websocket=lambda *_args, **_kwargs: None,
        report=lambda _state, _detail: None,
        stopping=threading.Event(),
        log=lambda _line: None,
    )


def test_telegram_send_calls_bot_api_without_logging_token():
    http = FakeHttp()
    channel = TelegramChannel()
    channel._ctx = _ctx(http)

    channel.send(OutboundMessage("telegram", "42", "hello", id="m1", reply_to="9"))

    call = http.calls[0]
    assert call["method"] == "POST"
    assert call["url"].startswith(f"https://{TELEGRAM_HOST}/bot123%3Asecret/sendMessage")
    assert call["body"] == {"chat_id": "42", "text": "hello", "reply_to_message_id": 9}


def test_telegram_send_puts_formatting_in_entities():
    http = FakeHttp()
    channel = TelegramChannel()
    channel._ctx = _ctx(http)

    channel.send(OutboundMessage("telegram", "42", "a **bold** move", id="m1"))

    assert http.calls[0]["body"] == {
        "chat_id": "42",
        "text": "a bold move",
        "entities": [{"type": "bold", "offset": 2, "length": 4}],
    }


class RecordingPlugin(ChannelPlugin):
    id = "recording"

    def __init__(self):
        self.ctx = None
        self.sent = []
        self.stopped = False

    def start(self, ctx: ChannelContext) -> None:
        self.ctx = ctx

    def stop(self) -> None:
        self.stopped = True

    def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)

    def probe(self) -> ChannelStatus:
        return ChannelStatus("connected")


class RecordingRegistry:
    def __init__(self, plugin):
        self.plugin = plugin

    def create(self, _channel):
        return self.plugin


def test_relay_configure_reads_channel_secret_and_proxy(monkeypatch):
    plugin = RecordingPlugin()
    emitted = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda name: {"telegram_bot_token": "token"}.get(name, ""))
    relay = Relay(RecordingRegistry(plugin), emitted.append, lambda _line: None)

    relay.configure(
        [ChannelSpec(channel="recording", secret_key="TELEGRAM_BOT_TOKEN")],
        cursors={"recording": "12"},
        proxies={"recording": "http://relay:proxy@127.0.0.1:3128"},
    )

    assert plugin.ctx is not None
    assert plugin.ctx.credential == "token"
    assert plugin.ctx.cursor == "12"
    assert plugin.ctx.proxy_url == "http://relay:proxy@127.0.0.1:3128"
    assert emitted == [
        {"type": "channel_state", "channel": "recording", "state": "connected"},
        {"type": "ready"},
    ]


@pytest.mark.parametrize("credential", ["ANTHROPIC_API_KEY", "anthropic_api_key", "custom_acme_api_key", "secret_index"])
def test_the_relay_reads_a_channel_token_and_no_other_secret(monkeypatch, credential):
    """What it reads is sent to a chat service, so a model key or a custom secret is refused."""
    read = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda name: read.append(name) or "value")

    with pytest.raises(relay_mod.ReportedError) as raised:
        relay_mod._channel_secret(credential)
    assert raised.value.code == "relay.relay.not_channel_token"

    assert read == []


def test_locked_relay_never_prompts_for_a_keychain_password(monkeypatch):
    emitted = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: True)
    monkeypatch.setattr(relay_mod, "get_secret", lambda _name: pytest.fail("locked keyring was read"))
    relay = Relay(RecordingRegistry(RecordingPlugin()), emitted.append, lambda _line: None)

    relay.configure([ChannelSpec(channel="recording", secret_key="TELEGRAM_BOT_TOKEN")])

    assert emitted[0]["state"] == "failed"
    assert "unlock it in the browser" in emitted[0]["detail"]


def test_relay_reads_the_named_bot_token_for_the_channel(monkeypatch):
    read = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda name: read.append(name) or "the work bot token")
    plugin = RecordingPlugin()
    relay = Relay(RecordingRegistry(plugin), lambda _event: None, lambda _line: None)

    relay.configure([ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN_WORK")])

    assert read == ["custom_telegram_bot_token_work"]
    assert plugin.ctx.credential == "the work bot token"


def test_relay_send_delegates_to_configured_plugin(monkeypatch):
    plugin = RecordingPlugin()
    emitted = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda _name: "token")
    relay = Relay(RecordingRegistry(plugin), emitted.append, lambda _line: None)
    relay.configure([ChannelSpec(channel="recording", secret_key="TELEGRAM_BOT_TOKEN")])

    relay.send(OutboundMessage("recording", "42", "hello", id="out-1"))

    assert plugin.sent == [OutboundMessage("recording", "42", "hello", id="out-1")]
    assert emitted[-1] == {"type": "sent", "id": "out-1", "ok": True}


def test_a_plugin_that_reports_its_own_state_starts_as_connecting(monkeypatch):
    class ReportingPlugin(RecordingPlugin):
        reports_state = True

    plugin = ReportingPlugin()
    emitted = []
    monkeypatch.setattr(relay_mod, "secret_store_needs_passphrase", lambda: False)
    monkeypatch.setattr(relay_mod, "get_secret", lambda _name: "token")
    relay = Relay(RecordingRegistry(plugin), emitted.append, lambda _line: None)

    relay.configure([ChannelSpec(channel="recording", secret_key="TELEGRAM_BOT_TOKEN")])
    plugin.ctx.report("connected", "")
    plugin.ctx.report("failed", "the provider rejected the bot token")

    assert emitted == [
        {"type": "channel_state", "channel": "recording", "state": "connecting"},
        {"type": "ready"},
        {"type": "channel_state", "channel": "recording", "state": "connected"},
        {"type": "channel_state", "channel": "recording", "state": "failed",
         "detail": "the provider rejected the bot token"},
    ]
