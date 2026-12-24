"""Root's admission of channel messages to the server."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..relay.spec import ADMIT_ANYONE, CHAT_SERVER, ChannelSpec, channel_key
from ..runtime.errors import EigenError, MemoryIdentityError, MemoryStoreError, error_code
from .channel_store import forget_chat, read_channel_config, record_chat, redeem_invite
from .settings import system_settings
from .workspace import read_graph

_LOG = logging.getLogger(__name__)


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
    server_input: str,
    channel_message_max_chars: int,
) -> AdmissionResult:
    """Decide whether a normalized channel message may reach the server."""
    if seen.seen(message):
        return AdmissionResult(Admission.IGNORE, "duplicate message")
    seen.mark(message)
    if spec.admission != ADMIT_ANYONE and message.sender not in spec.allow_from:
        if spec.builtin:
            return AdmissionResult(
                Admission.REFUSE,
                "This chat requires an invitation. Ask the admin for a code, send `/invite CODE` here "
                "with that code, then resend your message.",
            )
        return AdmissionResult(Admission.REFUSE, "sender is not allowed")
    if len(message.text) > channel_message_max_chars:
        return AdmissionResult(Admission.REFUSE, "message is too long")
    if server_input != spec.key:
        return AdmissionResult(Admission.REFUSE, "no server is bound to this channel")
    return AdmissionResult(Admission.ACCEPT)


class ChannelDriver:
    """Admit channel messages to the server and route them to conversations.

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
        if event.get("type") not in {"message", "chat_end"}:
            return
        message = InboundMessage.from_wire(event)
        if message.ends_chat:
            self._end_chat(message)
            return
        invite_code = _invite_code(message.text)
        if invite_code:
            self._redeem_invite(message, invite_code)
            return
        spec = self.specs.get(channel_key(message.channel))
        if spec is None:
            self._refuse(message, "No server is accepting messages on this channel.")
            return
        # The stored spec, read for each message, so a change to who is
        # admitted applies to the next message without restarting the channel.
        spec = read_channel_config(message.channel) or spec
        graph = read_graph(self.graph_path)
        result = admit(
            message,
            spec,
            self.seen,
            server_input=graph.settings.input,
            channel_message_max_chars=system_settings().resolved_channel_message_max_chars(),
        )
        if result.decision is Admission.IGNORE:
            return
        if result.decision is Admission.REFUSE:
            self._refuse(message, result.reason)
            return
        inputs = graph.open_inputs()
        if len(inputs) != 1:
            self._refuse(message, "The server needs a workflow with exactly one open input.")
            return
        node = inputs[0].partition(":")[0]
        voice = node in graph.voice_tasks()
        if message.starts_call and not (
            message.channel == CHAT_SERVER and spec.builtin and voice
            and message.sender == message.conversation and message.conversation.startswith("~")
        ):
            self._refuse(message, "This chat cannot take voice calls.")
            return
        if self._over_cap(message, spec):
            self._refuse(message, "Too many people are chatting right now. Please try again in a few minutes.")
            return
        if voice and not message.starts_call:
            if not self.conversations.typed_into_call(message):
                self._refuse(message, "Press Call to talk to this task. You can type during a call.")
            return
        # Admitted, so the chat is one an event is delivered in. A
        # list that cannot be written costs that, not this message.
        try:
            record_chat(message.channel, message.conversation, message.conversation_label)
        except EigenError:
            pass
        try:
            if message.starts_call:
                self.conversations.submit(message, inputs[0], call=node)
            else:
                self.conversations.submit(message, inputs[0])
        except MemoryIdentityError:
            # The chat server starts a new chat when the page's sign-in
            # changes, so this is a chat server that did not.
            self._refuse(message, "This chat started with another sign-in. Reload the page to start a new chat.")
        except MemoryStoreError as error:
            _LOG.error("Could not find the user of a chat [%s]: %s", error_code(error), error)
            self._refuse(message, "The server could not accept this message.")
        except EigenError:
            if not message.starts_call:
                raise
            self._refuse(message, "Could not start the call. Please try again.")

    def _end_chat(self, message: InboundMessage) -> None:
        # A visitor can stop their own chat even if they can no longer send to it.
        if (message.channel != CHAT_SERVER or CHAT_SERVER not in self.specs or
                not message.conversation or message.sender != message.conversation or
                not message.message_id):
            _LOG.warning("Ignored an invalid chat end event [supervisor.channel_driver.invalid_chat_end]")
            return
        if self.seen.seen(message):
            return
        self.seen.mark(message)
        try:
            forget_chat(message.channel, message.conversation)
        except EigenError as error:
            _LOG.error("Could not remove chat from event delivery [%s]: %s", error_code(error), error)
        self.conversations.end(message.channel, message.conversation)

    def _over_cap(self, message: InboundMessage, spec: ChannelSpec) -> bool:
        """Whether this message would open one conversation more than the channel allows at once.

        A message to a conversation already open never is, so nobody is cut
        off mid-conversation.
        """
        if self.conversations.chat_open(message.channel, message.conversation):
            return False
        return self.conversations.open_chats(message.channel) >= spec.max_open_chats

    def _refuse(self, message: InboundMessage, reason: str) -> None:
        if not reason:
            reason = "The server could not accept this message."
        if message.starts_call:
            self.relay.send_call(message, ended=True, error=reason, code="supervisor.channel_driver.call_refused")
            return
        self.relay.send(OutboundMessage(
            channel=message.channel,
            conversation=message.conversation,
            text=reason,
            reply_to=message.reply_to,
        ))

    def _redeem_invite(self, message: InboundMessage, code: str) -> None:
        try:
            result = redeem_invite(message.channel, code, message.sender)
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
