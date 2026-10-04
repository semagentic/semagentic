"""Root registry of isolated child supervisors, one per channel conversation."""

from __future__ import annotations

import shutil
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..graph.workflow_config import load_workflow
from ..relay.message import InboundMessage, OutboundMessage
from ..runtime.errors import EigenError
from ..supervisor.workspace import authored_graph_file, jobs_root
from ..system_settings import system_settings
from .supervisor_process import SupervisorProcess

# The unit a workflow's ``idle_timeout_minutes`` is counted in.
SECONDS_PER_MINUTE = 60.0


@dataclass
class _Pending:
    message: InboundMessage
    endpoint: str
    replied: bool = False


class ConversationSupervisors:
    """Start, retain and route one isolated workflow supervisor per conversation."""

    def __init__(self, *, service, relay, process_factory=SupervisorProcess, on_job_event=None):
        self.service = service
        self.relay = relay
        self.process_factory = process_factory
        self.on_job_event = on_job_event
        self._children: dict[tuple[str, str], SupervisorProcess] = {}
        self._pending: dict[SupervisorProcess, _Pending] = {}
        self._queues: dict[tuple[str, str], deque[_Pending]] = defaultdict(deque)
        # Every job, open and ended, in the order they began. A job is one
        # conversation from its first message to its end, whichever channel it
        # came in on. An ended job stays as the record of what it did, up to
        # the install's ``workflow_run_history_limit``.
        self._jobs: dict[str, dict] = {}
        # The job each open conversation is running.
        self._job_of: dict[tuple[str, str], str] = {}
        self._revision = 0
        # Held for every read and write of the jobs, and while an update is
        # handed to ``on_job_event``, so a job's updates leave in the order
        # they were made. The client drops an update older than one it has.
        self._jobs_lock = threading.Lock()
        # One per channel conversation that is waiting for its user. Taken
        # together with ``_idle_lock`` by a new message and by the cutoff, so a
        # message that arrives as the cutoff fires either reaches the old child
        # or starts a new one, never one being torn down.
        self._idle_timers: dict[tuple[str, str], threading.Timer] = {}
        self._idle_lock = threading.Lock()
        # How long each open conversation may wait for its user, from the
        # workflow snapshot its child runs, so the timeout and the graph it
        # applies to are read from the same document.
        self._idle_seconds: dict[tuple[str, str], float] = {}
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

    def jobs(self) -> list[dict]:
        with self._jobs_lock:
            return [{**job, "events": list(job["events"])} for job in self._jobs.values()]

    @property
    def revision(self) -> int:
        return self._revision

    def clear_ended(self) -> None:
        """Drop every ended job, and with it the record it was kept as."""
        with self._jobs_lock:
            for job_id in [job_id for job_id, job in self._jobs.items() if job["status"] == "ended"]:
                self._remove(job_id)

    def _open_job(self, key: tuple[str, str], child: SupervisorProcess) -> None:
        channel, conversation = key
        # A browser names its job itself, and that name is also its
        # conversation key. A channel conversation has no end of its own, so
        # each run of one is a new job, named after the execution root it runs
        # in -- the same name its audit log is filed under.
        job_id = conversation if channel == "browser" else f"{channel}:{Path(child.execution_root).name}"
        with self._jobs_lock:
            self._jobs[job_id] = {
                "job_id": job_id,
                "channel": channel,
                "sender_label": "",
                "prompt": "",
                "events": [],
                "status": "running",
                "started": time.time(),
                "ended": None,
                "seq": 0,
            }
            self._job_of[key] = job_id

    def _job_event(self, message: InboundMessage, event: dict, *, status: Optional[str] = None) -> None:
        key = (message.channel, message.conversation)
        with self._jobs_lock:
            job = self._jobs.get(self._job_of.get(key, ""))
            if job is None:
                return
            if event.get("type") == "workflow_prompt":
                # The message that started the job is what it is listed as.
                # Later messages are turns within it, not a new subject.
                if not job["prompt"]:
                    job["prompt"] = str(event.get("text") or "")
                job["sender_label"] = message.sender_label
                job["status"] = "running"
            elif event.get("type") == "pass_complete":
                job["status"] = "running" if self._queues[key] else "waiting_for_input"
            if status is not None:
                job["status"] = status
            job["events"].append(event)
            self._publish(job, event=event)

    def _end_job(self, key: tuple[str, str]) -> None:
        with self._jobs_lock:
            job = self._jobs.get(self._job_of.pop(key, ""))
            if job is None:
                return
            job["status"] = "ended"
            job["ended"] = time.time()
            self._publish(job)
            ended = sorted((job for job in self._jobs.values() if job["status"] == "ended"),
                           key=lambda job: job["ended"])
            excess = len(ended) - system_settings().resolved_run_history_limit()
            for job in ended[:max(0, excess)]:
                self._remove(job["job_id"])

    def _publish(self, job: dict, **fields) -> None:
        """Hand one job update to ``on_job_event``. Called with ``_jobs_lock`` held."""
        job["seq"] += 1
        self._revision += 1
        job["revision"] = self._revision
        if self.on_job_event is not None:
            self.on_job_event({
                "type": "job", "job_id": job["job_id"], "seq": job["seq"], "revision": job["revision"],
                "channel": job["channel"], "sender_label": job["sender_label"], "status": job["status"],
                "started": job["started"], "ended": job["ended"], **fields,
            })

    def _remove(self, job_id: str) -> None:
        """Forget one ended job. Called with ``_jobs_lock`` held."""
        job = self._jobs.pop(job_id)
        self._revision += 1
        if self.on_job_event is not None:
            self.on_job_event({"type": "job", "job_id": job_id, "seq": job["seq"] + 1,
                               "revision": self._revision, "removed": True})

    def _notice(self, message: InboundMessage, text: str, *, status: Optional[str] = None) -> None:
        """Say something to the conversation that is not the workflow's answer.

        It goes in the job's transcript whatever the channel. Only a real
        channel is sent it as well: a browser reads the transcript.
        """
        self._job_event(message, {"type": "channel_notice", "text": text}, status=status)
        if message.channel != "browser":
            self.relay.send(OutboundMessage(message.channel, message.conversation, text,
                                            reply_to=message.reply_to))

    def has_other_channels(self, channel: str) -> bool:
        return any(key[0] != channel for key in self._children)

    def end_channel(self, channel: str) -> None:
        """End every conversation on a stopped channel, including active passes."""
        for key in list(self._children):
            if key[0] == channel:
                self.end(*key)

    def submit(self, message: InboundMessage, endpoint: str) -> None:
        """Run one message in its conversation, starting the conversation if it is new.

        Raises ``EigenError`` for a browser job that has already ended. Its
        name is the conversation key, so running it again would put a second
        job under the name of one that is still in the record.
        """
        key = (message.channel, message.conversation)
        with self._idle_lock:
            self._disarm_idle(key)
            child = self._children.get(key)
            if child is None or not child.is_running():
                if message.channel == "browser" and key not in self._job_of and message.conversation in self._jobs:
                    raise EigenError("this chat has ended; begin a new one")
                child = self._start(message)
                self._children[key] = child
                if key not in self._job_of:
                    self._open_job(key, child)
        pending = _Pending(message, endpoint)
        self._job_event(message, {"type": "workflow_prompt", "text": message.text,
                        "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        if child in self._pending:
            self._queues[key].append(pending)
            if message.channel != "browser":
                self._notice(message, "Your message is queued.")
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
            self._notice(message, "Could not start your request. Please try again.", status="waiting_for_input")
            self._arm_idle((message.channel, message.conversation))
            return
        if message.channel != "browser":
            self._notice(message, "Working on your request.")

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
        child. Its job stays, marked ended, as the record of what it did.
        Stopping the old one means waiting for its container to stop,
        which is far too long to hold a browser's "End this chat" on, so that
        and the execution root's removal happen on a thread of their own.
        """
        key = (channel, conversation)
        self._disarm_idle(key)
        self._idle_seconds.pop(key, None)
        child = self._children.pop(key, None)
        if child is None:
            return
        self._pending.pop(child, None)
        self._queues.pop(key, None)
        self._end_job(key)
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
        seconds = self._idle_seconds.get(key)
        # None once the conversation has ended, which a pass finishing as
        # it is stopped can see: there is nothing left to wait for.
        if key[0] == "browser" or seconds is None:
            return
        timer = threading.Timer(seconds, self._expire)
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
        # Started under the lock, so ``wait_for_ended`` never finds a thread in
        # the set that it cannot join yet.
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
        minutes = load_workflow(root / "workflow.yaml").settings.idle_timeout_minutes
        self._idle_seconds[(message.channel, message.conversation)] = minutes * SECONDS_PER_MINUTE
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
        # ``submit`` recorded the prompt before handing the pass over. The
        # child's copy of it would show one prompt twice.
        if pending is not None and event.get("type") != "workflow_prompt":
            self._job_event(pending.message, event)
        if event.get("type") == "pass_complete":
            pending = self._pending.pop(child, None)
            if pending is not None:
                message = pending.message
                if message.channel != "browser" and not pending.replied:
                    self._notice(message, "This request finished without a reply. Please try again.")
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