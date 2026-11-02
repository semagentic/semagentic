"""When a workflow's schedules come due, and what is remembered of each run.

The clock is a number the test moves, and the scheduler is driven by calling
``tick`` rather than by its thread, so nothing here waits on real time. Every
schedule is in UTC, so a time in a test is the time it comes due.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from semagentic.graph.workflow_settings import Schedule
from semagentic.root import scheduler as scheduler_mod
from semagentic.root.scheduler import Scheduler
from semagentic.runtime.errors import EigenError, GraphError


def _at(hour, minute=0) -> float:
    return datetime(2026, 10, 26, hour, minute, tzinfo=timezone.utc).timestamp()


def _daily(name="digest", enabled=True, **when) -> Schedule:
    """A schedule that comes due every day at 07:00 UTC, unless ``when`` says otherwise."""
    fields = {"repeat": "day", "at": "07:00", "timezone": "UTC", **when}
    return Schedule(name=name, enabled=enabled, **fields)


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Runs:
    """Stands in for the conversation registry: records each run asked for."""

    def __init__(self):
        self.started = []
        self.busy = False
        self.error = None

    def __call__(self, schedule: Schedule, started_at: float) -> bool:
        if self.error is not None:
            raise self.error
        if self.busy:
            return False
        self.started.append((schedule.name, started_at))
        return True


@pytest.fixture
def state_path(tmp_path):
    return tmp_path / "schedules.json"


def _scheduler(state_path, clock, runs) -> Scheduler:
    return Scheduler(runs, state_path, clock=clock, threaded=False)


def _row(scheduler, schedule) -> dict:
    return scheduler.status([schedule])[0]


def test_a_schedule_runs_once_when_it_comes_due(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])

    scheduler.tick(_at(6, 59))
    assert runs.started == []

    clock.now = _at(7)
    scheduler.tick()
    scheduler.tick()
    assert runs.started == [("digest", _at(7))]
    assert _row(scheduler, _daily())["next"] == _at(7) + 24 * 3600


def test_a_run_missed_within_the_hour_runs_once_when_armed_again(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    _scheduler(state_path, clock, runs).arm([_daily()])

    # The server stopped at 06:00 and came back at 07:30: a new process, the same file.
    clock.now = _at(7, 30)
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    scheduler.tick()

    assert runs.started == [("digest", _at(7, 30))]


def test_a_run_missed_by_more_than_an_hour_is_recorded_and_not_run(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    _scheduler(state_path, clock, runs).arm([_daily()])

    clock.now = _at(9)
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    scheduler.tick()

    assert runs.started == []
    assert _row(scheduler, _daily())["outcome"] == scheduler_mod.OUTCOME_MISSED


def test_many_missed_times_make_one_run(state_path):
    every_quarter_hour = _daily(repeat="quarter-hour", at="")
    clock, runs = _Clock(_at(6)), _Runs()
    _scheduler(state_path, clock, runs).arm([every_quarter_hour])

    clock.now = _at(6, 42)
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([every_quarter_hour])
    scheduler.tick()

    assert len(runs.started) == 1


def test_a_schedule_switched_back_on_does_not_catch_up_on_the_time_it_was_off(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily(enabled=False)])

    clock.now = _at(7, 30)
    scheduler.arm([_daily()])
    scheduler.tick()

    assert runs.started == []


def test_a_run_due_while_the_last_run_is_still_going_is_skipped(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    runs.busy = True

    scheduler.tick(_at(7))

    row = _row(scheduler, _daily())
    assert row["outcome"] == scheduler_mod.OUTCOME_SKIPPED
    assert row["failures"] == 0


def test_a_run_that_cannot_start_counts_as_a_failure(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    runs.error = EigenError("this workflow cannot run")

    scheduler.tick(_at(7))

    row = _row(scheduler, _daily())
    assert (row["outcome"], row["failures"]) == (scheduler_mod.OUTCOME_FAILED, 1)


def test_three_failed_runs_in_a_row_stop_the_schedule_until_it_is_resumed(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    scheduler.record("digest", scheduler_mod.OUTCOME_FAILED)
    scheduler.record("digest", scheduler_mod.OUTCOME_TIMED_OUT)
    scheduler.record("digest", scheduler_mod.OUTCOME_FAILED)

    scheduler.tick(_at(7))
    assert runs.started == []
    row = _row(scheduler, _daily())
    assert row["disabled"] and row["next"] is None

    clock.now = _at(8)
    scheduler.resume("digest")
    scheduler.tick(_at(8) + 24 * 3600 - 3600)
    assert runs.started == [("digest", _at(8) + 24 * 3600 - 3600)]


def test_a_successful_run_clears_the_failures_before_it(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    scheduler.record("digest", scheduler_mod.OUTCOME_FAILED)
    scheduler.record("digest", scheduler_mod.OUTCOME_FAILED)
    scheduler.record("digest", scheduler_mod.OUTCOME_PUBLISHED)
    scheduler.record("digest", scheduler_mod.OUTCOME_FAILED)

    assert _row(scheduler, _daily())["failures"] == 1


def test_a_schedule_that_cannot_be_armed_leaves_the_armed_ones_alone(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])

    with pytest.raises(GraphError):
        scheduler.arm([_daily(timezone="Nowhere/Special")])
    scheduler.tick(_at(7))

    assert runs.started == [("digest", _at(7))]


def test_a_successful_run_leaves_the_schedule_enabled_and_armed(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    schedule = _daily()
    scheduler.arm([schedule])
    assert scheduler.run_now(schedule)
    scheduler.record(schedule.name, scheduler_mod.OUTCOME_PUBLISHED)

    row = _row(scheduler, schedule)
    assert schedule.enabled is True
    assert row["armed"] is True
    assert row["next"] == _at(7)
    assert row["disabled"] == ""


def test_running_now_leaves_the_next_due_time_where_it_was(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])

    assert scheduler.run_now(_daily())
    assert runs.started == [("digest", _at(6))]
    assert _row(scheduler, _daily())["next"] == _at(7)


def test_what_is_remembered_of_a_schedule_the_workflow_dropped_is_forgotten(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily(), _daily(name="weekly", repeat="week", on="monday", at="09:00")])
    scheduler.record("weekly", scheduler_mod.OUTCOME_FAILED)

    scheduler.arm([_daily()])
    scheduler.arm([_daily(), _daily(name="weekly", repeat="week", on="monday", at="09:00")])

    assert _row(scheduler, _daily(name="weekly"))["failures"] == 0


def test_a_disarmed_scheduler_runs_nothing(state_path):
    clock, runs = _Clock(_at(6)), _Runs()
    scheduler = _scheduler(state_path, clock, runs)
    scheduler.arm([_daily()])
    scheduler.disarm()

    scheduler.tick(_at(7))

    assert runs.started == []
