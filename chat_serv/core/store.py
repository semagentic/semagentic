"""The chat server's database: every message and reply, and which chat each visitor's cookie opens.

One SQLite file. Every message a visitor sends, and every reply the workflow
sends back, is one row of the ``messages`` table. Each row has a message id
from one counter shared by every chat, and the chat id of the chat it belongs
to. A reply is text, or one image, whose bytes are kept in its row. Each
visitor's row records the store account the chat started with, if any, so a
chat keeps one identity for its whole life.

The message ids keep three rules, which the relay depends on:

1. They only go up. SQLite's ``AUTOINCREMENT`` gives each new row a higher id.
2. They are never reused, even after old rows are deleted. ``AUTOINCREMENT``
   remembers the highest id it has given out in ``sqlite_sequence``, and that
   is what ``latest`` reports.
3. A row never appears after a higher id has been returned. Every write takes
   SQLite's write lock first (``BEGIN IMMEDIATE``), so rows are written one at
   a time, and each is committed before the next gets its id. This holds
   across processes too, because the lock is on the file.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat        TEXT NOT NULL,
    direction   TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    name        TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL,
    reply_id    TEXT UNIQUE,
    created_at  TEXT NOT NULL,
    image_type  TEXT,
    image       BLOB,
    alt         TEXT NOT NULL DEFAULT '',
    ended       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages (chat, id);
CREATE INDEX IF NOT EXISTS messages_by_direction ON messages (direction, id);
CREATE TABLE IF NOT EXISTS visitors (
    cookie_hash TEXT PRIMARY KEY,
    chat        TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    account     TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS memory_policy (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    revision TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_choices (
    account TEXT PRIMARY KEY,
    revision TEXT NOT NULL,
    allowed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS service_token (
    token_hash  TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_secret (
    secret      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""

# How often old chats are looked for, at most.
_RETENTION_CHECK_SECONDS = 3600.0


@dataclass(frozen=True)
class Row:
    """One message or reply, as the chat server keeps it."""

    id: int
    chat: str
    direction: str
    name: str
    text: str
    created_at: str
    # The image's type, on a reply that is an image, and what it shows.
    image_type: Optional[str] = None
    alt: str = ""
    ended: bool = False
    # The store account and email the chat started with, on a visitor's
    # message read for the relay. Empty for a visitor who was not logged in.
    account: str = ""
    email: str = ""
    content_id: str = ""
    kind: str = ""
    memory_consent: str = ""


@dataclass(frozen=True)
class Visitor:
    """The chat a visitor's cookie opens, and the store account it started with."""

    chat: str
    account: str
    email: str


class Store:
    """The chat server's SQLite file, opened once per thread."""

    def __init__(self, path: str, *, retention_days: int = 30):
        self.path = path
        self.retention_days = retention_days
        self._local = threading.local()
        # Held around every write in this process, beside SQLite's own lock,
        # so threads here queue for it rather than meet a busy database.
        self._write_lock = threading.Lock()
        # Notified after every write, so a request held open for new rows
        # wakes when one arrives. Another process's write is seen by the
        # held request's next look, within a second.
        self.changed = threading.Condition()
        self._next_retention = 0.0
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # ``executescript`` commits by itself, so it runs outside a transaction of ours.
        with self._write_lock:
            self._db().executescript(SCHEMA)
        with self._write() as db:
            columns = {column[1] for column in db.execute("PRAGMA table_info(messages)")}
            if "memory_consent" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN memory_consent TEXT NOT NULL DEFAULT ''")
            if "ended" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN ended INTEGER NOT NULL DEFAULT 0")
            if "content_id" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN content_id TEXT")
            if "kind" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS messages_by_content ON messages(content_id) "
                       "WHERE content_id IS NOT NULL")
            visitor_columns = {column[1] for column in db.execute("PRAGMA table_info(visitors)")}
            for column in ("account", "email"):
                if column not in visitor_columns:
                    db.execute(f"ALTER TABLE visitors ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")

            db.execute("CREATE INDEX IF NOT EXISTS visitors_by_account ON visitors(account)")

    # -- visitor memory -----------------------------------------------------

    def configure_memory(self, revision: str, message: str) -> None:
        """Only the serving workflow can change the policy. A new revision needs a new decision."""
        with self._write() as db:
            previous = db.execute("SELECT revision, message FROM memory_policy").fetchone()
            if previous == (revision, message):
                return
            if revision:
                # Keep decisions if the workflow temporarily disabled the same notice.
                if previous and previous[0] == revision:
                    db.execute("DELETE FROM memory_choices")
                else:
                    db.execute("DELETE FROM memory_choices WHERE revision != ?", (revision,))
            if revision or (previous and previous[0]):
                self._end_signed_in_chats(db)
            db.execute("INSERT OR REPLACE INTO memory_policy VALUES (1, ?, ?)", (revision, message))

    def memory_for(self, account: str) -> Optional[dict]:
        """The decision and a token for the signed-in account and the exact text shown."""
        if not account:
            return None
        row = self._db().execute(
            "SELECT p.revision, message, allowed FROM memory_policy p LEFT JOIN memory_choices c "
            "ON c.account=? AND c.revision=p.revision WHERE p.revision != ''", (account,)).fetchone()
        if not row:
            return None
        revision, message, allowed = row
        return {"message": message, "allowed": None if allowed is None else bool(allowed),
                "token": _hash(f"{revision}:{allowed}:{_hash(message)}:{account}")}

    def choose_memory(self, account: str, token: str, allowed: bool, forget: bool) -> Optional[dict]:
        """Serialize a change with text and call markers, including other tabs on this account."""
        with self._write() as db:
            current = self.memory_for(account)
            if not current or token != current["token"]:
                return None
            if allowed != current["allowed"] or forget:
                if current["allowed"] is not None:
                    self._end_signed_in_chats(db, account)
                db.execute("INSERT OR REPLACE INTO memory_choices SELECT ?, revision, ? FROM memory_policy",
                           (account, int(allowed)))
                if not allowed and (current["allowed"] or forget):
                    # This control row has no visitor chat. Deliver even if all old chats have expired.
                    db.execute("UPDATE messages SET memory_consent='' WHERE memory_consent!='' AND chat IN "
                               "(SELECT chat FROM visitors WHERE account=?)", (account,))
                    db.execute("INSERT INTO messages (chat, direction, name, text, created_at, ended, kind) "
                               "SELECT ?, 'in', ?, revision, ?, 1, ? FROM memory_policy",
                               ("memory_" + secrets.token_hex(8), account, _now(),
                                "memory_forget" if forget else "memory_off"))
            return self.memory_for(account)

    @staticmethod
    def _end_signed_in_chats(db, account=None):
        # End each open conversation before its next turn can run with different permissions.
        db.execute("INSERT INTO messages (chat, direction, text, created_at, ended) "
                   "SELECT v.chat, 'in', '', ?, 1 FROM visitors v "
                   "WHERE v.account!='' AND (? IS NULL OR v.account=?) AND "
                   "(SELECT ended FROM messages m WHERE m.chat=v.chat AND direction='in' "
                   "ORDER BY id DESC LIMIT 1)=0", (_now(), account, account))

    # -- the chat server token ----------------------------------------------

    def make_token(self) -> str:
        """Make a new chat server token and return it. It replaces the old one, which stops working."""
        token = secrets.token_urlsafe(32)
        with self._write() as db:
            db.execute("DELETE FROM service_token")
            db.execute("INSERT INTO service_token (token_hash, created_at) VALUES (?, ?)",
                       (_hash(token), _now()))
        return token

    def token_matches(self, token: str) -> bool:
        wanted = _hash(token)
        stored = [row[0] for row in self._db().execute("SELECT token_hash FROM service_token")]
        # Compared one by one in constant time, so the answer's timing says
        # nothing about how much of a guess was right.
        return any(hmac.compare_digest(wanted, value) for value in stored)

    def has_token(self) -> bool:
        return self._db().execute("SELECT 1 FROM service_token LIMIT 1").fetchone() is not None

    # -- the identity secret ---------------------------------------------------

    def make_identity_secret(self) -> str:
        """Make a new identity secret and return it. It replaces the old one, so notes signed with that fail.

        It is kept as it is, not hashed, because checking a note's signature needs it.
        """
        secret = secrets.token_urlsafe(32)
        with self._write() as db:
            db.execute("DELETE FROM identity_secret")
            db.execute("INSERT INTO identity_secret (secret, created_at) VALUES (?, ?)", (secret, _now()))
        return secret

    def identity_secret(self) -> Optional[str]:
        row = self._db().execute("SELECT secret FROM identity_secret LIMIT 1").fetchone()
        return row[0] if row else None

    # -- visitors ------------------------------------------------------------

    def visitor_for_cookie(self, cookie: str) -> Optional[Visitor]:
        row = self._db().execute("SELECT chat, account, email FROM visitors WHERE cookie_hash = ?",
                                 (_hash(cookie),)).fetchone()
        return Visitor(*row) if row else None

    def new_visitor(self, account: str = "", email: str = "") -> Tuple[str, str]:
        """Make a chat for a new visitor, logged in to ``account`` or not.

        Returns the cookie, which is the secret, and the chat id, which is not.
        """
        cookie = "s_" + secrets.token_urlsafe(24)
        chat = "c_" + secrets.token_hex(8)
        with self._write() as db:
            db.execute("INSERT INTO visitors (cookie_hash, chat, created_at, account, email) VALUES (?, ?, ?, ?, ?)",
                       (_hash(cookie), chat, _now(), account, email))
        return cookie, chat

    def chat_exists(self, chat: str) -> bool:
        """Whether a visitor has this chat, or has written in it."""
        return self._db().execute(
            "SELECT 1 FROM visitors WHERE chat = ? UNION ALL SELECT 1 FROM messages WHERE chat = ? LIMIT 1",
            (chat, chat)).fetchone() is not None

    # -- messages ------------------------------------------------------------

    def add_message(self, chat: str, text: str, name: str = "", *, kind: str = "") -> Optional[int]:
        """Write a visitor's message. Returns its message id."""
        with self._write() as db:
            choice = db.execute(
                "SELECT revision, allowed FROM visitors JOIN memory_policy ON revision!='' "
                "LEFT JOIN memory_choices USING (account, revision) WHERE chat=? AND account!=''", (chat,)).fetchone()
            if choice and choice[1] is None:
                return None
            consent = choice[0] if choice and choice[1] else ""
            cursor = db.execute(
                "INSERT INTO messages (chat, direction, name, text, created_at, kind, memory_consent) "
                "VALUES (?, 'in', ?, ?, ?, ?, ?)", (chat, name, text, _now(), kind, consent))
            return int(cursor.lastrowid)

    def end_chat(self, chat: str) -> Optional[int]:
        """Record the end in the same stream as messages, or return the existing end id."""
        with self._write() as db:
            last = db.execute(
                "SELECT id, ended FROM messages WHERE chat = ? AND direction = 'in' ORDER BY id DESC LIMIT 1",
                (chat,)).fetchone()
            if last is None:
                return None
            if last[1]:
                return int(last[0])
            cursor = db.execute(
                "INSERT INTO messages (chat, direction, text, created_at, ended) VALUES (?, 'in', '', ?, 1)",
                (chat, _now()))
            return int(cursor.lastrowid)

    def ended_since(self, chat: str, message_id: int) -> bool:
        return self._db().execute(
            "SELECT 1 FROM messages WHERE chat = ? AND ended AND id >= ? LIMIT 1",
            (chat, message_id)).fetchone() is not None

    def add_reply(self, reply_id: str, chat: str, text: str,
                  image: Optional[Tuple[str, bytes, str]] = None, *,
                  in_reply_to: Optional[int] = None, content_id: Optional[str] = None, kind: str = "") -> Optional[int]:
        """Write a reply, find it by ``reply_id``, or return ``None`` for an ended chat.

        ``image`` is ``(type, bytes, what it shows)``, for a reply that is an image.
        """
        image_type, data, alt = image if image is not None else (None, None, "")
        with self._write() as db:
            row = db.execute("SELECT id FROM messages WHERE reply_id = ?", (reply_id,)).fetchone()
            if row:
                return int(row[0])
            last = db.execute(
                "SELECT id, ended FROM messages WHERE chat = ? AND direction = 'in' ORDER BY id DESC LIMIT 1",
                (chat,)).fetchone()
            if last and last[1]:
                return None
            # A reply to an old prompt can arrive after the next conversation starts.
            if last and in_reply_to is not None and in_reply_to < last[0] and self.ended_since(chat, in_reply_to):
                return None
            cursor = db.execute(
                "INSERT INTO messages (chat, direction, text, reply_id, created_at, image_type, image, alt, content_id, kind) "
                "VALUES (?, 'out', ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat, text, reply_id, _now(), image_type, data, alt, content_id, kind))
            return int(cursor.lastrowid)

    def owns_content(self, chat: str, content_id: str) -> bool:
        """End markers invalidate prior publications even when the browser keeps its cookie."""
        return self._db().execute(
            "SELECT 1 FROM messages m WHERE content_id=? AND chat=? AND direction='out' "
            "AND NOT EXISTS (SELECT 1 FROM messages WHERE chat=m.chat AND ended AND id>m.id)",
            (content_id, chat)).fetchone() is not None

    def image(self, chat: str, message_id: int) -> Optional[Tuple[str, bytes]]:
        """The type and bytes of an image reply in ``chat``, or ``None`` if the chat has no such image."""
        row = self._db().execute(
            "SELECT image_type, image FROM messages WHERE id = ? AND chat = ? AND image_type IS NOT NULL",
            (message_id, chat)).fetchone()
        return (row[0], bytes(row[1])) if row else None

    def latest(self) -> int:
        """The highest message id given out, to any row, including rows since deleted."""
        row = self._db().execute("SELECT seq FROM sqlite_sequence WHERE name = 'messages'").fetchone()
        return int(row[0]) if row else 0

    def visitor_messages_after(self, after: int, limit: int) -> List[Row]:
        """Visitors' messages from every chat with an id greater than ``after``, oldest first.

        Each carries the store account and email its chat started with.
        """
        query = ("SELECT m.id, m.chat, m.direction, m.name, m.text, m.created_at, m.image_type, m.alt, m.ended, "
                 "COALESCE(v.account, ''), COALESCE(v.email, ''), m.kind, m.memory_consent "
                 "FROM messages m LEFT JOIN visitors v ON v.chat = m.chat "
                 "WHERE m.direction = 'in' AND m.id > ? ORDER BY m.id LIMIT ?")
        return [Row(*row[:8], ended=bool(row[8]), account=row[9], email=row[10], kind=row[11], memory_consent=row[12])
                for row in self._db().execute(query, (after, limit))]

    def chat_after(self, chat: str, after: int, limit: int) -> List[Row]:
        """One chat's rows, both ways, with an id greater than ``after``, oldest first."""
        return self._rows("WHERE chat = ? AND id > ? ORDER BY id LIMIT ?", (chat, after, limit))

    def chat_recent(self, chat: str, limit: int) -> List[Row]:
        """One chat's last ``limit`` rows, oldest first."""
        rows = self._rows("WHERE chat = ? ORDER BY id DESC LIMIT ?", (chat, limit))
        return list(reversed(rows))

    def recent_message_times(self, chat: str, seconds: int) -> List[str]:
        """When this chat's visitor sent each message in the last ``seconds``, oldest first."""
        since = _stamp(datetime.now(timezone.utc) - timedelta(seconds=seconds))
        return [row[0] for row in self._db().execute(
            "SELECT created_at FROM messages WHERE chat = ? AND direction = 'in' AND NOT ended "
            "AND created_at > ? ORDER BY id",
            (chat, since))]

    # -- keeping chats for a while, and no longer ------------------------------

    def delete_old(self) -> None:
        """Delete rows older than the retention period, and visitors left with no rows."""
        cutoff = _stamp(datetime.now(timezone.utc) - timedelta(days=self.retention_days))
        with self._write() as db:
            db.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
            db.execute("DELETE FROM visitors WHERE created_at < ? AND chat NOT IN (SELECT chat FROM messages)",
                       (cutoff,))

    def delete_old_now_and_then(self) -> None:
        """Delete old rows, at most once an hour."""
        now = time.monotonic()
        if now < self._next_retention:
            return
        self._next_retention = now + _RETENTION_CHECK_SECONDS
        self.delete_old()

    # -- inside ------------------------------------------------------------

    def _rows(self, where: str, params: tuple) -> List[Row]:
        # Never the image's bytes: a listing names an image, and the page loads it apart.
        query = ("SELECT id, chat, direction, name, text, created_at, image_type, alt, ended, content_id, kind "
                 "FROM messages " + where)
        return [Row(*row[:8], ended=bool(row[8]), content_id=row[9] or "", kind=row[10])
                for row in self._db().execute(query, params)]

    def _db(self) -> sqlite3.Connection:
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA busy_timeout = 10000")
            self._local.db = db
        return db

    def _write(self):
        return _Write(self)


class _Write:
    """One write transaction: this process's lock, then SQLite's, then commit and wake held requests."""

    def __init__(self, store: Store):
        self.store = store

    def __enter__(self) -> sqlite3.Connection:
        self.store._write_lock.acquire()
        db = self.store._db()
        try:
            db.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.store._write_lock.release()
            raise
        return db

    def __exit__(self, kind, value, traceback) -> None:
        db = self.store._db()
        try:
            db.execute("ROLLBACK" if kind else "COMMIT")
        finally:
            self.store._write_lock.release()
        if not kind:
            with self.store.changed:
                self.store.changed.notify_all()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> str:
    return _stamp(datetime.now(timezone.utc))


def _stamp(value: datetime) -> str:
    """A UTC time as ``2026-11-26T18:04:11Z``, which sorts as text in time order."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
