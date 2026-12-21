"""Transient viewer reads over the private relay socket. SQLite holds references only."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import secrets
import threading
import time

from ..core.app import HttpError


@dataclass
class Read:
    chat: str
    content_id: str
    tile: str = ""
    sent: bool = False
    answer: dict | None = None


class ContentRequests:
    def __init__(self):
        self.changed = threading.Condition()
        self.reads: dict[str, Read] = {}
        self.recent: deque[tuple[float, str]] = deque()
        self.tiles: deque[tuple[float, str]] = deque()

    def load(self, chat: str, content_id: str, *, tile: str = "") -> dict:
        with self.changed:
            now = time.monotonic()
            recent, total, per_chat = (self.tiles, 600, 180) if tile else (self.recent, 60, 12)
            while recent and recent[0][0] <= now - 60:
                recent.popleft()
            if (sum(bool(r.tile) == bool(tile) for r in self.reads.values()) >= (8 if tile else 4)
                    or len(recent) >= total or sum(owner == chat for _, owner in recent) >= per_chat):
                raise HttpError(429, "Map request limit reached. Please try again shortly.", "map_limit")
            recent.append((now, chat))
            key = secrets.token_hex(16)
            read = self.reads[key] = Read(chat, content_id, tile)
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
                    return {"request": key, "chat": read.chat, "id": read.content_id, "tile": read.tile}
            return {}

    def complete(self, body: dict) -> None:
        with self.changed:
            key = body.get("request")
            read = self.reads.get(key) if isinstance(key, str) else None
            if (read and read.sent and read.answer is None and body.get("chat") == read.chat
                    and body.get("id") == read.content_id and isinstance(body.get("result"), dict)):
                read.answer = body["result"]
                self.changed.notify_all()
