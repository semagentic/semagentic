"""Transport abstractions between the client and supervisor."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from abc import ABC, abstractmethod
from typing import IO, Optional

from ..logger import log_message
from ..runtime.errors import EigenError, TransportError


# How long to let the supervisor exit on its own after it has answered
# ``shutdown``. It has to cover the teardown that follows that answer: waiting
# on the runtime and the gateway for their own shutdown replies, then joining
# both log drains. Comfortably longer than the sum of those, because the cost
# of being too short is losing the record of how the session ended, and the
# cost of being too long is only paid by a supervisor that is already wedged.
SUPERVISOR_EXIT_GRACE = 10.0


def _is_log_frame(payload: dict) -> bool:
    """Whether this frame is itself a log entry on its way to the writer.

    Those are not logged. On the client the rule is load-bearing rather than
    tidy: logging a log frame would produce another one, without end.
    """
    return isinstance(payload, dict) and payload.get("method") == "log"


class Transport(ABC):
    @abstractmethod
    def open(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def is_open(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def send(self, payload: dict) -> None:
        raise NotImplementedError

    @abstractmethod
    def receive(self) -> Optional[dict]:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


class ClientSideLocalTransport(Transport):
    """Client-side transport that launches a local supervisor subprocess."""

    def __init__(self, backend: str, cwd: Optional[str] = None):
        self.backend = backend
        self.cwd = cwd
        self._proc: Optional[subprocess.Popen] = None

    @property
    def process(self) -> Optional[subprocess.Popen]:
        return self._proc

    def open(self) -> None:
        if self.is_open():
            return

        cmd = [sys.executable, "-m", "semagentic.supervisor", "--stdio", "--backend", self.backend]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                bufsize=1,
                # Where the user is, which is where its log file goes and
                # where it reads project settings from. Not the agent's
                # workspace: that is a folder the supervisor hands out, and it
                # does not exist yet when this starts.
                cwd=self.cwd or os.getcwd(),
            )
        except OSError as e:
            raise EigenError(f"failed to start supervisor: {e}")

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def send(self, payload: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise EigenError("supervisor transport is not connected")
        try:
            if not _is_log_frame(payload):
                log_message("cli", "super", payload, "send")
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()
        except OSError as e:
            raise EigenError(f"failed to write supervisor request: {e}")

    def receive(self) -> Optional[dict]:
        if self._proc is None or self._proc.stdout is None:
            raise EigenError("supervisor transport is not connected")
        line = self._proc.stdout.readline()
        if not line:
            return None
        try:
            payload = json.loads(line)
            log_message("super", "cli", payload, "receive")
            return payload
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid supervisor response: {e}")

    def close(self) -> None:
        """Let the supervisor finish before signalling it.

        By the time this runs the supervisor has already answered ``shutdown``
        and is working through its own teardown — stopping the runtime, telling
        the gateway to stop and reading its reply, draining both children's
        logs. Terminating on the strength of that answer arrives in the middle
        of all of it, and the work it interrupts is exactly the part that
        records how the session ended.

        So wait for the exit first. Signalling stays as the backstop for a
        supervisor that is wedged rather than busy.
        """
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
            # Closed before the wait, not after: the supervisor reads on to
            # end-of-file to collect the entries queued above, and this is the
            # end. Waiting first would leave both sides waiting on each other.
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=SUPERVISOR_EXIT_GRACE)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


class ServerSideLocalTransport(Transport):
    """Supervisor-side JSONL transport over stdin/stdout."""

    def __init__(self, reader: Optional[IO[str]] = None, writer: Optional[IO[str]] = None):
        self.reader = reader or sys.stdin
        self.writer = writer or sys.stdout

    def open(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def send(self, payload: dict) -> None:
        log_message("super", "cli", payload, "send")
        self.writer.write(json.dumps(payload, ensure_ascii=True) + "\n")
        self.writer.flush()

    def receive(self) -> Optional[dict]:
        raw = self.reader.readline()
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            if not _is_log_frame(payload):
                log_message("cli", "super", payload, "receive")
            return payload
        except json.JSONDecodeError as e:
            raise TransportError(f"invalid JSON request: {e}")

    def close(self) -> None:
        return None