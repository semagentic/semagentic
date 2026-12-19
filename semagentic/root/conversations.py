"""Root registry of isolated child supervisors, one per conversation.

A conversation with no child supervisor behind it is *saved*, and is one of two
kinds. A *frozen* one carries on when its user next writes: a conversation
that waited too long for its user, or one running when the server stopped
or the project shut down. An *ended* one takes no more messages: a browser
conversation its user ended, or a frozen one whose user did not come back within the
workflow's ``suspended_timeout_minutes``. A channel user's next message after
that starts a new conversation. Both keep their whole
folder under ``conv/``, because what a conversation is includes whatever its
nodes wrote there, not only what was said.

Freezing or ending stops the child and keeps the folder. *Thawing* starts a new
child in that same folder, with the current authored workflow, and carries on
from what the nodes remember. The folder holds:

* ``mount/<node>/``, each node's workspace, including ``history.json``, the
  history its runtime reads back when its session starts.
* ``conversation.json``, which conversation the folder holds and whether it
  is frozen or ended.
* ``transcript.jsonl``, the events the History panel shows.

Root writes the last two beside ``mount/`` rather than in it, so no sandbox can
reach them. A chat id is stored in the file and never used in a path, because
the platform chooses it. Saved conversations are kept up to the workflow's
``max_saved_conversations``, and the least recently active past it are deleted.

**A scheduled run is a conversation that ends with its pass.** It runs one
scheduled task's chain and nothing else (``GraphSpec.chain``). It has a folder
of its own, is listed beside the others and is deleted like them. Its tasks
start with empty workspaces like any new conversation's. What carries over
from one run to the next is what the chain published (:mod:`.published`). One
run of a chain goes at a time: one that comes due while another is going does not start
another. Runs of two chains may overlap.

A scheduled run publishes only after its child has stopped, so no sandbox is
still writing in a folder when it becomes the published version. Until then
the chain counts as running.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import shutil
import secrets
import tempfile
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Callable, Optional

from ..constants import WORKSPACE_DIR
from ..graph import confined
from ..graph.media import MAX_IMAGE_BYTES, MEDIA_DIR, Attachment, is_media_id, without_media_links
from ..graph.spec import GraphSpec
from ..graph.workflow_config import load_workflow, write_workflow
from ..graph.workflow_settings import DEFAULT_MAX_SAVED_CONVERSATIONS, DEFAULT_SUSPENDED_TIMEOUT_MINUTES
from ..mcp.apps import MAPBOX_APP_URI
from ..mcp.spec import split_tool_name
from ..relay.message import InboundMessage, OutboundImage, OutboundMessage
from ..relay.spec import ADMIT_ANYONE, CHAT_SERVER
from ..runtime.errors import EigenError, MemoryIdentityError
from ..supervisor.channel_store import read_channel_config, read_chats
from ..supervisor.media import MediaStore
from ..supervisor.workspace import authored_graph_file, conversations_root, snapshot_graph
from ..system_settings import system_settings
from ..graph.events import EVENT_FINISH_TURN
from . import published
from .events import Event
from .memory import MemoryBinding, memory_binding, memory_settings, user_for_message
from .scheduler import OUTCOME_FAILED, OUTCOME_PUBLISHED, OUTCOME_STOPPED, OUTCOME_TIMED_OUT, OUTCOME_UNCHANGED
from .supervisor_process import SupervisorProcess

# The unit a workflow's ``idle_timeout_minutes`` and ``suspended_timeout_minutes`` are counted in.
SECONDS_PER_MINUTE = 60.0

# Root's own files in a conversation's folder.
CONVERSATION_FILE = "conversation.json"
TRANSCRIPT_FILE = "transcript.jsonl"

# The statuses of a conversation with no child supervisor behind it. These are
# the ones ``max_saved_conversations`` counts.
_SAVED = frozenset({"frozen", "ended"})

# How long a thaw or a deletion waits for the folder's last child to stop. The
# child's own stop is bounded, so this is only a guard against one that hangs.
_STOP_WAIT_SECONDS = 30.0

# The channel of a run a schedule started. It names where a message came from,
# not a chat service: nothing is sent back through the relay.
SCHEDULE_CHANNEL = "schedule"

# The channel of a conversation in the browser's chat. Its conversation key is
# the job id the page gave it.
BROWSER_CHANNEL = "browser"


@dataclass
class _Pending:
    message: InboundMessage
    endpoint: str
    # The rid root gave this message when it arrived.
    rid: int
    replied: bool = False
    # Settings the pass runs with on top of each task's own, such as the
    # permission mode every scheduled run takes.
    config: Optional[dict] = None
    # A scheduled pass's: the task its schedule starts. Empty for a conversation's.
    chain: str = ""
    # A pass an event started: the tasks it wakes, given the message's text as
    # their turn. Empty for a pass started by a chat prompt.
    wake: tuple = ()
    # A pass that is a voice call: the task it is on. It stays open until the call ends.
    call: str = ""
    call_started: bool = False
    disconnected: bool = False
    next_access_check: float = 0
    # Whether the conversation ends when this pass does, because the user hung up.
    end_when_done: bool = False
    maps: list[str] = field(default_factory=list)
    map_error: bool = False


@dataclass
class _ScheduledRun:
    """One scheduled run that is going."""

    # The schedule that started it, which is what its outcome is reported under.
    schedule: str
    # The scheduled task, the tasks in its chain that publish, and the run's
    # folder, which they publish from.
    task: str
    publishers: frozenset
    folder: Path
    # Stops the run when it has gone on too long.
    timer: Optional[threading.Timer] = None
    # Root runs memory compaction in a dedicated workflow for one user.
    # It publishes nothing and raises no event.
    compaction: bool = False


class ConversationSupervisors:
    """Start, freeze, thaw and route one isolated workflow supervisor per conversation."""

    def __init__(self, *, service, relay, process_factory=SupervisorProcess, on_job_event=None, mint_rid=None,
                 on_scheduled_outcome=None, on_events=None, browser_attached=None):
        self.service = service
        self.relay = relay
        self.interactive_maps = False
        self.process_factory = process_factory
        self.on_job_event = on_job_event
        self.browser_attached = browser_attached or (lambda: False)
        # Told what became of each scheduled run, by schedule name, outcome and detail.
        self.on_scheduled_outcome = on_scheduled_outcome
        # Given the events raised by what a pass did, such as a task's
        # ``finish_turn``, after a pass that an event did not itself start
        # (see :mod:`.events`). Called on a thread of its own.
        self.on_events = on_events
        # The tasks that publish in each running conversation, from the
        # workflow its child runs. Their folders are in the conversation's.
        self._publishers: dict[tuple[str, str], frozenset] = {}
        # The scheduled runs that are going, by conversation key. One leaves
        # here when its pass ends, before its child has stopped.
        self._scheduled: dict[tuple[str, str], _ScheduledRun] = {}
        # The scheduled tasks whose chain is running, or is still being
        # published after its run. Under ``_idle_lock``.
        self._chains_running: set[str] = set()
        # Gives a message its rid when it arrives without one, as a channel's
        # does (:mod:`semagentic.root.request_ids`). A page's request was given
        # its rid when root read it, and brings that one.
        self.mint_rid = mint_rid if mint_rid is not None else itertools.count(1).__next__
        self._children: dict[tuple[str, str], SupervisorProcess] = {}
        # The memory user each running Chat server conversation is bound to,
        # by conversation key. A conversation of a visitor who is not logged
        # in, or with memory off, has none.
        self._users: dict[tuple[str, str], str] = {}
        # Told the user of each conversation that starts bound to one, so
        # that user's compaction can stop.
        self.on_user_opened: Optional[Callable[[str], None]] = None
        self._pending: dict[SupervisorProcess, _Pending] = {}
        self._queues: dict[tuple[str, str], deque[_Pending]] = defaultdict(deque)
        # Every conversation root knows of, in the order they began: running,
        # waiting for their user, frozen, or ended. A frozen or ended one is
        # kept up to the workflow's ``max_saved_conversations``.
        self._jobs: dict[str, dict] = {}
        # The job of each conversation that has not ended, frozen ones included.
        self._job_of: dict[tuple[str, str], str] = {}
        # The folder of every conversation root knows of, by job id.
        self._folders: dict[str, Path] = {}
        self._revision = 0
        # Held for every read and write of the jobs, and while an update is
        # handed to ``on_job_event``, so a job's updates leave in the order
        # they were made. The client drops an update older than one it has.
        self._jobs_lock = threading.Lock()
        # One per conversation that is waiting for its user. Taken
        # together with ``_idle_lock`` by a new message and by the cutoff, so a
        # message that arrives as the cutoff expires either reaches the old child
        # or thaws the conversation after it has frozen, never meets one half
        # frozen. Re-entrant because the cutoff freezes under it, and freezing
        # trims the saved conversations under it.
        self._idle_timers: dict[tuple[str, str], threading.Timer] = {}
        self._idle_lock = threading.RLock()
        # How long each open conversation may wait for its user, from the
        # workflow snapshot its child runs, so the timeout and the graph it
        # applies to are read from the same document.
        self._idle_seconds: dict[tuple[str, str], float] = {}
        # One per frozen conversation, ending it once it has stayed frozen for
        # its workflow's ``suspended_timeout_minutes``. Taken under
        # ``_idle_lock`` like the cutoff, so a message that thaws the
        # conversation and the timer that ends it never both win.
        self._end_timers: dict[tuple[str, str], threading.Timer] = {}
        # Teardowns and deletions still running. Ending or freezing a
        # conversation answers its caller at once and stops the child behind it
        # afterwards, so whoever needs that work actually finished -- shutdown,
        # a reset, a test -- waits on these.
        self._retiring: set[threading.Thread] = set()
        # The thread stopping the last child in each folder, while it runs. A
        # thaw waits for it, so two children never work in one folder.
        self._stopping: dict[Path, threading.Thread] = {}
        self._retiring_lock = threading.Lock()

    def active_count(self) -> int:
        """How many conversations have a child supervisor running.

        What a reset of the project waits on. A saved conversation is not
        counted: nothing of it is running.
        """
        return len(self._children)

    def open_chats(self, channel: str) -> int:
        """How many conversations on ``channel`` have a child supervisor running.

        What a channel's cap on open chats counts. A conversation that went
        idle and froze has none, so it stops counting.
        """
        with self._retiring_lock:
            return sum(1 for on, _ in list(self._children) if on == channel)

    def chat_open(self, channel: str, conversation: str) -> bool:
        """Whether this chat's conversation has a child supervisor running."""
        with self._retiring_lock:
            return (channel, conversation) in self._children

    def open_users(self) -> set:
        """The memory users with a conversation running."""
        with self._idle_lock:
            return set(self._users.values())

    def end_user(self, chats, rid: Optional[int] = None) -> None:
        """End every Chat server conversation in ``chats``, running or frozen, and wait for them to stop."""
        for chat in chats:
            key = (CHAT_SERVER, chat)
            with self._idle_lock:
                known = key in self._children or key in self._job_of
            if known:
                self.end(*key, rid=rid)
        self.wait_for_ended()

    def jobs(self) -> list[dict]:
        with self._jobs_lock:
            return [{**job, "events": list(job["events"])} for job in self._jobs.values()]

    @property
    def revision(self) -> int:
        return self._revision

    def restore(self) -> None:
        """Take up the saved conversations a previous run of the server kept.

        Called once, before any message arrives. A folder without a readable
        ``conversation.json`` is not a saved conversation -- it is a run kept
        for audit -- and is left alone.
        """
        root = conversations_root()
        if not root.is_dir():
            return
        found = []
        for folder in root.iterdir():
            if folder.is_symlink() or not folder.is_dir():
                continue
            record = _read_record(folder)
            if record is not None:
                found.append((folder, record))
        found.sort(key=lambda item: item[1]["started"])
        frozen = []
        with self._jobs_lock:
            for folder, record in found:
                key = (record["channel"], record["conversation"])
                job_id = _job_id(key, folder)
                if key in self._job_of or job_id in self._jobs:
                    continue
                scheduled_run_cut_short = record["channel"] == SCHEDULE_CHANNEL and record["status"] == "frozen"
                if scheduled_run_cut_short:
                    # A scheduled run the last server stopped without ending,
                    # which has nothing to carry on from: its pass ended with
                    # that server.
                    record = {**record, "status": "ended", "ended": record["last_active"]}
                self._jobs[job_id] = {
                    "job_id": job_id,
                    "channel": record["channel"],
                    "sender_label": record["sender_label"],
                    "conversation_label": record["conversation_label"],
                    "prompt": record["prompt"],
                    "events": _read_transcript(folder),
                    "status": record["status"],
                    "started": record["started"],
                    "ended": record["ended"],
                    "last_active": record["last_active"],
                    "suspended": record["suspended"],
                    "seq": 0,
                }
                if scheduled_run_cut_short:
                    _write_record(folder, self._jobs[job_id], record["conversation"])
                if record["status"] == "frozen":
                    self._job_of[key] = job_id
                    frozen.append((key, folder, record["suspended"]))
                self._folders[job_id] = folder
        self._trim()
        # What was frozen before the restart has been frozen all along, so its
        # time counts from then. One past its time is ended now.
        now = time.time()
        with self._idle_lock:
            for key, folder, suspended in frozen:
                if self._job_of.get(key) is not None:
                    self._arm_end(key, max(0.0, suspended + _suspended_seconds(folder) - now))

    def drop_saved(self) -> None:
        """Forget every saved conversation. Called once their folders have been deleted."""
        with self._idle_lock, self._jobs_lock:
            for job_id in [job_id for job_id, job in self._jobs.items() if job["status"] in _SAVED]:
                for key in [key for key, held in self._job_of.items() if held == job_id]:
                    del self._job_of[key]
                    self._disarm_end(key)
                self._folders.pop(job_id, None)
                self._remove(job_id)

    def _open_job(self, key: tuple[str, str], child: SupervisorProcess) -> None:
        channel, conversation = key
        job_id = _job_id(key, Path(child.execution_root))
        now = time.time()
        with self._jobs_lock:
            self._jobs[job_id] = {
                "job_id": job_id,
                "channel": channel,
                "sender_label": "",
                "conversation_label": "",
                "prompt": "",
                "events": [],
                "status": "running",
                "started": now,
                "ended": None,
                "last_active": now,
                "suspended": None,
                "seq": 0,
            }
            self._job_of[key] = job_id
            self._folders[job_id] = Path(child.execution_root)

    def _job_event(self, message: InboundMessage, event: dict, *, status: Optional[str] = None) -> None:
        key = (message.channel, message.conversation)
        with self._jobs_lock:
            job = self._jobs.get(self._job_of.get(key, ""))
            if job is None:
                return
            if event.get("type") == "call_requested" and message.starts_call:
                job.update(prompt="Voice call", sender_label=message.sender_label,
                           conversation_label=message.conversation_label)
            if event.get("type") == "workflow_prompt":
                # A browser job is listed as the message that started it:
                # later messages are passes within it, not a new subject. A
                # channel job is listed as its latest message, beside the name
                # of whoever sent that one.
                if message.channel != "browser" or not job["prompt"]:
                    job["prompt"] = str(event.get("text") or "")
                job["sender_label"] = message.sender_label
                # Kept when this message came without one, which is a plugin
                # that could not find the name out this time.
                job["conversation_label"] = message.conversation_label or job["conversation_label"]
                job["status"] = "running"
            elif event.get("type") == "pass_complete":
                job["status"] = "running" if self._queues[key] else "waiting_for_input"
                job.pop("approval", None)
            if status is not None:
                job["status"] = status
            job["last_active"] = time.time()
            job["events"].append(event)
            self._publish(job, event=event)
            folder = self._folders.get(job["job_id"])
            if folder is not None:
                _append_transcript(folder, event)
                if event.get("type") in ("workflow_prompt", "call_requested"):
                    _write_record(folder, job, message.conversation)

    def _end_job(self, key: tuple[str, str]) -> None:
        with self._jobs_lock:
            job = self._jobs.get(self._job_of.pop(key, ""))
            if job is None:
                return
            job["status"] = "ended"
            job.pop("approval", None)
            job["ended"] = time.time()
            job["last_active"] = job["ended"]
            self._publish(job)
            folder = self._folders.get(job["job_id"])
            if folder is not None:
                _write_record(folder, job, key[1])

    def _publish(self, job: dict, **fields) -> None:
        """Hand one job update to ``on_job_event``. Called with ``_jobs_lock`` held."""
        job["seq"] += 1
        self._revision += 1
        job["revision"] = self._revision
        if self.on_job_event is not None:
            self.on_job_event({
                "type": "job", "job_id": job["job_id"], "seq": job["seq"], "revision": job["revision"],
                "channel": job["channel"], "sender_label": job["sender_label"],
                "conversation_label": job["conversation_label"], "status": job["status"],
                "started": job["started"], "ended": job["ended"], "last_active": job["last_active"],
                "approval": job.get("approval"), **fields,
            })

    def _remove(self, job_id: str) -> None:
        """Forget one job that is not running. Called with ``_jobs_lock`` held."""
        job = self._jobs.pop(job_id)
        self._revision += 1
        if self.on_job_event is not None:
            self.on_job_event({"type": "job", "job_id": job_id, "seq": job["seq"] + 1,
                               "revision": self._revision, "removed": True})

    def _notice(self, message: InboundMessage, text: str, *, status: Optional[str] = None) -> None:
        """Say something to the conversation that is not the workflow's answer.

        It goes in the job's transcript whatever the channel. Only a chat
        service is sent it as well: a browser reads the transcript, and a
        schedule has nobody to tell.
        """
        self._job_event(message, {"type": "channel_notice", "text": text}, status=status)
        if _is_chat(message.channel):
            self.relay.send(OutboundMessage(message.channel, message.conversation, text,
                                            reply_to=message.reply_to))

    def freeze_all(self, rid: Optional[int] = None) -> None:
        """Freeze every running conversation, including active passes, when the server stops.

        A scheduled run is ended rather than frozen: the next run starts afresh
        from its schedule, so there is nothing for it to carry on. ``rid`` is
        the request that stopped it, when one did.
        """
        for key in list(self._children):
            if key in self._scheduled:
                self._finish_scheduled(key, OUTCOME_STOPPED, "the server stopped during the run", rid)
            else:
                self._freeze(key, rid)

    def submit(self, message: InboundMessage, endpoint: str, rid: Optional[int] = None, wake: tuple = (), call: str = "") -> None:
        """Run one message in its conversation, thawing or starting the conversation first.

        ``rid`` is the one the message was given when it arrived, if it has
        one yet; a message without one is given one here. ``wake`` makes it an
        event's message rather than a chat prompt: it goes to those
        tasks as a turn of their own, and ``endpoint`` is not used. ``call`` makes
        it a voice call on that task, and its text and ``endpoint`` are not used.

        Raises ``EigenError`` for a browser job that has already ended. Its
        name is the conversation key, so running it again would put a second
        job under the name of one that is still in the record.
        """
        if rid is None:
            rid = self.mint_rid()
        key = (message.channel, message.conversation)
        with self._idle_lock:
            if wake and message.channel == CHAT_SERVER and not any(
                chat["conversation"] == message.conversation for chat in read_chats(CHAT_SERVER)
            ):
                return
            user_id = self._memory_user(message, bool(wake))
            child = self._children.get(key)
            if child is not None and child.is_running() and self._users.get(key) != user_id:
                raise MemoryIdentityError("this conversation started with another sign-in",
                                          code="root.conversations.identity_changed")
            self._disarm_idle(key)
            self._disarm_end(key)
            if child is None or not child.is_running():
                if message.channel == "browser" and key not in self._job_of and message.conversation in self._jobs:
                    raise EigenError("this chat has ended; begin a new one", code="root.conversations.chat_ended_begin_new")
                folder = self._existing_folder(key, child)
                if folder is not None:
                    # Under the lock, so the conversation cannot be trimmed
                    # between finding its folder and starting in it. A child
                    # stopping elsewhere never needs this lock to finish.
                    self._wait_for_stop(folder)
                if child is not None:
                    # A child that died on its own never ran its teardown, so
                    # root takes back what it was granted before the next one
                    # starts under the same log tag.
                    child.close(forget_history=False, rid=rid)
                child = self._start(message, folder, rid, user_id=user_id)
                self._children[key] = child
                if user_id is not None:
                    self._users[key] = user_id
                    if self.on_user_opened is not None:
                        self.on_user_opened(user_id)
                if key not in self._job_of:
                    self._open_job(key, child)
                else:
                    with self._jobs_lock:
                        job = self._jobs.get(self._job_of[key])
                        if job is not None:
                            job["suspended"] = None
                            job.pop("approval", None)
        pending = _Pending(message, endpoint, rid, wake=tuple(wake), call=call)
        if call:
            self._job_event(message, {"type": "call_requested"}, status="running")
        else:
            self._job_event(message, {"type": "workflow_prompt", "text": message.text,
                            "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        if child in self._pending:
            self._queues[key].append(pending)
            if message.channel != "browser" and not pending.wake:
                self._notice(message, "Your message is queued.")
            return
        self._run(child, pending)

    @staticmethod
    def _memory_user(message: InboundMessage, wake: bool) -> Optional[str]:
        """The memory user a message is from: a Chat server visitor's, while memory is on."""
        if message.channel != CHAT_SERVER or memory_settings() is None:
            return None
        return user_for_message(message, wake=wake)

    def _open_call(self, job_id: str) -> Optional[SupervisorProcess]:
        """The child of the browser conversation ``job_id`` if it has a voice call open."""
        child = self._children.get((BROWSER_CHANNEL, job_id))
        pending = self._pending.get(child) if child is not None else None
        return child if pending is not None and pending.call else None

    def call_audio(self, job_id: str, data) -> None:
        """Pass one frame of the page's audio to the call. With no call open it goes nowhere."""
        child = self._open_call(job_id)
        if child is not None:
            child.call_frame({"method": "call_audio", "params": {"data": data}, "unlogged": True})

    def visitor_call_frame(self, event: dict) -> None:
        """Bind audio and disconnects to the exact admitted call, even across redials."""
        key = (CHAT_SERVER, event["conversation"])
        child = self._children.get(key)
        pending = self._pending.get(child)
        marker = event["message_id"]
        if not pending or not pending.message.starts_call or pending.message.message_id != marker:
            if event["type"] == "visitor_hangup" and key in self._queues:
                self._queues[key] = deque(p for p in self._queues[key]
                                          if not (p.message.starts_call and p.message.message_id == marker))
            return
        if pending.disconnected:
            return
        hangup = event["type"] == "visitor_hangup"
        if not hangup and time.monotonic() >= pending.next_access_check:
            # Admission can change mid-call. Check it at most once a second
            # instead of reading the project settings for every audio frame.
            pending.next_access_check = time.monotonic() + 1
            try:
                spec = read_channel_config(CHAT_SERVER)
            except EigenError:
                spec = None
            if not (child.is_running() and spec and spec.builtin and (
                spec.admission == ADMIT_ANYONE or pending.message.sender in spec.allow_from
            )):
                self.relay.send_call(pending.message, ended=True)
                hangup = True
        if hangup:
            pending.disconnected = True
            if pending.call_started:
                child.call_frame({"method": "call_end"})
        elif pending.call_started:
            child.call_frame({"method": "call_audio", "params": {"data": event["data"]}, "unlogged": True})

    def hang_up(self, job_id: str, rid: Optional[int] = None) -> None:
        """End the voice call of ``job_id``, and with it the conversation.

        The conversation ends when the pass does, not now. Stopping the child now
        would discard what the call's tasks are still working on and what they
        publish when the pass finishes.
        """
        key = (BROWSER_CHANNEL, job_id)
        queued = self._queues.get(key)
        if queued:
            self._queues[key] = deque(pending for pending in queued if not pending.call)
        child = self._children.get(key)
        pending = self._pending.get(child) if child is not None else None
        if pending is None:
            self.end(*key, rid=rid)
            return
        pending.end_when_done = True
        if pending.call:
            child.call_frame({"method": "call_end"})

    def typed_into_call(self, message: InboundMessage) -> bool:
        """Give a typed message to the conversation's open call. False if it has none."""
        child = self._children.get((message.channel, message.conversation))
        pending = self._pending.get(child)
        if not pending or not pending.call or pending.disconnected:
            return False
        if message.channel != BROWSER_CHANNEL and (
            not pending.call_started or not pending.message.starts_call or message.user_account != pending.message.user_account
        ):
            return False
        self._job_event(message, {"type": "workflow_prompt", "text": message.text,
                        "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        child.call_frame({"method": "call_input", "params": {"text": message.text}})
        return True

    def latest_browser_conversation(self) -> str:
        """The browser conversation most recently active that has not ended, or "" when there is none."""
        with self._jobs_lock:
            found = [
                (self._jobs[job_id]["last_active"], conversation)
                for (channel, conversation), job_id in self._job_of.items()
                if channel == "browser" and job_id in self._jobs
            ]
        return max(found)[1] if found else ""

    def _existing_folder(self, key: tuple[str, str], child: Optional[SupervisorProcess]) -> Optional[Path]:
        """The folder a conversation already has: a frozen one's, or that of a child that died."""
        if child is not None:
            return Path(child.execution_root)
        with self._jobs_lock:
            return self._folders.get(self._job_of.get(key, ""))

    def _run(self, child: SupervisorProcess, pending: _Pending) -> None:
        self._pending[child] = pending
        message = pending.message
        endpoint = pending.endpoint
        params = {
            "inputs": {endpoint: [message.text]}, "origin": {
                "channel": message.channel, "sender": message.sender,
                "sender_label": message.sender_label, "conversation": message.conversation,
            },
        }
        if pending.chain:
            # The scheduled task has no inputs. The schedule's text is its first turn.
            params["inputs"] = {}
            params["chain"] = pending.chain
            params["opening"] = message.text
        elif pending.call:
            params["inputs"] = {}
            params["call"] = pending.call
        elif pending.wake:
            # The event's text is a turn of their own for each task it wakes.
            params["inputs"] = {}
            params["wake"] = list(pending.wake)
            params["opening"] = message.text
        if pending.config:
            params["config"] = dict(pending.config)
        key = (message.channel, message.conversation)
        submitted = self._refresh_publishers(key, child)
        if submitted:
            submitted = child.run_graph({"method": "run_graph", "params": params}, pending.rid)
        if not submitted:
            self._pending.pop(child, None)
            if message.starts_call:
                self.relay.send_call(message, ended=True)
            if key in self._scheduled:
                self._finish_scheduled(key, OUTCOME_FAILED, "the run's supervisor did not accept its pass")
                return
            self._notice(message, "Could not start your request. Please try again.", status="waiting_for_input")
            self._arm_idle(key)
            return
        if _is_chat(message.channel) and not pending.wake and not pending.call:
            self._notice(message, "Working on your request.")

    def _refresh_publishers(self, key: tuple[str, str], child: SupervisorProcess) -> bool:
        """Start a conversation's publishing folders from the latest version, before a pass. False if one failed.

        Another conversation may have published since this one's last pass.
        A scheduled run's folders were just staged.
        """
        publishers = self._publishers.get(key)
        if not publishers or key in self._scheduled:
            return True
        try:
            published.refresh(publishers, Path(child.execution_root))
        except OSError:
            return False
        return True

    def _finish_pass(self, key: tuple[str, str], child: SupervisorProcess, pending: _Pending, result) -> None:
        """Publish what a conversation's pass wrote, or put its folders back when the pass failed, then raise its events.

        Done before the conversation's next pass starts, while none of its
        sandboxes is working. After a pass that succeeded and was published,
        each task that ran in it raises ``finish_turn``, unless an event
        started the pass, so two tasks that listen to each other cannot keep
        waking each other.
        """
        failed = bool(_pass_failure(result))
        publishers = self._publishers.get(key)
        if publishers:
            folder = Path(child.execution_root)
            try:
                if failed:
                    published.refresh(publishers, folder)
                else:
                    published.publish(publishers, folder, datetime.now(timezone.utc))
            except OSError as e:
                self._job_event(pending.message, {"type": "channel_notice",
                                                  "text": f"What this pass wrote could not be published: {e}"})
                return
        if not failed and not pending.wake:
            self._raise(_finish_turn_events(_ran(result)))

    def _raise(self, events: list) -> None:
        """Hand ``events`` to ``on_events``, on a thread of its own."""
        if not events or self.on_events is None:
            return
        threading.Thread(target=self.on_events, args=(events,), daemon=True, name="semagentic-events").start()

    def close(self) -> None:
        """Freeze every conversation, for the server stopping, and wait for their children to stop.

        Frozen rather than ended, so each carries on when its user next writes
        after the server starts again.
        """
        self.freeze_all()
        # Not counted down while the server is stopped: the next one restores
        # these and counts from when each was frozen.
        with self._idle_lock:
            for key in list(self._end_timers):
                self._disarm_end(key)
        self._pending.clear()
        self._queues.clear()
        self.wait_for_ended()

    def end(self, channel: str, conversation: str, rid: Optional[int] = None) -> None:
        """End one conversation: it is kept, like a frozen one, but takes no more messages.

        The registry entry goes synchronously, so the moment this returns
        nothing can route to the conversation. Stopping its child means
        waiting for its container to stop, which is far too long to hold a
        browser's "End this chat" on, so that happens on a thread of its own.
        A frozen conversation has no child, and is only marked ended.
        ``rid`` is the request that ended it.
        """
        key = (channel, conversation)
        if key in self._scheduled:
            self._finish_scheduled(key, OUTCOME_STOPPED, "the run was ended from the editor", rid)
            return
        with self._idle_lock:
            self._disarm_idle(key)
            self._disarm_end(key)
            self._idle_seconds.pop(key, None)
            child = self._retire(key, rid)
            if child is not None:
                self._drop_passes(key, child)
            elif key not in self._job_of:
                return
            self._end_job(key)
            self._trim()

    def _drop_passes(self, key, child):
        for pending in (self._pending.pop(child, None), *self._queues.pop(key, ())):
            if pending and pending.message.starts_call:
                self.relay.send_call(pending.message, ended=True)

    def end_job(self, job_id: str, rid: Optional[int] = None) -> None:
        """End the conversation ``job_id`` names, from the browser or a channel.

        A browser job is named after its conversation. A channel job is named
        after its folder, so its conversation is looked up.
        """
        with self._jobs_lock:
            key = next((key for key, held in self._job_of.items() if held == job_id), ("browser", job_id))
        self.end(*key, rid=rid)

    def _freeze(self, key: tuple[str, str], rid: Optional[int] = None) -> None:
        """Stop a channel conversation's child, and keep its folder for the user's next message.

        Like :meth:`end`, the registry entry goes synchronously and the child
        stops on a thread of its own. The child is told to keep what its nodes
        remember, which a stop otherwise discards. ``rid`` is the request that
        froze it; one that went idle has none.
        """
        with self._idle_lock:
            self._disarm_idle(key)
            self._idle_seconds.pop(key, None)
            child = self._retire(key, rid)
            if child is None:
                return
            self._drop_passes(key, child)
            with self._jobs_lock:
                job = self._jobs.get(self._job_of.get(key, ""))
                folder = None
                if job is not None:
                    job["status"] = "frozen"
                    job.pop("approval", None)
                    job["suspended"] = time.time()
                    self._publish(job)
                    folder = self._folders.get(job["job_id"])
                    if folder is not None:
                        _write_record(folder, job, key[1])
            if folder is not None:
                self._arm_end(key, _suspended_seconds(folder))
            self._trim()

    def _trim(self) -> None:
        """Delete the saved conversations past the workflow's ``max_saved_conversations``.

        Saved means frozen or ended. The ones least recently active go first.
        A frozen one loses its folder, so its user's next message starts a new
        conversation.
        """
        limit = _saved_limit()
        with self._idle_lock, self._jobs_lock:
            saved = sorted((job for job in self._jobs.values() if job["status"] in _SAVED),
                           key=lambda job: job["last_active"], reverse=True)
            for job in saved[limit:]:
                job_id = job["job_id"]
                for key in [key for key, held in self._job_of.items() if held == job_id]:
                    del self._job_of[key]
                    self._disarm_end(key)
                folder = self._folders.pop(job_id, None)
                self._remove(job_id)
                if folder is not None:
                    self._discard(folder)

    def _arm_idle(self, key: tuple[str, str]) -> None:
        """Start the cutoff for a conversation now waiting for its user.

        Only when nothing is running or queued, which is why the callers are
        the places a pass ends. Browser and channel conversations alike: the
        cutoff freezes, which loses nothing.
        """
        seconds = self._idle_seconds.get(key)
        # None once the conversation has ended or frozen, which a pass
        # finishing as it is stopped can see: there is nothing left to wait for.
        if seconds is None:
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
            self._freeze(key)

    def _arm_end(self, key: tuple[str, str], seconds: float) -> None:
        """Start the countdown to ending a conversation that has just been frozen.

        Called with ``_idle_lock`` held.
        """
        timer = threading.Timer(seconds, self._end_suspended)
        timer.args = (key, timer)
        timer.daemon = True
        self._disarm_end(key)
        self._end_timers[key] = timer
        timer.start()

    def _disarm_end(self, key: tuple[str, str]) -> None:
        timer = self._end_timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _end_suspended(self, key: tuple[str, str], timer: threading.Timer) -> None:
        with self._idle_lock:
            # A message that thawed the conversation first has removed this
            # timer, and so has anything that ended or deleted it.
            if self._end_timers.get(key) is not timer:
                return
            self._end_timers.pop(key, None)
            if key in self._children:
                return
            self.end(*key)

    def _retire(self, key: tuple[str, str], rid: Optional[int]) -> Optional[SupervisorProcess]:
        """Take a conversation's child out of service and start stopping it. Returns the child.

        The child is told to keep what its nodes remember, which a stop
        otherwise discards: the folder outlives it whether the conversation is
        frozen or ended, and only :meth:`_trim` deletes it.

        Both under ``_retiring_lock``, as one step. A caller that finds the
        child gone from ``_children`` -- a reset reading :meth:`active_count`
        -- then also finds its teardown among the threads
        :meth:`wait_for_ended` waits for.
        """
        with self._retiring_lock:
            child = self._children.pop(key, None)
            if child is not None:
                self._spawn(_stop_child, (child, rid), stops=Path(child.execution_root))
        self._publishers.pop(key, None)
        self._users.pop(key, None)
        return child

    def _discard(self, folder: Path) -> None:
        """Delete a saved conversation's folder, once its last child has stopped.

        With audit mode on the folder is kept for review, and only its record
        goes, so it is never taken up again as a frozen conversation.
        """
        retain = system_settings().resolved_audit_mode()
        with self._retiring_lock:
            self._spawn(_discard_folder, (folder, self._stopping.get(folder), retain))

    def _spawn(self, target, args: tuple, *, stops: Optional[Path] = None) -> None:
        """Run ``target`` on a thread that :meth:`wait_for_ended` waits for.

        Called with ``_retiring_lock`` held, and the thread is started under
        it, so ``wait_for_ended`` never finds a thread in the set that it
        cannot join yet.
        """
        thread = threading.Thread(
            target=self._tracked,
            args=(target, args, stops),
            name="conversation-teardown",
            daemon=True,
        )
        self._retiring.add(thread)
        if stops is not None:
            self._stopping[stops] = thread
        thread.start()

    def _tracked(self, target, args, stops: Optional[Path]) -> None:
        try:
            target(*args)
        finally:
            with self._retiring_lock:
                current = threading.current_thread()
                self._retiring.discard(current)
                if stops is not None and self._stopping.get(stops) is current:
                    del self._stopping[stops]

    def _wait_for_stop(self, folder: Path) -> None:
        with self._retiring_lock:
            thread = self._stopping.get(folder)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_STOP_WAIT_SECONDS)

    def wait_for_ended(self, timeout: float = 30.0) -> None:
        """Wait for the teardowns and deletions already started to finish.

        The bound is on the whole set, not on each one: a wedged child must not
        let a queue of them hold shutdown open for a multiple of it.
        """
        with self._retiring_lock:
            threads = list(self._retiring)
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _start(self, message: InboundMessage, folder: Optional[Path], rid: int, chain: str = "", *,
               user_id: Optional[str] = None, workflow: Optional[GraphSpec] = None,
               binding: Optional[MemoryBinding] = None) -> SupervisorProcess:
        """Start a child for ``message``'s conversation, in ``folder`` if it already has one.

        The authored workflow is copied in either way, so a thawed conversation
        runs what is authored now. Its nodes keep what they remember by name,
        and a node no longer in the workflow loses its folder. ``chain`` is a
        scheduled run's scheduled task. For compaction, root supplies a
        dedicated ``workflow``.

        Each task the child runs that publishes is given its folder to publish
        in, holding the current version, before the child starts.

        ``user_id`` binds the conversation's interactive task to that user's
        memory. For compaction the caller supplies ``binding``. Either way the
        child's requests to root carry the binding, which the child never sees.
        """
        key = (message.channel, message.conversation)
        root = folder if folder is not None else self._new_execution_root()
        try:
            if workflow is not None:
                write_workflow(workflow, root / "workflow.yaml")
                graph = workflow
            else:
                graph = snapshot_graph(root / "workflow.yaml")
        except OSError as e:
            raise EigenError(f"could not snapshot authored workflow: {e}", code="root.conversations.could_not_snapshot_authored")
        if user_id is not None:
            config = memory_settings()
            if config is not None:
                binding = memory_binding(user_id, graph, config, message.conversation)
        if folder is not None:
            _drop_departed_nodes(root, graph)
        runs = graph.chain(chain) if chain else graph.conversation_tasks()
        publishers = graph.publishing_tasks() & runs
        try:
            published.stage(publishers, root)
        except OSError as e:
            raise EigenError(f"could not prepare the folders this conversation publishes from: {e}", code="root.conversations.could_not_prepare_folders")
        self._publishers[key] = publishers
        minutes = graph.settings.idle_timeout_minutes
        self._idle_seconds[key] = minutes * SECONDS_PER_MINUTE
        settings = system_settings()
        audit_log_path = str(_audit_log_path(root)) if settings.resolved_audit_mode() else None
        service = partial(self.service, memory=binding) if binding is not None else self.service
        if self.interactive_maps and message.channel == CHAT_SERVER and message.conversation.startswith("~"):
            service = partial(service, visitor=message.conversation)
        child = self.process_factory(
            str(root),
            audit_log_path=audit_log_path,
            log_path=settings.log_path,
            service=service,
            on_event=lambda event: self._event(child, event),
        )
        child.start(rid)
        return child

    @staticmethod
    def _new_execution_root():
        root = conversations_root()
        for _ in range(8):
            candidate = root / secrets.token_hex(6)
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            return candidate
        raise EigenError("could not allocate a unique execution root", code="root.conversations.could_not_allocate_unique")

    def _workflow_approval(self, child: SupervisorProcess, frame: dict) -> None:
        approval = frame["event"]
        with self._jobs_lock:
            pending = self._pending.get(child)
            if pending is not None and pending.rid == frame["rid"] and pending.message.channel == BROWSER_CHANNEL:
                key = (BROWSER_CHANNEL, pending.message.conversation)
                job = self._jobs.get(self._job_of.get(key, ""))
                if job is not None and self._children.get(key) is child and self.browser_attached():
                    job["approval"] = approval
                    self._publish(job)
                    if self.browser_attached():
                        return
                    # Publishing can discover that the connection has gone.
                    del job["approval"]
                    self._publish(job)
        child.answer_approval(approval["approval_id"], False)

    def answer_approval(self, job_id: str, approval_id: int, approved: bool) -> None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            approval = job.get("approval") if job is not None else None
            child = self._children.get((BROWSER_CHANNEL, job_id))
            if child is None or approval is None or approval["approval_id"] != approval_id:
                raise EigenError("this approval is no longer pending", code="root.conversations.no_pending_approval")
            if not child.answer_approval(approval_id, approved):
                raise EigenError("could not send the approval decision to the conversation",
                                 code="root.conversations.approval_send_failed")
            del job["approval"]
            self._publish(job)

    def deny_unattended_approvals(self) -> None:
        with self._jobs_lock:
            if self.browser_attached():
                return
            for job_id, job in self._jobs.items():
                approval = job.pop("approval", None)
                if approval is not None:
                    child = self._children.get((BROWSER_CHANNEL, job_id))
                    if child is not None:
                        child.answer_approval(approval["approval_id"], False)
                    self._publish(job)

    def _visitor_event(self, pending: _Pending, event: dict) -> dict:
        """Publish only the interactive task's renders when that turn sends a reply."""
        event = dict(event)
        event.pop("published_maps", None)
        event.pop("visitor_map", None)
        node = event.get("node")
        if pending.message.starts_call and node == pending.call:
            self._visitor_voice_event(pending, event)
        if not self.interactive_maps or not node or pending.endpoint != f"{node}:input":
            return event
        kind = event.get("type")
        if kind == "tool_result":
            name = event.get("name")
            parts = split_tool_name(name)
            if not parts or parts[1] != "render_map_tool":
                return event
            app = event.get("app")
            if (event.get("is_error") or not isinstance(app, dict) or "error" in app
                    or app.get("tool") != name or app.get("uri") != MAPBOX_APP_URI):
                pending.map_error = True
            elif len(pending.maps) < 4:
                event["visitor_map"] = "m_" + secrets.token_hex(16)
                pending.maps.append(event["visitor_map"])
        elif kind == "output":
            output = event.get("output") or {}
            if output.get("node") == node and output.get("port") == "output":
                if pending.maps:
                    event["published_maps"] = pending.maps
                elif pending.map_error:
                    event["output"] = {**output, "text": (str(output.get("text") or "") +
                                       "\n\nMap unavailable. Ask for a new route or a static map.").strip()}
                pending.maps, pending.map_error = [], False
        elif kind == "agent_finished":
            pending.maps, pending.map_error = [], False
        return event

    def _visitor_voice_event(self, pending, event):
        message = pending.message
        kind = event.get("type")
        if kind == "call_started":
            pending.call_started = True
            if pending.disconnected:
                child = self._children.get((message.channel, message.conversation))
                if child:
                    child.call_frame({"method": "call_end"})
            else:
                self.relay.send_call(message, started=True)
        elif kind == "call_said" and event.get("role") in ("user", "model") and event.get("text"):
            self.relay.send(OutboundMessage(message.channel, message.conversation, str(event["text"]),
                                           reply_to=message.reply_to, visitor_speech=event["role"] == "user"))
        elif kind == "call_ended":
            pending.disconnected = True
            self.relay.send_call(message, ended=True)

    def visitor_map(self, conversation: str, key: str) -> dict:
        """Resolve a publication in the current chat, including while frozen."""
        with self._jobs_lock:
            job_id = self._job_of.get((CHAT_SERVER, conversation))
            job = self._jobs.get(job_id)
            if self.interactive_maps and conversation.startswith("~") and job:
                published = False
                for event in reversed(job["events"]):
                    if event.get("type") == "output" and key in event.get("published_maps", ()):
                        published = True
                    if published and event.get("type") == "tool_result" and event.get("visitor_map") == key:
                        return event["app"]
        raise EigenError("Map is no longer available in this chat.", code="root.conversations.map_unavailable")

    def _event(self, child: SupervisorProcess, frame: dict) -> None:
        if frame.get("type") == "workflow_approval":
            self._workflow_approval(child, frame)
            return
        if frame.get("type") == "call_audio":
            self._call_audio_out(child, frame)
            return
        if frame.get("type") != "workflow_event":
            return
        nested = frame.get("event") or {}
        event = nested.get("event") or {}
        pending = self._pending.get(child)
        maps = ()
        if pending and pending.message.channel == CHAT_SERVER and pending.message.conversation.startswith("~"):
            event = self._visitor_event(pending, event)
            maps = tuple(event.get("published_maps", ()))
        # ``submit`` recorded the prompt before handing the pass over. The
        # child's copy of it would show one prompt twice.
        if pending is not None and event.get("type") != "workflow_prompt":
            self._job_event(pending.message, event)
        if event.get("type") == "pass_complete":
            pending = self._pending.pop(child, None)
            if pending is not None:
                message = pending.message
                key = (message.channel, message.conversation)
                if key in self._scheduled:
                    outcome, detail = _scheduled_outcome(event.get("result"))
                    self._finish_scheduled(key, outcome, detail, ran=_ran(event.get("result")))
                    return
                self._finish_pass(key, child, pending, event.get("result"))
                if message.starts_call:
                    if not pending.disconnected:
                        self.relay.send_call(message, ended=True)
                    if _pass_failure(event.get("result")):
                        self._notice(message, "The voice call failed. Try again or ask the host to check the server.")
                elif _is_chat(message.channel) and not pending.replied and not pending.wake:
                    self._notice(message, "This request finished without a reply. Please try again.")
                if pending.end_when_done:
                    self.end(*key, rid=pending.rid)
                    return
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
        output = event.get("output") or {}
        text = str(output.get("text") or "")
        attachments = output.get("attachments")
        # The page fetches a conversation's images itself, by ``get_media``;
        # only a chat service is sent the bytes.
        if _is_chat(message.channel):
            images = _outbound_images(Path(child.execution_root), attachments)
            said = bool(text or images or maps)
        else:
            images = ()
            said = bool(text or attachments)
        if said:
            pending.replied = True
        if (text or images or maps) and message.channel != SCHEDULE_CHANNEL:
            self.relay.send(OutboundMessage(
                message.channel, message.conversation, without_media_links(text),
                reply_to=message.reply_to, images=images, maps=maps,
            ))

    def _call_audio_out(self, child: SupervisorProcess, frame: dict) -> None:
        """Pass what the call says to the page. Kept nowhere: the transcript is the record."""
        pending = self._pending.get(child)
        if pending is None or not pending.call:
            return
        message = pending.message
        audio = {key: frame[key] for key in ("data", "clear") if key in frame}
        if message.starts_call:
            if not pending.disconnected:
                self.relay.send_call(message, **audio)
            return
        if self.on_job_event is None:
            return
        job_id = self._job_of.get((message.channel, message.conversation))
        if job_id is not None:
            self.on_job_event({
                "type": "call_audio", "job_id": job_id, "unlogged": True,
                **audio,
            })

    # -- scheduled runs -------------------------------------------------------

    def run_scheduled(self, message: InboundMessage, task: str, config: dict, limit_seconds: float) -> bool:
        """Start one run of ``task``'s chain for the schedule ``message`` names.

        False if the chain's last run has not finished. ``message`` comes from
        the ``schedule`` channel, with the schedule's name as its sender label,
        and its text is the scheduled task's first turn. The run ends when its
        pass does, or after ``limit_seconds``, and its outcome goes to
        ``on_scheduled_outcome`` once what it wrote is published or dropped.
        Raises ``EigenError`` when the run cannot start.
        """
        key = (message.channel, message.conversation)
        rid = self.mint_rid()
        with self._idle_lock:
            if task in self._chains_running:
                return False
            self._chains_running.add(task)
        with self._idle_lock:
            try:
                child = self._start(message, None, rid, chain=task)
            except EigenError:
                self._chain_done(task)
                raise
            self._children[key] = child
            run = _ScheduledRun(schedule=message.sender_label, task=task,
                                publishers=self._publishers.pop(key, frozenset()),
                                folder=Path(child.execution_root))
            self._scheduled[key] = run
            self._open_job(key, child)
            timer = threading.Timer(limit_seconds, self._run_limit_reached, args=(key, limit_seconds))
            timer.daemon = True
            run.timer = timer
            timer.start()
        self._job_event(message, {"type": "workflow_prompt", "text": message.text,
                        "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        self._run(child, _Pending(message, "", rid, config=config, chain=task))
        return True

    def run_compaction(self, message: InboundMessage, workflow: GraphSpec, binding: MemoryBinding,
                       config: dict, limit_seconds: float) -> None:
        """Run the scheduled compaction task with access to one user's memory.

        ``message`` comes from the ``schedule`` channel, as a scheduled run's
        does, and its outcome goes to ``on_scheduled_outcome`` under the
        message's sender label. Raises ``EigenError`` when it cannot start.
        """
        key = (message.channel, message.conversation)
        task = binding.node
        rid = self.mint_rid()
        with self._idle_lock:
            child = self._start(message, None, rid, chain=task, workflow=workflow, binding=binding)
            self._children[key] = child
            self._publishers.pop(key, None)
            run = _ScheduledRun(schedule=message.sender_label, task=task, publishers=frozenset(),
                                folder=Path(child.execution_root), compaction=True)
            self._scheduled[key] = run
            self._open_job(key, child)
            timer = threading.Timer(limit_seconds, self._run_limit_reached, args=(key, limit_seconds))
            timer.daemon = True
            run.timer = timer
            timer.start()
        self._job_event(message, {"type": "workflow_prompt", "text": message.text,
                        "origin": {"channel": message.channel, "sender_label": message.sender_label}})
        self._run(child, _Pending(message, "", rid, config=config, chain=task))

    def _run_limit_reached(self, key: tuple[str, str], seconds: float) -> None:
        minutes = round(seconds / SECONDS_PER_MINUTE)
        self._finish_scheduled(key, OUTCOME_TIMED_OUT, f"the run was stopped after {minutes} minutes")

    def _finish_scheduled(self, key: tuple[str, str], outcome: str, detail: str = "",
                          rid: Optional[int] = None, ran: frozenset = frozenset()) -> None:
        """End the scheduled run ``key`` with ``outcome``. A run already ended is left alone.

        Its child stops on a thread of its own, as an ended conversation's
        does. That thread then publishes what the chain wrote, or drops it,
        and reports the outcome. ``ran`` is the tasks that ran in the run's
        pass, each of which raises ``finish_turn`` if the run succeeded and
        what it wrote was published.
        """
        with self._idle_lock:
            run = self._scheduled.pop(key, None)
            if run is None:
                return
            if run.timer is not None:
                run.timer.cancel()
            self._idle_seconds.pop(key, None)
            with self._retiring_lock:
                child = self._children.pop(key, None)
                self._spawn(self._close_scheduled, (child, run, outcome, detail, rid, ran),
                            stops=Path(child.execution_root) if child is not None else None)
            if child is not None:
                self._pending.pop(child, None)
            self._queues.pop(key, None)
            self._end_job(key)
            self._trim()

    def _close_scheduled(self, child: Optional[SupervisorProcess], run: _ScheduledRun, outcome: str,
                         detail: str, rid: Optional[int], ran: frozenset) -> None:
        """Stop a scheduled run's child, then publish what its chain wrote if the run succeeded."""
        raised = frozenset()
        try:
            if child is not None:
                _stop_child(child, rid)
            if outcome == OUTCOME_PUBLISHED and not run.compaction:
                try:
                    if not published.publish(run.publishers, run.folder, datetime.now(timezone.utc)):
                        outcome = OUTCOME_UNCHANGED
                    raised = ran
                except OSError as e:
                    outcome, detail = OUTCOME_FAILED, f"what the run wrote could not be published: {e}"
            published.discard(run.publishers, run.folder)
        finally:
            if not run.compaction:
                self._chain_done(run.task)
        if self.on_scheduled_outcome is not None:
            self.on_scheduled_outcome(run.schedule, outcome, detail)
        self._raise(_finish_turn_events(raised))

    def _chain_done(self, task: str) -> None:
        with self._idle_lock:
            self._chains_running.discard(task)

    def app(self, job_id: str, call_id: str, node: str) -> dict:
        """Only an app result actually recorded in the named conversation."""
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            events = list(job["events"]) if job is not None else []
        for event in reversed(events):
            if (
                event.get("type") == "tool_result" and event.get("id") == call_id
                and event.get("node", "") == node and isinstance(event.get("app"), dict)
            ):
                app = event["app"]
                if app.get("tool") != event.get("name") or "error" in app:
                    raise EigenError("this tool result has no available interactive map", code="root.conversations.tool_result_no_available")
                return app
        raise EigenError("this conversation has no such interactive map", code="root.conversations.conversation_no_such_interactive")

    def media(self, job_id: str, media_id: str) -> dict:
        """One stored image of a conversation, as its type and its bytes in base64.

        Only an image one of that conversation's outputs named. The id is a
        hash, and without this check it would be a way to read any image in
        any conversation.
        """
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            folder = self._folders.get(job_id)
            events = list(job["events"]) if job is not None else []
        if job is None or folder is None:
            raise EigenError(f"no conversation {job_id}", code="root.conversations.no_conversation")
        named = any(
            isinstance(event, dict) and event.get("type") == "output"
            and any(
                isinstance(item, dict) and item.get("id") == media_id
                for item in (event.get("output") or {}).get("attachments") or []
            )
            for event in events
        )
        if not named or not is_media_id(media_id):
            raise EigenError(f"conversation {job_id} has no image {media_id}", code="root.conversations.conversation_no_image")
        found = MediaStore(Path(folder) / MEDIA_DIR).find(media_id)
        if found is None:
            raise EigenError(f"the image {media_id} is no longer stored", code="root.conversations.image_no_longer_stored")
        path, content_type = found
        try:
            data = confined.read_bytes(Path(folder), path, limit=MAX_IMAGE_BYTES)
        except OSError as e:
            raise EigenError(f"could not read the image {media_id}: {e}", code="root.conversations.could_not_read_image")
        return {"content_type": content_type, "data": base64.b64encode(data).decode("ascii")}


def _job_id(key: tuple[str, str], folder: Path) -> str:
    """A conversation's job id.

    A browser names its job itself, and that name is also its conversation key.
    A channel conversation is named after its folder, which is also the name
    its audit log is filed under.
    """
    channel, conversation = key
    return conversation if channel == "browser" else f"{channel}:{Path(folder).name}"


def _outbound_images(folder: Path, attachments) -> tuple:
    """The images an output names, read from the conversation's folder, for the relay to send.

    An image that is no longer stored, or cannot be read, is left out rather
    than failing the reply it came with.
    """
    store = MediaStore(Path(folder) / MEDIA_DIR)
    images = []
    for item in attachments if isinstance(attachments, list) else []:
        attachment = Attachment.from_dict(item)
        found = store.find(attachment.id) if attachment is not None else None
        if found is None:
            continue
        path, content_type = found
        try:
            data = confined.read_bytes(Path(folder), path, limit=MAX_IMAGE_BYTES)
        except OSError:
            continue
        images.append(OutboundImage(content_type, base64.b64encode(data).decode("ascii"), attachment.alt))
    return tuple(images)


def _stop_child(child: SupervisorProcess, rid: Optional[int]) -> None:
    child.close(forget_history=False, rid=rid)


def scheduled_message(schedule_name: str, text: str) -> InboundMessage:
    """The message one run of ``schedule_name`` starts with. Every run is a conversation of its own."""
    return InboundMessage(
        channel=SCHEDULE_CHANNEL,
        conversation=secrets.token_hex(6),
        sender=f"schedule:{schedule_name}",
        message_id=f"schedule-{secrets.token_hex(6)}",
        text=text,
        sender_label=schedule_name,
        conversation_label=schedule_name,
    )


def _finish_turn_events(tasks) -> list:
    """The ``finish_turn`` event of each of ``tasks``, which took a turn in a pass that has just succeeded."""
    now = datetime.now(timezone.utc)
    return [Event(task, EVENT_FINISH_TURN, now) for task in sorted(tasks)]


def _ran(result) -> frozenset:
    """The tasks that ran in a pass and succeeded, from its result."""
    nodes = (result or {}).get("nodes") if isinstance(result, dict) else None
    return frozenset(
        node["node"] for node in (nodes if isinstance(nodes, list) else [])
        if isinstance(node, dict) and node.get("status") == "ok" and isinstance(node.get("node"), str)
    )


def new_browser_job_id() -> str:
    """A job id for a browser conversation root starts itself, in the form the page gives its own."""
    return f"job-{secrets.token_hex(6)}"


def _is_chat(channel: str) -> bool:
    """Whether ``channel`` is a chat service, which is sent notices and replies through the relay."""
    return channel not in (BROWSER_CHANNEL, SCHEDULE_CHANNEL)


def _pass_failure(result) -> str:
    """Why a pass failed, from its result, or "" when every task it ran succeeded."""
    nodes = (result or {}).get("nodes") if isinstance(result, dict) else None
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict) and node.get("status") != "ok":
            detail = str(node.get("detail") or "").strip()
            return f"task '{node.get('node')}' failed" + (f": {detail}" if detail else "")
    return ""


def _scheduled_outcome(result) -> tuple[str, str]:
    """What became of a scheduled run, from its pass's result, and the detail a page shows with it.

    One failed task fails the run, and then nothing the chain wrote is published.
    """
    failure = _pass_failure(result)
    return (OUTCOME_FAILED, failure) if failure else (OUTCOME_PUBLISHED, "")


def _saved_limit() -> int:
    """The authored workflow's ``max_saved_conversations``, or the default if it cannot be read."""
    try:
        return load_workflow(authored_graph_file()).settings.max_saved_conversations
    except EigenError:
        return DEFAULT_MAX_SAVED_CONVERSATIONS


def _suspended_seconds(folder: Path) -> float:
    """How long the conversation in ``folder`` may stay frozen before it is ended.

    From the workflow that conversation runs, the same document its idle
    timeout is read from.
    """
    try:
        minutes = load_workflow(Path(folder) / "workflow.yaml").settings.suspended_timeout_minutes
    except (EigenError, OSError):
        minutes = DEFAULT_SUSPENDED_TIMEOUT_MINUTES
    return minutes * SECONDS_PER_MINUTE


def _audit_log_path(root: Path) -> Path:
    """Where a conversation's audit log goes: named after its folder, in the log directory."""
    return system_settings().resolved_log_dir() / f"{Path(root).name}_log.jsonl"


def _drop_departed_nodes(root: Path, graph: GraphSpec) -> None:
    """Delete the folders of nodes the workflow no longer has, and what they remembered."""
    mounts = Path(root) / WORKSPACE_DIR
    if not mounts.is_dir():
        return
    for entry in mounts.iterdir():
        if entry.name not in graph.nodes and entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)


def _discard_folder(folder: Path, stopping: Optional[threading.Thread], retain: bool) -> None:
    if stopping is not None:
        stopping.join(timeout=_STOP_WAIT_SECONDS)
    if retain:
        (folder / CONVERSATION_FILE).unlink(missing_ok=True)
        return
    shutil.rmtree(folder, ignore_errors=True)
    _audit_log_path(folder).unlink(missing_ok=True)


def _write_record(folder: Path, job: dict, conversation: str) -> None:
    """Write which conversation ``folder`` holds, for a server started later to take it up.

    Replaced whole, so a reader never sees half a record. A record that cannot
    be written costs only what a restart restores: the conversation still
    freezes and thaws while this server runs.
    """
    record = {
        "channel": job["channel"],
        "conversation": conversation,
        "status": "ended" if job["status"] == "ended" else "frozen",
        "sender_label": job["sender_label"],
        "conversation_label": job["conversation_label"],
        "prompt": job["prompt"],
        "started": job["started"],
        "ended": job["ended"],
        "last_active": job["last_active"],
        "suspended": job.get("suspended"),
    }
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=f".{CONVERSATION_FILE}.", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        os.replace(temporary, folder / CONVERSATION_FILE)
    except OSError:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _read_record(folder: Path) -> Optional[dict]:
    """The record :func:`_write_record` wrote, or ``None`` if it is missing or not one."""
    try:
        data = json.loads((folder / CONVERSATION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    channel = data.get("channel")
    conversation = data.get("conversation")
    if not isinstance(channel, str) or not channel:
        return None
    if not isinstance(conversation, str) or not conversation:
        return None
    started = _seconds(data.get("started"))
    if started is None:
        return None
    ended = _seconds(data.get("ended"))
    status = "ended" if data.get("status") == "ended" else "frozen"
    if status == "ended" and ended is None:
        ended = started
    last_active = _seconds(data.get("last_active"))
    if last_active is None:
        last_active = started
    # When it was frozen. A record written while it was running has none, and
    # a conversation still running when the server stopped was last doing
    # something at ``last_active``.
    suspended = _seconds(data.get("suspended"))
    return {
        "channel": channel,
        "conversation": conversation,
        "status": status,
        "sender_label": str(data.get("sender_label") or ""),
        "conversation_label": str(data.get("conversation_label") or ""),
        "prompt": str(data.get("prompt") or ""),
        "started": started,
        "ended": ended if status == "ended" else None,
        "last_active": last_active,
        "suspended": suspended if suspended is not None else last_active,
    }


def _seconds(raw) -> Optional[float]:
    """``raw`` as a time in seconds, or ``None`` if it is not a number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _append_transcript(folder: Path, event: dict) -> None:
    """Add one event to the conversation's transcript. A failed write loses only what the panel shows."""
    try:
        with open(folder / TRANSCRIPT_FILE, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
    except (OSError, TypeError, ValueError):
        pass


def _read_transcript(folder: Path) -> list[dict]:
    """The events :func:`_append_transcript` wrote. A line that does not read back is skipped."""
    events = []
    try:
        with open(folder / TRANSCRIPT_FILE, encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        return []
    return events
