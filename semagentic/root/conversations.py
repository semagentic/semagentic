"""Root registry of isolated child supervisors, one per channel conversation."""

from __future__ import annotations

import shutil
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..runtime.errors import EigenError
from ..supervisor.workspace import authored_graph_file, jobs_root
from ..system_settings import system_settings
from .supervisor_process import SupervisorProcess


@dataclass
class _Pending:
    message: InboundMessage
    endpoint: str
    on_event: Optional[Callable[[dict], None]] = None
    on_complete: Optional[Callable[[dict], None]] = None


class ConversationSupervisors:
    """Start, retain and route one isolated workflow supervisor per conversation."""

    def __init__(self, *, service, relay, process_factory=SupervisorProcess):
        self.service = service
        self.relay = relay
        self.process_factory = process_factory
        self._children: dict[tuple[str, str], SupervisorProcess] = {}
        self._pending: dict[SupervisorProcess, _Pending] = {}
        self._queues: dict[tuple[str, str], deque[_Pending]] = defaultdict(deque)
        # Teardowns still running. Ending a conversation answers its caller at
        # once and stops the child behind it afterwards, so whoever needs that
        # work actually finished -- shutdown, a test -- waits on these.
        self._retiring: set[threading.Thread] = set()
        self._retiring_lock = threading.Lock()

    def active_count(self) -> int:
        """How many conversations are still open.

        What stopping the workflow waits on: a conversation still here has a
        child supervisor behind it that has not finished or been terminated.
        """
        return len(self._children)

    def has_other_channels(self, channel: str) -> bool:
        return any(key[0] != channel for key in self._children)

    def end_channel(self, channel: str) -> None:
        """End every conversation on a stopped channel, including active passes."""
        for key in list(self._children):
            if key[0] == channel:
                self.end(*key)

    def submit(
        self,
        message: InboundMessage,
        endpoint: str,
        *,
        on_event: Optional[Callable[[dict], None]] = None,
        on_complete: Optional[Callable[[dict], None]] = None,
    ) -> None:
        key = (message.channel, message.conversation)
        child = self._children.get(key)
        if child is None or not child.is_running():
            child = self._start(message)
            self._children[key] = child
        pending = _Pending(message, endpoint, on_event, on_complete)
        if child in self._pending:
            self._queues[key].append(pending)
            return
        self._run(child, pending)

    def _run(self, child: SupervisorProcess, pending: _Pending) -> None:
        self._pending[child] = pending
        message = pending.message
        endpoint = pending.endpoint
        child.run_graph({"method": "run_graph", "params": {
            "inputs": {endpoint: [message.text]}, "origin": {
                "channel": message.channel, "sender": message.sender,
                "sender_label": message.sender_label, "conversation": message.conversation,
            },
        }})

    def close(self) -> None:
        for key in list(self._children):
            self.end(*key)
        self._pending.clear()
        self._queues.clear()
        self.wait_for_ended()

    def end(self, channel: str, conversation: str) -> None:
        """Take one conversation out of service, and tear it down behind it.

        The registry entry goes synchronously, so the moment this returns
        nothing can route to the conversation and a new message starts a fresh
        child. Stopping the old one means waiting for its container to stop,
        which is far too long to hold a browser's "End this chat" on, so that
        and the execution root's removal happen on a thread of their own.
        """
        key = (channel, conversation)
        child = self._children.pop(key, None)
        if child is None:
            return
        self._pending.pop(child, None)
        self._queues.pop(key, None)
        # Read here rather than on the teardown thread: whether to keep the run
        # is a decision about the moment the conversation ended, not about
        # whenever the thread gets to it.
        retain = system_settings().resolved_audit_mode()
        self._retire(child, remove_root=not retain, remove_log=not retain)

    def _retire(self, child: SupervisorProcess, *, remove_root: bool, remove_log: bool) -> None:
        thread = threading.Thread(
            target=self._teardown,
            args=(child, remove_root, remove_log),
            name="conversation-teardown",
            daemon=True,
        )
        with self._retiring_lock:
            self._retiring.add(thread)
        thread.start()

    def _teardown(self, child: SupervisorProcess, remove_root: bool, remove_log: bool) -> None:
        try:
            child.close()
            if remove_root:
                shutil.rmtree(child.execution_root, ignore_errors=True)
            if remove_log and child.audit_log_path is not None:
                try:
                    child.audit_log_path.unlink()
                except FileNotFoundError:
                    pass
        finally:
            with self._retiring_lock:
                self._retiring.discard(threading.current_thread())

    def wait_for_ended(self, timeout: float = 30.0) -> None:
        """Wait for the conversations already ended to finish tearing down.

        The bound is on the whole set, not on each one: a wedged child must not
        let a queue of them hold shutdown open for a multiple of it.
        """
        with self._retiring_lock:
            threads = list(self._retiring)
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _start(self, message: InboundMessage) -> SupervisorProcess:
        root = self._new_execution_root()
        try:
            shutil.copy2(authored_graph_file(), root / "workflow.yaml")
        except OSError as e:
            raise EigenError(f"could not snapshot authored workflow: {e}")
        settings = system_settings()
        audit_log_path = str(settings.resolved_log_dir() / f"{root.name}_log.jsonl") if settings.resolved_audit_mode() else None
        child = self.process_factory(
            str(root),
            audit_log_path=audit_log_path,
            log_path=settings.log_path,
            service=self.service,
            on_event=lambda event: self._event(child, event),
        )
        child.start()
        return child

    @staticmethod
    def _new_execution_root():
        root = jobs_root()
        for _ in range(8):
            candidate = root / secrets.token_hex(6)
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            return candidate
        raise EigenError("could not allocate a unique execution root")

    def _event(self, child: SupervisorProcess, frame: dict) -> None:
        if frame.get("type") != "workflow_event":
            return
        nested = frame.get("event") or {}
        event = nested.get("event") or {}
        pending = self._pending.get(child)
        # Root has already recorded the browser prompt before submitting the
        # child pass. Mirroring the child's copy would show one prompt twice.
        if pending is not None and pending.on_event is not None and event.get("type") != "workflow_prompt":
            pending.on_event(event)
        if event.get("type") == "pass_complete":
            pending = self._pending.pop(child, None)
            if pending is not None:
                if pending.on_complete is not None:
                    pending.on_complete(event.get("result") or {})
                message = pending.message
                queued = self._queues[(message.channel, message.conversation)]
                if queued:
                    self._run(child, queued.popleft())
            return
        if event.get("type") != "output":
            return
        if pending is None:
            return
        message = pending.message
        text = str((event.get("output") or {}).get("text") or "")
        if text:
            self.relay.send(OutboundMessage(message.channel, message.conversation, text, reply_to=message.reply_to))