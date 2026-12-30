"""The relay as a child process of the supervisor."""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
from typing import Callable, Optional

from ..logger import NO_LOG_FLAG, discarding, log_message
from ..relay.message import OutboundMessage
from ..relay.protocol import decode_frame, encode_frame
from ..relay.spec import ChannelSpec
from ..runtime.errors import EigenError
from .channel_store import consent_revision
from .log_drain import LogDrain
from .relay_events import RelayEvents

_SUPERVISOR = "super"
_RELAY = "relay"
_STOP = object()
QUEUE_LIMIT = 128


class RelayProcess:
    """A relay worker running as a separate OS process."""

    def __init__(self, command: Optional[list[str]] = None, on_event: Optional[Callable[[dict], None]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.relay"] + (
            [NO_LOG_FLAG] if discarding() else []
        )
        self.on_event = on_event or (lambda _event: None)
        self._proc: Optional[subprocess.Popen] = None
        # What the running relay last said about its copy of the keychain. Set
        # from the first frame of every process this starts, because a new
        # process has none of the previous one's unlock.
        self._locked = False
        self._log_drain: Optional[LogDrain] = None
        self._event_drain: Optional[RelayEvents] = None
        self._queue: "queue.Queue[dict | object]" = queue.Queue(maxsize=QUEUE_LIMIT)
        self._writer: Optional[threading.Thread] = None

    def start(self) -> None:
        if self.is_running():
            return
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as e:
            raise EigenError(f"failed to start relay worker: {e}", code="supervisor.relay_process.failed_start_relay_worker")
        self._log_drain = LogDrain(self._proc.stderr, name=_RELAY)
        self._log_drain.start()
        self._locked = self._read_keychain_frame()
        self._event_drain = RelayEvents(self._proc.stdout, self._on_event)
        self._event_drain.start()
        self._writer = threading.Thread(target=self._write_loop, name="relay-writer", daemon=True)
        self._writer.start()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def locked(self) -> bool:
        """Whether the running relay's keychain still waits for a passphrase."""
        return self.is_running() and self._locked

    def _read_keychain_frame(self) -> bool:
        """Read the relay's first frame, which reports its keychain state.

        Read here rather than by the event drain, so a caller that asks
        :meth:`locked` straight after :meth:`start` gets the relay's answer
        and not the one left from the previous process.
        """
        proc = self._proc
        raw = proc.stdout.readline() if proc is not None and proc.stdout is not None else ""
        try:
            frame = decode_frame(raw) if raw.strip() else {}
        except EigenError:
            frame = {}
        if frame.get("type") != "keychain":
            # Not ``close``: no writer is running yet to drain the ``stop``
            # it queues, and the next relay would read it as its first command.
            self._proc = None
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if self._log_drain is not None:
                drain, self._log_drain = self._log_drain, None
                drain.join()
            detail = frame.get("error") or "it exited before reporting its keychain"
            raise EigenError(f"failed to start relay worker: {detail}", code="supervisor.relay_process.failed_start_relay_worker")
        log_message(_RELAY, _SUPERVISOR, frame, "receive")
        return bool(frame.get("locked"))

    def _on_event(self, event: dict) -> None:
        if event.get("type") == "keychain":
            self._locked = bool(event.get("locked"))
            return
        self.on_event(event)

    def configure(self, specs: list[ChannelSpec], *, cursors: dict[str, str], proxies: dict[str, str],
                  chat_socket: str = "") -> bool:
        return self._enqueue({
            "type": "configure",
            "proxy": proxies,
            **({"chat_socket": chat_socket} if chat_socket else {}),
            "channels": [spec.to_dict() for spec in specs],
            "memory_policy": {spec.key: consent_revision(spec.memory) for spec in specs
                              if spec.channel == "chat_server" and not spec.builtin},
            "cursors": cursors,
        })

    def send(self, message: OutboundMessage) -> bool:
        return self._enqueue(message.to_wire())

    def send_call(self, message, **frame) -> bool:
        return self._enqueue({"type": "visitor_call", "unlogged": True, "frame": frame,
                              "conversation": message.conversation, "message_id": message.message_id})

    def send_content(self, request: dict, result: dict) -> bool:
        return self._enqueue({"type": "content_response", "unlogged": True, "result": result,
                              "conversation": request["conversation"], "request": request["request"],
                              "id": request["id"]})

    def unlock(self, passphrase: str) -> bool:
        # Counted as unlocked once queued, so the next ``locked`` does not
        # race the relay's reply. The gateway has already opened the same
        # file with this passphrase; a relay that still fails says so in its
        # next ``keychain`` frame.
        queued = self._enqueue({"type": "unlock", "passphrase": passphrase})
        if queued:
            self._locked = False
        return queued

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._enqueue({"type": "stop"})
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:
            pass
        if self._writer is not None:
            writer, self._writer = self._writer, None
            writer.join(timeout=2.0)
        self._proc = None
        if proc.poll() is None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                    except OSError:
                        pass
        if self._event_drain is not None:
            drain, self._event_drain = self._event_drain, None
            drain.join()
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()

    def _enqueue(self, frame: dict) -> bool:
        if not self.is_running():
            return False
        try:
            self._queue.put_nowait(frame)
            return True
        except queue.Full:
            return False

    def _write_loop(self) -> None:
        while True:
            frame = self._queue.get()
            if frame is _STOP:
                return
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return
            try:
                log_message(_SUPERVISOR, _RELAY, frame, "send")
                proc.stdin.write(encode_frame(frame))
                proc.stdin.flush()
            except OSError:
                return
