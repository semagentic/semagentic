"""Root registry of isolated child supervisors, one per channel conversation."""

from __future__ import annotations

import shutil
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..relay.message import InboundMessage, OutboundMessage
from ..runtime.errors import EigenError
from ..supervisor.workspace import authored_graph_file, jobs_root
from ..system_settings import system_settings
from .supervisor_process import SupervisorProcess

# How long a channel conversation may wait for its user's next message before
# it ends. A channel such as Telegram has no "end chat", so this is what ends
# one.
CHANNEL_IDLE_SECONDS = 60.0


@dataclass
class _Pending:
    message: InboundMessage
    endpoint: str
    on_event: Optional[Callable[[dict], None]] = None
    on_complete: Optional[Callable[[dict], None]] = None
    replied: bool = False


class ConversationSupervisors:
    """Start, retain and route one isolated workflow supervisor per conversation."""

    def __init__(self, *, service, relay, process_factory=SupervisorProcess, on_channel_event=None):
        self.service = service
        self.relay = relay
        self.process_factory = process_factory
        self.on_channel_event = on_channel_event
        self._children: dict[tuple[str, str], SupervisorProcess] = {}
        self._pending: dict[SupervisorProcess, _Pending] = {}
        self._queues: dict[tuple[str, str], deque[_Pending]] = defaultdict(deque)
        self._channel_jobs: dict[tuple[str, str], dict] = {}
        self._channel_revision = 0
        # One per channel conversation that is waiting for its user. Taken
        # together with ``_idle_lock`` by a new message and by the cutoff, so a
        # message that arrives as the cutoff fires either reaches the old child
        # or starts a new one, never one being torn down.
        self._idle_timers: dict[tuple[str, str], threading.Timer] = {}
        self._idle_lock = threading.Lock()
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

    def channel_jobs(self) -> list[dict]:
        return [{**job, "events": list(job["events"])} for job in self._channel_jobs.values()]

    @property
    def channel_revision(self) -> int:
        return self._channel_revision

    def _channel_event(self, message: InboundMessage, event: dict) -> None:
        if message.channel == "browser":
            return
        key = (message.channel, message.conversation)
        job = self._channel_jobs.setdefault(key, {
            "job_id": f"{message.channel}:{Path(self._children[key].execution_root).name}",
            "channel": message.channel,
            "sender_label": message.sender_label,
            "prompt": "",
            "events": [],
            "status": "running",
            "seq": 0,
        })
        if event.get("type") == "workflow_prompt":
            job["prompt"] = str(event.get("text") or "")
            job["sender_label"] = message.sender_label
            job["status"] = "running"
        elif event.get("type") == "pass_complete":
            job["status"] = "running" if self._queues[key] else "waiting_for_input"
        job["events"].append(event)
        job["seq"] += 1
        self._channel_revision += 1
        job["revision"] = self._channel_revision
        if self.on_channel_event is not None:
            self.on_channel_event({"type": "channel_job", "job_id": job["job_id"], "seq": job["seq"],
                                   "revision": job["revision"], "event": event,
                                   "sender_label": job["sender_label"], "status": job["status"]})

    def _channel_notice(self, message: InboundMessage, text: str) -> None:
        self._channel_event(message, {"type": "channel_notice", "text": text})
        self.relay.send(OutboundMessage(message.channel, message.conversation, text,
                                        reply_to=message.reply_to))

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
        with self._idle_lock:
            self._disarm_idle(key)
            child = self._children.get(key)
            if child is None or not child.is_running():
                child = self._start(message)
                self._children[key] = child
        pending = _Pending(message, endpoint, on_event, on_complete)
        self._channel_event(message, {"type": "workflow_prompt", "text": message.text,
                          "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        if child in self._pending:
            self._queues[key].append(pending)
            if message.channel != "browser":
                self._channel_notice(message, "Your message is queued.")
            return
        self._run(child, pending)

    def _run(self, child: SupervisorProcess, pending: _Pending) -> None:
        self._pending[child] = pending
        message = pending.message
        endpoint = pending.endpoint
        submitted = child.run_graph({"method": "run_graph", "params": {
            "inputs": {endpoint: [message.text]}, "origin": {
                "channel": message.channel, "sender": message.sender,
                "sender_label": message.sender_label, "conversation": message.conversation,
            },
        }})
        if not submitted:
            self._pending.pop(child, None)
            if message.channel != "browser":
                self._channel_notice(message, "Could not start your request. Please try again.")
            self._arm_idle((message.channel, message.conversation))
            return
        if submitted and message.channel != "browser":
            self._channel_notice(message, "Working on your request.")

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
        self._disarm_idle(key)
        child = self._children.pop(key, None)
        if child is None:
            return
        self._pending.pop(child, None)
        self._queues.pop(key, None)
        job = self._channel_jobs.pop(key, None)
        if job is not None:
            self._channel_revision += 1
        if job is not None and self.on_channel_event is not None:
            self.on_channel_event({"type": "channel_job", "job_id": job["job_id"],
                                   "seq": job["seq"] + 1, "revision": self._channel_revision,
                                   "closed": True})
        # Read here rather than on the teardown thread: whether to keep the run
        # is a decision about the moment the conversation ended, not about
        # whenever the thread gets to it.
        retain = system_settings().resolved_audit_mode()
        self._retire(child, remove_root=not retain, remove_log=not retain)

    def _arm_idle(self, key: tuple[str, str]) -> None:
        """Start the cutoff for a channel conversation now waiting for its user.

        Only when nothing is running or queued, which is why the callers are
        the places a pass ends. A browser conversation is left alone: the
        browser ends its own with "End this chat".
        """
        if key[0] == "browser":
            return
        timer = threading.Timer(CHANNEL_IDLE_SECONDS, self._expire)
        timer.args = (key, timer)
        timer.daemon = True
        with self._idle_lock:
            self._disarm_idle(key)
            self._idle_timers[key] = timer
        timer.start()

    def _disarm_idle(self, key: tuple[str, str]) -> None:
        timer = self._idle_timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _expire(self, key: tuple[str, str], timer: threading.Timer) -> None:
        with self._idle_lock:
            # A message that arrived first has already replaced or removed
            # this timer; the conversation it belongs to is active again.
            if self._idle_timers.get(key) is not timer:
                return
            child = self._children.get(key)
            if child is None or child in self._pending or self._queues.get(key):
                self._idle_timers.pop(key, None)
                return
            self.end(*key)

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
        if pending is not None and event.get("type") != "workflow_prompt":
            self._channel_event(pending.message, event)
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
                if message.channel != "browser" and not pending.replied:
                    self._channel_notice(message, "This request finished without a reply. Please try again.")
                key = (message.channel, message.conversation)
                queued = self._queues[key]
                if queued:
                    self._run(child, queued.popleft())
                else:
                    self._arm_idle(key)
            return
        if event.get("type") != "output":
            return
        if pending is None:
            return
        message = pending.message
        text = str((event.get("output") or {}).get("text") or "")
        if text:
            pending.replied = True
            self.relay.send(OutboundMessage(message.channel, message.conversation, text, reply_to=message.reply_to))