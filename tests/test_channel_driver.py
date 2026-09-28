"""Supervisor channel admission and dispatch."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.supervisor.channel_driver import (  # noqa: E402
    Admission,
    ChannelDriver,
    SeenMessages,
    admit,
)
from semagentic.supervisor.channel_store import create_invite, read_channel_config, write_channel_config  # noqa: E402
from support import declare_graph  # noqa: E402


class FakeDispatcher:
    def __init__(self):
        self.submitted = []

    def submit(self, request: dict) -> None:
        self.submitted.append(request)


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

    result = admit(_message(), spec, seen, workflow_input="telegram", channel_message_max_chars=8000)

    assert result.decision is Admission.ACCEPT
    assert admit(_message(), spec, seen, workflow_input="telegram", channel_message_max_chars=8000).decision is Admission.IGNORE
    assert admit(_message(sender="999", message_id="10"), spec, seen, workflow_input="telegram", channel_message_max_chars=8000).decision is Admission.REFUSE
    assert admit(_message(message_id="11"), spec, seen, workflow_input="slack/work", channel_message_max_chars=8000).decision is Admission.REFUSE


def test_empty_allowlist_does_not_admit_uninvited_sender():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN")
    result = admit(_message(), spec, SeenMessages(), workflow_input="telegram", channel_message_max_chars=8000)
    assert result.decision is Admission.REFUSE


def test_admission_uses_the_global_message_size_limit():
    spec = ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))

    result = admit(
        _message(text="12345"),
        spec,
        SeenMessages(),
        workflow_input="telegram",
        channel_message_max_chars=4,
    )

    assert result.decision is Admission.REFUSE
    assert result.reason == "message is too long"


def test_channel_message_submits_a_workflow_request_with_origin():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    dispatcher = FakeDispatcher()
    relay = FakeRelay()
    driver = ChannelDriver(
        dispatcher,
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))},
    )

    driver.on_event(_message().to_wire())

    assert relay.sent == []
    assert dispatcher.submitted == [
        {
            "rid": -1,
            "method": "run_graph",
            "params": {
                "inputs": {"operator:input": ["hello"]},
                "origin": {
                    "channel": "telegram",
                    "sender": "123",
                    "sender_label": "@ada",
                    "conversation": "42",
                },
            },
        }
    ]


def test_channel_message_for_unbound_workflow_is_refused():
    declare_graph({"operator": {"can_interact": True}}, input="Prompt")
    dispatcher = FakeDispatcher()
    relay = FakeRelay()
    driver = ChannelDriver(
        dispatcher,
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))},
    )

    driver.on_event(_message().to_wire())

    assert dispatcher.submitted == []
    assert relay.sent[0].conversation == "42"
    assert "no workflow" in relay.sent[0].text


def test_channel_output_sends_reply_and_pass_complete_drains_queue():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    dispatcher = FakeDispatcher()
    relay = FakeRelay()
    driver = ChannelDriver(
        dispatcher,
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN", allow_from=("123",))},
    )

    driver.on_event(_message("first", message_id="1").to_wire())
    driver.on_event(_message("second", message_id="2").to_wire())
    assert [request["rid"] for request in dispatcher.submitted] == [-1]

    driver.on_output({
        "rid": -1,
        "type": "event",
        "event": {"type": "output", "output": {"text": "answer"}},
    })
    driver.on_output({"rid": -1, "type": "event", "event": {"type": "pass_complete"}})

    assert relay.sent == [OutboundMessage("telegram", "42", "answer", reply_to="1")]
    assert [request["rid"] for request in dispatcher.submitted] == [-1, -2]
    assert dispatcher.submitted[1]["params"]["inputs"] == {"operator:input": ["second"]}


def test_invite_command_enrolls_sender_without_running_workflow():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, _ = create_invite("telegram")
    dispatcher = FakeDispatcher()
    relay = FakeRelay()
    driver = ChannelDriver(
        dispatcher,
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN")},
    )

    driver.on_event(_message(f"/start {code}").to_wire())

    assert dispatcher.submitted == []
    assert relay.sent == [OutboundMessage("telegram", "42", "You're connected.", reply_to="9")]
    assert read_channel_config("telegram").allow_from == ("123",)


def test_invalid_invite_is_refused_without_running_workflow():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    dispatcher = FakeDispatcher()
    relay = FakeRelay()
    driver = ChannelDriver(
        dispatcher,
        relay,
        {"telegram": ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN")},
    )

    driver.on_event(_message("/invite NOPE").to_wire())

    assert dispatcher.submitted == []
    assert relay.sent == [OutboundMessage("telegram", "42", "This invite is not valid.", reply_to="9")]
