"""Cron expressions: which times they name, and which ones a schedule may use.

The times are checked as instants, in UTC, so a test that crosses a
daylight-saving change says exactly which of two wall-clock readings it means.
Los Angeles changes on 8 March 2026 (02:00 becomes 03:00) and on 1 November
2026 (02:00 becomes 01:00).
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from semagentic.root import cron
from semagentic.runtime.errors import GraphError

LA = ZoneInfo("America/Los_Angeles")


def _next(expression: str, after: datetime, zone=LA) -> datetime:
    return cron.next_after(cron.parse(expression), zone, after)


def _la(*parts) -> datetime:
    return datetime(*parts, tzinfo=LA)


def _utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def test_a_weekday_schedule_skips_the_weekend():
    # Friday 23 October, after its 07:00 has passed.
    assert _next("0 7 * * 1-5", _la(2026, 10, 23, 8, 0)) == _la(2026, 10, 26, 7, 0)


def test_a_step_runs_from_the_start_of_the_field():
    assert _next("*/15 * * * *", _la(2026, 10, 23, 10, 7)) == _la(2026, 10, 23, 10, 15)
    assert _next("5/20 * * * *", _la(2026, 10, 23, 10, 26)) == _la(2026, 10, 23, 10, 45)


def test_the_next_firing_is_strictly_after_the_time_given():
    assert _next("0 7 * * *", _la(2026, 10, 23, 7, 0)) == _la(2026, 10, 24, 7, 0)


def test_two_restricted_day_fields_match_a_day_either_one_names():
    # 1 November 2026 is a Sunday: the first of the month, but not a Monday.
    after = _la(2026, 10, 31, 12, 0)
    first = _next("0 9 1 * mon", after)
    assert first == _la(2026, 11, 1, 9, 0)
    assert _next("0 9 1 * mon", first) == _la(2026, 11, 2, 9, 0)


def test_a_day_field_starting_with_a_star_leaves_the_day_to_the_other():
    assert _next("0 9 */1 * mon", _la(2026, 10, 31, 12, 0)) == _la(2026, 11, 2, 9, 0)


def test_sunday_is_both_zero_and_seven_and_names_are_read():
    after = _la(2026, 10, 26, 12, 0)
    sunday = _la(2026, 11, 1, 9, 0)
    assert _next("0 9 * * 0", after) == sunday
    assert _next("0 9 * * 7", after) == sunday
    assert _next("0 9 * NOV Sun", after) == sunday


def test_a_time_a_daylight_saving_change_skips_does_not_fire_that_day():
    assert _next("30 2 * * *", _la(2026, 3, 7, 3, 0)) == _la(2026, 3, 9, 2, 30)


def test_a_time_a_daylight_saving_change_repeats_fires_once():
    first = _next("30 1 * * *", _la(2026, 11, 1, 0, 0))
    assert first == _utc(2026, 11, 1, 8, 30)   # 01:30 PDT
    assert _next("30 1 * * *", first) == _utc(2026, 11, 2, 9, 30)   # 01:30 PST, a day later


def test_the_answer_is_in_utc_whatever_zone_it_was_asked_in():
    answer = _next("0 7 * * *", _utc(2026, 10, 23, 12, 0))
    assert answer.utcoffset().total_seconds() == 0
    assert answer == _utc(2026, 10, 23, 14, 0)


def test_upcoming_lists_successive_firings():
    times = cron.upcoming(cron.parse("0 */6 * * *"), ZoneInfo("UTC"), _utc(2026, 10, 23, 1, 0), 3)
    assert times == [_utc(2026, 10, 23, 6), _utc(2026, 10, 23, 12), _utc(2026, 10, 23, 18)]


@pytest.mark.parametrize("expression", [
    "0 7 * *",
    "0 7 * * * *",
    "60 * * * *",
    "* 24 * * *",
    "* * 0 * *",
    "* * * 13 *",
    "* * * * 8",
    "5-1 * * * *",
    "*/0 * * * *",
    "1,,2 * * * *",
    "a * * * *",
    "² * * * *",
    "* * * foo *",
])
def test_an_expression_that_is_not_five_valid_fields_is_refused(expression):
    with pytest.raises(GraphError):
        cron.parse(expression)


def test_an_unknown_time_zone_is_refused():
    with pytest.raises(GraphError):
        cron.time_zone("Mars/Olympus_Mons")
    with pytest.raises(GraphError):
        cron.time_zone("../etc/passwd")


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
    assert cron.standard_offset_minutes(name, _utc(2026, month, 15, 12)) == expected


def test_a_standard_offset_for_an_unknown_zone_is_refused():
    with pytest.raises(GraphError, match="not a time zone"):
        cron.standard_offset_minutes("Mars/Olympus_Mons", _utc(2026, 10, 26, 12))


NOW = _utc(2026, 10, 26, 12, 0)


@pytest.mark.parametrize("expression", ["*/5 * * * *", "0 7 * * 1-5", "0 0 29 2 *", "0,30 9-17 * * *"])
def test_a_schedule_at_least_five_minutes_apart_has_no_problem(expression):
    assert cron.problem(expression, "America/Los_Angeles", NOW) == ""


@pytest.mark.parametrize("expression", [
    "* * * * *",
    "*/4 * * * *",
    # Close together only on one day a month.
    "0,1 9 1 * *",
    # 23:58 and then 00:00: close together across midnight.
    "58,0 23,0 * * *",
])
def test_a_schedule_that_fires_closer_than_five_minutes_has_a_problem(expression):
    assert cron.problem(expression, "America/Los_Angeles", NOW) != ""


def test_a_schedule_that_never_fires_has_a_problem():
    assert cron.problem("0 0 30 2 *", "UTC", NOW) != ""


def test_a_schedule_in_an_unknown_zone_has_a_problem():
    assert cron.problem("0 7 * * *", "Nowhere/Special", NOW) != ""
