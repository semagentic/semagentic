"""Messages crossing the relay/supervisor boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple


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
    ends_chat: bool = False
    # The store account a Chat server visitor was logged in to when the chat
    # started, and its email. Empty on every other channel, and for a visitor
    # who was not logged in. Root keeps them; no task receives them.
    user_account: str = ""
    user_email: str = ""
    starts_call: bool = False
    # The chat server attests to the choice made under this project's current consent text.
    memory_consent: str = ""
    memory_action: str = ""

    def to_wire(self) -> dict:
        return {
            "type": self.memory_action or ("chat_end" if self.ends_chat else "message"),
            **({"memory_consent": self.memory_consent} if self.memory_consent else {}),
            "channel": self.channel,
            "conversation": self.conversation,
            "sender": self.sender,
            "sender_label": self.sender_label,
            "conversation_label": self.conversation_label,
            "message_id": self.message_id,
            "text": self.text,
            "reply_to": self.reply_to,
            "user_account": self.user_account,
            "user_email": self.user_email,
            **({"starts_call": True} if self.starts_call else {}),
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
            ends_chat=data.get("type") in ("chat_end", "memory_off", "memory_forget"),
            memory_action=data["type"] if data.get("type") in ("memory_off", "memory_forget") else "",
            user_account=str(data.get("user_account") or ""),
            user_email=str(data.get("user_email") or ""),
            starts_call=data.get("starts_call") is True,
            memory_consent=str(data.get("memory_consent") or ""),
        )


@dataclass(frozen=True)
class OutboundImage:
    """One image sent with a message: its type, its bytes as base64, and what it shows."""

    content_type: str
    data: str
    alt: str = ""

    def to_wire(self) -> dict:
        return {"content_type": self.content_type, "data": self.data, "alt": self.alt}

    @classmethod
    def from_wire(cls, data: dict) -> "OutboundImage":
        return cls(
            content_type=str(data.get("content_type") or ""),
            data=str(data.get("data") or ""),
            alt=str(data.get("alt") or ""),
        )


@dataclass(frozen=True)
class OutboundMessage:
    channel: str
    conversation: str
    text: str
    id: str = ""
    reply_to: str = ""
    # Sent after the text, each as a photo. Root reads them from the
    # conversation's folder, so the relay holds no folder of its own.
    images: Tuple[OutboundImage, ...] = field(default_factory=tuple)
    # References issued by root for this built-in chat's published maps.
    maps: Tuple[str, ...] = ()
    visitor_speech: bool = False
    # A built-in viewer update. Empty text clears the current activity.
    activity: bool = False

    def to_wire(self) -> dict:
        return {
            "type": "send",
            "id": self.id,
            "channel": self.channel,
            "conversation": self.conversation,
            "text": self.text,
            "reply_to": self.reply_to,
            "images": [image.to_wire() for image in self.images],
            **({"maps": list(self.maps)} if self.maps else {}),
            **({"visitor_speech": True} if self.visitor_speech else {}),
            **({"activity": True, "unlogged": True} if self.activity else {}),
        }

    @classmethod
    def from_wire(cls, data: dict) -> "OutboundMessage":
        images = data.get("images")
        maps = data.get("maps")
        return cls(
            id=str(data.get("id") or ""),
            visitor_speech=data.get("visitor_speech") is True,
            activity=data.get("activity") is True,
            maps=tuple(key for key in maps if isinstance(key, str)) if isinstance(maps, list) else (),
            channel=str(data.get("channel") or ""),
            conversation=str(data.get("conversation") or ""),
            text=str(data.get("text") or ""),
            reply_to=str(data.get("reply_to") or ""),
            images=tuple(
                OutboundImage.from_wire(image) for image in (images if isinstance(images, list) else [])
                if isinstance(image, dict)
            ),
        )
