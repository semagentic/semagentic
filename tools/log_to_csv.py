#!/usr/bin/env python3
"""Convert a Semagentic JSONL log into a readable CSV.

Log entries are grouped by session and then by ``rid`` (the chat turn id).
Within a group, two entries carrying the same message are a talking pair -- one
message sent and received -- and fold into a single CSV row holding both
timestamps and the latency between them in milliseconds. Entries left unpaired
keep a row of their own. Rows are ordered by the time the message was sent, so
a turn reads top to bottom as a story regardless of how many messages it
contains.

**A rid is unique within a session, not within a log.** Every client mints its
own sequence from 1, and a supervisor running as a server writes one log across
every client it serves -- so a log can hold several rid 1s, one per session.
Grouping on the rid alone would put them in one group, which costs two things:
the file stops reading in time order once two sessions interleave, and a send
whose own receive is missing pairs with the *next session's* identical frame
and reports the gap between the two sessions as that hop's latency. So the
entries are cut into sessions first (see :func:`assign_sessions`).

Output columns:
    session, rid, logging time, from, to, message, time sent, time received,
    latency (ms)

Messages longer than --max-message characters are trimmed with a trailing
"..." so that one oversized payload does not swamp the sheet.
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def default_input() -> Path:
    """The log this install actually writes.

    Asked of the install rather than assumed, and asked the way the supervisor
    asks: settings are applied to the environment first, because ``LOG_PATH``
    and ``LOG_FILE`` may be declared in ``supervisor.json`` or ``.env.local``
    rather than exported by a shell. Guessing a path instead reads whatever
    happens to sit there — an old log from a run configured differently, which
    is converted without complaint because it is a perfectly good file.
    """
    from semagentic.logger import process_log_path
    from semagentic.supervisor.memory import apply_settings_to_environment

    apply_settings_to_environment()
    return process_log_path()

CSV_HEADER = [
    "session",
    "rid",
    "logging time",
    "from",
    "to",
    "message",
    "time sent",
    "time received",
    "latency (ms)",
]

# Long messages make the CSV unreadable, so trim them by default.
DEFAULT_MAX_MESSAGE = 512

# How far a receive may be stamped *before* its send and still be that send's
# receive. Two processes, two clocks, and on the client seam one of them is a
# browser: the disagreement is milliseconds, while two different exchanges of
# the same message under the same rid are a session apart. Generous enough to
# absorb the first, far short of the second.
SKEW_TOLERANCE = timedelta(seconds=1)

SEND_STATUSES = {"send", "sent", "sending", "request"}
RECEIVE_STATUSES = {"receive", "received", "recv", "response"}

# Excel silently truncates cells longer than this.
EXCEL_CELL_LIMIT = 32767


@dataclass
class Entry:
    """One line of the log file."""

    index: int
    raw_time: str
    time: datetime | None
    status: str
    sender: str
    receiver: str
    rid: Any
    message: Any
    message_key: str
    #: Which session this entry belongs to, filled in by ``assign_sessions``.
    session: int = 0

    @property
    def endpoints(self) -> tuple[str, str]:
        return (self.sender, self.receiver)

    @property
    def order_key(self) -> tuple[datetime, int]:
        """Entries sort by timestamp; unparsable ones keep their file order."""
        return (self.time or datetime.max, self.index)

    @property
    def direction(self) -> str:
        status = self.status.strip().lower()
        if status in SEND_STATUSES:
            return "send"
        if status in RECEIVE_STATUSES:
            return "receive"
        return "other"


@dataclass
class Row:
    """A CSV row: either a talking pair or a single entry of a talking group."""

    rid: Any
    sender: str
    receiver: str
    message: Any
    sent: Entry | None
    received: Entry | None

    @property
    def anchor(self) -> Entry:
        """The entry a row is timed by."""
        return self.sent or self.received  # type: ignore[return-value]

    @property
    def latency_ms(self) -> float | None:
        """How long the message took to arrive, in milliseconds.

        Milliseconds because that is the scale the hops actually run at: a
        gateway reply is a few hundred microseconds and a process start is a
        few hundred milliseconds, so seconds would print both as 0.000 and 0.422.

        ``None`` when the receive is stamped before the send. The two halves
        are still one hop -- they are paired above -- but the two clocks
        disagree by more than the hop took, so how long it took is not
        something this log knows. Blank says that; a negative number would
        claim to know it and be wrong.
        """
        if self.sent is None or self.received is None:
            return None
        if self.sent.time is None or self.received.time is None:
            return None
        if (self.sent.time.tzinfo is None) != (self.received.time.tzinfo is None):
            return None
        milliseconds = (self.received.time - self.sent.time).total_seconds() * 1000.0
        return None if milliseconds < 0 else milliseconds


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def message_rid(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("rid")
    return None


def stringify(value: Any, *, sort_keys: bool = False) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=sort_keys)


def read_entries(path: Path) -> tuple[list[Entry], list[tuple[int, str]]]:
    """Parse the log file, returning entries and (line number, reason) failures."""

    entries: list[Entry] = []
    failures: list[tuple[int, str]] = []

    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                failures.append((line_number, f"invalid JSON: {error.msg}"))
                continue
            if not isinstance(record, dict):
                failures.append((line_number, "log entry is not an object"))
                continue

            message = record.get("message")
            entries.append(
                Entry(
                    index=line_number,
                    raw_time=str(record.get("time") or ""),
                    time=parse_time(record.get("time")),
                    status=str(record.get("status") or ""),
                    sender=stringify(record.get("from")),
                    receiver=stringify(record.get("to")),
                    rid=message_rid(message),
                    message=message,
                    message_key=json.dumps(message, ensure_ascii=False, sort_keys=True),
                )
            )

    return entries, failures


def make_pair(sent: Entry, received: Entry) -> Row:
    """Fold the two entries of a talking pair into one row.

    The row is labelled with the sender/receiver of the outgoing entry, which
    is the direction the message actually travelled.
    """

    return Row(
        rid=sent.rid,
        sender=sent.sender,
        receiver=sent.receiver,
        message=sent.message,
        sent=sent,
        received=received,
    )


def make_standalone(entry: Entry) -> Row:
    """Turn a single entry into a row, timed by whether it was sent or received."""

    received = entry.direction == "receive"
    return Row(
        rid=entry.rid,
        sender=entry.sender,
        receiver=entry.receiver,
        message=entry.message,
        sent=None if received else entry,
        received=entry if received else None,
    )


#: The hop a client's own rid sequence travels on. Both entries of it are
#: labelled this way -- the client logs the send, the supervisor the receive.
CLIENT_HOP = ("cli", "super")


def assign_sessions(entries: list[Entry]) -> None:
    """Number each entry with the session it belongs to, in place.

    A session is one client's conversation with the supervisor, and the signal
    that a new one has begun is the client's **first request**: every client
    mints its rids from 1 and only ever increments, so ``rid`` 1 on the
    ``cli -> super`` hop happens exactly once per session -- once as the
    client's record of sending it, once as the supervisor's record of
    receiving it. A second entry with the same status and that rid is
    therefore a second client.

    Counted per status rather than per entry because both halves of that one
    frame are logged, and because either half may be missing: a client that
    reports nothing leaves only the supervisor's receive, and the rule has to
    hold for one entry per session as well as two.

    Deliberately not keyed on the rid merely *decreasing*. It legitimately
    does inside a session: an approval decision takes a fresh, higher rid
    while the turn it answers goes on streaming events under its own lower
    one, so "the rid went backwards" would cut a session in half at every
    approval.
    """
    session = 0
    seen: set[str] = set()
    for entry in sorted(entries, key=lambda e: e.order_key):
        if entry.endpoints == CLIENT_HOP and numeric_rid(entry.rid) == 1:
            if entry.status in seen:
                session += 1
                seen = set()
            seen.add(entry.status)
        entry.session = session


def numeric_rid(rid: Any) -> float | None:
    try:
        return float(rid)
    except (TypeError, ValueError):
        return None


def group_key(rid: Any) -> tuple[int, float, str]:
    """Order groups by numeric rid; unparsable and missing rids come last."""

    if rid is None or rid == "":
        return (2, 0.0, "")
    try:
        return (0, float(rid), "")
    except (TypeError, ValueError):
        return (1, 0.0, str(rid))


def happened_after(candidate: Entry, entry: Entry) -> bool:
    """Whether ``candidate`` could be the receive belonging to ``entry``.

    By timestamp whenever both carry a comparable one: entries reach the log
    from several processes over separate pipes, so the file is in arrival order
    and a reply's receive can be written ahead of the send that caused it.

    By line number otherwise. An entry whose time is missing, unparsable, or
    not comparable with the other's still belongs to the exchange it was
    written beside, and file order is the only evidence left.

    **A little earlier still counts.** The two halves of a hop are stamped by
    two different processes reading two different clocks, and on the client
    seam one of them may be a browser -- whose clock is deliberately coarse,
    and which may be on the other end of a tunnel. A receive stamped slightly
    before its send is that disagreement, not a different exchange: refusing it
    leaves a hop that plainly happened reported as two halves that never met.
    Beyond :data:`SKEW_TOLERANCE` the earlier entry really is something else,
    which is what keeps a genuinely unanswered send unanswered.
    """
    if candidate.time is not None and entry.time is not None:
        if (candidate.time.tzinfo is None) == (entry.time.tzinfo is None):
            if candidate.order_key > entry.order_key:
                return True
            return entry.time - candidate.time <= SKEW_TOLERANCE
    return candidate.index > entry.index


def pair_group(members: list[Entry]) -> list[Row]:
    """Fold the talking pairs of one rid group into rows, oldest first.

    A send pairs with the earliest later receive carrying the same message.
    The same sender/receiver orientation is preferred; a receive logged with
    the roles swapped is accepted as a fallback. Whatever is left over -- a
    send with no answering receive, a receive with no send, a broadcast --
    keeps a row of its own.

    "Later" is decided by :func:`happened_after`, which asks the clock rather
    than the file wherever it can: a reply's receive is routinely written ahead
    of the send that caused it, and pairing on line number would leave those
    halves unfolded and report no latency for exactly the hops that cross a
    process boundary.
    """

    receives: dict[tuple[str, tuple[str, str]], deque[Entry]] = defaultdict(deque)
    for entry in members:
        if entry.direction == "receive":
            receives[(entry.message_key, entry.endpoints)].append(entry)

    rows: list[Row] = []
    consumed: set[int] = set()

    for entry in members:
        if entry.direction != "send":
            continue

        match: Entry | None = None
        sender, receiver = entry.endpoints
        for endpoints in ((sender, receiver), (receiver, sender)):
            pool = receives.get((entry.message_key, endpoints))
            if not pool:
                continue
            while pool and (pool[0].index in consumed or not happened_after(pool[0], entry)):
                pool.popleft()
            if pool:
                match = pool.popleft()
                consumed.add(match.index)
                break

        rows.append(make_pair(entry, match) if match else make_standalone(entry))

    for entry in members:
        if entry.direction != "send" and entry.index not in consumed:
            rows.append(make_standalone(entry))

    return sorted(rows, key=lambda row: row.anchor.order_key)


def build_rows(entries: list[Entry]) -> Iterator[Row]:
    """Group entries by session, then by rid, and emit each group's rows.

    Sessions come out in the order they ran and rids ascend within one, so a
    log holding several sessions reads down the page in the order it happened
    rather than interleaving them at every repeated rid.
    """

    assign_sessions(entries)

    groups: dict[tuple[int, Any], list[Entry]] = defaultdict(list)
    for entry in entries:
        groups[(entry.session, entry.rid)].append(entry)

    for session, rid in sorted(groups, key=lambda k: (k[0], group_key(k[1]))):
        members = sorted(groups[(session, rid)], key=lambda entry: entry.order_key)
        yield from pair_group(members)


def format_latency(milliseconds: float | None) -> str:
    if milliseconds is None:
        return ""
    return f"{milliseconds:.3f}"


def render_message(message: Any, max_chars: int) -> str:
    text = stringify(message)
    if max_chars > 0 and len(text) > max_chars:
        return text[:max_chars] + "..."
    return text


def to_csv_row(row: Row, max_chars: int) -> list[str]:
    rid = row.rid
    return [
        # One-based, because it is a thing a reader counts rather than indexes.
        str(row.anchor.session + 1),
        "" if rid is None else str(rid),
        row.anchor.raw_time,
        row.sender,
        row.receiver,
        render_message(row.message, max_chars),
        row.sent.raw_time if row.sent else "",
        row.received.raw_time if row.received else "",
        format_latency(row.latency_ms),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Semagentic JSONL log into a grouped, readable CSV."
    )
    default_log = default_input()
    parser.add_argument(
        "input",
        nargs="?",
        default=str(default_log),
        help=f"Path to the .jsonl log file (default: {default_log})",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Path to the .csv file to write (default: input path with .csv suffix)",
    )
    parser.add_argument(
        "--max-message",
        type=int,
        default=DEFAULT_MAX_MESSAGE,
        help=(
            "Truncate the message column to this many characters, appending "
            f"'...' (default: {DEFAULT_MAX_MESSAGE}; 0 disables truncation)"
        ),
    )
    args = parser.parse_args()

    input_path = Path(args.input).expanduser()
    if not input_path.is_absolute():
        input_path = (Path.cwd() / input_path).resolve()
    if not input_path.exists():
        print(f"log file not found: {input_path}", file=sys.stderr)
        return 1

    output_path = (
        Path(args.output).expanduser()
        if args.output
        else input_path.with_suffix(".csv")
    )
    if not output_path.is_absolute():
        output_path = (Path.cwd() / output_path).resolve()

    entries, failures = read_entries(input_path)
    for line_number, reason in failures:
        print(f"skipped line {line_number}: {reason}", file=sys.stderr)

    rows = list(build_rows(entries))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        oversized = 0
        for row in rows:
            csv_row = to_csv_row(row, args.max_message)
            if len(csv_row[4]) > EXCEL_CELL_LIMIT:
                oversized += 1
            writer.writerow(csv_row)

    pairs = sum(1 for row in rows if row.sent and row.received)
    singles = len(rows) - pairs

    no_rid = sum(1 for row in rows if row.rid is None or row.rid == "")
    rids = {row.rid for row in rows}

    print(f"read {len(entries)} log entries from {input_path}")
    print(f"wrote {len(rows)} rows across {len(rids)} rid group(s) to {output_path}")
    print(f"  talking pairs: {pairs}, unpaired entries: {singles}")
    if no_rid:
        print(f"  {no_rid} row(s) had no rid and were grouped last")
    if oversized:
        print(
            f"  {oversized} message cell(s) exceed Excel's {EXCEL_CELL_LIMIT}-character "
            "limit; use --max-message to truncate them"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
