"""Telegram relay channel."""

from __future__ import annotations

import base64
import binascii
import json
import threading
from typing import List, Optional, Tuple
from urllib.parse import quote

from telegramify_markdown import convert, split_entities

from ...graph.media import IMAGE_EXTENSIONS
from ...runtime.errors import ProviderError
from ..message import InboundMessage, OutboundImage, OutboundMessage
from ..relay import ChannelContext, ChannelPlugin, ChannelStatus


TELEGRAM_HOST = "api.telegram.org"
# Telegram's limit on one message's text, counted in UTF-16 code units.
MAX_MESSAGE_CHARS = 4096
# Telegram's limit on a photo's caption.
MAX_CAPTION_CHARS = 1024


class TelegramChannel(ChannelPlugin):
    """Telegram Bot API transport for the configured bot."""

    id = "telegram"
    provider_hosts = (TELEGRAM_HOST,)

    def __init__(self):
        self._ctx: Optional[ChannelContext] = None
        self._thread: Optional[threading.Thread] = None

    def start(self, ctx: ChannelContext) -> None:
        self._ctx = ctx
        self._thread = threading.Thread(target=self._poll_loop, name="telegram", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

    def probe(self) -> ChannelStatus:
        self._call("getMe", {}, timeout=10.0)
        return ChannelStatus("connected")

    def send(self, message: OutboundMessage) -> None:
        for text, entities in telegram_chunks(message.text):
            body = {"chat_id": message.conversation, "text": text}
            if entities:
                body["entities"] = entities
            if message.reply_to:
                try:
                    body["reply_to_message_id"] = int(message.reply_to)
                except ValueError:
                    pass
            self._call("sendMessage", body, timeout=30.0)
        for image in message.images:
            self._send_image(message.conversation, image)

    def _send_image(self, chat_id: str, image: OutboundImage) -> None:
        """One image, after the text: a GIF as an animation, which keeps it moving, and anything else as a photo."""
        extension = IMAGE_EXTENSIONS.get(image.content_type)
        if extension is None:
            return
        try:
            data = base64.b64decode(image.data, validate=True)
        except (binascii.Error, ValueError):
            return
        method, field = ("sendAnimation", "animation") if image.content_type == "image/gif" else ("sendPhoto", "photo")
        fields = {"chat_id": chat_id}
        if image.alt:
            fields["caption"] = image.alt[:MAX_CAPTION_CHARS]
        self._call(method, None, timeout=60.0,
                   files=[(field, "image" + extension, image.content_type, data)], fields=fields)

    def _poll_loop(self) -> None:
        ctx = self._require_context()
        offset = _cursor_offset(ctx.cursor)
        backoff = 1.0
        while not ctx.stopping.is_set():
            body = {"timeout": 25, "allowed_updates": ["message"]}
            if offset is not None:
                body["offset"] = offset
            try:
                payload = self._call("getUpdates", body, timeout=35.0)
                backoff = 1.0
            except ProviderError as e:
                ctx.log(f"telegram: {e}")
                ctx.stopping.wait(backoff)
                backoff = min(backoff * 2, 30.0)
                continue

            for update in payload.get("result") or []:
                next_offset = _next_offset(update)
                message = telegram_message(update, ctx.spec.channel)
                if message is not None:
                    ctx.deliver(message)
                if next_offset is not None:
                    offset = next_offset
                    ctx.checkpoint(str(next_offset))

    def _call(self, method: str, body: Optional[dict], *, timeout: float, files=None, fields=None) -> dict:
        ctx = self._require_context()
        url = _api_url(ctx.credential, method)
        if files is not None:
            response = ctx.http(method="POST", url=url, headers={}, timeout=timeout, files=files, fields=fields)
        else:
            response = ctx.http(method="POST", url=url, body=body, headers={}, timeout=timeout)
        try:
            payload = json.loads(response.body or "{}")
        except json.JSONDecodeError as e:
            raise ProviderError("Telegram returned invalid JSON", code="plugins.telegram.telegram_returned_invalid_json") from e
        if not isinstance(payload, dict) or not payload.get("ok", False):
            description = str(payload.get("description") or "Telegram request failed") if isinstance(payload, dict) else "Telegram request failed"
            raise ProviderError(description, code="plugins.telegram.request_refused")
        return payload

    def _require_context(self) -> ChannelContext:
        if self._ctx is None:
            raise ProviderError("Telegram channel is not configured", code="plugins.telegram.telegram_channel_not_configured")
        return self._ctx


def _api_url(token: str, method: str) -> str:
    return f"https://{TELEGRAM_HOST}/bot{quote(token, safe='')}/{method}"


def _cursor_offset(cursor: Optional[str]) -> Optional[int]:
    try:
        return int(cursor) if cursor not in (None, "") else None
    except ValueError:
        return None


def _next_offset(update: dict) -> Optional[int]:
    try:
        return int(update.get("update_id")) + 1
    except (AttributeError, TypeError, ValueError):
        return None


def telegram_message(update: dict, channel: str = "telegram") -> Optional[InboundMessage]:
    """Convert one Telegram update into a bounded Semagentic message."""
    if not isinstance(update, dict):
        return None
    raw_message = update.get("message")
    if not isinstance(raw_message, dict):
        return None
    chat = raw_message.get("chat")
    sender = raw_message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return None
    if "id" not in chat or "id" not in sender or "message_id" not in raw_message:
        return None
    text = raw_message.get("text")
    if text is None:
        text = ""
    sender_label = _sender_label(sender)
    return InboundMessage(
        channel=channel,
        conversation=str(chat.get("id")),
        sender=str(sender.get("id")),
        sender_label=sender_label,
        conversation_label=_conversation_label(chat, sender_label),
        message_id=str(raw_message.get("message_id")),
        reply_to=str(raw_message.get("message_id")),
        text=str(text),
    )


def _conversation_label(chat: dict, sender_label: str) -> str:
    """What a chat is called: its one person if it is private, otherwise the title of the group."""
    if chat.get("type") == "private":
        return sender_label
    return str(chat.get("title") or "").strip()


def _sender_label(sender: dict) -> str:
    username = sender.get("username")
    if username:
        return "@" + str(username)
    return " ".join(str(sender.get(part) or "").strip() for part in ("first_name", "last_name")).strip()


def telegram_chunks(markdown: str) -> List[Tuple[str, List[dict]]]:
    """The model's Markdown as Telegram messages: each one's text and its entities.

    Formatting is sent as entities, offsets into plain text, rather than as
    MarkdownV2. Nothing in the text then needs escaping, so a character the
    model wrote cannot make Telegram refuse the message.

    Split to Telegram's limit, at a line break where there is one. An entity
    that crosses a split is carried into both messages. Text with nothing but
    whitespace yields no message, because Telegram refuses an empty one.
    """
    text, entities = convert(str(markdown or ""))
    return [
        (chunk, [entity.to_dict() for entity in chunk_entities])
        for chunk, chunk_entities in split_entities(text, entities, MAX_MESSAGE_CHARS)
    ]
