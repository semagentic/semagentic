"""Root's admission of channel messages to the workflow."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..relay.spec import ADMIT_ANYONE, ChannelSpec, channel_key
from ..runtime.errors import EigenError
from .channel_store import read_channel_config, record_chat, redeem_invite
from .memory import system_settings
from .workspace import read_graph


class Admission(str, Enum):
    ACCEPT = "accept"
    IGNORE = "ignore"
    REFUSE = "refuse"


class SeenMessages:
    """Message ids this supervisor has already made an admission decision for."""

    def __init__(self):
        self._seen: set[tuple[str, str, str, str]] = set()

    def seen(self, message: InboundMessage) -> bool:
        return self._key(message) in self._seen

    def mark(self, message: InboundMessage) -> None:
        self._seen.add(self._key(message))

    @staticmethod
    def _key(message: InboundMessage) -> tuple[str, str, str, str]:
        return (message.channel, message.conversation, message.message_id)


@dataclass(frozen=True)
class AdmissionResult:
    decision: Admission
    reason: str = ""


def admit(
    message: InboundMessage,
    spec: ChannelSpec,
    seen: SeenMessages,
    *,
    workflow_input: str,
    channel_message_max_chars: int,
) -> AdmissionResult:
    """Decide whether a normalized channel message may drive the workflow."""
    if seen.seen(message):
        return AdmissionResult(Admission.IGNORE, "duplicate message")
    seen.mark(message)
    if spec.admission != ADMIT_ANYONE and message.sender not in spec.allow_from:
        return AdmissionResult(Admission.REFUSE, "sender is not allowed")
    if len(message.text) > channel_message_max_chars:
        return AdmissionResult(Admission.REFUSE, "message is too long")
    if workflow_input != spec.key:
        return AdmissionResult(Admission.REFUSE, "no workflow is bound to this channel")
    return AdmissionResult(Admission.ACCEPT)


class ChannelDriver:
    """Admit relay events and hand what is admitted to its conversation.

    Each admitted message goes to ``conversations``, which gives it its rid,
    runs it in its conversation, queues it behind a pass already running there,
    and sends the replies.
    """

    def __init__(self, relay, specs: Mapping[str, ChannelSpec], *, conversations, graph_path: Optional[str] = None):
        self.relay = relay
        self.specs = dict(specs)
        self.graph_path = graph_path
        self.conversations = conversations
        self.seen = SeenMessages()

    def on_event(self, event: dict) -> None:
        if event.get("type") != "message":
            return
        message = InboundMessage.from_wire(event)
        invite_code = _invite_code(message.text)
        if invite_code:
            self._redeem_invite(message, invite_code)
            return
        spec = self.specs.get(channel_key(message.channel))
        if spec is None:
            self._refuse(message, "This channel is not configured.")
            return
        # The stored spec, read for each message, so a change to who is
        # admitted applies to the next message without restarting the channel.
        spec = read_channel_config(message.channel) or spec
        graph = read_graph(self.graph_path)
        result = admit(
            message,
            spec,
            self.seen,
            workflow_input=graph.settings.input,
            channel_message_max_chars=system_settings().resolved_channel_message_max_chars(),
        )
        if result.decision is Admission.IGNORE:
            return
        if result.decision is Admission.REFUSE:
            self._refuse(message, result.reason)
            return
        inputs = graph.open_inputs()
        if len(inputs) != 1:
            self._refuse(message, "This workflow does not have exactly one open input.")
            return
        # Admitted, so the chat is one an event is delivered in. A
        # list that cannot be written costs that, not this message.
        try:
            record_chat(message.channel, message.conversation, message.conversation_label)
        except EigenError:
            pass
        self.conversations.submit(message, inputs[0])

    def _refuse(self, message: InboundMessage, reason: str) -> None:
        if not reason:
            reason = "This message cannot drive the workflow."
        self.relay.send(OutboundMessage(
            channel=message.channel,
            conversation=message.conversation,
            text=reason,
            reply_to=message.reply_to,
        ))

    def _redeem_invite(self, message: InboundMessage, code: str) -> None:
        try:
            result = redeem_invite(message.channel, code, message.sender)
            updated = read_channel_config(message.channel)
            if updated is not None:
                self.specs[updated.key] = updated
        except EigenError:
            result = None
        text = "You're connected." if result is not None and result.ok else "This invite is not valid."
        self.relay.send(OutboundMessage(
            channel=message.channel,
            conversation=message.conversation,
            text=text,
            reply_to=message.reply_to,
        ))


def _invite_code(text: str) -> str:
    parts = str(text or "").strip().split()
    if len(parts) != 2:
        return ""
    command = parts[0].split("@", 1)[0].lower()
    if command not in {"/start", "/invite"}:
        return ""
    return parts[1]
