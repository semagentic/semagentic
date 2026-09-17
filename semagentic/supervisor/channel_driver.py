"""Supervisor policy for channel-driven workflow passes."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from enum import Enum
from typing import Deque, Mapping, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..relay.spec import ChannelSpec, channel_key
from ..runtime.errors import EigenError
from .channel_store import read_channel_config, redeem_invite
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
    if not spec.enabled:
        return AdmissionResult(Admission.IGNORE, "channel disabled")
    if spec.allow_from and message.sender not in spec.allow_from:
        return AdmissionResult(Admission.REFUSE, "sender is not allowed")
    if len(message.text) > channel_message_max_chars:
        return AdmissionResult(Admission.REFUSE, "message is too long")
    if workflow_input != spec.key:
        return AdmissionResult(Admission.REFUSE, "no workflow is bound to this channel")
    return AdmissionResult(Admission.ACCEPT)


class ChannelDriver:
    """Turn relay events into ordinary dispatcher requests and replies."""

    def __init__(self, dispatcher, relay, specs: Mapping[str, ChannelSpec], *, graph_path: Optional[str] = None, conversations=None):
        self.dispatcher = dispatcher
        self.relay = relay
        self.specs = dict(specs)
        self.graph_path = graph_path
        self.conversations = conversations
        self.seen = SeenMessages()
        self._next_rid = -1
        self._pending: dict[int, InboundMessage] = {}
        self._busy: set[str] = set()
        self._queues: dict[str, Deque[InboundMessage]] = defaultdict(deque)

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
        if message.conversation in self._busy:
            self._queues[message.conversation].append(message)
            return
        if self.conversations is not None:
            self.conversations.submit(message, inputs[0])
            return
        self._submit(message, inputs[0])

    def on_output(self, payload: dict) -> None:
        if payload.get("type") != "event":
            return
        rid = payload.get("rid")
        message = self._pending.get(rid)
        if message is None:
            return
        event = payload.get("event") or {}
        if event.get("type") == "output":
            output = event.get("output") or {}
            text = str(output.get("text") or "")
            if text:
                self.relay.send(OutboundMessage(
                    channel=message.channel,
                    conversation=message.conversation,
                    text=text,
                    reply_to=message.reply_to,
                ))
        if event.get("type") == "pass_complete":
            self._complete(rid, message)

    def _submit(self, message: InboundMessage, endpoint: str) -> None:
        rid = self._next_rid
        self._next_rid -= 1
        self._pending[rid] = message
        self._busy.add(message.conversation)
        self.dispatcher.submit({
            "rid": rid,
            "method": "run_graph",
            "params": {
                "inputs": {endpoint: [message.text]},
                "origin": {
                    "channel": message.channel,
                    "sender": message.sender,
                    "sender_label": message.sender_label,
                    "conversation": message.conversation,
                },
            },
        })

    def _complete(self, rid: int, message: InboundMessage) -> None:
        self._pending.pop(rid, None)
        self._busy.discard(message.conversation)
        queued = self._queues[message.conversation]
        if not queued:
            return
        graph = read_graph(self.graph_path)
        inputs = graph.open_inputs()
        if len(inputs) != 1:
            while queued:
                self._refuse(queued.popleft(), "This workflow does not have exactly one open input.")
            return
        self._submit(queued.popleft(), inputs[0])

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
