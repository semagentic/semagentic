"""Discord relay channel."""

from __future__ import annotations

import base64
import binascii
import json
import random
import re
import sys
import threading
import unicodedata
from typing import Callable, List, Optional
from urllib.parse import urlsplit

from ... import __version__
from ...graph.media import IMAGE_EXTENSIONS
from ...runtime.errors import ProviderError, ProviderStatusError
from ..channel_ws import ChannelSocket
from ..message import InboundMessage, OutboundMessage
from ..relay import ChannelContext, ChannelPlugin, ChannelStatus


DISCORD_API = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg"
GATEWAY_QUERY = "/?v=10&encoding=json"
# Discord refuses REST requests that do not name a bot library this way.
USER_AGENT = f"DiscordBot (https://github.com/semagentic/semagentic, {__version__})"

# Direct messages, and messages in servers the bot is a member of. Neither is
# privileged. Without the privileged MESSAGE_CONTENT intent Discord sends the
# text of a direct message and of a server message that mentions the bot, and
# those are the only two the bot answers.
INTENT_GUILD_MESSAGES = 1 << 9
INTENT_DIRECT_MESSAGES = 1 << 12
INTENTS = INTENT_GUILD_MESSAGES | INTENT_DIRECT_MESSAGES

# Discord's limit on one message's content.
MAX_MESSAGE_CHARS = 2000
_FENCE = "```"
# The longest opening fence a split repeats in full. A longer one is reopened
# without its language, so repeating it cannot fill the message.
_MAX_FENCE_CHARS = 40

# Gateway opcodes.
_OP_DISPATCH = 0
_OP_HEARTBEAT = 1
_OP_IDENTIFY = 2
_OP_RESUME = 6
_OP_RECONNECT = 7
_OP_INVALID_SESSION = 9
_OP_HELLO = 10
_OP_HEARTBEAT_ACK = 11

# Close codes after which connecting again cannot work until the admin
# changes something. Discord resets a bot's token when it identifies more than
# a thousand times in a day, so these stop the plugin instead of being retried.
FATAL_CLOSE_CODES = {
    4004: "Discord rejected the bot token",
    4010: "Discord rejected the shard",
    4011: "Discord requires this bot to be sharded",
    4012: "Discord no longer accepts this gateway version",
    4013: "Discord rejected the gateway intents",
    4014: "Discord has not enabled the intents this bot asks for",
}
# Close codes that end the gateway session, so the next connection identifies
# afresh. After any other close the session can be resumed.
_SESSION_ENDING_CLOSE_CODES = {1000, 1001, 4007, 4009}
# What this end closes with when it means to resume. Not 1000 or 1001, which
# tell Discord to end the session.
_CLOSE_TO_RESUME = 4000

# The ordinary plain-message types: a message, and a reply to one.
_TEXT_MESSAGE_TYPES = {0, 19}

_BACKOFF_START = 1.0
# With every attempt identifying, two minutes apart stays under Discord's
# thousand identifies a day.
_BACKOFF_MAX = 120.0
# The longest a send waits out a rate limit before failing instead.
_MAX_RATE_LIMIT_WAIT = 10.0


class DiscordChannel(ChannelPlugin):
    """Discord Gateway and REST transport for the configured bot."""

    id = "discord"
    reports_state = True

    def __init__(self):
        self._ctx: Optional[ChannelContext] = None
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[ChannelSocket] = None
        # The gateway session, kept so a dropped connection resumes it and
        # Discord replays what was missed.
        self._session_id = ""
        self._resume_url = ""
        self._seq: Optional[int] = None
        self._bot_id = ""
        # The names of the server channels the bot has been mentioned in, by
        # channel id.
        self._channel_names: dict[str, str] = {}
        # Whether the current connection got as far as a live session.
        self._ready = False
        # Whether Discord has acknowledged the last heartbeat sent.
        self._acked = True

    def start(self, ctx: ChannelContext) -> None:
        self._ctx = ctx
        self._thread = threading.Thread(target=self._run, name="discord", daemon=True)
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
        self._rest("GET", "/users/@me", None, timeout=10.0)
        return ChannelStatus("connected")

    def send(self, message: OutboundMessage) -> None:
        # A snowflake, checked because it becomes part of the request path.
        if not message.conversation.isdigit():
            raise ProviderError("Discord conversation id is not a channel id", code="plugins.discord.discord_conversation_id_not")
        for index, chunk in enumerate(discord_chunks(discord_markdown(message.text))):
            body = {
                "content": chunk,
                # Nothing the model wrote may ping a person, a role or everyone.
                "allowed_mentions": {"parse": []},
            }
            if index == 0 and message.reply_to.isdigit():
                # Shown as a reply to the message that asked, which in a server
                # channel says who is being answered. Sent as an ordinary
                # message if that one has been deleted since.
                body["message_reference"] = {"message_id": message.reply_to, "fail_if_not_exists": False}
            self._post_message(f"/channels/{message.conversation}/messages", body)
        files = []
        attachments = []
        for image in message.images:
            extension = IMAGE_EXTENSIONS.get(image.content_type)
            if extension is None:
                continue
            try:
                data = base64.b64decode(image.data, validate=True)
            except (binascii.Error, ValueError):
                continue
            index = len(files)
            files.append((f"files[{index}]", f"image{index + 1}{extension}", image.content_type, data))
            attachments.append({"id": index, "filename": f"image{index + 1}{extension}", "description": image.alt[:1024]})
        if files:
            # One message for all of them, after the text: Discord shows the
            # images together under it.
            payload = {"attachments": attachments, "allowed_mentions": {"parse": []}}
            self._post_message(f"/channels/{message.conversation}/messages", payload, files=files)

    def _post_message(self, path: str, body: dict, files=None) -> None:
        ctx = self._require_context()
        try:
            self._rest("POST", path, body, timeout=30.0, files=files)
        except ProviderStatusError as e:
            wait = e.retry_after
            if e.status != 429 or wait is None or wait > _MAX_RATE_LIMIT_WAIT:
                raise
            if ctx.stopping.wait(wait):
                raise
            self._rest("POST", path, body, timeout=30.0, files=files)

    def _rest(self, method: str, path: str, body: Optional[dict], *, timeout: float, files=None) -> dict:
        """One REST call. With ``files``, ``body`` goes as the form's ``payload_json`` beside them."""
        ctx = self._require_context()
        headers = {"Authorization": f"Bot {ctx.credential}", "User-Agent": USER_AGENT}
        if files is not None:
            response = ctx.http(
                method=method,
                url=DISCORD_API + path,
                headers=headers,
                timeout=timeout,
                files=files,
                fields={"payload_json": json.dumps(body or {})},
            )
        else:
            response = ctx.http(method=method, url=DISCORD_API + path, body=body, headers=headers, timeout=timeout)
        try:
            payload = json.loads(response.body or "{}")
        except json.JSONDecodeError as e:
            raise ProviderError("Discord returned invalid JSON", code="plugins.discord.discord_returned_invalid_json") from e
        return payload if isinstance(payload, dict) else {}

    # -- the gateway -------------------------------------------------------

    def _run(self) -> None:
        ctx = self._require_context()
        backoff = _BACKOFF_START
        while not ctx.stopping.is_set():
            self._ready = False
            try:
                code = self._connection()
                detail = f"Discord closed the gateway connection ({code})" if code else "Discord gateway connection lost"
            except ProviderError as e:
                code, detail = None, str(e)
            if ctx.stopping.is_set():
                return
            if code in FATAL_CLOSE_CODES:
                ctx.log(f"discord: {FATAL_CLOSE_CODES[code]} (close code {code})")
                ctx.report("failed", FATAL_CLOSE_CODES[code])
                return
            if code in _SESSION_ENDING_CLOSE_CODES:
                self._forget_session()
            if self._ready:
                # A connection that worked and then ended, which Discord does
                # to every connection now and then. Resumed straight away.
                backoff = _BACKOFF_START
            else:
                ctx.log(f"discord: {detail}")
                ctx.report("degraded", detail)
            ctx.stopping.wait(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)

    def _connection(self) -> Optional[int]:
        """Hold one gateway connection until it ends. Returns Discord's close code, if it gave one."""
        ctx = self._require_context()
        url = (self._resume_url if self._session_id else GATEWAY_URL) + GATEWAY_QUERY
        sock = ctx.websocket(url, headers={"User-Agent": USER_AGENT})
        self._sock = sock
        beating = threading.Event()
        try:
            hello = self._receive(sock)
            interval = _heartbeat_seconds(hello)
            if interval is None:
                raise ProviderError("Discord gateway did not open with a heartbeat interval", code="plugins.discord.discord_gateway_did_not")
            # ``stop`` may have run while this was connecting, with no socket
            # yet to close. Identifying now would start a session nobody reads.
            if ctx.stopping.is_set():
                return None
            self._acked = True
            threading.Thread(
                target=self._heartbeat, args=(sock, interval, beating), name="discord-heartbeat", daemon=True
            ).start()
            self._send(sock, self._resume() if self._session_id else self._identify())
            while True:
                payload = self._receive(sock)
                if payload is None:
                    return sock.close_code
                if not self._handle(sock, payload):
                    return None
        finally:
            beating.set()
            self._sock = None
            sock.close(1000 if ctx.stopping.is_set() else _CLOSE_TO_RESUME)

    def _handle(self, sock: ChannelSocket, payload: dict) -> bool:
        """Act on one gateway payload. False when this connection should be replaced."""
        ctx = self._require_context()
        op = payload.get("op")
        if op == _OP_DISPATCH:
            seq = payload.get("s")
            if isinstance(seq, int) and not isinstance(seq, bool):
                self._seq = seq
            self._dispatch(str(payload.get("t") or ""), payload.get("d"))
        elif op == _OP_HEARTBEAT:
            self._send(sock, {"op": _OP_HEARTBEAT, "d": self._seq})
        elif op == _OP_HEARTBEAT_ACK:
            self._acked = True
        elif op == _OP_RECONNECT:
            return False
        elif op == _OP_INVALID_SESSION:
            if payload.get("d") is not True:
                self._forget_session()
            # Discord asks for a wait of one to five seconds before the next
            # identify or resume.
            ctx.stopping.wait(1.0 + 4.0 * random.random())
            return False
        return True

    def _dispatch(self, event: str, data) -> None:
        ctx = self._require_context()
        if not isinstance(data, dict):
            return
        if event == "READY":
            user = data.get("user")
            self._bot_id = str(user.get("id") or "") if isinstance(user, dict) else ""
            self._session_id = str(data.get("session_id") or "")
            self._resume_url = _resume_url(data.get("resume_gateway_url"))
            self._ready = True
            ctx.report("connected", "")
        elif event == "RESUMED":
            self._ready = True
            ctx.report("connected", "")
        elif event == "MESSAGE_CREATE":
            message = discord_message(
                data, ctx.spec.channel, bot_id=self._bot_id, channel_name=self._channel_name
            )
            if message is not None:
                ctx.deliver(message)

    def _channel_name(self, channel_id: str) -> str:
        """The name of a server channel, asked of Discord once and then remembered.

        Empty when Discord does not give one. That is not remembered, so the
        next message in the channel asks again.
        """
        name = self._channel_names.get(channel_id, "")
        if name:
            return name
        ctx = self._require_context()
        try:
            # The gateway thread waits for this, and it is also the thread that
            # reads heartbeat acknowledgements, so the wait is kept well under
            # Discord's heartbeat interval.
            channel = self._rest("GET", f"/channels/{channel_id}", None, timeout=10.0)
        except ProviderError as e:
            ctx.log(f"discord: could not read the name of channel {channel_id}: {e}")
            return ""
        name = str(channel.get("name") or "")
        if name:
            self._channel_names[channel_id] = name
        return name

    def _heartbeat(self, sock: ChannelSocket, interval: float, stopped: threading.Event) -> None:
        ctx = self._require_context()
        # The first beat comes after a random part of the interval, as Discord
        # asks, so bots that reconnect together do not all beat together.
        wait = interval * random.random()
        while not stopped.wait(wait) and not ctx.stopping.is_set():
            wait = interval
            if not self._acked:
                # No answer to the last beat: the connection is dead although
                # the socket has not said so. Closing it ends the read loop.
                sock.close(_CLOSE_TO_RESUME)
                return
            self._acked = False
            try:
                self._send(sock, {"op": _OP_HEARTBEAT, "d": self._seq})
            except ProviderError:
                sock.close(_CLOSE_TO_RESUME)
                return

    def _identify(self) -> dict:
        ctx = self._require_context()
        return {
            "op": _OP_IDENTIFY,
            "d": {
                "token": ctx.credential,
                "intents": INTENTS,
                "properties": {"os": sys.platform, "browser": "semagentic", "device": "semagentic"},
            },
        }

    def _resume(self) -> dict:
        ctx = self._require_context()
        return {
            "op": _OP_RESUME,
            "d": {"token": ctx.credential, "session_id": self._session_id, "seq": self._seq},
        }

    def _forget_session(self) -> None:
        self._session_id = ""
        self._resume_url = ""
        self._seq = None

    @staticmethod
    def _send(sock: ChannelSocket, payload: dict) -> None:
        sock.send_text(json.dumps(payload))

    @staticmethod
    def _receive(sock: ChannelSocket) -> Optional[dict]:
        """The next gateway payload, or ``None`` once the connection has ended."""
        text = sock.receive_text()
        if text is None:
            return None
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as e:
            raise ProviderError("Discord gateway sent invalid JSON", code="plugins.discord.discord_gateway_sent_invalid") from e
        return payload if isinstance(payload, dict) else {}

    def _require_context(self) -> ChannelContext:
        if self._ctx is None:
            raise ProviderError("Discord channel is not configured", code="plugins.discord.discord_channel_not_configured")
        return self._ctx


def _heartbeat_seconds(hello: Optional[dict]) -> Optional[float]:
    if not isinstance(hello, dict) or hello.get("op") != _OP_HELLO:
        return None
    data = hello.get("d")
    interval = data.get("heartbeat_interval") if isinstance(data, dict) else None
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval <= 0:
        return None
    return interval / 1000.0


def _resume_url(value) -> str:
    """The URL Discord named for resuming, or its ordinary gateway if that is not one of Discord's.

    It comes out of a payload and is then dialled, so it is held to Discord's
    gateway domain here as well as by the proxy's allowlist.
    """
    url = str(value or "").rstrip("/")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "wss" and host.endswith(".discord.gg") and not parts.path and not parts.query:
        return url
    return GATEWAY_URL


def discord_message(
    data: dict,
    channel: str = "discord",
    *,
    bot_id: str = "",
    channel_name: Optional[Callable[[str], str]] = None,
) -> Optional[InboundMessage]:
    """Convert one Discord MESSAGE_CREATE into a bounded Semagentic message.

    A person's direct message, or their message in a server channel that
    mentions the bot. ``None`` for anything else: a server message that does
    not mention the bot, a system message, and anything a bot wrote. Discord
    sends the bot its own messages too, and answering those would never end.

    A server channel is one conversation, whoever in it mentions the bot. Its
    message carries ``reply_to``, so the answer is shown as a reply to it.

    A direct message's conversation is labelled with its sender. A server
    channel's is labelled with the channel's name, which ``channel_name`` gives
    for a channel id, and is left unlabelled when it gives none.
    """
    if not isinstance(data, dict):
        return None
    in_server = data.get("guild_id") is not None
    if in_server and not _mentions(data, bot_id):
        return None
    if data.get("type", 0) not in _TEXT_MESSAGE_TYPES:
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot"):
        return None
    message_id, conversation, sender = data.get("id"), data.get("channel_id"), author.get("id")
    if not all(isinstance(value, str) and value.isdigit() for value in (message_id, conversation, sender)):
        return None
    if sender == bot_id:
        return None
    content = data.get("content")
    sender_label = str(author.get("global_name") or author.get("username") or "")
    conversation_label = sender_label
    if in_server:
        name = channel_name(conversation) if channel_name is not None else ""
        conversation_label = "#" + name if name else ""
    return InboundMessage(
        channel=channel,
        conversation=conversation,
        sender=sender,
        sender_label=sender_label,
        conversation_label=conversation_label,
        message_id=message_id,
        reply_to=message_id if in_server else "",
        text=_without_mention(content if isinstance(content, str) else "", bot_id),
    )


def _mentions(data: dict, bot_id: str) -> bool:
    """Whether the message mentions the bot itself, by name or by replying to it.

    Not a mention of everyone, or of a role the bot has: Discord sends the
    text of neither.
    """
    mentions = data.get("mentions")
    if not bot_id or not isinstance(mentions, list):
        return False
    return any(isinstance(user, dict) and user.get("id") == bot_id for user in mentions)


def _without_mention(text: str, bot_id: str) -> str:
    """``text`` with the bot's own mention taken out, so the workflow reads what was asked.

    Discord writes a mention into the text as the bot's id, in a direct message
    as in a server.
    """
    if not bot_id:
        return text
    for mention in (f"<@{bot_id}>", f"<@!{bot_id}>"):
        text = text.replace(mention, "")
    return text.strip()


def discord_markdown(markdown: str) -> str:
    """The model's Markdown with its tables rewritten as code blocks.

    Discord renders no tables, and shows a table's pipes and dashes as they
    were written. A code block is shown in a monospace font, so a table becomes
    one, its columns padded to line up and its header ruled off. A table inside
    a code block is left as it is. Everything else is returned as written.
    """
    lines = str(markdown or "").split("\n")
    out: List[str] = []
    in_code = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if in_code:
            in_code = not _closes_fence(line)
        elif _opens_fence(line):
            in_code = True
        elif index + 1 < len(lines) and _table_alignments(line, lines[index + 1]) is not None:
            alignments = _table_alignments(line, lines[index + 1])
            rows = [_table_cells(line)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            out.extend(_table_block(rows, alignments))
            continue
        out.append(line)
        index += 1
    return "\n".join(out)


def _table_alignments(header: str, delimiter: str) -> Optional[List[str]]:
    """Each column's alignment, if ``header`` and ``delimiter`` open a table. ``None`` if they do not.

    A table opens with a row of cells and then a row of dashes, one per cell,
    each of which may carry a colon at either end to say how its column is
    aligned.
    """
    if "|" not in header or "|" not in delimiter:
        return None
    marks = _table_cells(delimiter)
    if len(marks) != len(_table_cells(header)):
        return None
    if not all(re.fullmatch(r":?-+:?", mark) for mark in marks):
        return None
    return [
        "center" if mark.startswith(":") and mark.endswith(":") else "right" if mark.endswith(":") else "left"
        for mark in marks
    ]


def _table_cells(line: str) -> List[str]:
    """One table row's cells, without the pipes around them or the bold and code marks in them.

    Those marks are not rendered inside a code block, so they are taken out.
    A single ``*`` is kept, because it is as often a footnote mark as emphasis.
    A pipe escaped as ``\\|`` is part of its cell.
    """
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells = re.split(r"(?<!\\)\|", text)
    return [re.sub(r"\*\*|__|`", "", cell).replace("\\|", "|").strip() for cell in cells]


def _table_block(rows: List[List[str]], alignments: List[str]) -> List[str]:
    """A table's rows as the lines of a code block, the first row ruled off as its header."""
    count = len(alignments)
    # A row with too few cells is filled out, and one with too many is cut, so
    # every row has the header's columns.
    rows = [(row + [""] * count)[:count] for row in rows]
    widths = [max(_display_width(row[column]) for row in rows) for column in range(count)]

    def line(cells: List[str]) -> str:
        padded = []
        for cell, width, alignment in zip(cells, widths, alignments):
            room = width - _display_width(cell)
            if alignment == "right":
                padded.append(" " * room + cell)
            elif alignment == "center":
                padded.append(" " * (room // 2) + cell + " " * (room - room // 2))
            else:
                padded.append(cell + " " * room)
        return "  ".join(padded).rstrip()

    rule = "  ".join("-" * width for width in widths)
    return [_FENCE, line(rows[0]), rule, *(line(row) for row in rows[1:]), _FENCE]


def _display_width(text: str) -> int:
    """How many columns ``text`` takes in a monospace font: two for a wide character, none for a combining one."""
    width = 0
    for char in text:
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def discord_chunks(markdown: str, limit: int = MAX_MESSAGE_CHARS) -> List[str]:
    """The model's Markdown as Discord messages, each within Discord's limit.

    Discord renders Markdown itself, so the text is sent as written. It is
    split at line breaks. A fenced code block that crosses a split is closed at
    the end of one message and reopened at the start of the next, so both
    render as code. A single line longer than the limit is cut. Text with
    nothing but whitespace yields no message, because Discord refuses an empty
    one.
    """
    chunks: List[str] = []
    lines: List[str] = []
    fence = ""  # the line that opened the code block the next line is inside, if any

    def flush() -> None:
        body = list(lines)
        if fence:
            if body[-1:] == [fence]:
                # The block opens on this message's last line. The next
                # message opens it instead.
                body.pop()
            else:
                body.append(_FENCE)
        text = "\n".join(body)
        if text.strip():
            chunks.append(text)
        lines.clear()
        if fence:
            lines.append(fence)

    for line in str(markdown or "").split("\n"):
        closes = bool(fence) and _closes_fence(line)
        opens = not fence and _opens_fence(line)
        # Inside a code block, room is kept for the fence that reopens it at
        # the top of a message and the one that closes it at the bottom.
        reserve = _units("\n" + _FENCE) if fence and not closes else 0
        room = limit - reserve - (_units(fence + "\n") if fence else 0)
        for piece in _pieces(line, max(1, room)):
            if lines and _units("\n".join(lines + [piece])) + reserve > limit:
                flush()
            lines.append(piece)
        if closes:
            fence = ""
        elif opens:
            fence = _opening_fence(line)
    # What is left ends the text, so it is sent as written: a block the model
    # left open is not closed for it.
    fence = ""
    flush()
    return chunks


def _opens_fence(line: str) -> bool:
    """Whether ``line`` opens a fenced code block, rather than holding a whole one."""
    text = line.strip()
    return text.startswith(_FENCE) and _FENCE not in text[len(_FENCE):]


def _closes_fence(line: str) -> bool:
    """Whether ``line`` closes the code block it is in: backticks and nothing else."""
    text = line.strip()
    return len(_FENCE) <= len(text) <= _MAX_FENCE_CHARS and set(text) == {"`"}


def _opening_fence(line: str) -> str:
    """The line a split reopens a code block with: the opener, language included, unless it is long."""
    text = line.strip()
    return text if _units(text) <= _MAX_FENCE_CHARS else _FENCE


def _units(text: str) -> int:
    """Length in UTF-16 code units, which is never less than Discord's own count."""
    return len(text.encode("utf-16-le")) // 2


def _pieces(line: str, limit: int) -> List[str]:
    """``line`` cut into parts of at most ``limit`` UTF-16 units. One part when it fits."""
    if _units(line) <= limit:
        return [line]
    pieces, current, used = [], [], 0
    for char in line:
        width = _units(char)
        if used + width > limit:
            pieces.append("".join(current))
            current, used = [], 0
        current.append(char)
        used += width
    pieces.append("".join(current))
    return pieces
