"""The chat server: endpoints between visitors' browsers and the Semagentic relay.

A WSGI application. Under the prefix it is mounted at, by default ``/chat``:

| Path | Called by | Proves who it is with |
|---|---|---|
| ``POST api/visitor/messages`` | the chat page | the visitor's cookie |
| ``POST api/visitor/memory`` | the chat page | verified visitor identity |
| ``POST api/relay/memory`` | the relay | the chat server token |
| ``POST api/visitor/end`` | the chat page | the visitor's cookie |
| ``GET api/visitor/chat`` | the chat page | the visitor's cookie |
| ``GET api/visitor/images/<id>`` | the chat page's ``<img>`` | the visitor's cookie |
| ``GET api/relay/messages`` | the relay | the chat server token |
| ``POST api/relay/replies`` | the relay | the chat server token |

The protocol is in Semagentic's ``docs/design/chat-server.md``, under "The
protocol". API requests carry ``Semagentic-Chat-Server: <version>``. The chat server
sends no CORS headers, so a browser will not send that header from another
site's page, and another site cannot post as a visitor. The one request
without it is an image's, because an ``<img>`` cannot send a header. It only
reads, and only for the cookie's own chat, and the cookie is ``SameSite=Lax``,
so another site's page cannot load it with the visitor's cookie.

A page for a visitor logged in to the store carries a note the store's server
signed, naming the account. The chat page sends it with each API request, in
``Semagentic-Identity``, and the chat server checks it (``read_identity_note``). A
chat keeps the identity it started with: a request with another one ends the
chat, and the visitor's next message starts a new one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import re
import threading
import time
import traceback
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from .. import PROTOCOL_VERSION
from .store import Row, Store


VERSION_HEADER = "HTTP_SEMAGENTIC_CHAT_SERVER"
# MAJOR.MINOR.PATCH, and a pre-release or build part after it, such as ``0.1.0rc1``.
_VERSION = re.compile(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})[0-9A-Za-z.+-]{0,40}")
COOKIE_NAME = "semagentic_chat"
IDENTITY_HEADER = "HTTP_SEMAGENTIC_IDENTITY"

# What the chat server accepts.
MAX_MESSAGE_CHARS = 8000          # the install refuses longer, too
MAX_REPLY_CHARS = 32_000          # the relay sends at most 16,000 in one reply
MAX_BODY_BYTES = 256 * 1024
# A reply may be one image: up to 10 MiB, sent as base64.
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_REPLY_BODY_BYTES = 16 * 1024 * 1024
MAX_ALT_CHARS = 2000
# The image types a reply may be. SVG is not one: it is a document that can run script.
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
MAX_ROWS_PER_ANSWER = 100
RECENT_ROWS = 50
MAX_WAIT_SECONDS = 25
# How many requests may be held open at once. Past this, they are answered at once.
MAX_HELD_REQUESTS = 64
# The longest sign-in note, account id and email address the chat server takes.
MAX_IDENTITY_NOTE_CHARS = 2048
MAX_ACCOUNT_CHARS = 256
MAX_EMAIL_CHARS = 254

_MESSAGE_ID = re.compile(r"[0-9]{1,20}")
_CHAT_ID = re.compile(r"[A-Za-z0-9_:-]{1,128}")
_REPLY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_IMAGE_ROUTE = "/api/visitor/images/"
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def chat_script() -> bytes:
    """Serve the same versioned browser client in both hosting modes."""
    script = Path(__file__).resolve().parents[1] / "shared" / "semagentic-chat.js"
    return script.read_bytes().replace(b"__CHAT_PROTOCOL_VERSION__", PROTOCOL_VERSION.encode())


@dataclass(frozen=True)
class Config:
    """How one chat server runs."""

    # The SQLite file that holds the chats.
    database: str
    # Where the chat server is mounted on the site. The relay's address is this plus ``/api``.
    prefix: str = "/chat"
    # The longest a request for new rows is held open. 0 answers every one at
    # once, for a host that cannot spare a worker for that long.
    max_wait: int = MAX_WAIT_SECONDS
    # How many days chats are kept.
    retention_days: int = 30
    # How many messages one visitor may send in a minute.
    messages_per_minute: int = 10
    # How many new chats one address may open in an hour.
    new_chats_per_hour: int = 30
    # Whether the address of a visitor is the last one in ``X-Forwarded-For``,
    # as a reverse proxy in front of the chat server writes it. Set only when one
    # is, or a visitor could claim any address.
    trust_forwarded_for: bool = False


@dataclass(frozen=True)
class Identity:
    """The store account a visitor's page names, from its signed note. Empty for a visitor not logged in."""

    account: str = ""
    email: str = ""


class HttpError(Exception):
    """An answer with an error status, as ``{"error": ..., "code": ...}``."""

    def __init__(self, status: int, error: str, code: str, headers: Optional[List[Tuple[str, str]]] = None):
        super().__init__(error)
        self.status = status
        self.code = code
        self.headers = headers or []


@dataclass
class _Answer:
    status: int
    body: bytes
    content_type: str
    headers: List[Tuple[str, str]]


_REASONS = {
    200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Internal Server Error",
    503: "Service Unavailable",
}


class ChatServer:
    """The WSGI application."""

    interactive_maps = False

    def __init__(self, config: Config, store: Optional[Store] = None):
        prefix = "/" + config.prefix.strip("/") if config.prefix.strip("/") else ""
        self.config = config
        self.prefix = prefix
        self.store = store or Store(config.database, retention_days=config.retention_days)
        self._held = threading.BoundedSemaphore(MAX_HELD_REQUESTS)
        # New chats opened by each address, as the times they were opened.
        # In memory: a restart forgets them, which costs nothing worse than a
        # fresh hour's allowance.
        self._new_chats = defaultdict(deque)
        self._new_chats_lock = threading.Lock()
        self.store.delete_old_now_and_then()

    def __call__(self, environ: dict, start_response: Callable) -> Iterable[bytes]:
        try:
            answer = self._route(environ)
        except HttpError as e:
            # With the chat server's version, so a caller refused for its own
            # version learns which one this chat server speaks.
            answer = _json(e.status, {"error": str(e), "code": e.code, "version": PROTOCOL_VERSION}, e.headers)
        except Exception:  # noqa: BLE001 - one request's failure must not take the chat server down
            errors = environ.get("wsgi.errors")
            if errors is not None:
                errors.write(traceback.format_exc())
            answer = _json(500, {"error": "the chat server failed", "code": "internal", "version": PROTOCOL_VERSION})
        headers = [
            ("Content-Type", answer.content_type),
            ("Content-Length", str(len(answer.body))),
            ("X-Content-Type-Options", "nosniff"),
            *answer.headers,
        ]
        start_response(f"{answer.status} {_REASONS.get(answer.status, '')}".strip(), headers)
        return [answer.body]

    # -- routing ------------------------------------------------------------

    def _route(self, environ: dict) -> _Answer:
        path = environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "GET")
        if not path.startswith(self.prefix + "/"):
            raise HttpError(404, "nothing here", "not_found")
        route = path[len(self.prefix):]
        if route.startswith(_IMAGE_ROUTE):
            _method(method, "GET")
            return self._visitor_image(environ, route[len(_IMAGE_ROUTE):])
        handlers = {
            "/api/visitor/memory": ("POST", self._choose_memory),
            "/api/relay/memory": ("POST", self._relay_memory),
            "/api/visitor/messages": ("POST", self._send_message),
            "/api/visitor/end": ("POST", self._end_chat),
            "/api/visitor/chat": ("GET", self._get_chat),
            "/api/relay/messages": ("GET", self._relay_messages),
            "/api/relay/replies": ("POST", self._relay_reply),
        }
        if route not in handlers:
            raise HttpError(404, "nothing here", "not_found")
        wanted, handler = handlers[route]
        _method(method, wanted)
        caller = environ.get(VERSION_HEADER, "")
        major = protocol_major(caller)
        if major is None:
            raise HttpError(400, "send the header Semagentic-Chat-Server with your protocol version, "
                                 f"such as {PROTOCOL_VERSION}", "version")
        if major != protocol_major(PROTOCOL_VERSION):
            raise HttpError(400, f"protocol {caller} and chat server {PROTOCOL_VERSION} have different major versions",
                            "incompatible_version")
        self.store.delete_old_now_and_then()
        return handler(environ)

    # -- the chat page's endpoints --------------------------------------------

    def _choose_memory(self, environ: dict) -> _Answer:
        account = self._identity(environ).account
        if not account:
            raise HttpError(403, "Sign in to choose memory.", "signin_required")
        body = _body(environ)
        allowed, forget = body.get("allowed"), body.get("forget", False)
        if not isinstance(allowed, bool) or not isinstance(forget, bool) or (allowed and forget):
            raise HttpError(400, "Choose whether to allow memory.", "invalid_memory_choice")
        memory = self.store.choose_memory(account, body.get("token"), allowed, forget)
        if not memory:
            raise HttpError(409, "Memory settings changed. Reload this page.", "memory_changed")
        return _json(200, {"version": PROTOCOL_VERSION, "memory": memory})

    def _send_message(self, environ: dict) -> _Answer:
        body = _body(environ)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise HttpError(400, "the message is empty", "empty_text")
        if len(text) > MAX_MESSAGE_CHARS:
            raise HttpError(413, f"a message may be at most {MAX_MESSAGE_CHARS} characters", "text_too_long")
        chat, headers = self._prepare_message(environ)
        message_id = self.store.add_message(chat, text)
        if message_id is None:
            raise HttpError(409, "Choose whether to allow memory before chatting.", "memory_choice_required")
        return _json(200, {"version": PROTOCOL_VERSION, "id": str(message_id)}, headers)

    def _prepare_message(self, environ):
        identity = self._identity(environ)
        memory = self.store.memory_for(identity.account)
        if memory and memory["allowed"] is None:
            raise HttpError(409, "Choose whether to allow memory before chatting.", "memory_choice_required")
        chat, headers = self._visitor_chat(environ, identity)
        if chat is None:
            self._allow_new_chat(_client_address(environ, self.config.trust_forwarded_for))
            cookie, chat = self.store.new_visitor(identity.account, identity.email)
            headers.append(("Set-Cookie", self._cookie(cookie)))
        self._allow_message(chat)
        return chat, headers

    def _end_chat(self, environ: dict) -> _Answer:
        chat, headers = self._visitor_chat(environ, self._identity(environ))
        message_id = self.store.end_chat(chat) if chat else None
        return _json(200, {"version": PROTOCOL_VERSION, "id": str(message_id) if message_id is not None else None},
                     headers)

    def _get_chat(self, environ: dict, *, activity=None) -> _Answer:
        query = _query(environ)
        after = _after(query)
        identity = self._identity(environ)
        chat, headers = self._visitor_chat(environ, identity)
        watching = chat is not None and activity is not None and "activity" in query
        if chat is None:
            # A browser that has never written has no chat. Nothing is made for it.
            rows = []
        elif after is None:
            rows = self.store.chat_recent(chat, RECENT_ROWS)
        else:
            rows = self._held_open(query, lambda: self.store.chat_after(chat, after, MAX_ROWS_PER_ANSWER),
                                   changed=lambda: watching and activity(chat)[0] != query["activity"][0])
        answer = {"version": PROTOCOL_VERSION, "items": [_item(row) for row in rows]}
        if memory := self.store.memory_for(identity.account):
            answer["memory"] = memory
        if watching:
            answer["activity_id"], answer["activity"] = activity(chat)
        return _json(200, answer)

    def _visitor_image(self, environ: dict, message_id: str) -> _Answer:
        """An image reply's bytes, for its own chat's visitor only.

        An ``<img>`` cannot send the sign-in note, so this checks the cookie
        alone. The chat page's next API request checks the note.
        """
        cookie = _cookie_value(environ.get("HTTP_COOKIE", ""))
        visitor = self.store.visitor_for_cookie(cookie) if cookie else None
        found = (self.store.image(visitor.chat, int(message_id))
                 if visitor and _MESSAGE_ID.fullmatch(message_id) else None)
        if found is None:
            raise HttpError(404, "nothing here", "not_found")
        image_type, data = found
        return _Answer(status=200, body=data, content_type=image_type, headers=[
            ("Cache-Control", "private, max-age=86400"),
            ("Content-Security-Policy", "default-src 'none'"),
        ])

    # -- the relay's endpoints ------------------------------------------------

    def _relay_memory(self, environ: dict) -> _Answer:
        self._check_token(environ)
        body = _body(environ)
        revision, message = body.get("revision"), body.get("message")
        if (not isinstance(revision, str) or not isinstance(message, str) or len(message) > 2000
                or (revision and not re.fullmatch(r"[0-9a-f]{32}", revision))
                or bool(revision) != bool(message.strip())):
            raise HttpError(400, "Invalid memory consent settings.", "invalid_memory_policy")
        self.store.configure_memory(revision, message)
        return _json(200, {"version": PROTOCOL_VERSION})

    def _relay_messages(self, environ: dict) -> _Answer:
        self._check_token(environ)
        query = _query(environ)
        after = _after(query)
        if after is None:
            # The relay's first question: where to start from, with no old chats.
            return _json(200, {"version": PROTOCOL_VERSION, "latest": str(self.store.latest()), "messages": []})
        rows = self._held_open(query, lambda: self.store.visitor_messages_after(after, MAX_ROWS_PER_ANSWER))
        # Read after the rows, so it is never lower than an id it is sent with.
        latest = self.store.latest()
        return _json(200, {
            "version": PROTOCOL_VERSION,
            "latest": str(latest),
            "messages": [_relay_item(row) for row in rows],
        })

    def _relay_reply(self, environ: dict) -> _Answer:
        self._check_token(environ)
        body = _body(environ, MAX_REPLY_BODY_BYTES)
        reply_id, chat = body.get("reply_id"), body.get("chat")
        if not isinstance(reply_id, str) or not _REPLY_ID.fullmatch(reply_id):
            raise HttpError(400, "reply_id must be 1 to 64 letters, digits, _ or -", "bad_reply_id")
        if not isinstance(chat, str) or not _CHAT_ID.fullmatch(chat):
            raise HttpError(400, "chat must be a chat id", "bad_chat")
        in_reply_to = body.get("in_reply_to")
        if in_reply_to is not None and (not isinstance(in_reply_to, str) or not _MESSAGE_ID.fullmatch(in_reply_to)):
            raise HttpError(400, "in_reply_to must be a message id", "bad_in_reply_to")
        content_id = None
        if "content" in body:
            content = body["content"]
            if (not self.interactive_maps or "image" in body or "text" in body
                    or not isinstance(content, dict) or content.get("type") != "mapbox"
                    or not isinstance(content.get("id"), str)
                    or not re.fullmatch(r"m_[a-f0-9]{32}", content["id"])):
                raise HttpError(400, "Unsupported chat content.", "bad_content")
            content_id = content["id"]
            text, image = "Interactive Mapbox map", None
        elif "image" in body:
            if body.get("text", "") != "":
                raise HttpError(400, "a reply is text or one image, not both", "text_and_image")
            text, image = "", _image(body["image"])
        else:
            text, image = body.get("text"), None
            if not isinstance(text, str) or not text.strip():
                raise HttpError(400, "the reply is empty", "empty_text")
            if len(text) > MAX_REPLY_CHARS:
                raise HttpError(413, f"a reply may be at most {MAX_REPLY_CHARS} characters", "text_too_long")
        if not self.store.chat_exists(chat):
            raise HttpError(404, "the chat server has no such chat", "unknown_chat")
        # A transcript of the visitor's speech is an outbound row. It must
        # never reach the workflow again as typed input.
        kind = "speech" if environ.get("semagentic.private") and body.get("visitor_speech") is True else ""
        message_id = self.store.add_reply(reply_id, chat, text, image, content_id=content_id, kind=kind,
                                          in_reply_to=int(in_reply_to) if in_reply_to is not None else None)
        if message_id is None:
            raise HttpError(409, "this chat has ended", "chat_ended")
        return _json(200, {"version": PROTOCOL_VERSION, "id": str(message_id)})

    # -- checks ---------------------------------------------------------------

    def _check_token(self, environ: dict) -> None:
        header = environ.get("HTTP_AUTHORIZATION", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip() or not self.store.token_matches(token.strip()):
            raise HttpError(401, "the chat server token is missing or wrong", "token_refused",
                            [("WWW-Authenticate", "Bearer")])

    def _identity(self, environ: dict) -> Identity:
        """The identity the request's sign-in note names, or no identity when it has none."""
        note = environ.get(IDENTITY_HEADER, "")
        if not note:
            return Identity()
        return read_identity_note(note, self.store.identity_secret(), time.time())

    def _visitor_chat(self, environ: dict, identity: Identity) -> Tuple[Optional[str], List[Tuple[str, str]]]:
        """The chat the request's cookie opens, and the headers the answer must carry.

        The chat is ``None`` for no cookie, or one the chat server does not know.
        A chat that started with another identity is ended and its cookie
        cleared, so the visitor's next message starts a new chat.
        """
        cookie = _cookie_value(environ.get("HTTP_COOKIE", ""))
        visitor = self.store.visitor_for_cookie(cookie) if cookie else None
        if visitor is None:
            return None, []
        if visitor.account != identity.account:
            self.store.end_chat(visitor.chat)
            return None, [("Set-Cookie", self._cookie("", max_age=0))]
        return visitor.chat, []

    def _allow_message(self, chat: str) -> None:
        times = self.store.recent_message_times(chat, 60)
        if len(times) >= self.config.messages_per_minute:
            # Until the oldest of them is a minute old, and the visitor may send one more.
            oldest = datetime.strptime(times[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            wait = max(1, int(60 - (datetime.now(timezone.utc) - oldest).total_seconds()) + 1)
            raise HttpError(429, "too many messages; wait a moment", "too_many_messages",
                            [("Retry-After", str(wait))])

    def _allow_new_chat(self, address: str) -> None:
        now = time.monotonic()
        with self._new_chats_lock:
            opened = self._new_chats[address]
            while opened and opened[0] <= now - 3600:
                opened.popleft()
            if len(opened) >= self.config.new_chats_per_hour:
                wait = int(opened[0] + 3600 - now) + 1
                raise HttpError(429, "too many new chats from this address; try again later", "too_many_chats",
                                [("Retry-After", str(wait))])
            opened.append(now)

    def _cookie(self, value: str, max_age: Optional[int] = None) -> str:
        age = self.config.retention_days * 24 * 3600 if max_age is None else max_age
        path = self.prefix or "/"
        return f"{COOKIE_NAME}={value}; Path={path}; Max-Age={age}; HttpOnly; Secure; SameSite=Lax"

    def _held_open(self, query: dict, look: Callable[[], List[Row]], *, changed=None) -> List[Row]:
        """Wait for rows or a change in the viewer's transient activity."""
        wait = min(_wait(query), self.config.max_wait)
        rows = look()
        if rows or wait <= 0 or not self._held.acquire(blocking=False):
            return rows
        try:
            deadline = time.monotonic() + wait
            while not rows:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                # Woken by a write in this process; another process's write is
                # seen within the second.
                with self.store.changed:
                    if changed and changed():
                        break
                    self.store.changed.wait(timeout=min(1.0, remaining))
                rows = look()
            return rows
        finally:
            self._held.release()


# -- helpers --------------------------------------------------------------------

def _method(method: str, wanted: str) -> None:
    if method != wanted:
        raise HttpError(405, f"use {wanted}", "method_not_allowed", [("Allow", wanted)])


def _body(environ: dict, limit: int = MAX_BODY_BYTES) -> dict:
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        raise HttpError(400, "the request's length is not a number", "bad_length")
    if length > limit:
        raise HttpError(413, "the request is too large", "body_too_large")
    raw = environ["wsgi.input"].read(length) if length > 0 else b""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HttpError(400, "the request body is not JSON", "bad_json")
    if not isinstance(body, dict):
        raise HttpError(400, "the request body is not a JSON object", "bad_json")
    return body


def _image(value) -> Tuple[str, bytes, str]:
    """A reply's image as ``(type, bytes, what it shows)``, or the error that says what is wrong with it.

    The bytes must be the type they are called, because the chat server serves
    them under that type.
    """
    if not isinstance(value, dict):
        raise HttpError(400, "image must be an object", "bad_image")
    image_type, data, alt = value.get("type"), value.get("data"), value.get("alt", "")
    if image_type not in IMAGE_TYPES:
        raise HttpError(400, "an image is PNG, JPEG, WebP or GIF", "bad_image_type")
    if not isinstance(data, str) or not isinstance(alt, str):
        raise HttpError(400, "an image's data and alt must be text", "bad_image")
    if len(alt) > MAX_ALT_CHARS:
        raise HttpError(413, f"an image's alt may be at most {MAX_ALT_CHARS} characters", "alt_too_long")
    if len(data) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
        raise HttpError(413, f"an image may be at most {MAX_IMAGE_BYTES} bytes", "image_too_large")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HttpError(400, "an image's data must be base64", "bad_image")
    if len(raw) > MAX_IMAGE_BYTES:
        raise HttpError(413, f"an image may be at most {MAX_IMAGE_BYTES} bytes", "image_too_large")
    if _sniff(raw) != image_type:
        raise HttpError(400, f"the image's bytes are not {image_type}", "bad_image")
    return image_type, raw, alt


def _sniff(data: bytes) -> Optional[str]:
    """The type of image ``data`` holds, from its first bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _query(environ: dict) -> dict:
    return parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True)


def _after(query: dict) -> Optional[int]:
    values = query.get("after")
    if values is None:
        return None
    if len(values) != 1 or not _MESSAGE_ID.fullmatch(values[0]):
        raise HttpError(400, "after must be a message id", "bad_after")
    return int(values[0])


def _wait(query: dict) -> int:
    values = query.get("wait")
    if values is None:
        return 0
    if len(values) != 1 or not values[0].isdigit():
        raise HttpError(400, "wait must be a whole number of seconds", "bad_wait")
    return min(int(values[0]), MAX_WAIT_SECONDS)


def _cookie_value(header: str, name: str = COOKIE_NAME) -> str:
    try:
        cookies = SimpleCookie()
        cookies.load(header)
    except CookieError:
        return ""
    morsel = cookies.get(name)
    return morsel.value if morsel is not None else ""


def _client_address(environ: dict, trust_forwarded_for: bool) -> str:
    if trust_forwarded_for:
        forwarded = [part.strip() for part in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
        if forwarded:
            return forwarded[-1]
    return environ.get("REMOTE_ADDR", "")


def _item(row: Row) -> dict:
    if row.ended:
        return {"id": str(row.id), "type": "end"}
    item = {
        "id": str(row.id),
        "from": "visitor" if row.direction == "in" or row.kind == "speech" else "agent",
        "text": row.text,
        "at": row.created_at,
    }
    if row.image_type:
        # The page loads the image from api/visitor/images/<id>.
        item["image"] = {"alt": row.alt}
    if row.content_id:
        item["content"] = {"type": "mapbox", "id": row.content_id}
    return item


def _relay_item(row: Row) -> dict:
    if row.kind in ("memory_off", "memory_forget"):
        return {"id": str(row.id), "chat": row.chat, "type": row.kind, "account": row.name,
                "revision": row.text}
    if row.ended:
        return {"id": str(row.id), "chat": row.chat, "type": "end"}
    return {"id": str(row.id), "chat": row.chat, "name": row.name, "text": row.text,
            **({"type": "call"} if row.kind == "call" else {}),
            **({"memory_consent": row.memory_consent} if row.memory_consent else {}),
            "account": row.account, "email": row.email}


def _json(status: int, data: dict, headers: Optional[List[Tuple[str, str]]] = None) -> _Answer:
    return _Answer(
        status=status,
        body=json.dumps(data).encode("utf-8"),
        content_type="application/json; charset=utf-8",
        headers=[("Cache-Control", "no-store"), *(headers or [])],
    )


def read_identity_note(note: str, secret: Optional[str], now: float) -> Identity:
    """The identity a signed note names, or the ``HttpError`` that refuses it.

    A note is ``<payload>.<signature>``, both base64url. The payload is JSON:
    ``{"sub": "<account id>", "email": "<address>", "exp": <unix seconds>}``.
    The signature is HMAC-SHA256 of the payload's base64url text, keyed with
    the identity secret as UTF-8. A note is refused when the chat server has no
    secret, the signature does not match, the payload is malformed, or it has
    expired.
    """
    if secret is None:
        raise HttpError(403, "this chat server has no identity secret, so it cannot check sign-in notes",
                        "no_identity_secret")
    refused = ("the page's sign-in note was refused; reload the page", "identity_refused")
    payload_text, dot, signature_text = note.partition(".")
    if (len(note) > MAX_IDENTITY_NOTE_CHARS or not dot
            or not _BASE64URL.fullmatch(payload_text) or not _BASE64URL.fullmatch(signature_text)):
        raise HttpError(403, *refused)
    signature = hmac.new(secret.encode("utf-8"), payload_text.encode("ascii"), hashlib.sha256).digest()
    try:
        matches = hmac.compare_digest(signature, _unbase64url(signature_text))
        payload = json.loads(_unbase64url(payload_text).decode("utf-8")) if matches else None
    except (binascii.Error, ValueError):
        raise HttpError(403, *refused)
    if not isinstance(payload, dict):
        raise HttpError(403, *refused)
    account, email, expires = payload.get("sub"), payload.get("email"), payload.get("exp")
    if (not _identity_text(account, MAX_ACCOUNT_CHARS) or not account
            or not _identity_text(email, MAX_EMAIL_CHARS)
            or isinstance(expires, bool) or not isinstance(expires, (int, float))):
        raise HttpError(403, *refused)
    if expires <= now:
        raise HttpError(403, "the page's sign-in note has expired; reload the page", "identity_expired")
    return Identity(account, email)


def _unbase64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _identity_text(value: object, limit: int) -> bool:
    """Whether ``value`` is text of at most ``limit`` characters with no control characters."""
    return isinstance(value, str) and len(value) <= limit and not _CONTROL.search(value)


def protocol_major(version: object) -> Optional[int]:
    """The major number of a protocol version such as ``0.1.0``, or ``None`` if it is not one."""
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    return int(match.group(1)) if match else None


def check_public_url(url: str) -> str:
    """The chat server's public address as ``https://host``, or ``ValueError`` saying what is wrong with it.

    The same rule a Semagentic install applies to the chat server address it is
    given, so an address the chat server reports is one an install takes: HTTPS
    on port 443, not ``localhost``, and nothing but the site's own address.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as e:
        raise ValueError(f"the public address is not a web address: {e}") from e
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        raise ValueError("the public address must start with https://")
    if port not in (None, 443):
        raise ValueError("the public address must be on port 443, the one a Semagentic install connects to")
    if host == "localhost" or _is_loopback(host):
        raise ValueError("the public address must not be localhost: a Semagentic install reaches the chat server "
                         "through its egress proxy, which cannot reach this machine's own address")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path.strip("/"):
        raise ValueError("the public address is the site's address alone, such as https://shop.example")
    return "https://" + (f"[{host}]" if ":" in host else host)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
