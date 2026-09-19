"""Drain relay stdout events into the supervisor."""

from __future__ import annotations

import threading
from typing import Callable, IO, Optional

from ..logger import log_message
from ..relay.protocol import decode_frame
from ..runtime.errors import TransportError

_SUPERVISOR = "super"
_RELAY = "relay"


class RelayEvents:
    """Reads one relay's stdout until EOF and calls ``on_event`` for each frame."""

    def __init__(self, stream: Optional[IO[str]], on_event: Callable[[dict], None]):
        self._stream = stream
        self._on_event = on_event
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._stream is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="relay-events", daemon=True)
        self._thread.start()

    def join(self, timeout: float = 2.0) -> None:
        if self._thread is None:
            return
        thread, self._thread = self._thread, None
        thread.join(timeout)

    def _run(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            for raw in stream:
                if not raw.strip():
                    continue
                event = decode_frame(raw)
                log_message(_RELAY, _SUPERVISOR, event, "receive")
                self._on_event(event)
        except TransportError as error:
            self._on_event({"type": "fatal", "error": str(error)})
        except OSError:
            return
