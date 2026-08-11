"""Transport abstractions between the client and supervisor."""

from __future__ import annotations

import json
import subprocess
import sys
from abc import ABC, abstractmethod
from typing import IO, Optional

from ..logger import log_message
from ..runtime.errors import EigenError, TransportError
from ..runtime.workspace_path import WorkspacePath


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
                cwd=self.cwd or str(WorkspacePath.root),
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
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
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