"""When a schedule fires: its next time, the ones after, and whether it can fire at all.

A schedule says how often it repeats and when (see
``graph.workflow_settings.Schedule``). Root works out the moments from that
here, and :mod:`semagentic.root.scheduler` fires them from inside the running
server. Nothing here involves the system's cron daemon.

**The repeats.** ``quarter-hour`` fires at :00, :15, :30 and :45 of every hour,
and ``hour`` at :00. ``hour`` with an ``every`` of more than one fires first at
``at`` on ``starting`` and then every ``every`` hours, counted on the clock. The rest fire once on each day they name, at their ``at``:
``day`` every day, ``weekday`` Monday to Friday, ``week`` on its ``on``
weekday, and ``month`` on its ``on`` day.

**Counting.** A ``day``, ``week`` or ``month`` schedule whose ``every`` is more
than one fires on every ``every``-th one, counted from its ``starting`` date,
which is the first that may fire. Weeks are counted from the Monday of the week
``starting`` falls in, and months from its month. Hours are counted from ``at``
on ``starting``, in wall-clock hours, so across a daylight-saving change one
gap is an hour longer or shorter than the rest.

**Wall-clock times.** ``at`` is a time in the schedule's own zone. A time that
a daylight-saving change skips does not fire that day. A time that a change
repeats fires once, at its first occurrence. The quarter hours and hours are
wall-clock times too, so the hour a change skips has no firings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..graph.workflow_settings import WEEKDAYS, Schedule
from ..runtime.errors import GraphError

# How many days ahead of where it starts a search for the next firing looks.
# The search starts no earlier than a schedule's ``starting``, and from there
# every repeat fires within ten months, or twenty when a daylight-saving change
# skips one firing's time, so two years is past every real gap.
_SEARCH_DAYS = 366 * 2


@dataclass(frozen=True)
class Recurrence:
    """A schedule's firing rule, read once: what the next-firing search needs, with the zone resolved."""

    repeat: str
    every: int
    # A weekly schedule's weekday, Monday 0, or a monthly schedule's day.
    on: Optional[int]
    # The times of day it fires at, in order, as (hour, minute).
    times: Tuple[Tuple[int, int], ...]
    # The hour of day counting starts from, for an hourly schedule that skips.
    first_hour: int
    starting: Optional[date]
    zone: ZoneInfo


def time_zone(name: str) -> ZoneInfo:
    """The time zone ``name`` names. Raises :class:`GraphError` for one this machine does not know."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise GraphError(f"'{name}' is not a time zone this machine knows, such as America/Los_Angeles", code="root.recurrence.not_time_zone_machine")


def standard_offset_minutes(name: str, now: datetime) -> int:
    """The zone's standard UTC offset, without its daylight-saving adjustment."""
    local = now.astimezone(time_zone(name))
    offset, daylight = local.utcoffset(), local.dst()
    if offset is None or daylight is None:
        raise GraphError(f"could not determine the standard UTC offset for '{name}'", code="root.recurrence.could_not_determine_standard")
    return int((offset - daylight).total_seconds() // 60)


def recurrence(schedule: Schedule) -> Recurrence:
    """``schedule``'s firing rule. Raises :class:`GraphError` for a time zone this machine does not know."""
    first_hour = 0
    if schedule.repeat == "quarter-hour":
        times = tuple((hour, minute) for hour in range(24) for minute in (0, 15, 30, 45))
    elif schedule.repeat == "hour" and schedule.every > 1:
        first_hour, minute = (int(part) for part in schedule.at.split(":"))
        times = tuple((hour, minute) for hour in range(24))
    elif schedule.repeat == "hour":
        times = tuple((hour, 0) for hour in range(24))
    else:
        hour, minute = schedule.at.split(":")
        times = ((int(hour), int(minute)),)
    on = None
    if schedule.repeat == "week":
        on = WEEKDAYS.index(schedule.on)
    elif schedule.repeat == "month":
        on = int(schedule.on)
    return Recurrence(
        repeat=schedule.repeat,
        every=schedule.every,
        on=on,
        times=times,
        first_hour=first_hour,
        starting=date.fromisoformat(schedule.starting) if schedule.starting else None,
        zone=time_zone(schedule.timezone),
    )


def problem(schedule: Schedule) -> str:
    """Why ``schedule`` cannot be armed, or "" when it can.

    Its shape was checked when it was read, so what is left is its time zone.
    """
    try:
        recurrence(schedule)
    except GraphError as e:
        return str(e)
    return ""


def next_after(rule: Recurrence, after: datetime) -> datetime:
    """The first time ``rule`` fires strictly after ``after``, in UTC. ``after`` must carry a time zone."""
    after = after.astimezone(timezone.utc)
    day = after.astimezone(rule.zone).date()
    # Nothing fires before the start, however far off it is.
    if rule.starting is not None and day < rule.starting:
        day = rule.starting
    for _ in range(_SEARCH_DAYS):
        if _fires_on(rule, day):
            for hour, minute in rule.times:
                if not _fires_at(rule, day, hour):
                    continue
                candidate = _wall_clock(day, hour, minute, rule.zone)
                if candidate is not None and candidate > after:
                    return candidate
        day += timedelta(days=1)
    raise GraphError("this schedule names no time that comes, so it never fires", code="root.recurrence.schedule_names_no_time")


def upcoming(rule: Recurrence, after: datetime, count: int) -> List[datetime]:
    """The next ``count`` times ``rule`` fires after ``after``, in UTC."""
    times: List[datetime] = []
    moment = after
    for _ in range(count):
        moment = next_after(rule, moment)
        times.append(moment)
    return times


def _fires_on(rule: Recurrence, day: date) -> bool:
    """Whether ``rule`` fires at all on ``day``, a date in its own zone."""
    if rule.repeat == "weekday":
        return day.weekday() < 5
    if rule.repeat == "week" and day.weekday() != rule.on:
        return False
    if rule.repeat == "month" and day.day != rule.on:
        return False
    if rule.every == 1:
        return True
    start = rule.starting
    if day < start:
        return False
    if rule.repeat == "hour":
        return True
    if rule.repeat == "day":
        counted = (day - start).days
    elif rule.repeat == "week":
        counted = (_monday(day) - _monday(start)).days // 7
    else:
        counted = (day.year - start.year) * 12 + day.month - start.month
    return counted % rule.every == 0


def _fires_at(rule: Recurrence, day: date, hour: int) -> bool:
    """Whether an hourly schedule that skips fires at ``hour`` on ``day``. True for every other schedule."""
    if rule.repeat != "hour" or rule.every == 1:
        return True
    counted = (day - rule.starting).days * 24 + hour - rule.first_hour
    return counted >= 0 and counted % rule.every == 0


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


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
