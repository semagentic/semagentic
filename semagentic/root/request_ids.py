"""The rid: the number root gives each request that comes in from outside.

A request from outside is a visitor's message on any channel, or a request from
the editor page. Root numbers it when it arrives, and every frame sent while
handling it carries that number, on every hop and in every log. A frame that
no outside request caused, such as the teardown of a conversation that went
idle, carries none.

The numbers count up across the whole project and are saved as they are
given, so no two requests share one: not across conversations, not across a
freeze, and not across a restart of the server. That is what lets one number
find the same request in root's log and in a conversation's log.

Matching a reply to its request on one hop is not the rid's job. A page
matches its replies by the ``id`` it put on the request, and a child
supervisor matches root's answers by the ``id`` on ``root_request``.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

# Beside the project's other state, in ``.semagentic/``.
REQUEST_ID_FILE = "request_id"


class RequestIds:
    """Hands out rids, and saves the last one given before returning it."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._last = self._read()

    def _read(self) -> int:
        try:
            return max(0, int(self._path.read_text(encoding="utf-8").strip() or 0))
        except (OSError, ValueError):
            return 0

    def next(self) -> int:
        """The next rid. Saved first, so a crash cannot hand it out again."""
        with self._lock:
            self._last += 1
            temporary = self._path.with_name(self._path.name + ".tmp")
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_bytes(f"{self._last}\n".encode("ascii"))
                os.replace(temporary, self._path)
            except OSError:
                # The number is still unique for as long as this process
                # runs. Refusing the request over a file that could not be
                # written would cost the user more than a repeat after a
                # restart would.
                pass
            return self._last
