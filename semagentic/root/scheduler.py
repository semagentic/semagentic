"""Run schedules declared in the server's workflow.

Each schedule belongs to a task, and each one that comes due runs that task's chain. A
schedule comes due only while the server is running.
**Start server** arms the schedules and **Stop server** disarms them. When
each comes due is worked out in :mod:`semagentic.root.recurrence`; nothing here
involves the system's cron daemon.

**What is remembered.** ``.semagentic/schedules.json`` holds, for each
schedule, the time up to which its due times have been dealt with, what became of
its last run, and how many runs in a row have failed. It is root's own file,
outside every sandbox, and it is what lets a run missed while the server was
down be noticed when it comes back.

**A missed time is run once, if it is recent.** A run that came due while
nothing could run it is run when the scheduler next looks, if one came due
within :data:`CATCH_UP_SECONDS`. Older ones are recorded as missed and not run.
Several missed times never become several runs.

**Runs of one chain never overlap.** A run that comes due while the
previous run of its chain is still going is recorded as skipped. Each run is a
conversation of its own, so two could run side by side, but a run slower than
its schedule would then start more runs than finish, with nobody watching, and
two runs would be writing the same folders to publish. Runs of two different
chains may overlap.

**Failures stop a schedule.** After :data:`FAILURES_BEFORE_DISABLE` failed runs
in a row the schedule stops running until someone resumes it, so a broken run
does not spend tokens with nobody watching.

:meth:`Scheduler.tick` makes every decision, from a clock it is handed, so a
test advances time by calling it rather than by waiting.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from ..graph.workflow_settings import Schedule
from ..runtime.errors import EigenError, GraphError
from . import recurrence
from .recurrence import Recurrence

# How long after a run came due it is still started.
CATCH_UP_SECONDS = 60 * 60
FAILURES_BEFORE_DISABLE = 3
# The longest the scheduler's thread waits before it reads the clock again. A
# machine that sleeps stops the monotonic clock a wait is measured on, so a
# long wait could end hours after the time it was meant to.
_LONGEST_WAIT_SECONDS = 60.0

# Task schedule names start with a letter or digit, so this name belongs to memory alone.
COMPACTION_SCHEDULE = ":compaction"

# What became of a schedule's last run.
OUTCOME_RUNNING = "running"
# Every task in the run finished, and what they wrote is published.
OUTCOME_PUBLISHED = "published"
# Every task in the run finished, and nothing it wrote differed from what was
# already published, so no new version went out.
OUTCOME_UNCHANGED = "unchanged"
OUTCOME_FAILED = "failed"
OUTCOME_TIMED_OUT = "timed_out"
# The server stopped during the run, or someone ended the run.
OUTCOME_STOPPED = "stopped"
# The previous run was still going.
OUTCOME_SKIPPED = "skipped"
# It came due while nothing was running, too long ago to run now.
OUTCOME_MISSED = "missed"
# Memory compaction finished and each updated user has a new index.
OUTCOME_DONE = "done"

_FAILURES = frozenset({OUTCOME_FAILED, OUTCOME_TIMED_OUT})
_SUCCESSES = frozenset({OUTCOME_PUBLISHED, OUTCOME_UNCHANGED, OUTCOME_DONE})


class Scheduler:
    """Run the server's schedules, one run of each chain at a time."""

    def __init__(
        self,
        start_run: Callable[[Schedule, float], bool],
        state_path: Path,
        *,
        clock: Callable[[], float] = time.time,
        on_change: Optional[Callable[[], None]] = None,
        threaded: bool = True,
    ):
        # Starts one run of ``schedule`` at the given time. False
        # when a run is still going. Raises ``EigenError`` when it cannot start
        # one; the run's own outcome comes back later through :meth:`record`.
        self.start_run = start_run
        self.state_path = Path(state_path)
        self.clock = clock
        # Told after anything a page shows has changed.
        self.on_change = on_change
        # False leaves calling :meth:`tick` to the caller, which is how a test
        # moves time on without a thread reading the same clock.
        self.threaded = threaded
        # Guards everything below, and is notified to make the thread look again.
        self._lock = threading.Condition()
        self._armed: Dict[str, Tuple[Schedule, Recurrence]] = {}
        # When each armed schedule next comes due, in seconds since the epoch.
        self._next: Dict[str, float] = {}
        self._state: Dict[str, dict] = _read_state(self.state_path)
        self._thread: Optional[threading.Thread] = None

    def arm(self, schedules: Iterable[Schedule]) -> None:
        """Run the enabled ones of ``schedules`` from now on, in place of whatever was armed.

        ``schedules`` is every schedule the workflow has, so what is remembered
        of one it no longer has is dropped. Raises :class:`GraphError` for one
        that cannot be armed, and then arms nothing new.
        """
        schedules = list(schedules)
        now = self.clock()
        armed = {}
        for schedule in schedules:
            if not schedule.enabled:
                continue
            reason = recurrence.problem(schedule)
            if reason:
                raise GraphError(f"schedule '{schedule.name}': {reason}", code="root.scheduler.schedule")
            armed[schedule.name] = (schedule, recurrence.recurrence(schedule))
        with self._lock:
            names = {schedule.name for schedule in schedules}
            self._state = {name: state for name, state in self._state.items() if name in names}
            self._armed = armed
            self._next = {}
            for schedule in schedules:
                state = self._state.setdefault(schedule.name, {})
                was_on = state.get("enabled", True)
                state["enabled"] = schedule.enabled
                if schedule.name not in armed:
                    continue
                if state.get("disabled"):
                    continue
                # A schedule armed for the first time, or switched back on,
                # starts from now: nothing that came due before was its to run.
                # Any other starts from where it was last dealt with, so a
                # run that came due while it was not armed is found by the
                # next tick.
                checked = _seconds(state.get("checked"))
                if checked is None or not was_on:
                    state["checked"] = checked = now
                _, rule = armed[schedule.name]
                self._next[schedule.name] = recurrence.next_after(rule, _moment(checked)).timestamp()
            self._save()
            if self.threaded and self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
                self._thread.start()
            self._lock.notify_all()
        self._changed()

    def disarm(self) -> None:
        """Stop running them. What has been dealt with is kept, so the next arm finds what it missed."""
        with self._lock:
            was_armed = bool(self._armed)
            self._armed = {}
            self._next = {}
            thread, self._thread = self._thread, None
            self._lock.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        if was_armed:
            self._changed()

    def tick(self, now: Optional[float] = None) -> None:
        """Deal with every armed schedule that has come due by ``now``, and start the runs it calls for."""
        now = self.clock() if now is None else now
        due: List[Schedule] = []
        changed = False
        with self._lock:
            for name, at in list(self._next.items()):
                if at > now:
                    continue
                changed = True
                schedule, rule = self._armed[name]
                state = self._state.setdefault(name, {})
                recent = at >= now - CATCH_UP_SECONDS or (
                    recurrence.next_after(rule, _moment(now - CATCH_UP_SECONDS)).timestamp() <= now
                )
                if recent:
                    due.append(schedule)
                    state.update(last_started=now, outcome=OUTCOME_RUNNING, detail="", at=now)
                else:
                    state.update(outcome=OUTCOME_MISSED, at=now,
                                 detail=f"it was due at {_moment(at).isoformat()} while the server was stopped")
                state["checked"] = now
                self._next[name] = recurrence.next_after(rule, _moment(now)).timestamp()
            if changed:
                self._save()
        for schedule in due:
            self._start(schedule, now)
        if changed:
            self._changed()

    def run_now(self, schedule: Schedule) -> bool:
        """Start one run of ``schedule`` at once, armed or not. False when a run is still going.

        When it next comes due on its own is left as it was.
        """
        now = self.clock()
        with self._lock:
            self._state.setdefault(schedule.name, {}).update(
                last_started=now, outcome=OUTCOME_RUNNING, detail="", at=now)
            self._save()
        started = self._start(schedule, now)
        self._changed()
        return started

    def record(self, name: str, outcome: str, detail: str = "") -> None:
        """What became of a run of ``name``. A failure counts towards stopping the schedule."""
        with self._lock:
            state = self._state.setdefault(name, {})
            state.update(outcome=outcome, detail=detail, at=self.clock())
            if outcome in _FAILURES:
                failures = int(state.get("failures") or 0) + 1
                state["failures"] = failures
                if failures >= FAILURES_BEFORE_DISABLE:
                    state["disabled"] = f"stopped after {failures} failed runs in a row"
                    self._next.pop(name, None)
            elif outcome in _SUCCESSES:
                state["failures"] = 0
            self._save()
        self._changed()

    def resume(self, name: str) -> None:
        """Let a schedule that failures stopped run again, from now."""
        now = self.clock()
        with self._lock:
            state = self._state.setdefault(name, {})
            state.pop("disabled", None)
            state["failures"] = 0
            state["checked"] = now
            if name in self._armed:
                _, rule = self._armed[name]
                self._next[name] = recurrence.next_after(rule, _moment(now)).timestamp()
                self._lock.notify_all()
            self._save()
        self._changed()

    def next_due(self) -> Optional[float]:
        """When the soonest armed schedule next comes due, or ``None`` when none is armed."""
        with self._lock:
            return min(self._next.values(), default=None)

    def status(self, schedules: Iterable[Schedule]) -> List[dict]:
        """What a page shows of each of ``schedules``, in their order. Times are seconds since the epoch."""
        with self._lock:
            rows = []
            for schedule in schedules:
                state = self._state.get(schedule.name, {})
                rows.append({
                    "name": schedule.name,
                    "task": schedule.task,
                    "armed": schedule.name in self._armed,
                    "next": self._next.get(schedule.name),
                    "last_started": _seconds(state.get("last_started")),
                    "outcome": str(state.get("outcome") or ""),
                    "detail": str(state.get("detail") or ""),
                    "at": _seconds(state.get("at")),
                    "failures": int(state.get("failures") or 0),
                    "disabled": str(state.get("disabled") or ""),
                })
            return rows

    def _start(self, schedule: Schedule, started_at: float) -> bool:
        try:
            started = self.start_run(schedule, started_at)
        except EigenError as e:
            self.record(schedule.name, OUTCOME_FAILED, str(e))
            return False
        if not started:
            self.record(schedule.name, OUTCOME_SKIPPED, "the previous run was still going")
        return started

    def _loop(self) -> None:
        current = threading.current_thread()
        while True:
            with self._lock:
                if self._thread is not current:
                    return
            self.tick()
            with self._lock:
                if self._thread is not current:
                    return
                soonest = min(self._next.values(), default=None)
                wait = _LONGEST_WAIT_SECONDS
                if soonest is not None:
                    wait = min(wait, max(0.0, soonest - self.clock()))
                self._lock.wait(wait)

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def _save(self) -> None:
        """Write what is remembered. Called with the lock held.

        Replaced whole, so a reader never sees half of it. A write that fails
        costs only what a restart would have caught up on.
        """
        temporary = None
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{self.state_path.name}.", dir=self.state_path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(self._state, stream)
            os.replace(temporary, self.state_path)
        except OSError:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass


def _read_state(path: Path) -> Dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    states = {str(name): dict(state) for name, state in data.items() if isinstance(state, dict)}
    # Keep the last run and any pause after repeated failures in older projects.
    if ":dream" in states:
        states.setdefault(COMPACTION_SCHEDULE, states.pop(":dream"))
    return states


def _moment(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _seconds(raw) -> Optional[float]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)
