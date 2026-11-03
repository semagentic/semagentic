"""Settings shared by all nodes in a workflow run."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as date_type
from typing import List, Optional, Tuple, Union

from ..config import PERMISSION_ASK, PERMISSION_AUTO, PERMISSION_PLAN
from ..runtime.errors import GraphError

DEFAULT_MAX_PARALLEL = 4
DEFAULT_IDLE_TIMEOUT_MINUTES = 5
IDLE_TIMEOUT_MINUTES_RANGE = (1, 60)
DEFAULT_SUSPENDED_TIMEOUT_MINUTES = 90
SUSPENDED_TIMEOUT_MINUTES_RANGE = (60, 300)
DEFAULT_MAX_SAVED_CONVERSATIONS = 64
MAX_SAVED_CONVERSATIONS_CEILING = 256

# The input of a workflow whose conversations are the browser client's own chat.
INPUT_LOCAL = "local"

PERMISSION_MODES = (PERMISSION_ASK, PERMISSION_AUTO, PERMISSION_PLAN)

# A schedule's name: the same shape as a task's, because both are written into
# records and shown as labels.
_SCHEDULE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# How often a schedule comes due. ``quarter-hour`` comes due on the quarter hour, and
# ``hour`` on the hour, or every ``every`` hours from ``at`` on ``starting``.
# The rest come due once on each day they name, at ``at``.
REPEATS = ("quarter-hour", "hour", "day", "weekday", "week", "month")
# The repeats that come due at a time of day, and so have an ``at``. An hourly
# schedule has one too when its ``every`` is more than one: the first run.
TIMED_REPEATS = ("day", "weekday", "week", "month")
# The repeats that may skip: every second hour, day, week or month, and so on.
COUNTED_REPEATS = ("hour", "day", "week", "month")
MAX_EVERY = 10
# The days a weekly schedule may come due on, Monday first, as Python numbers them.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# The last day of the month a monthly schedule may come due on. Every month has it.
LAST_MONTH_DAY = 28

_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class Schedule:
    """One schedule that starts a task, as its author wrote it.

    A schedule is written under the task it starts. Its shape is checked here.
    Whether its time zone exists is decided in :mod:`semagentic.root.recurrence`:
    root is the only process that runs a schedule, and this package is copied
    into the sandbox image, which need not have the time-zone database.
    """

    name: str
    # One of REPEATS.
    repeat: str
    # An IANA time zone name, such as ``America/Los_Angeles``. ``at`` is a
    # wall-clock time there.
    timezone: str
    # Come due on every ``every``-th day, week or month, counted from ``starting``.
    # One for every other repeat.
    every: int = 1
    # A weekly schedule's weekday, one of WEEKDAYS, or a monthly schedule's day,
    # from 1 to LAST_MONTH_DAY. ``None`` for the other repeats.
    on: Optional[Union[str, int]] = None
    # The 24-hour ``HH:MM`` time a timed repeat comes due at. Empty for the others.
    at: str = ""
    # The ISO date counting starts from when ``every`` is more than one: the
    # first day, week or month that may come due. Empty otherwise.
    starting: str = ""
    # Added after the line that tells the task which schedule started the run.
    # Blank for a task whose prompt is the whole job.
    message: str = ""
    # Off keeps the schedule in the workflow without running it.
    enabled: bool = True
    # The task this schedule starts. Not authored: it is the task the schedule
    # is written under, filled in by ``GraphSpec.schedules``.
    task: str = ""

    @classmethod
    def from_data(cls, data, where: str) -> "Schedule":
        if not isinstance(data, dict):
            raise GraphError(f"{where}: a schedule must be an object", code="graph.workflow_settings.schedule_must_object")
        name = data.get("name")
        if not isinstance(name, str) or not _SCHEDULE_NAME.match(name):
            raise GraphError(
                f"{where}: a schedule's 'name' must be lowercase letters, digits, '-' or '_', "
                "start with a letter or digit, and be at most 64 characters", code="graph.workflow_settings.schedule_name_must_lowercase"
            )
        where = f"{where}: schedule '{name}'"
        if "cron" in data:
            raise GraphError(
                f"{where}: 'cron' is not a schedule field. Say when it runs with 'repeat', "
                "'every', 'on' and 'at'", code="graph.workflow_settings.cron_not_schedule_field"
            )
        repeat = data.get("repeat")
        if repeat not in REPEATS:
            raise GraphError(f"{where}: 'repeat' must be one of {', '.join(REPEATS)}", code="graph.workflow_settings.repeat_must")
        timezone = data.get("timezone")
        if not isinstance(timezone, str) or not timezone.strip():
            raise GraphError(f"{where}: 'timezone' must be a time zone name, such as America/Los_Angeles", code="graph.workflow_settings.timezone_must_time_zone")
        every = _every(data.get("every", 1), repeat, where)
        message = data.get("message", "")
        if message is None:
            message = ""
        if not isinstance(message, str):
            raise GraphError(f"{where}: 'message' must be a string", code="graph.workflow_settings.message_must_string")
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise GraphError(f"{where}: 'enabled' must be true or false", code="graph.workflow_settings.enabled_must_true_false")
        return cls(
            name=name,
            repeat=repeat,
            timezone=timezone.strip(),
            every=every,
            on=_on(data.get("on"), repeat, where),
            at=_at(data.get("at"), repeat, every, where),
            starting=_starting(data.get("starting"), every, where),
            message=message,
            enabled=enabled,
        )

    def to_dict(self) -> dict:
        """The schedule as its file holds it: only the fields its repeat uses."""
        data: dict = {"name": self.name, "repeat": self.repeat}
        if self.every > 1:
            data["every"] = self.every
        if self.on is not None:
            data["on"] = self.on
        if self.at:
            data["at"] = self.at
        if self.starting:
            data["starting"] = self.starting
        data.update(timezone=self.timezone, message=self.message, enabled=self.enabled)
        return data


def _every(raw, repeat: str, where: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= MAX_EVERY:
        raise GraphError(f"{where}: 'every' must be a whole number from 1 to {MAX_EVERY}", code="graph.workflow_settings.must_whole_number")
    if raw > 1 and repeat not in COUNTED_REPEATS:
        raise GraphError(f"{where}: 'every' may be more than 1 only for {', '.join(COUNTED_REPEATS)}", code="graph.workflow_settings.may_more")
    return raw


def _on(raw, repeat: str, where: str) -> Optional[Union[str, int]]:
    """A weekly schedule's weekday, or a monthly schedule's day. Refused for the other repeats."""
    if repeat == "week":
        if not isinstance(raw, str) or raw.strip().lower() not in WEEKDAYS:
            raise GraphError(f"{where}: 'on' must be a weekday, such as monday", code="graph.workflow_settings.must_weekday_such_monday")
        return raw.strip().lower()
    if repeat == "month":
        if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= LAST_MONTH_DAY:
            raise GraphError(f"{where}: 'on' must be a day of the month from 1 to {LAST_MONTH_DAY}", code="graph.workflow_settings.must_day_month")
        return raw
    if raw is not None:
        raise GraphError(f"{where}: 'on' is only for a schedule that repeats every week or month", code="graph.workflow_settings.schedule_repeats_week_month")
    return None


def _at(raw, repeat: str, every: int, where: str) -> str:
    """A timed repeat's ``HH:MM``, or the first run of one every few hours. Refused for the others.

    YAML 1.1 reads an unquoted ``7:00`` as the number 420, counting in sixties,
    so a whole number is taken as minutes after midnight.
    """
    if repeat not in TIMED_REPEATS and not (repeat == "hour" and every > 1):
        if raw not in (None, ""):
            raise GraphError(
                f"{where}: 'at' is not used by a schedule that repeats every {repeat}"
                + (", unless its 'every' is more than 1" if repeat == "hour" else ""), code="graph.workflow_settings.not_used_schedule_repeats"
            )
        return ""
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw < 24 * 60:
        raw = f"{raw // 60:02d}:{raw % 60:02d}"
    if isinstance(raw, str) and re.match(r"^\d:[0-5]\d$", raw.strip()):
        raw = "0" + raw.strip()
    if not isinstance(raw, str) or not _TIME.match(raw.strip()):
        raise GraphError(f"{where}: 'at' must be a 24-hour time such as \"07:00\"", code="graph.workflow_settings.must_hour_time_such")
    return raw.strip()


def _starting(raw, every: int, where: str) -> str:
    """The ISO date counting starts from. Needed when ``every`` is more than one, and refused otherwise.

    YAML reads an unquoted ``2026-11-02`` as a date, so a date is taken as well as its text.
    """
    if every == 1:
        if raw not in (None, ""):
            raise GraphError(f"{where}: 'starting' is only for a schedule whose 'every' is more than 1", code="graph.workflow_settings.starting_schedule_whose_more")
        return ""
    if isinstance(raw, date_type):
        return raw.isoformat()
    try:
        return date_type.fromisoformat(str(raw).strip()).isoformat()
    except ValueError:
        raise GraphError(f"{where}: 'starting' must be a date such as 2026-11-02, the first day it may run", code="graph.workflow_settings.starting_must_date_such")


@dataclass(frozen=True)
class WorkflowSettings:
    """The settings shared by every node in one workflow run.

    These travel with the authored document, so a workflow opened on another
    install runs with the same answers. What belongs to the machine instead —
    where the log goes — is in
    :mod:`semagentic.system_settings`.
    """

    # What the workflow is called on screen. Blank is a workflow nobody has
    # named yet, which the client shows as "Untitled workflow".
    name: str = ""
    max_parallel: int = DEFAULT_MAX_PARALLEL
    # Where the workflow's conversations come from: ``local``, the chat in the
    # browser client, or the name of a chat channel such as ``telegram``.
    input: str = INPUT_LOCAL
    # How long a conversation, browser or channel, may wait for its user's next
    # message before it is frozen, in whole minutes. Freezing stops the
    # conversation's processes and keeps what its nodes remember, so the user's
    # next message carries on from where it left off.
    idle_timeout_minutes: int = DEFAULT_IDLE_TIMEOUT_MINUTES
    # How long a frozen conversation is kept waiting for its user before it is
    # ended, in whole minutes, counted from when it was frozen. Ending it means
    # the user's next message starts a new conversation that remembers nothing
    # of this one, so a channel chat does not grow without end.
    suspended_timeout_minutes: int = DEFAULT_SUSPENDED_TIMEOUT_MINUTES
    # How many conversations that are not running are kept, frozen and ended
    # together, each with its whole folder. Past this, the one least recently
    # active is deleted, and a frozen one's user starts afresh on their next
    # message.
    max_saved_conversations: int = DEFAULT_MAX_SAVED_CONVERSATIONS
    # The hosts this workflow's nodes may reach through the managed egress
    # proxy, on top of the ones semagentic always allows. An empty list narrows
    # nothing. It belongs to the workflow rather than to a node because the
    # proxy enforces one policy for the whole run and cannot tell which node a
    # request came from.
    egress_allowlist: Tuple[str, ...] = field(default_factory=tuple)
    # The permission mode every task in a browser conversation starts with:
    # ``ask``, ``auto`` or ``plan``. A task that runs on a schedule, and every
    # task connected to it, runs in ``auto`` whatever this says, because nobody
    # is there to approve a tool call.
    permissions: str = PERMISSION_ASK

    @classmethod
    def from_data(cls, data: dict, where: str) -> "WorkflowSettings":
        _no_workflow_schedules(data.get("schedules"), where)
        return cls(
            name=_name(data.get("name"), where),
            max_parallel=_max_parallel(data.get("max_parallel", DEFAULT_MAX_PARALLEL), where),
            input=str(data.get("input", INPUT_LOCAL)),
            idle_timeout_minutes=_minutes(
                data.get("idle_timeout_minutes", DEFAULT_IDLE_TIMEOUT_MINUTES),
                "idle_timeout_minutes", IDLE_TIMEOUT_MINUTES_RANGE, where,
            ),
            suspended_timeout_minutes=_minutes(
                data.get("suspended_timeout_minutes", DEFAULT_SUSPENDED_TIMEOUT_MINUTES),
                "suspended_timeout_minutes", SUSPENDED_TIMEOUT_MINUTES_RANGE, where,
            ),
            max_saved_conversations=_max_saved_conversations(
                data.get("max_saved_conversations", DEFAULT_MAX_SAVED_CONVERSATIONS), where
            ),
            egress_allowlist=_egress_allowlist(data.get("egress_allowlist"), where),
            permissions=_permissions(data.get("permissions", PERMISSION_ASK), where),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "max_parallel": self.max_parallel,
            "input": self.input,
            "idle_timeout_minutes": self.idle_timeout_minutes,
            "suspended_timeout_minutes": self.suspended_timeout_minutes,
            "max_saved_conversations": self.max_saved_conversations,
            "egress_allowlist": list(self.egress_allowlist),
            "permissions": self.permissions,
        }


def _permissions(raw, where: str) -> str:
    if raw not in PERMISSION_MODES:
        raise GraphError(f"{where}: 'permissions' must be one of {', '.join(PERMISSION_MODES)}", code="graph.workflow_settings.permissions_must")
    return raw


def schedules_from(raw, where: str) -> Tuple[Schedule, ...]:
    """One task's authored schedules, each with a name no other one has. Absent means none."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise GraphError(f"{where}: 'schedules' must be a list", code="graph.workflow_settings.schedules_must_list")
    schedules = tuple(Schedule.from_data(entry, where) for entry in raw)
    seen = set()
    for schedule in schedules:
        if schedule.name in seen:
            raise GraphError(f"{where}: two schedules are called '{schedule.name}'", code="graph.workflow_settings.two_schedules_called")
        seen.add(schedule.name)
    return schedules


def _no_workflow_schedules(raw, where: str) -> None:
    """Refuse schedules written in the workflow's settings, where they no longer belong.

    An empty list is accepted, because workflows saved while schedules were a
    workflow setting carry one.
    """
    if raw is None or raw == []:
        return
    raise GraphError(
        f"{where}: 'schedules' belong to the task they start, not to the workflow's settings. "
        "Move each schedule into the 'schedules' list of the task it should start", code="graph.workflow_settings.schedules_belong_task_they"
    )


def _name(raw, where: str) -> str:
    """The workflow's display name, trimmed. Absent means blank."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise GraphError(f"{where}: 'name' must be a string", code="graph.workflow_settings.name_must_string")
    return raw.strip()


def _max_parallel(raw, where: str) -> int:
    """How many nodes a run may have going at once. One is the floor."""
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        raise GraphError(f"{where}: 'max_parallel' must be a whole number", code="graph.workflow_settings.max_parallel_must_whole")


def _minutes(raw, key: str, bounds: Tuple[int, int], where: str) -> int:
    """Whole minutes within ``bounds``, both ends included, refused rather than rounded or clamped.

    YAML reads ``5`` as an int and ``5.0`` as a float, and both mean five
    minutes. ``5.5`` means something this setting cannot hold, and rounding it
    would run the workflow on a number nobody wrote.
    """
    low, high = bounds
    count = _whole_number(raw)
    if count is None or not low <= count <= high:
        raise GraphError(f"{where}: '{key}' must be a whole number of minutes from {low} to {high}", code="graph.workflow_settings.must_whole_number_minutes")
    return count


def _max_saved_conversations(raw, where: str) -> int:
    """A whole number of conversations, from one to the ceiling, refused rather than rounded or clamped."""
    count = _whole_number(raw)
    if count is None or not 1 <= count <= MAX_SAVED_CONVERSATIONS_CEILING:
        raise GraphError(
            f"{where}: 'max_saved_conversations' must be a whole number from 1 to {MAX_SAVED_CONVERSATIONS_CEILING}", code="graph.workflow_settings.max_saved_conversations_must"
        )
    return count


def _whole_number(raw):
    """``raw`` as an int if it states a whole number exactly, else ``None``."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def normalized_allowlist(entries) -> List[str]:
    """Allowlist entries as the proxy is given them.

    Case is dropped because host matching ignores it, and a blank entry is
    dropped because it names no host. An entry typed as a URL, or as a host
    with a path or a port, is cut back to its host, because the proxy matches
    hosts only: `https://mcp.example.com/api/mcp` is `mcp.example.com`. Order
    is kept, so an allowlist reads back the way it was authored.

    Here rather than beside the matcher in :mod:`semagentic.egress`, because
    this package is copied into the sandbox image and that module is not.
    """
    hosts = (_host_pattern(str(entry)) for entry in (entries or ()))
    return [host for host in hosts if host]


# One label of a host pattern: letters, digits and '-', not starting or ending
# with '-', at most 63 characters, where '*' and '?' may stand for characters.
# A pattern is matched with fnmatch, so '[' is not allowed: it would start a
# character class that nobody meant.
_HOST_LABEL = re.compile(r"^[a-z0-9*?](?:[a-z0-9*?-]{0,61}[a-z0-9*?])?$")
_HOST_MAX_CHARS = 253


def host_pattern_problem(host: str) -> str:
    """Why ``host`` is not an allowlist entry, or "" when it is one.

    The editor holds the same rule in ``allowlistProblem``, to say so as an
    entry is typed. This one is what a saved workflow is held to.
    """
    if len(host) > _HOST_MAX_CHARS:
        return f"is longer than {_HOST_MAX_CHARS} characters"
    if any(not label for label in host.split(".")):
        return "has an empty part between dots"
    bad = sorted({ch for ch in host if not (ch.isascii() and (ch.isalnum() or ch in ".-*?"))})
    if bad:
        return "contains " + " ".join(repr(ch) for ch in bad)
    if not all(_HOST_LABEL.match(label) for label in host.split(".")):
        return "has a part that starts or ends with '-', or is longer than 63 characters"
    return ""


def _host_pattern(entry: str) -> str:
    """The host an allowlist entry names, with any scheme, path, query or port taken off."""
    text = entry.strip().lower()
    # '?' is a wildcard in a host pattern, so it starts a query only in a URL.
    ends = r"[/#]"
    if "://" in text:
        text, ends = text.split("://", 1)[1], r"[/?#]"
    text = re.split(ends, text, maxsplit=1)[0]
    return re.sub(r":\d*$", "", text)


def _egress_allowlist(raw, where: str) -> Tuple[str, ...]:
    """The authored host patterns, tidied. Absent means an empty list.

    A bare string is refused rather than accepted as one entry, because YAML
    would also let it through as a list of its characters.
    """
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise GraphError(f"{where}: 'egress_allowlist' must be a list of host patterns", code="graph.workflow_settings.egress_allowlist_must_list")
    entries: List[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            raise GraphError(f"{where}: every 'egress_allowlist' entry must be a host pattern", code="graph.workflow_settings.egress_allowlist_entry_must")
        host = _host_pattern(entry)
        problem = host_pattern_problem(host) if host else ""
        if problem:
            raise GraphError(
                f"{where}: egress_allowlist entry {entry.strip()!r} is not a host name: it {problem}. "
                "An entry is a host such as mcp.example.com, with * and ? as wildcards", code="graph.workflow_settings.egress_allowlist_entry_not"
            )
        entries.append(entry)
    return tuple(normalized_allowlist(entries))
