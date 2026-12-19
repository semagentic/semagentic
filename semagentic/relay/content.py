"""Read-only built-in chat content transport, separate from the durable message cursor."""

from __future__ import annotations

import json
import re
import threading

from ..runtime.errors import ProviderError
from .channel_http import private_chat_http
from .plugins.chat_server import VERSION_HEADER, PROTOCOL_VERSION


class ContentRelay:
    def __init__(self, socket_path: str, emit, stopping: threading.Event):
        self.http = private_chat_http(socket_path)
        self.emit = emit
        self.stopping = stopping
        self.thread = threading.Thread(target=self.poll, name="chat-content", daemon=True)
        self.thread.start()

    def request(self, method, body=None):
        return self.http(method=method, url="/relay/content", headers={VERSION_HEADER: PROTOCOL_VERSION},
                         body=body, timeout=25 if method == "GET" else 5, max_bytes=2048)

    def poll(self):
        while not self.stopping.is_set():
            try:
                item = json.loads(self.request("GET").body)
                if self.stopping.is_set():
                    return
                if (isinstance(item, dict) and isinstance(item.get("chat"), str)
                        and re.fullmatch(r"c_[a-f0-9]{16}", item["chat"])
                        and isinstance(item.get("request"), str) and re.fullmatch(r"[a-f0-9]{32}", item["request"])
                        and isinstance(item.get("tile", ""), str) and len(item.get("tile", "")) <= 40
                        and isinstance(item.get("id"), str) and re.fullmatch(r"m_[a-f0-9]{32}", item["id"])):
                    self.emit({"type": "content_request", "request": item["request"],
                               "tile": item.get("tile", ""),
                               "conversation": "~" + item["chat"], "id": item["id"], "unlogged": True})
                else:
                    self.stopping.wait(0.2)
            except (ProviderError, ValueError, RecursionError):
                self.stopping.wait(1)

    def answer(self, frame: dict):
        if not self.stopping.is_set():
            try:
                self.request("POST", {"request": frame["request"], "chat": frame["conversation"][1:],
                                      "id": frame["id"], "result": frame["result"]})
            except ProviderError:
                # The visitor's bounded wait reports a timeout even if this relay stops.
                pass
