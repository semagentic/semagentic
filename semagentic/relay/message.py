"""Messages crossing the relay/supervisor boundary."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class InboundMessage:
    channel: str
    conversation: str
    sender: str
    message_id: str
    text: str = ""
    sender_label: str = ""
    reply_to: str = ""
    # What the plugin calls the conversation this message is in: the person in
    # a one-to-one chat, the channel or group where several people write. Empty
    # when the plugin could not find out.
    conversation_label: str = ""

    def to_wire(self) -> dict:
        return {
            "type": "message",
            "channel": self.channel,
            "conversation": self.conversation,
            "sender": self.sender,
            "sender_label": self.sender_label,
            "conversation_label": self.conversation_label,
            "message_id": self.message_id,
            "text": self.text,
            "reply_to": self.reply_to,
        }

    @classmethod
    def from_wire(cls, data: dict) -> "InboundMessage":
        return cls(
            channel=str(data.get("channel") or ""),
            conversation=str(data.get("conversation") or ""),
            sender=str(data.get("sender") or ""),
            sender_label=str(data.get("sender_label") or ""),
            conversation_label=str(data.get("conversation_label") or ""),
            message_id=str(data.get("message_id") or ""),
            text=str(data.get("text") or ""),
            reply_to=str(data.get("reply_to") or ""),
        )


@dataclass(frozen=True)
class OutboundMessage:
    channel: str
    conversation: str
    text: str
    id: str = ""
    reply_to: str = ""

    def to_wire(self) -> dict:
        return {
            "type": "send",
            "id": self.id,
            "channel": self.channel,
            "conversation": self.conversation,
            "text": self.text,
            "reply_to": self.reply_to,
        }

    @classmethod
    def from_wire(cls, data: dict) -> "OutboundMessage":
        return cls(
            id=str(data.get("id") or ""),
            channel=str(data.get("channel") or ""),
            conversation=str(data.get("conversation") or ""),
            text=str(data.get("text") or ""),
            reply_to=str(data.get("reply_to") or ""),
        )
