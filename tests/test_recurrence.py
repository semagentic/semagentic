"""When a schedule comes due: each repeat, counting from a start, and wall-clock times.

The times are checked as instants, in UTC, so a test that crosses a
daylight-saving change says exactly which of two wall-clock readings it means.
Los Angeles changes on 8 March 2026 (02:00 becomes 03:00) and on 1 November
2026 (02:00 becomes 01:00).
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from semagentic.graph.workflow_settings import Schedule
from semagentic.root import recurrence
from semagentic.runtime.errors import GraphError

LA = ZoneInfo("America/Los_Angeles")


def _schedule(**fields) -> Schedule:
    return Schedule.from_data({"name": "digest", "timezone": "America/Los_Angeles", **fields}, "a test")


def _next(after: datetime, **fields) -> datetime:
    return recurrence.next_after(recurrence.recurrence(_schedule(**fields)), after)


def _upcoming(after: datetime, count: int, **fields) -> list:
    return recurrence.upcoming(recurrence.recurrence(_schedule(**fields)), after, count)


def _la(*parts) -> datetime:
    return datetime(*parts, tzinfo=LA)


def _utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


# -- each repeat ------------------------------------------------------------

def test_every_15_minutes_comes_due_on_the_quarter_hours():
    assert _upcoming(_la(2026, 10, 23, 10, 7), 3, repeat="quarter-hour") == [
        _la(2026, 10, 23, 10, 15), _la(2026, 10, 23, 10, 30), _la(2026, 10, 23, 10, 45)]


def test_every_hour_comes_due_on_the_hour():
    assert _next(_la(2026, 10, 23, 10, 7), repeat="hour") == _la(2026, 10, 23, 11, 0)


def test_every_day_comes_due_at_its_time_and_strictly_after_the_time_given():
    assert _next(_la(2026, 10, 23, 7, 0), repeat="day", at="07:00") == _la(2026, 10, 24, 7, 0)


def test_every_weekday_skips_the_weekend():
    # Friday 23 October, after its 07:00 has passed.
    assert _next(_la(2026, 10, 23, 8, 0), repeat="weekday", at="07:00") == _la(2026, 10, 26, 7, 0)


def test_every_week_comes_due_on_its_weekday():
    # Friday 23 October; the next Wednesday is the 28th.
    assert _next(_la(2026, 10, 23, 8, 0), repeat="week", on="wednesday", at="09:30") == _la(2026, 10, 28, 9, 30)


def test_every_month_comes_due_on_its_day():
    assert _next(_la(2026, 10, 23, 8, 0), repeat="month", on=1, at="06:00") == _la(2026, 11, 1, 6, 0)


# -- counting ---------------------------------------------------------------

def test_every_two_days_counts_from_its_start_across_a_month_end():
    times = _upcoming(_la(2026, 10, 28, 0, 0), 3, repeat="day", every=2, at="07:00", starting="2026-10-29")
    assert times == [_la(2026, 10, 29, 7, 0), _la(2026, 10, 31, 7, 0), _la(2026, 11, 2, 7, 0)]


def test_every_two_weeks_counts_weeks_from_the_week_it_starts_in():
    # Thursday 29 October starts the count. The Monday of that week is before
    # the start, so the first run is the Monday two weeks on.
    times = _upcoming(_la(2026, 10, 28, 0, 0), 3, repeat="week", every=2, on="monday", at="07:00",
                      starting="2026-10-29")
    assert times == [_la(2026, 11, 9, 7, 0), _la(2026, 11, 23, 7, 0), _la(2026, 12, 7, 7, 0)]


def test_every_three_months_counts_months_from_its_start():
    times = _upcoming(_la(2026, 10, 1, 0, 0), 3, repeat="month", every=3, on=15, at="07:00", starting="2026-10-01")
    assert times == [_la(2026, 10, 15, 7, 0), _la(2027, 1, 15, 7, 0), _la(2027, 4, 15, 7, 0)]


def test_every_three_hours_comes_due_from_its_first_time_on_its_start():
    times = _upcoming(_la(2026, 11, 2, 0, 0), 3, repeat="hour", every=3, at="08:00", starting="2026-11-02")
    assert times == [_la(2026, 11, 2, 8, 0), _la(2026, 11, 2, 11, 0), _la(2026, 11, 2, 14, 0)]


def test_every_five_hours_carries_its_count_across_midnight():
    times = _upcoming(_la(2026, 11, 2, 20, 0), 2, repeat="hour", every=5, at="08:30", starting="2026-11-02")
    assert times == [_la(2026, 11, 2, 23, 30), _la(2026, 11, 3, 4, 30)]


def test_every_ten_months_counts_months_from_its_start():
    times = _upcoming(_la(2026, 10, 1, 0, 0), 2, repeat="month", every=10, on=1, at="07:00", starting="2026-10-01")
    assert times == [_la(2026, 10, 1, 7, 0), _la(2027, 8, 1, 7, 0)]


def test_a_start_more_than_a_year_off_is_found():
    # Thursday 1 June 2028 starts the count, in the week of Monday 29 May,
    # which is before the start. Ten weeks on is Monday 7 August.
    assert _next(_la(2026, 10, 1, 0, 0), repeat="week", every=10, on="monday", at="07:00",
                 starting="2028-06-01") == _la(2028, 8, 7, 7, 0)


def test_nothing_comes_due_before_the_start():
    assert _next(_la(2026, 1, 1, 0, 0), repeat="day", every=2, at="07:00", starting="2026-10-29") == \
        _la(2026, 10, 29, 7, 0)


# -- wall-clock times -------------------------------------------------------

def test_a_time_a_daylight_saving_change_skips_does_not_come_due_that_day():
    assert _next(_la(2026, 3, 7, 3, 0), repeat="day", at="02:30") == _la(2026, 3, 9, 2, 30)


def test_a_time_a_daylight_saving_change_repeats_comes_due_once():
    first = _next(_la(2026, 11, 1, 0, 0), repeat="day", at="01:30")
    assert first == _utc(2026, 11, 1, 8, 30)   # 01:30 PDT
    assert _next(first, repeat="day", at="01:30") == _utc(2026, 11, 2, 9, 30)   # 01:30 PST, a day later


def test_the_answer_is_in_utc_whatever_zone_it_was_asked_in():
    answer = _next(_utc(2026, 10, 23, 12, 0), repeat="day", at="07:00")
    assert answer.utcoffset().total_seconds() == 0
    assert answer == _utc(2026, 10, 23, 14, 0)


# -- time zones -------------------------------------------------------------

def test_an_unknown_time_zone_is_refused():
    with pytest.raises(GraphError):
        recurrence.time_zone("Mars/Olympus_Mons")
    with pytest.raises(GraphError):
        recurrence.time_zone("../etc/passwd")


def test_a_schedule_in_an_unknown_zone_has_a_problem_and_one_in_a_known_zone_has_none():
    assert recurrence.problem(_schedule(repeat="day", at="07:00")) == ""
    assert recurrence.problem(_schedule(repeat="day", at="07:00", timezone="Nowhere/Special")) != ""


@pytest.mark.parametrize("name, expected", [
    ("America/Los_Angeles", -480),
    ("America/New_York", -300),
    ("America/St_Johns", -210),
    ("Asia/Kolkata", 330),
    ("Asia/Kathmandu", 345),
    ("Australia/Lord_Howe", 630),
    ("Australia/Eucla", 525),
    ("Pacific/Chatham", 765),
    ("UTC", 0),
])
@pytest.mark.parametrize("month", [1, 7])
def test_standard_offsets_exclude_seasonal_daylight_saving(name, expected, month):
    assert recurrence.standard_offset_minutes(name, _utc(2026, month, 15, 12)) == expected


def test_a_standard_offset_for_an_unknown_zone_is_refused():
    with pytest.raises(GraphError) as raised:
        recurrence.standard_offset_minutes("Mars/Olympus_Mons", _utc(2026, 10, 26, 12))
    assert raised.value.code == "root.recurrence.not_time_zone_machine"
