"""Transient viewer reads over the private relay socket. SQLite holds references only."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import secrets
import threading
import time

from .app import HttpError


@dataclass
class Read:
    chat: str
    content_id: str
    sent: bool = False
    answer: dict | None = None


class ContentRequests:
    def __init__(self):
        self.changed = threading.Condition()
        self.reads: dict[str, Read] = {}
        self.recent: deque[tuple[float, str]] = deque()

    def load(self, chat: str, content_id: str) -> dict:
        with self.changed:
            now = time.monotonic()
            while self.recent and self.recent[0][0] <= now - 60:
                self.recent.popleft()
            if (len(self.reads) >= 4 or len(self.recent) >= 60
                    or sum(owner == chat for _, owner in self.recent) >= 12):
                raise HttpError(429, "Please wait before opening another map.", "map_limit")
            self.recent.append((now, chat))
            key = secrets.token_hex(16)
            read = self.reads[key] = Read(chat, content_id)
            self.changed.notify_all()
            try:
                if not self.changed.wait_for(lambda: read.answer is not None, timeout=28):
                    raise HttpError(503, "Map request timed out. Please try again.", "map_timeout")
                if not read.answer:
                    raise HttpError(404, "Map unavailable. Ask for a new route or a static map.", "map_unavailable")
                return read.answer
            finally:
                del self.reads[key]

    def take(self) -> dict:
        with self.changed:
            self.changed.wait_for(lambda: any(not r.sent for r in self.reads.values()), timeout=20)
            for key, read in self.reads.items():
                if not read.sent:
                    read.sent = True
                    return {"request": key, "chat": read.chat, "id": read.content_id}
            return {}

    def complete(self, body: dict) -> None:
        with self.changed:
            key = body.get("request")
            read = self.reads.get(key) if isinstance(key, str) else None
            if (read and read.sent and read.answer is None and body.get("chat") == read.chat
                    and body.get("id") == read.content_id and isinstance(body.get("result"), dict)):
                read.answer = body["result"]
                self.changed.notify_all()
