"""Draining a child process's log stream into this process's log.

A child started by the supervisor writes its entries as JSON lines on stderr
(:func:`semagentic.logger.force_stream_output`); this reads them and writes
them here. That is the whole of the mechanism, and it is what makes the
supervisor the only process appending to the log file.

Two properties are worth stating, because both are the reason this is a thread
rather than a read in the main loop:

* **It must not gate the child.** stderr is a pipe with a fixed buffer. A
  parent that only drains between requests would let a chatty child fill that
  buffer and block on its next log line — in the middle of a turn, on a path
  that exists to observe the turn.
* **It must outlive the last frame.** The entries explaining why a session
  ended badly are written on the way out, so the drain is joined after the
  child is gone rather than stopped with it (§3.5, teardown in strict reverse).
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Callable, IO, Optional

from ..logger import write_entry


class LogDrain:
    """Reads one child's stderr until EOF, writing what it finds to the log."""

    def __init__(
        self,
        stream: Optional[IO[str]],
        *,
        name: str,
        write: Optional[Callable[[dict], None]] = None,
    ):
        self._stream = stream
        self._name = name
        self._write = write or write_entry
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._stream is None or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name=f"log-drain-{self._name}", daemon=True
        )
        self._thread.start()

    def join(self, timeout: float = 2.0) -> None:
        """Wait for EOF on the child's stderr.

        Called after the child has been stopped, so EOF is already on its way.
        The timeout is a bound on a wedged child, not an expectation.
        """
        if self._thread is None:
            return
        thread, self._thread = self._thread, None
        thread.join(timeout)

    def _run(self) -> None:
        stream = self._stream
        if stream is None:  # pragma: no cover - start() guarantees otherwise
            return
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    return
                line = raw.strip()
                if line:
                    self._forward(line)
        except Exception:
            # The child is gone, or its pipe is broken. Either way this thread
            # has nothing left to read and must not take the supervisor with it.
            return

    def _forward(self, line: str) -> None:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            entry = None

        if not isinstance(entry, dict):
            # Not an entry: a traceback, an interpreter warning, anything the
            # child wrote before its logger existed or after it failed. Passed
            # through rather than dropped — a child that dies before it can log
            # is exactly the case where these bytes are the only account there
            # is of what happened.
            print(f"[{self._name}] {line}", file=sys.stderr, flush=True)
            return

        self._write(entry)
