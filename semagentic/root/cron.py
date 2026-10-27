"""Cron expressions: reading one, and working out when it next fires.

Only the expression format comes from Unix cron. Nothing here involves the
system's cron daemon: :mod:`semagentic.root.scheduler` fires a workflow's
schedules from inside the running server.

An expression is five fields separated by spaces: minute (0-59), hour (0-23),
day of month (1-31), month (1-12 or jan-dec) and day of week (0-7 or sun-sat,
where 0 and 7 are both Sunday). A field is ``*``, a number, or a range ``a-b``,
each optionally followed by a step ``/n``, or a comma-separated list of those.
``a/n`` runs from ``a`` to the end of the field's range.

When both day fields are restricted, a day matches if either one does, as in
Unix cron: ``0 9 1 * mon`` fires on the first of each month and on every
Monday. A day field that starts with ``*`` leaves the decision to the other.

The times are wall-clock times in the schedule's time zone. A time that a
daylight-saving change skips does not fire that day. A time that a change
repeats fires once, at its first occurrence.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import FrozenSet, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..runtime.errors import GraphError

# The shortest time allowed between two firings of one schedule. Each firing
# starts a run that spends model tokens with nobody watching.
MIN_INTERVAL_MINUTES = 5

# How far ahead a search for the next firing looks before deciding there is
# none. Nine years covers the longest gap a real expression has: 29 February
# on a given weekday.
_SEARCH_DAYS = 366 * 9

# How many firings, and how far ahead, are compared when checking the interval.
_INTERVAL_SAMPLE = 300
_INTERVAL_HORIZON = timedelta(days=366)

_MONTHS = {name: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_WEEKDAYS = {name: number for number, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}


@dataclass(frozen=True)
class CronExpression:
    minutes: Tuple[int, ...]
    hours: Tuple[int, ...]
    days: FrozenSet[int]
    months: FrozenSet[int]
    # Sunday is 0.
    weekdays: FrozenSet[int]
    # Whether each day field was restricted rather than starting with ``*``,
    # which decides how the two combine.
    days_restricted: bool
    weekdays_restricted: bool

    def matches_day(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        by_day = day.day in self.days
        by_weekday = day.isoweekday() % 7 in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return by_day or by_weekday
        return by_day and by_weekday


def parse(text: str) -> CronExpression:
    """Read a five-field cron expression. Raises :class:`GraphError` saying what is wrong."""
    fields = text.split()
    if len(fields) != 5:
        raise GraphError(
            f"a cron expression has five fields (minute, hour, day of month, month, "
            f"day of week); '{text}' has {len(fields)}"
        )
    minute, hour, day, month, weekday = fields
    weekdays = _field(weekday, "day of week", 0, 7, _WEEKDAYS)
    return CronExpression(
        minutes=tuple(sorted(_field(minute, "minute", 0, 59))),
        hours=tuple(sorted(_field(hour, "hour", 0, 23))),
        days=frozenset(_field(day, "day of month", 1, 31)),
        months=frozenset(_field(month, "month", 1, 12, _MONTHS)),
        weekdays=frozenset(0 if value == 7 else value for value in weekdays),
        days_restricted=not day.startswith("*"),
        weekdays_restricted=not weekday.startswith("*"),
    )


def time_zone(name: str) -> ZoneInfo:
    """The time zone ``name`` names. Raises :class:`GraphError` for one this machine does not know."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise GraphError(f"'{name}' is not a time zone this machine knows, such as America/Los_Angeles")


def standard_offset_minutes(name: str, now: datetime) -> int:
    """The zone's standard UTC offset, without its daylight-saving adjustment."""
    local = now.astimezone(time_zone(name))
    offset, daylight = local.utcoffset(), local.dst()
    if offset is None or daylight is None:
        raise GraphError(f"could not determine the standard UTC offset for '{name}'")
    return int((offset - daylight).total_seconds() // 60)


def next_after(expression: CronExpression, zone: ZoneInfo, after: datetime) -> datetime:
    """The first time ``expression`` fires strictly after ``after``, in UTC.

    ``after`` must carry a time zone. Raises :class:`GraphError` for an
    expression that names no day that exists, such as 30 February.
    """
    after = after.astimezone(timezone.utc)
    day = after.astimezone(zone).date()
    for _ in range(_SEARCH_DAYS):
        if expression.matches_day(day):
            for hour in expression.hours:
                for minute in expression.minutes:
                    candidate = _wall_clock(day, hour, minute, zone)
                    if candidate is not None and candidate > after:
                        return candidate
        day += timedelta(days=1)
    raise GraphError("this cron expression names no day that exists, so it never fires")


def upcoming(expression: CronExpression, zone: ZoneInfo, after: datetime, count: int) -> List[datetime]:
    """The next ``count`` times ``expression`` fires after ``after``, in UTC."""
    times: List[datetime] = []
    moment = after
    for _ in range(count):
        moment = next_after(expression, zone, moment)
        times.append(moment)
    return times


def problem(text: str, zone_name: str, now: datetime) -> str:
    """Why a schedule with this expression and time zone cannot be armed, or "" when it can.

    Besides being readable, its firings must be at least
    :data:`MIN_INTERVAL_MINUTES` apart. That is checked over the firings of
    the coming year, which is enough to meet every gap a five-field expression
    can produce.
    """
    try:
        expression = parse(text)
        zone = time_zone(zone_name)
        previous = next_after(expression, zone, now)
        horizon = now + _INTERVAL_HORIZON
        for _ in range(_INTERVAL_SAMPLE):
            if previous > horizon:
                break
            following = next_after(expression, zone, previous)
            if following - previous < timedelta(minutes=MIN_INTERVAL_MINUTES):
                return (
                    f"this schedule fires {_gap(following - previous)} apart at times; "
                    f"a schedule may fire at most once every {MIN_INTERVAL_MINUTES} minutes"
                )
            previous = following
    except GraphError as e:
        return str(e)
    return ""


def _gap(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def _wall_clock(day: date, hour: int, minute: int, zone: ZoneInfo) -> Optional[datetime]:
    """The moment it is ``hour:minute`` on ``day`` in ``zone``, in UTC, or ``None`` if it never is.

    ``fold`` 0 is the first of a repeated time. A skipped time does not come
    back unchanged from a round trip through UTC.
    """
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
    moment = local.astimezone(timezone.utc)
    if moment.astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None):
        return None
    return moment


def _field(text: str, label: str, low: int, high: int, names: Optional[dict] = None) -> FrozenSet[int]:
    values = set()
    for item in text.split(","):
        if not item:
            raise GraphError(f"the {label} field has an empty item in '{text}'")
        body, slash, step_text = item.partition("/")
        step = 1
        if slash:
            step = _number(step_text, label, names=None)
            if step < 1:
                raise GraphError(f"the {label} field's step must be at least 1, not {step}")
        if body == "*":
            start, end = low, high
        elif "-" in body:
            first, _, last = body.partition("-")
            start, end = _number(first, label, names), _number(last, label, names)
            if start > end:
                raise GraphError(f"the {label} field's range {body} runs backwards")
        else:
            start = _number(body, label, names)
            end = high if slash else start
        for value in (start, end):
            if not low <= value <= high:
                raise GraphError(f"the {label} field must be from {low} to {high}; {value} is outside it")
        values.update(range(start, end + 1, step))
    return frozenset(values)


def _number(text: str, label: str, names: Optional[dict]) -> int:
    if names is not None and text.lower() in names:
        return names[text.lower()]
    if not (text.isascii() and text.isdigit()):
        raise GraphError(f"the {label} field has '{text}', which is not a number")
    return int(text)
