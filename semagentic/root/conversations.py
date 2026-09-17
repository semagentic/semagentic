"""Root registry of isolated child supervisors, one per channel conversation."""

from __future__ import annotations

import shutil
import secrets
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..runtime.errors import EigenError
from ..supervisor.workspace import authored_graph_file, runs_root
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

    def end(self, channel: str, conversation: str) -> None:
        """End one conversation and remove its root unless retention is enabled."""
        key = (channel, conversation)
        child = self._children.pop(key, None)
        if child is None:
            return
        child.close()
        self._pending.pop(child, None)
        self._queues.pop(key, None)
        if not system_settings().resolved_retain_conversation():
            shutil.rmtree(child.execution_root, ignore_errors=True)

    def _start(self, message: InboundMessage) -> SupervisorProcess:
        root = self._new_execution_root()
        try:
            shutil.copy2(authored_graph_file(), root / "workflow.yaml")
        except OSError as e:
            raise EigenError(f"could not snapshot authored workflow: {e}")
        child = self.process_factory(
            str(root),
            audit_log_path=str(system_settings().resolved_log_dir() / f"{root.name}_log.jsonl"),
            log_path=system_settings().log_path,
            service=self.service,
            on_event=lambda event: self._event(child, event),
        )
        child.start()
        return child

    @staticmethod
    def _new_execution_root():
        root = runs_root()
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