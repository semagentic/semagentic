"""Channel admission, and handing what is admitted to its conversation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.relay.spec import ChannelSpec, default_channel_spec  # noqa: E402
from semagentic.supervisor.channel_driver import (  # noqa: E402
    Admission,
    ChannelDriver,
    SeenMessages,
    admit,
)
from semagentic.supervisor.channel_store import (  # noqa: E402
    create_invite,
    read_channel_config,
    set_channel_admission,
    write_channel_config,
)
from support import declare_graph  # noqa: E402


class FakeConversations:
    def __init__(self):
        self.submitted = []

    def chat_open(self, channel: str, conversation: str) -> bool:
        return any(msg.channel == channel and msg.conversation == conversation for msg, _ in self.submitted)

    def open_chats(self, channel: str) -> int:
        return len({msg.conversation for msg, _ in self.submitted if msg.channel == channel})

    def submit(self, message: InboundMessage, endpoint: str) -> None:
        self.submitted.append((message, endpoint))


class FakeRelay:
    def __init__(self):
        self.sent: list[OutboundMessage] = []

    def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)


def _message(text: str = "hello", sender: str = "123", message_id: str = "9") -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        conversation="42",
        sender=sender,
        sender_label="@ada",
        message_id=message_id,
        reply_to=message_id,
        text=text,
    )


def test_admission_accepts_only_bound_allowed_messages():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))
    seen = SeenMessages()

    result = admit(_message(), spec, seen, server_input="telegram", channel_message_max_chars=8000)

    assert result.decision is Admission.ACCEPT
    assert admit(_message(), spec, seen, server_input="telegram", channel_message_max_chars=8000).decision is Admission.IGNORE
    assert admit(_message(sender="999", message_id="10"), spec, seen, server_input="telegram", channel_message_max_chars=8000).decision is Admission.REFUSE
    assert admit(_message(message_id="11"), spec, seen, server_input="slack/work", channel_message_max_chars=8000).decision is Admission.REFUSE


def test_empty_allowlist_does_not_admit_uninvited_sender():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN")
    result = admit(_message(), spec, SeenMessages(), server_input="telegram", channel_message_max_chars=8000)
    assert result.decision is Admission.REFUSE


def test_a_channel_open_to_anyone_admits_a_sender_nobody_invited():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", admission="anyone")
    seen = SeenMessages()

    def decide(message, server_input="telegram"):
        return admit(message, spec, seen, server_input=server_input, channel_message_max_chars=8).decision

    assert decide(_message(sender="999")) is Admission.ACCEPT
    # Everything else about admission still applies.
    assert decide(_message(sender="999")) is Admission.IGNORE
    assert decide(_message(text="far too long", message_id="10")) is Admission.REFUSE
    assert decide(_message(message_id="11"), server_input="local") is Admission.REFUSE


def test_discord_admits_anyone_and_telegram_only_the_invited_until_the_operator_chooses():
    assert default_channel_spec("discord").admission == "anyone"
    assert default_channel_spec("telegram").admission == "invited"
    # A config stored before the setting existed takes its channel's default.
    assert ChannelSpec.from_dict({"channel": "discord", "secret_key": "DISCORD_BOT_TOKEN"}).admission == "anyone"
    assert ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN"}).admission == "invited"


def test_admission_uses_the_global_message_size_limit():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))

    result = admit(
        _message(text="12345"),
        spec,
        SeenMessages(),
        server_input="telegram",
        channel_message_max_chars=4,
    )

    assert result.decision is Admission.REFUSE
    assert result.reason == "message is too long"


def _driver(conversations, relay, allow_from=("123",)):
    return ChannelDriver(
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=allow_from)},
        conversations=conversations,
    )


def test_an_admitted_message_goes_to_its_conversation():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    conversations = FakeConversations()
    relay = FakeRelay()

    _driver(conversations, relay).on_event(_message().to_wire())

    assert relay.sent == []
    assert conversations.submitted == [(_message(), "operator:input")]


def test_channel_message_not_bound_to_server_is_refused():
    declare_graph({"operator": {"can_interact": True}}, input="local")
    conversations = FakeConversations()
    relay = FakeRelay()

    _driver(conversations, relay).on_event(_message().to_wire())

    assert conversations.submitted == []
    assert relay.sent[0].conversation == "42"
    assert relay.sent[0].text == "no server is bound to this channel"


def test_invite_command_enrolls_sender_without_starting_a_conversation():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, _ = create_invite("telegram")
    conversations = FakeConversations()
    relay = FakeRelay()
    driver = _driver(conversations, relay, allow_from=())

    driver.on_event(_message(f"/start {code}").to_wire())

    assert conversations.submitted == []
    assert relay.sent == [OutboundMessage("telegram", "42", "You're connected.", reply_to="9")]
    assert read_channel_config("telegram").allow_from == ("123",)


def test_invalid_invite_is_refused_without_starting_a_conversation():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    conversations = FakeConversations()
    relay = FakeRelay()
    driver = _driver(conversations, relay, allow_from=())

    driver.on_event(_message("/invite NOPE").to_wire())

    assert conversations.submitted == []
    assert relay.sent == [OutboundMessage("telegram", "42", "This invite is not valid.", reply_to="9")]


def test_signed_in_visitor_can_redeem_an_invite_in_the_refused_chat():
    declare_graph({"navigator": {"can_interact": True}}, input="chat_server")
    spec = set_channel_admission("chat_server", "invited")
    conversations, relay = FakeConversations(), FakeRelay()
    driver = ChannelDriver(relay, {"chat_server": spec}, conversations=conversations)

    def send(mid, text, chat="~c_0000000000000001"):
        msg = InboundMessage("chat_server", chat, chat, mid, text, reply_to=mid, user_account="\0builtin:ana")
        driver.on_event(msg.to_wire())
        return msg

    send("1", "hey")
    assert "invitation" in relay.sent[-1].text and "/invite CODE" in relay.sent[-1].text
    code, _ = create_invite("chat_server")
    send("2", "/invite " + code)
    assert relay.sent[-1].text == "You're connected."
    assert conversations.submitted == []
    accepted = send("3", "hey")
    send("4", "hey", chat="~c_0000000000000002")
    assert conversations.submitted == [(accepted, "navigator:input")]
    assert "/invite CODE" in relay.sent[-1].text


def test_a_change_to_who_is_admitted_applies_to_the_next_message():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    conversations = FakeConversations()
    relay = FakeRelay()
    driver = _driver(conversations, relay, allow_from=())

    driver.on_event(_message(message_id="1").to_wire())
    assert conversations.submitted == []
    assert relay.sent[-1].text == "sender is not allowed"

    set_channel_admission("telegram", "anyone")
    driver.on_event(_message(message_id="2").to_wire())
    assert [message.message_id for message, _endpoint in conversations.submitted] == ["2"]

    set_channel_admission("telegram", "invited")
    driver.on_event(_message(message_id="3").to_wire())
    assert len(conversations.submitted) == 1


def test_an_invite_cannot_restore_a_stopped_servers_channel_binding():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, _ = create_invite("telegram")
    conversations = FakeConversations()
    relay = FakeRelay()
    driver = _driver(conversations, relay)
    driver.specs = {}

    driver.on_event(_message(f"/start {code}", message_id="8").to_wire())
    driver.on_event(_message().to_wire())

    assert driver.specs == {}
    assert conversations.submitted == []
    assert relay.sent[-1].text == "No server is accepting messages on this channel."
