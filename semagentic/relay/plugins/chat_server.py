"""Chat server relay channel for managed hosting and external websites.

The relay asks the chat server for visitors' new messages and posts the
workflow's replies over a private socket or HTTPS. Nothing stays
connected, so the chat server can run on any web host. The protocol is in
``docs/design/chat-server.md``, under "The protocol".

Every visitor's message carries the chat id the chat server gave that visitor's
chat, and a message id from one counter the chat server shares across all chats.
The relay asks for every chat's messages after the last message id it handed
on, its cursor, and replies to a chat by its chat id. A reply's images follow
its text, each posted as a reply of its own, so one request carries at most
one image.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, replace
from typing import List, Optional
from urllib.parse import urlencode

from ... import CHAT_PROTOCOL_VERSION as PROTOCOL_VERSION, protocol_major
from ...graph.media import IMAGE_EXTENSIONS
from ...runtime.errors import ProviderError, ProviderRefused, ProviderStatusError
from ..message import InboundMessage, OutboundImage, OutboundMessage
from ..relay import ChannelContext, ChannelPlugin, ChannelStatus


# Sent on every request, naming the relay's protocol version. A browser sends
# no custom header from another site's page unless the chat server allows it,
# which is what keeps another site from posting as a visitor.
VERSION_HEADER = "Semagentic-Chat-Server"

# How long one request for messages offers to wait for one to arrive, and how
# long the relay waits for the answer at all.
POLL_WAIT_SECONDS = 25
POLL_TIMEOUT_SECONDS = 35.0
# The soonest the relay asks again after an answer with no messages, counted
# from when it last asked. A chat server that answers at once is asked this often.
MIN_POLL_INTERVAL_SECONDS = 2.0
BACKOFF_START_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 30.0
# The longest a poll waits out the chat server's ``Retry-After``.
MAX_POLL_RETRY_AFTER_SECONDS = 60.0
# The longest a send waits out a rate limit. The wait holds the relay's
# command loop, so a longer one fails the send instead.
MAX_SEND_RETRY_AFTER_SECONDS = 10.0
SEND_TIMEOUT_SECONDS = 30.0
# An image is up to 10 MiB, sent as base64, so it is given longer.
IMAGE_SEND_TIMEOUT_SECONDS = 60.0

# Bounds on what the chat server sends. It is code nobody has reviewed.
MAX_ANSWER_BYTES = 1024 * 1024
MAX_MESSAGES_PER_ANSWER = 100
MAX_NAME_CHARS = 120
# The longest store account id and email address a message may carry, as the
# chat server limits them.
MAX_ACCOUNT_CHARS = 256
MAX_EMAIL_CHARS = 254
# The longest reply sent in one request. The chat server accepts at least this.
MAX_REPLY_CHARS = 16_000
# The longest description sent with an image. The chat server accepts at least this.
MAX_ALT_CHARS = 1000

_MESSAGE_ID = re.compile(r"[0-9]{1,20}")
_CHAT_ID = re.compile(r"[A-Za-z0-9_:-]{1,128}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class MessagesAnswer:
    """What one request for new messages came back with."""

    # The highest message id the chat server has given out, to any row.
    latest: str
    # Each message as the chat server sent it, at most ``MAX_MESSAGES_PER_ANSWER``.
    messages: tuple
    # Whether the chat server sent as many as one answer may hold, so more may be waiting.
    full: bool


class ChatServerChannel(ChannelPlugin):
    """The chat server channel: a chat server the relay asks for messages and posts replies to."""

    id = "chat_server"
    reports_state = True

    def __init__(self):
        self._ctx: Optional[ChannelContext] = None
        self._thread: Optional[threading.Thread] = None

    def start(self, ctx: ChannelContext) -> None:
        if not ctx.spec.builtin and not ctx.spec.service_url:
            raise ProviderError("set the chat server address before starting the chat server channel",
                                code="plugins.chat_server.no_service_url")
        self._ctx = ctx
        self._thread = threading.Thread(target=self._poll_loop, name="chat_server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

    def probe(self) -> ChannelStatus:
        self._get_messages(None)
        return ChannelStatus("connected")

    def send(self, message: OutboundMessage) -> None:
        ctx = self._require_context()
        # Checked because it is sent back to the chat server as the chat to file under.
        if ctx.spec.builtin:
            if not message.conversation.startswith("~"):
                raise ProviderError("this chat belongs to another host", code="plugins.chat_server.other_host")
            message = replace(message, conversation=message.conversation[1:])
        if not _CHAT_ID.fullmatch(message.conversation):
            raise ProviderError("a conversation on the chat server channel is named by a chat id", code="plugins.chat_server.conversation_not_chat_id")
        origin = {"in_reply_to": message.reply_to} if _MESSAGE_ID.fullmatch(message.reply_to) else {}
        if message.activity:
            if ctx.spec.builtin and origin:
                self._request("POST", "/relay/activity", timeout=1.0,
                              body={"chat": message.conversation, "text": message.text, **origin})
            return
        if ctx.spec.builtin and message.visitor_speech:
            origin["visitor_speech"] = True
        for text in chat_server_chunks(message.text):
            self._post_reply(message.conversation, {"text": text, **origin}, SEND_TIMEOUT_SECONDS)
        if ctx.spec.builtin and ctx.spec.rendering == "html":
            for key in message.maps:
                if re.fullmatch(r"m_[0-9a-f]{32}", key):
                    self._post_reply(message.conversation, {
                        "content": {"type": "mapbox", "id": key}, **origin,
                    }, SEND_TIMEOUT_SECONDS)
        for image in message.images:
            # Root sends only these types; checked because the chat server is told
            # the type and serves the image under it.
            if image.content_type not in IMAGE_EXTENSIONS:
                ctx.log(f"chat_server: left out an image of type {image.content_type!r}, which the chat server channel does not send")
                continue
            self._post_reply(message.conversation, {"image": chat_server_image(image), **origin}, IMAGE_SEND_TIMEOUT_SECONDS)

    # -- asking for messages ------------------------------------------------

    def _poll_loop(self) -> None:
        ctx = self._require_context()
        cursor = _cursor(ctx.cursor)
        backoff = BACKOFF_START_SECONDS
        connected = False
        while not ctx.stopping.is_set():
            started = time.monotonic()
            # Check the built-in queue immediately on startup and recovery.
            # The first long poll could otherwise delay readiness by 25 seconds.
            checking = ctx.spec.builtin and not connected
            try:
                configure = not connected and getattr(ctx, "memory_revision", None) is not None
                if configure and cursor is None:
                    # Establish the first cursor before the notice can invite a new visitor to chat.
                    cursor = self._get_messages(None).latest
                    if ctx.stopping.is_set():
                        return
                    ctx.checkpoint(cursor)
                if configure:
                    self._configure_memory(ctx)
                answer = self._get_messages(cursor, wait=0 if checking or configure else POLL_WAIT_SECONDS)
            except ProviderError as e:
                # Stopping the built-in server can interrupt a pending long poll.
                if ctx.stopping.is_set():
                    return
                ctx.log(f"chat_server: {e}")
                if isinstance(e, ProviderRefused):
                    ctx.report("failed", str(e))
                    return
                connected = False
                ctx.report("degraded", _degraded_detail(e))
                wait = backoff
                if isinstance(e, ProviderStatusError) and e.status == 429 and e.retry_after is not None:
                    wait = min(max(e.retry_after, backoff), MAX_POLL_RETRY_AFTER_SECONDS)
                backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)
                ctx.stopping.wait(wait)
                continue
            backoff = BACKOFF_START_SECONDS
            # An answer that arrives after the channel was stopped is left for
            # the next start, which asks again from the stored cursor.
            if ctx.stopping.is_set():
                return
            if not connected:
                ctx.report("connected", "")
                connected = True
            if cursor is None:
                # The first time, the relay starts from now: the store's old
                # chats are not handed to a new install.
                cursor = answer.latest
                ctx.checkpoint(cursor)
            else:
                cursor = self._hand_on(answer.messages, cursor)
                if answer.full or checking:
                    continue
            remaining = MIN_POLL_INTERVAL_SECONDS - (time.monotonic() - started)
            if remaining > 0:
                ctx.stopping.wait(remaining)

    def _hand_on(self, messages: tuple, cursor: str) -> str:
        """Deliver each message after ``cursor``, recording each as read. Returns the new cursor."""
        ctx = self._require_context()
        for raw in messages:
            message_id = raw.get("id") if isinstance(raw, dict) else None
            if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
                ctx.log("chat_server: dropped a message with no valid message id")
                continue
            if int(message_id) <= int(cursor):
                continue
            message = chat_server_message(raw, ctx.spec.channel)
            if message is None:
                ctx.log(f"chat_server: dropped item {message_id}, whose chat id or content is not valid")
            else:
                if ctx.spec.builtin:
                    # Neither '~' in a chat id nor NUL in an account can come
                    # from a shop. Keep conversations, grants and memories apart.
                    chat = "~" + message.conversation
                    account = "\0builtin:" + message.user_account if message.user_account else ""
                    message = replace(message, sender=chat, conversation=chat, user_account=account,
                                      starts_call=raw.get("type") == "call")
                ctx.deliver(message)
            cursor = message_id
            ctx.checkpoint(cursor)
        return cursor

    def _configure_memory(self, ctx: ChannelContext) -> None:
        """Publish the public notice to an external site before accepting its messages."""
        revision = ctx.memory_revision
        try:
            self._request("POST", "/relay/memory", timeout=SEND_TIMEOUT_SECONDS, body={
                "revision": revision, "message": ctx.spec.memory.consent_message if revision else "",
            })
        except ProviderStatusError as e:
            if e.status == 404:
                if not revision:
                    return
                raise ProviderRefused("Update the website chat server to support memory consent.",
                                      code="plugins.chat_server.consent_unsupported") from e
            if e.status in (401, 403):
                raise ProviderRefused("the chat server refused the token",
                                      code="plugins.chat_server.token_refused") from e
            raise

    def _get_messages(self, cursor: Optional[str], *, wait: int = POLL_WAIT_SECONDS) -> MessagesAnswer:
        """One request for messages after ``cursor``, or, with none, for the latest id alone."""
        query = {"after": cursor, "wait": wait} if cursor is not None else {}
        try:
            payload = self._request("GET", "/relay/messages", query=query, timeout=POLL_TIMEOUT_SECONDS)
        except ProviderStatusError as e:
            if e.status in (401, 403):
                raise ProviderRefused("the chat server refused the token",
                                     code="plugins.chat_server.token_refused") from e
            if e.status == 404:
                raise ProviderRefused("the chat server address is wrong: nothing answers at /relay/messages",
                                     code="plugins.chat_server.messages_not_found") from e
            if e.status == 400:
                raise ProviderRefused(
                    "the chat server refused the request. "
                    f"Check that it has the same major version as Semagentic {PROTOCOL_VERSION}.",
                    code="plugins.chat_server.request_refused") from e
            raise
        latest = payload.get("latest")
        if not isinstance(latest, str) or not _MESSAGE_ID.fullmatch(latest):
            raise ProviderRefused("the chat server did not say its latest message id",
                                 code="plugins.chat_server.no_latest")
        if cursor is not None and int(latest) < int(cursor):
            raise ProviderRefused(
                f"the chat server's message ids went back: its latest is {latest}, and the relay has read up to {cursor}",
                code="plugins.chat_server.ids_went_back")
        messages = payload.get("messages", [])
        if not isinstance(messages, list):
            raise ProviderRefused("the chat server's messages are not a list", code="plugins.chat_server.messages_not_list")
        return MessagesAnswer(
            latest=latest,
            messages=tuple(messages[:MAX_MESSAGES_PER_ANSWER]),
            full=len(messages) >= MAX_MESSAGES_PER_ANSWER,
        )

    # -- posting replies ----------------------------------------------------

    def _post_reply(self, chat: str, content: dict, timeout: float) -> None:
        """Post one reply: its ``text``, or one ``image``.

        The same ``reply_id`` on a retry lets the chat server see it is one reply.
        """
        ctx = self._require_context()
        body = {"reply_id": "r_" + secrets.token_hex(8), "chat": chat, **content}
        retried = False
        while True:
            try:
                self._request("POST", "/relay/replies", body=body, timeout=timeout)
                return
            except ProviderStatusError as e:
                if e.status == 404:
                    raise ProviderError("the chat server has no such chat", code="plugins.chat_server.unknown_chat") from e
                if e.status == 409:
                    raise ProviderError("the chat has ended", code="plugins.chat_server.chat_ended") from e
                wait = e.retry_after
                if e.status != 429 or retried or wait is None or wait > MAX_SEND_RETRY_AFTER_SECONDS:
                    raise
                if ctx.stopping.wait(wait):
                    raise
            except ProviderRefused:
                raise
            except ProviderError:
                # No answer that says what became of the reply: the chat server may
                # have saved it. Sending it again under the same id is safe.
                if retried:
                    raise
            retried = True

    def _request(self, method: str, path: str, *, query: Optional[dict] = None,
                 body: Optional[dict] = None, timeout: float) -> dict:
        ctx = self._require_context()
        url = ("" if ctx.spec.builtin else ctx.spec.service_url) + path + ("?" + urlencode(query) if query else "")
        headers = {
            VERSION_HEADER: PROTOCOL_VERSION,
            "Authorization": "Bearer " + ctx.credential,
            "Accept": "application/json",
        }
        response = ctx.http(method=method, url=url, headers=headers, body=body, timeout=timeout,
                            max_bytes=MAX_ANSWER_BYTES)
        try:
            payload = json.loads(response.body or "")
        except json.JSONDecodeError as e:
            raise ProviderError("the chat server's answer is not JSON", code="plugins.chat_server.answer_not_json") from e
        if not isinstance(payload, dict):
            raise ProviderError("the chat server's answer is not a JSON object", code="plugins.chat_server.answer_not_object")
        version = payload.get("version")
        major = protocol_major(version)
        if major is None:
            raise ProviderRefused("the chat server did not say which protocol version it speaks",
                                  code="plugins.chat_server.no_version")
        if major != protocol_major(PROTOCOL_VERSION):
            raise ProviderRefused(
                f"chat server {version} is incompatible with Semagentic {PROTOCOL_VERSION}. "
                "Use the same major version for both.",
                code="plugins.chat_server.incompatible_version")
        return payload

    def _require_context(self) -> ChannelContext:
        if self._ctx is None:
            raise ProviderError("the chat server channel is not configured", code="plugins.chat_server.not_configured")
        return self._ctx


def chat_server_message(raw: dict, channel: str = "chat_server") -> Optional[InboundMessage]:
    """One visitor's message or end request from the chat server, or ``None`` if it is invalid.

    The chat id is both the conversation and the sender, so root keeps one
    conversation per visitor's chat, and admits by it. A message carries the
    store account its chat started with, and the account's email; a message
    whose account or email is not text within its limit, or has control
    characters, is invalid. A chat server that sends neither has no logged-in
    visitors.
    """
    if not isinstance(raw, dict):
        return None
    message_id, chat, text = raw.get("id"), raw.get("chat"), raw.get("text")
    if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
        return None
    if not isinstance(chat, str) or not _CHAT_ID.fullmatch(chat):
        return None
    action = raw.get("type") if raw.get("type") in ("memory_off", "memory_forget") else ""
    consent = raw.get("revision" if action else "memory_consent", "")
    if not isinstance(consent, str) or (consent and not re.fullmatch("[a-f0-9]{32}", consent)):
        return None
    ends_chat = raw.get("type") == "end" or bool(action)
    if ends_chat:
        text = ""
    elif not isinstance(text, str):
        return None
    account, email = raw.get("account", ""), raw.get("email", "")
    if not _identity_text(account, MAX_ACCOUNT_CHARS) or not _identity_text(email, MAX_EMAIL_CHARS):
        return None
    if ((email or consent) and not account) or (action and not consent):
        return None
    name = raw.get("name")
    label = _CONTROL.sub("", name).strip()[:MAX_NAME_CHARS].strip() if isinstance(name, str) else ""
    label = label or "Visitor " + chat[-4:]
    return InboundMessage(
        channel=channel,
        conversation=chat,
        sender=chat,
        sender_label=label,
        conversation_label=label,
        message_id=message_id,
        reply_to=message_id,
        text=text,
        ends_chat=ends_chat,
        user_account=account,
        user_email=email,
        memory_consent=consent,
        memory_action=action,
    )


def _identity_text(value: object, limit: int) -> bool:
    """Whether ``value`` is text of at most ``limit`` characters with no control characters."""
    return isinstance(value, str) and len(value) <= limit and not _CONTROL.search(value)


def chat_server_image(image: OutboundImage) -> dict:
    """One image as a reply carries it: its type, its bytes as base64, and what it shows."""
    return {"type": image.content_type, "data": image.data, "alt": image.alt[:MAX_ALT_CHARS]}


def chat_server_chunks(text: str) -> List[str]:
    """``text`` as replies of at most ``MAX_REPLY_CHARS``, split at a line break where there is one.

    Text with nothing but whitespace yields no reply.
    """
    rest = str(text or "")
    chunks = []
    while len(rest) > MAX_REPLY_CHARS:
        cut = rest.rfind("\n", 0, MAX_REPLY_CHARS + 1)
        if cut <= 0:
            cut = MAX_REPLY_CHARS
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest.strip():
        chunks.append(rest)
    return [chunk for chunk in chunks if chunk.strip()]


def _cursor(value: Optional[str]) -> Optional[str]:
    """A stored cursor, or ``None`` for none or for one that is not a message id."""
    text = str(value or "")
    return text if _MESSAGE_ID.fullmatch(text) else None


def _degraded_detail(error: ProviderError) -> str:
    """What the editor says while the relay retries: short, and not the chat server's own text."""
    if isinstance(error, ProviderStatusError):
        return f"the chat server answered HTTP {error.status}; retrying"
    return f"{error}; retrying"
