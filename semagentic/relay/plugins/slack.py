"""Slack relay channel, over Socket Mode."""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
from typing import Callable, List, Optional
from urllib.parse import urlsplit

from ...graph.media import IMAGE_EXTENSIONS
from ...runtime.errors import ChannelRefusedError, ProviderError, ProviderReplyError, ProviderStatusError
from ..channel_ws import ChannelSocket
from ..message import InboundMessage, OutboundImage, OutboundMessage
from ..relay import ChannelContext, ChannelPlugin, ChannelStatus
from .discord import discord_chunks


SLACK_API = "https://slack.com/api/"
# The keychain entry of the app-level token, which opens Socket Mode
# connections. The bot token, which everything else is done with, is the
# channel's credential.
APP_TOKEN_KEY = "SLACK_APP_TOKEN"

# Slack's limit on the text of all the markdown blocks in one message.
MAX_MESSAGE_CHARS = 12000

# Web API errors after which trying again cannot work until the operator
# changes the token or the app's settings. These stop the plugin.
FATAL_API_ERRORS = {
    "invalid_auth",
    "not_authed",
    "account_inactive",
    "token_revoked",
    "token_expired",
    "not_allowed_token_type",
    "missing_scope",
}

# A Slack id: a user, a channel, a direct message or a group. Checked because
# it is sent back to Slack in a request.
_ID = re.compile(r"[A-Z0-9]{1,32}")
# A message's timestamp, which is also its id within its channel.
_TS = re.compile(r"\d{1,12}\.\d{1,8}")

# How often the plugin pings, and how long a connection may send nothing at
# all, not even a pong, before it is taken for dead. Slack sends no heartbeat
# of its own over Socket Mode.
_PING_SECONDS = 20.0
_QUIET_LIMIT = 60.0

_BACKOFF_START = 1.0
# ``apps.connections.open`` is in Slack's lowest rate-limit tier.
_BACKOFF_MAX = 60.0
# The longest a send waits out a rate limit before failing instead.
_MAX_RATE_LIMIT_WAIT = 10.0


class SlackChannel(ChannelPlugin):
    """Slack Socket Mode and Web API transport for the configured app."""

    id = "slack"
    reports_state = True

    def __init__(self):
        self._ctx: Optional[ChannelContext] = None
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[ChannelSocket] = None
        # The bot's own user id, which Slack writes into the text of a
        # message that mentions it.
        self._bot_user = ""
        # The names of users and channels, by id. Slack's user ids and channel
        # ids start with different letters, so one table holds both.
        self._names: dict[str, str] = {}
        # Whether the current connection got as far as Slack's hello.
        self._ready = False

    def start(self, ctx: ChannelContext) -> None:
        self._ctx = ctx
        self._thread = threading.Thread(target=self._run, name="slack", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        # Closing the socket is what releases the thread blocked reading it.
        sock = self._sock
        if sock is not None:
            sock.close()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

    def probe(self) -> ChannelStatus:
        self._api("auth.test", self._bot_token(), body={}, timeout=10.0)
        return ChannelStatus("connected")

    def send(self, message: OutboundMessage) -> None:
        if not _ID.fullmatch(message.conversation):
            raise ProviderError("Slack conversation id is not a channel id", code="plugins.slack.slack_conversation_id_not")
        thread = message.reply_to if _TS.fullmatch(message.reply_to) else ""
        for chunk in slack_chunks(message.text):
            body = {
                "channel": message.conversation,
                # Shown in notifications. The block is what the channel shows.
                "text": chunk,
                "blocks": [{"type": "markdown", "text": chunk}],
            }
            if thread:
                body["thread_ts"] = thread
            self._call("chat.postMessage", body=body)
        self._upload(message.conversation, thread, message.images)

    def _upload(self, conversation: str, thread: str, images: tuple[OutboundImage, ...]) -> None:
        """Upload ``images`` and share them in one message, after the text.

        Slack takes a file in three steps: ask for an upload URL, send the
        bytes there, then share every file uploaded that way in a channel.
        """
        ctx = self._require_context()
        uploaded = []
        for image in images:
            extension = IMAGE_EXTENSIONS.get(image.content_type)
            if extension is None:
                continue
            try:
                data = base64.b64decode(image.data, validate=True)
            except (binascii.Error, ValueError):
                continue
            name = f"image{len(uploaded) + 1}{extension}"
            form = {"filename": name, "length": str(len(data))}
            if image.alt:
                form["alt_txt"] = image.alt[:1000]
            ticket = self._call("files.getUploadURLExternal", form=form)
            url, file_id = _upload_url(ticket.get("upload_url")), str(ticket.get("file_id") or "")
            if not url or not file_id:
                raise ProviderError("Slack did not give an upload URL on its own domain", code="plugins.slack.slack_upload_url_not")
            # The URL is signed for this one file, so it is sent no token.
            ctx.http(method="POST", url=url, timeout=60.0, files=[("file", name, image.content_type, data)], fields={})
            uploaded.append({"id": file_id, "title": name})
        if not uploaded:
            return
        form = {"files": json.dumps(uploaded), "channel_id": conversation}
        if thread:
            form["thread_ts"] = thread
        self._call("files.completeUploadExternal", form=form)

    def _call(self, method: str, *, body: Optional[dict] = None, form: Optional[dict] = None) -> dict:
        """A Web API call with the bot token, which waits out one short rate limit."""
        ctx = self._require_context()
        try:
            return self._api(method, self._bot_token(), body=body, form=form, timeout=30.0)
        except ProviderStatusError as e:
            wait = e.retry_after
            if e.status != 429 or wait is None or wait > _MAX_RATE_LIMIT_WAIT:
                raise
            if ctx.stopping.wait(wait):
                raise
            return self._api(method, self._bot_token(), body=body, form=form, timeout=30.0)

    def _api(
        self, method: str, token: str, *, body: Optional[dict] = None, form: Optional[dict] = None, timeout: float
    ) -> dict:
        """One Web API call: ``body`` as JSON, or ``form`` as form fields. Slack's answer, once it says ``ok``."""
        ctx = self._require_context()
        url = SLACK_API + method
        if body is not None:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
            response = ctx.http(method="POST", url=url, body=body, headers=headers, timeout=timeout)
        else:
            headers = {"Authorization": f"Bearer {token}"}
            response = ctx.http(method="POST", url=url, headers=headers, timeout=timeout, files=[], fields=form or {})
        try:
            payload = json.loads(response.body or "{}")
        except json.JSONDecodeError as e:
            raise ProviderError("Slack returned invalid JSON", code="plugins.slack.slack_returned_invalid_json") from e
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            error = str(payload.get("error") or "unknown_error") if isinstance(payload, dict) else "unknown_error"
            raise ProviderReplyError(f"Slack {method} failed: {error}", reason=error, code="plugins.slack.slack_api_call_failed")
        return payload

    # -- Socket Mode -------------------------------------------------------

    def _run(self) -> None:
        ctx = self._require_context()
        backoff = _BACKOFF_START
        while not ctx.stopping.is_set():
            self._ready = False
            try:
                self._connection()
                detail = "Slack Socket Mode connection lost"
            except ChannelRefusedError as e:
                if ctx.stopping.is_set():
                    return
                ctx.log(f"slack: {e}")
                ctx.report("failed", str(e))
                return
            except ProviderError as e:
                detail = str(e)
            if ctx.stopping.is_set():
                return
            if self._ready:
                # A connection that worked and then ended, which Slack does to
                # every connection every few hours.
                backoff = _BACKOFF_START
            else:
                ctx.log(f"slack: {detail}")
                ctx.report("degraded", detail)
            ctx.stopping.wait(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)

    def _connection(self) -> None:
        """Hold one Socket Mode connection until it ends."""
        ctx = self._require_context()
        if not self._bot_user:
            self._bot_user = self._whoami()
        url = self._socket_url()
        if ctx.stopping.is_set():
            return
        sock = ctx.websocket(url)
        self._sock = sock
        alive = threading.Event()
        try:
            # ``stop`` may have run while this was connecting, with no socket
            # yet to close.
            if ctx.stopping.is_set():
                return
            threading.Thread(target=self._keepalive, args=(sock, alive), name="slack-keepalive", daemon=True).start()
            while True:
                payload = self._receive(sock)
                if payload is None:
                    return
                if not self._handle(sock, payload):
                    return
        finally:
            alive.set()
            self._sock = None
            sock.close()

    def _whoami(self) -> str:
        """The bot's user id, which also proves Slack accepts the bot token."""
        try:
            payload = self._api("auth.test", self._bot_token(), body={}, timeout=10.0)
        except ProviderReplyError as e:
            if e.reason in FATAL_API_ERRORS:
                raise ChannelRefusedError(f"Slack refused the bot token ({e.reason})", code="plugins.slack.slack_refused_bot_token") from e
            raise
        user = str(payload.get("user_id") or "")
        if not _ID.fullmatch(user):
            raise ProviderError("Slack did not say which user the bot is", code="plugins.slack.slack_did_not_say")
        return user

    def _socket_url(self) -> str:
        """A fresh Socket Mode URL. Slack names a new one for every connection."""
        ctx = self._require_context()
        token = ctx.secrets.get(APP_TOKEN_KEY, "")
        if not token:
            raise ChannelRefusedError(f"{APP_TOKEN_KEY} is not set", code="plugins.slack.slack_app_token_not_set")
        try:
            payload = self._api("apps.connections.open", token, body={}, timeout=10.0)
        except ProviderReplyError as e:
            if e.reason in FATAL_API_ERRORS:
                raise ChannelRefusedError(f"Slack refused the app-level token ({e.reason})", code="plugins.slack.slack_refused_app_token") from e
            raise
        url = _socket_url(payload.get("url"))
        if not url:
            raise ProviderError("Slack did not give a Socket Mode URL on its own domain", code="plugins.slack.slack_socket_url_not")
        return url

    def _handle(self, sock: ChannelSocket, payload: dict) -> bool:
        """Act on one Socket Mode message. False when this connection should be replaced."""
        ctx = self._require_context()
        envelope = payload.get("envelope_id")
        if isinstance(envelope, str) and envelope:
            # Acknowledged first, whatever it is, or Slack sends it again.
            sock.send_text(json.dumps({"envelope_id": envelope}))
        kind = payload.get("type")
        if kind == "hello":
            self._ready = True
            ctx.report("connected", "")
        elif kind == "disconnect":
            if payload.get("reason") == "link_disabled":
                raise ChannelRefusedError("Socket Mode is turned off for this Slack app", code="plugins.slack.slack_socket_mode_off")
            # Slack is about to close this connection, or asks for a new one.
            return False
        elif kind == "events_api":
            callback = payload.get("payload")
            if isinstance(callback, dict) and callback.get("type") == "event_callback":
                message = slack_message(
                    callback.get("event"),
                    ctx.spec.channel,
                    bot_user=self._bot_user,
                    user_name=self._user_name,
                    channel_name=self._channel_name,
                )
                if message is not None:
                    ctx.deliver(message)
        return True

    def _user_name(self, user_id: str) -> str:
        return self._lookup(user_id, "users.info", {"user": user_id}, _user_label)

    def _channel_name(self, channel_id: str) -> str:
        return self._lookup(channel_id, "conversations.info", {"channel": channel_id}, _channel_label)

    def _lookup(self, key: str, method: str, form: dict, pick: Callable[[dict], str]) -> str:
        """A name asked of Slack once and then remembered.

        Empty when Slack does not give one, which happens when the app lacks
        the scope to ask. That is not remembered, so the next message asks
        again. The socket's reader waits for this, so the wait is kept short.
        """
        name = self._names.get(key, "")
        if name:
            return name
        ctx = self._require_context()
        try:
            name = pick(self._api(method, self._bot_token(), form=form, timeout=10.0))
        except ProviderError as e:
            ctx.log(f"slack: could not read the name of {key}: {e}")
            return ""
        if name:
            self._names[key] = name
        return name

    def _keepalive(self, sock: ChannelSocket, stopped: threading.Event) -> None:
        ctx = self._require_context()
        while not stopped.wait(_PING_SECONDS) and not ctx.stopping.is_set():
            if sock.quiet_seconds > _QUIET_LIMIT:
                # Nothing from Slack, not even a pong: the connection is dead
                # although the socket has not said so. Closing it ends the
                # read loop.
                sock.close()
                return
            try:
                sock.ping()
            except ProviderError:
                sock.close()
                return

    @staticmethod
    def _receive(sock: ChannelSocket) -> Optional[dict]:
        """The next Socket Mode message, or ``None`` once the connection has ended."""
        text = sock.receive_text()
        if text is None:
            return None
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as e:
            raise ProviderError("Slack sent invalid JSON over Socket Mode", code="plugins.slack.slack_sent_invalid_json") from e
        return payload if isinstance(payload, dict) else {}

    def _bot_token(self) -> str:
        return self._require_context().credential

    def _require_context(self) -> ChannelContext:
        if self._ctx is None:
            raise ProviderError("Slack channel is not configured", code="plugins.slack.slack_channel_not_configured")
        return self._ctx


def _user_label(payload: dict) -> str:
    user = payload.get("user")
    if not isinstance(user, dict):
        return ""
    profile = user.get("profile") if isinstance(user.get("profile"), dict) else {}
    return str(profile.get("display_name") or profile.get("real_name") or user.get("real_name") or user.get("name") or "")


def _channel_label(payload: dict) -> str:
    channel = payload.get("channel")
    return str(channel.get("name") or "") if isinstance(channel, dict) else ""


def _socket_url(value) -> str:
    """The Socket Mode URL Slack named, or empty if it is not on Slack's domain.

    It comes out of a payload and is then dialled, so it is held to Slack's
    domain here as well as by the proxy's allowlist.
    """
    url = str(value or "")
    parts = urlsplit(url)
    return url if parts.scheme == "wss" and (parts.hostname or "").endswith(".slack.com") else ""


def _upload_url(value) -> str:
    """The upload URL Slack named, or empty if it is not on Slack's domain."""
    url = str(value or "")
    parts = urlsplit(url)
    return url if parts.scheme == "https" and (parts.hostname or "").endswith(".slack.com") else ""


def slack_message(
    event,
    channel: str = "slack",
    *,
    bot_user: str = "",
    user_name: Optional[Callable[[str], str]] = None,
    channel_name: Optional[Callable[[str], str]] = None,
) -> Optional[InboundMessage]:
    """Convert one Slack event into a bounded Semagentic message.

    A person's direct message to the app, or their message in a channel that
    mentions it. ``None`` for anything else: a message in a channel that does
    not mention the app, an edit, a deletion or another system message, and
    anything a bot wrote. Slack sends the app its own messages in a direct
    message, and answering those would never end.

    A channel is one conversation, whoever in it mentions the app. Its answer
    goes in the thread of the message that asked, which ``reply_to`` names: the
    thread it was written in, or a new thread under it. A direct message is
    answered in its thread if it was written in one, and in the conversation
    otherwise.

    A direct message's conversation is labelled with its sender, whose name
    ``user_name`` gives for a user id. A channel's is labelled with the
    channel's name, which ``channel_name`` gives for a channel id.
    """
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    in_channel = kind == "app_mention"
    if kind == "message":
        if event.get("channel_type") != "im":
            return None
    elif not in_channel:
        return None
    if event.get("subtype") or event.get("bot_id"):
        return None
    conversation, sender, ts = event.get("channel"), event.get("user"), event.get("ts")
    if not all(isinstance(value, str) and _ID.fullmatch(value) for value in (conversation, sender)):
        return None
    if not isinstance(ts, str) or not _TS.fullmatch(ts):
        return None
    if sender == bot_user:
        return None
    thread = event.get("thread_ts")
    thread = thread if isinstance(thread, str) and _TS.fullmatch(thread) else ""
    text = event.get("text")
    sender_label = user_name(sender) if user_name is not None else ""
    conversation_label = sender_label
    if in_channel:
        name = channel_name(conversation) if channel_name is not None else ""
        conversation_label = "#" + name if name else ""
    return InboundMessage(
        channel=channel,
        conversation=conversation,
        sender=sender,
        sender_label=sender_label,
        conversation_label=conversation_label,
        message_id=ts,
        reply_to=(thread or ts) if in_channel else thread,
        text=_plain_text(text if isinstance(text, str) else "", bot_user),
    )


def _plain_text(text: str, bot_user: str) -> str:
    """``text`` with the app's own mention taken out and Slack's escapes undone.

    Slack writes a mention into the text as ``<@U…>``, and escapes ``&``, ``<``
    and ``>`` in what a person typed.
    """
    if bot_user:
        text = re.sub(rf"<@{re.escape(bot_user)}(\|[^>]*)?>", "", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


# Slack's syntax for a mention that notifies: a user, a user group, or
# everyone in a channel or workspace.
_PING = re.compile(r"<(?=@[UW][A-Z0-9]+[|>]|!(?:here|channel|everyone|subteam\^))")


def slack_markdown(markdown: str) -> str:
    """The model's Markdown with Slack's notifying mentions broken.

    A zero-width space after the ``<`` leaves the text looking as it did and
    no longer a mention, so nothing the model wrote can notify a person, a
    group or a channel.
    """
    return _PING.sub("<\u200b", str(markdown or ""))


def slack_chunks(markdown: str, limit: int = MAX_MESSAGE_CHARS) -> List[str]:
    """The model's Markdown as Slack messages, each within Slack's limit.

    Slack renders Markdown in a markdown block, tables included, so the text
    is sent as written. It is split as a Discord message is: at line breaks,
    with a code block that crosses a split closed and reopened.
    """
    return discord_chunks(slack_markdown(markdown), limit)
