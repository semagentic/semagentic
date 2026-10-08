"""Tests for the JSONL-log-to-CSV conversion tool."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tools"))

import log_to_csv  # noqa: E402


# Message payloads shaped like the ones the runtime actually logs.
START_SESSION = {
    "rid": 1,
    "method": "start_session",
    "params": {"config": {"model": "gpt-5.6-luna", "max_tokens": 8192}},
}
START_RESULT = {"rid": 1, "type": "result", "ok": True, "result": {"model": "gpt-5.6-luna"}}
RUN_TURN = {"rid": 2, "method": "run_turn", "params": {"prompt": "who won the last superbowl"}}
PROXY_REQUEST = {
    "rid": 2,
    "method": "proxy_http",
    "payload": {"method": "GET", "url": "http://localhost:8000/v1/models"},
}
PROXY_REPLY = {"rid": 2, "ok": True, "headers": {"server": "uvicorn"}, "body": "{}"}
TOOL_INVOKE = {"rid": 2, "method": "invoke", "tool": "WebSearch", "input": {"query": "x"}}
NOTICE_EVENT = {"rid": 2, "type": "event", "event": {"type": "notice", "text": "adapted budget"}}
SHUTDOWN = {"rid": 3, "method": "shutdown", "params": {}}


def entry(time: str, status: str, sender: str, receiver: str | None, message: dict) -> dict:
    return {
        "time": time,
        "status": status,
        "from": sender,
        "to": receiver,
        "message": message,
    }


def exchange(
    sent_at: str,
    received_at: str,
    sender: str,
    receiver: str,
    message: dict,
) -> list[dict]:
    """The two log entries the runtime writes for one delivered message."""
    return [
        entry(sent_at, "send", sender, receiver, message),
        entry(received_at, "receive", sender, receiver, message),
    ]


def run_tool(*argv: str) -> int:
    """Invoke the tool's command line, leaving sys.argv as it was found."""
    original = sys.argv
    sys.argv = ["log_to_csv.py", *argv]
    try:
        return log_to_csv.main()
    finally:
        sys.argv = original


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_log(tmp_path: Path, entries: list[dict]) -> Path:
    log_path = tmp_path / "log.jsonl"
    lines = [json.dumps(item, ensure_ascii=False) for item in entries]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log_path


def convert(tmp_path: Path, entries: list[dict], *args: str) -> list[dict[str, str]]:
    """Run the tool over the given log entries and return the CSV rows."""
    log_path = write_log(tmp_path, entries)
    out_path = tmp_path / "out.csv"

    assert run_tool(str(log_path), "-o", str(out_path), *args) == 0

    return read_csv(out_path)


def test_header_columns_are_in_the_required_order(tmp_path):
    log_path = write_log(tmp_path, [entry("2026-08-05T04:01:18", "send", "cli", "super", SHUTDOWN)])
    out_path = tmp_path / "out.csv"

    assert run_tool(str(log_path), "-o", str(out_path)) == 0

    header = out_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == (
        "session,rid,logging time,from,to,message,time sent,time received,latency (ms)"
    )


def test_talking_pair_folds_into_one_row_with_both_timestamps(tmp_path):
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:18", "2026-08-05T04:01:21", "cli", "super", START_SESSION),
    )

    assert len(rows) == 1
    row = rows[0]
    assert row["rid"] == "1"
    assert row["from"] == "cli"
    assert row["to"] == "super"
    assert row["time sent"] == "2026-08-05T04:01:18"
    assert row["time received"] == "2026-08-05T04:01:21"
    assert row["latency (ms)"] == "3000.000"
    assert row["logging time"] == "2026-08-05T04:01:18"


def test_a_pair_folds_even_when_the_receive_was_written_first(tmp_path):
    """The shape every cross-process reply arrives in.

    The gateway writes its reply on stdout and its log entry about that reply
    on stderr, so the supervisor's record of receiving lands in the file ahead
    of the gateway's record of sending. Pairing on line number leaves both
    halves standalone and reports no latency for precisely the hops that cross
    a process boundary; the timestamps say which came first.
    """
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18.657461", "receive", "gate", "super", PROXY_REPLY),
            entry("2026-08-05T04:01:18.657145", "send", "gate", "super", PROXY_REPLY),
        ],
    )

    assert len(rows) == 1
    row = rows[0]
    assert row["from"] == "gate"
    assert row["to"] == "super"
    assert row["time sent"] == "2026-08-05T04:01:18.657145"
    assert row["time received"] == "2026-08-05T04:01:18.657461"
    assert row["latency (ms)"] == "0.316"


def test_a_receive_before_its_send_is_not_paired_backwards(tmp_path):
    """Two separate deliveries, not one folded pair.

    A receive earlier than every send of the same message belongs to an
    exchange of its own. Accepting it would invent a negative latency and hide
    a genuinely unanswered send.
    """
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:10", "receive", "gate", "super", PROXY_REPLY),
            entry("2026-08-05T04:01:20", "send", "gate", "super", PROXY_REPLY),
        ],
    )

    assert len(rows) == 2
    assert [row["time received"] for row in rows] == ["2026-08-05T04:01:10", ""]
    assert [row["time sent"] for row in rows] == ["", "2026-08-05T04:01:20"]
    assert [row["latency (ms)"] for row in rows] == ["", ""]


def test_latency_spans_minutes_and_hours(tmp_path):
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:59:50", "2026-08-05T05:00:20", "agent", "gate", PROXY_REQUEST)
        + exchange("2026-08-05T05:00:20", "2026-08-05T06:00:20", "gate", "agent", PROXY_REPLY),
    )

    assert [row["latency (ms)"] for row in rows] == ["30000.000", "3600000.000"]


def test_pair_matches_on_message_content_not_group_size(tmp_path):
    """A rid group larger than two still resolves into its talking pairs."""
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:20", "2026-08-05T04:01:20", "cli", "super", RUN_TURN)
        + exchange("2026-08-05T04:01:21", "2026-08-05T04:01:22", "agent", "gate", PROXY_REQUEST)
        + exchange("2026-08-05T04:01:23", "2026-08-05T04:01:23", "gate", "agent", PROXY_REPLY)
        + exchange("2026-08-05T04:01:24", "2026-08-05T04:01:24", "super", "cli", NOTICE_EVENT),
    )

    assert len(rows) == 4
    assert all(row["rid"] == "2" for row in rows)
    assert all(row["time sent"] and row["time received"] for row in rows)
    assert [(row["from"], row["to"]) for row in rows] == [
        ("cli", "super"),
        ("agent", "gate"),
        ("gate", "agent"),
        ("super", "cli"),
    ]


def test_receive_logged_with_swapped_roles_still_pairs(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18", "send", "agent", "gate", TOOL_INVOKE),
            entry("2026-08-05T04:01:19", "receive", "gate", "agent", TOOL_INVOKE),
        ],
    )

    assert len(rows) == 1
    assert rows[0]["from"] == "agent"
    assert rows[0]["to"] == "gate"
    assert rows[0]["latency (ms)"] == "1000.000"


def test_same_rid_with_different_messages_stays_on_separate_rows(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18", "send", "cli", "super", START_SESSION),
            entry("2026-08-05T04:01:19", "receive", "cli", "super", START_RESULT),
        ],
    )

    assert len(rows) == 2
    assert [row["time sent"] for row in rows] == ["2026-08-05T04:01:18", ""]
    assert [row["time received"] for row in rows] == ["", "2026-08-05T04:01:19"]
    assert [row["latency (ms)"] for row in rows] == ["", ""]


def test_repeated_identical_message_pairs_with_the_earliest_later_receive(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18", "send", "agent", "gate", TOOL_INVOKE),
            entry("2026-08-05T04:01:19", "receive", "agent", "gate", TOOL_INVOKE),
            entry("2026-08-05T04:01:30", "send", "agent", "gate", TOOL_INVOKE),
            entry("2026-08-05T04:01:34", "receive", "agent", "gate", TOOL_INVOKE),
        ],
    )

    assert len(rows) == 2
    assert [row["time sent"] for row in rows] == ["2026-08-05T04:01:18", "2026-08-05T04:01:30"]
    assert [row["latency (ms)"] for row in rows] == ["1000.000", "4000.000"]


def test_broadcast_without_receiver_is_a_standalone_row(tmp_path):
    rows = convert(
        tmp_path,
        [entry("2026-08-05T04:01:24", "send", "super", None, NOTICE_EVENT)]
        + exchange("2026-08-05T04:01:25", "2026-08-05T04:01:25", "cli", "super", RUN_TURN),
    )

    assert len(rows) == 2
    broadcast = rows[0]
    assert broadcast["to"] == ""
    assert broadcast["time sent"] == "2026-08-05T04:01:24"
    assert broadcast["time received"] == ""
    assert broadcast["latency (ms)"] == ""


def test_unanswered_send_and_orphan_receive_keep_their_own_rows(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18", "send", "agent", "gate", PROXY_REQUEST),
            entry("2026-08-05T04:01:19", "receive", "gate", "agent", PROXY_REPLY),
        ],
    )

    assert len(rows) == 2
    assert rows[0]["time sent"] == "2026-08-05T04:01:18"
    assert rows[0]["time received"] == ""
    assert rows[1]["time sent"] == ""
    assert rows[1]["time received"] == "2026-08-05T04:01:19"


def test_rows_group_by_rid_and_sort_by_time_sent(tmp_path):
    """Turns come out in rid order, and each turn reads oldest first."""
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:40", "2026-08-05T04:01:40", "cli", "super", SHUTDOWN)
        + exchange("2026-08-05T04:01:30", "2026-08-05T04:01:31", "gate", "agent", PROXY_REPLY)
        + exchange("2026-08-05T04:01:18", "2026-08-05T04:01:18", "cli", "super", START_SESSION)
        + exchange("2026-08-05T04:01:20", "2026-08-05T04:01:20", "cli", "super", RUN_TURN),
    )

    assert [row["rid"] for row in rows] == ["1", "2", "2", "3"]
    assert [row["time sent"] for row in rows] == [
        "2026-08-05T04:01:18",
        "2026-08-05T04:01:20",
        "2026-08-05T04:01:30",
        "2026-08-05T04:01:40",
    ]


def test_entries_without_rid_are_grouped_last(tmp_path):
    ping = {"method": "ping"}
    pong = {"rid": None, "ok": True, "result": "pong"}
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:50", "2026-08-05T04:01:50", "agent", "gate", ping)
        + exchange("2026-08-05T04:01:51", "2026-08-05T04:01:51", "gate", "agent", pong)
        + exchange("2026-08-05T04:01:52", "2026-08-05T04:01:52", "cli", "super", SHUTDOWN),
    )

    assert [row["rid"] for row in rows] == ["3", "", ""]


def test_message_is_trimmed_to_the_default_width(tmp_path):
    long_message = {"rid": 2, "type": "event", "event": {"text": "x" * 900}}
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:18", "2026-08-05T04:01:18", "super", "cli", long_message),
    )

    message = rows[0]["message"]
    # Read from the tool rather than repeated here, so changing the default is
    # one edit and not two.
    assert len(message) == log_to_csv.DEFAULT_MAX_MESSAGE + len("...")
    assert message.endswith("...")
    assert message.startswith('{"rid": 2, "type": "event"')


def test_max_message_option_overrides_and_zero_disables_trimming(tmp_path):
    long_message = {"rid": 2, "type": "event", "event": {"text": "x" * 500}}
    entries = exchange("2026-08-05T04:01:18", "2026-08-05T04:01:18", "super", "cli", long_message)
    full = json.dumps(long_message, ensure_ascii=False)

    trimmed = convert(tmp_path, entries, "--max-message", "50")
    assert trimmed[0]["message"] == full[:50] + "..."

    untrimmed = convert(tmp_path, entries, "--max-message", "0")
    assert untrimmed[0]["message"] == full


def test_message_keeps_its_original_key_order(tmp_path):
    rows = convert(
        tmp_path,
        exchange("2026-08-05T04:01:18", "2026-08-05T04:01:18", "agent", "gate", TOOL_INVOKE),
        "--max-message",
        "0",
    )

    assert rows[0]["message"] == json.dumps(TOOL_INVOKE, ensure_ascii=False)


def test_blank_lines_are_ignored_and_malformed_lines_are_reported(tmp_path, capsys):
    log_path = tmp_path / "log.jsonl"
    log_path.write_text(
        "\n".join(
            [
                json.dumps(entry("2026-08-05T04:01:18", "send", "cli", "super", SHUTDOWN)),
                "",
                "{not json",
                json.dumps(entry("2026-08-05T04:01:19", "receive", "cli", "super", SHUTDOWN)),
                "   ",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out_path = tmp_path / "out.csv"

    assert run_tool(str(log_path), "-o", str(out_path)) == 0

    captured = capsys.readouterr()
    assert "skipped line 3" in captured.err
    assert "read 2 log entries" in captured.out

    rows = read_csv(out_path)
    assert len(rows) == 1
    assert rows[0]["latency (ms)"] == "1000.000"


def test_timezone_suffixed_timestamps_parse_and_yield_latency(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18Z", "send", "cli", "super", SHUTDOWN),
            entry("2026-08-05T04:01:20Z", "receive", "cli", "super", SHUTDOWN),
        ],
    )

    assert rows[0]["latency (ms)"] == "2000.000"


def test_unparsable_timestamp_leaves_latency_blank_but_keeps_the_row(tmp_path):
    rows = convert(
        tmp_path,
        [
            entry("not a timestamp", "send", "cli", "super", SHUTDOWN),
            entry("2026-08-05T04:01:20", "receive", "cli", "super", SHUTDOWN),
        ],
    )

    assert len(rows) == 1
    assert rows[0]["time sent"] == "not a timestamp"
    assert rows[0]["latency (ms)"] == ""


def test_default_output_path_sits_next_to_the_input(tmp_path, capsys):
    log_path = write_log(tmp_path, [entry("2026-08-05T04:01:18", "send", "cli", "super", SHUTDOWN)])

    assert run_tool(str(log_path)) == 0
    capsys.readouterr()

    assert (tmp_path / "log.csv").exists()


def test_missing_input_file_reports_an_error(tmp_path, capsys):
    assert run_tool(str(tmp_path / "absent.jsonl")) == 1
    assert "log file not found" in capsys.readouterr().err


def test_realistic_session_converts_to_one_row_per_message(tmp_path, capsys):
    """A full session: start, a turn with a tool call, then shutdown."""
    entries = (
        exchange("2026-08-05T04:01:18", "2026-08-05T04:01:18", "cli", "super", START_SESSION)
        + exchange("2026-08-05T04:01:19", "2026-08-05T04:01:19", "super", "cli", START_RESULT)
        + exchange("2026-08-05T04:01:20", "2026-08-05T04:01:20", "cli", "super", RUN_TURN)
        + exchange("2026-08-05T04:01:21", "2026-08-05T04:01:23", "agent", "gate", PROXY_REQUEST)
        + exchange("2026-08-05T04:01:23", "2026-08-05T04:01:23", "gate", "agent", PROXY_REPLY)
        + exchange("2026-08-05T04:01:24", "2026-08-05T04:01:24", "agent", "gate", TOOL_INVOKE)
        + exchange("2026-08-05T04:01:25", "2026-08-05T04:01:25", "super", "cli", NOTICE_EVENT)
        + exchange("2026-08-05T04:01:40", "2026-08-05T04:01:40", "cli", "super", SHUTDOWN)
    )

    rows = convert(tmp_path, entries)

    assert len(rows) == len(entries) // 2
    assert [row["rid"] for row in rows] == ["1", "1", "2", "2", "2", "2", "2", "3"]
    assert all(row["time sent"] and row["time received"] for row in rows)
    assert sum(float(row["latency (ms)"]) for row in rows) == 2000.0

    output = capsys.readouterr().out
    assert "talking pairs: 8, unpaired entries: 0" in output


# -- several sessions in one log -------------------------------------------
#
# A supervisor running as a server writes one log across every client it
# serves, and each client mints its rids from 1. So the same rid means
# different things in different sessions, and the tool has to cut the log into
# sessions before it groups anything.

NEEDS_UNLOCK = {"rid": 1, "method": "needs_unlock", "params": {}}
UNLOCK_RESULT = {"rid": 1, "type": "result", "ok": True, "result": {"needed": False}}


def one_session(minute: str, model: str) -> list[dict]:
    """A client's whole conversation: rid 1, then 2, then goodbye."""
    start = {"rid": 2, "method": "start_session", "params": {"config": {"model": model}}}
    bye = {"rid": 3, "method": "shutdown", "params": {}}
    return (
        exchange(f"{minute}:01", f"{minute}:01", "cli", "super", NEEDS_UNLOCK)
        + exchange(f"{minute}:02", f"{minute}:02", "super", "cli", UNLOCK_RESULT)
        + exchange(f"{minute}:03", f"{minute}:03", "cli", "super", start)
        + exchange(f"{minute}:09", f"{minute}:09", "cli", "super", bye)
    )


def test_two_sessions_are_kept_apart_rather_than_merged_by_rid(tmp_path):
    """Each client's rid 1 is its own, and the file reads in the order it ran."""
    entries = (
        one_session("2026-08-05T04:01", "gpt-5.6-luna")
        + one_session("2026-08-05T04:02", "qwen3.5")
    )

    rows = convert(tmp_path, entries)

    assert [row["session"] for row in rows] == ["1", "1", "1", "1", "2", "2", "2", "2"]
    # Within a session the rids ascend, and the second session starts over.
    assert [row["rid"] for row in rows] == ["1", "1", "2", "3", "1", "1", "2", "3"]
    # And every row is a pair: nothing reached across the boundary to find one.
    assert all(row["time sent"] and row["time received"] for row in rows)
    # Read top to bottom, the file is in the order things happened.
    stamps = [row["time sent"] for row in rows]
    assert stamps == sorted(stamps)


def test_a_send_never_pairs_with_the_next_sessions_identical_frame(tmp_path):
    """The failure this segmentation exists to prevent.

    Two clients send a byte-identical first request under the same rid. If the
    first one's receive is missing — a client that reports nothing, a dropped
    entry — pairing on the rid alone hands it the *next* session's receive and
    reports the gap between two sessions as that hop's latency, while leaving
    the second session's own send unpaired. One missing entry becomes two
    wrong rows.
    """
    entries = [
        entry("2026-08-05T04:01:01", "send", "cli", "super", NEEDS_UNLOCK),
        # (the receive of that one never reached the log)
        entry("2026-08-05T04:02:01", "send", "cli", "super", NEEDS_UNLOCK),
        entry("2026-08-05T04:02:01", "receive", "cli", "super", NEEDS_UNLOCK),
    ]

    rows = convert(tmp_path, entries)

    assert [row["session"] for row in rows] == ["1", "2"]
    # The first session's send stayed unpaired, which is the truth about it.
    assert rows[0]["time sent"] and not rows[0]["time received"]
    assert rows[0]["latency (ms)"] == ""
    # The second session kept its own halves.
    assert rows[1]["time sent"] and rows[1]["time received"]


def test_a_rid_that_dips_inside_a_session_is_not_a_new_session(tmp_path):
    """An approval takes a fresh rid while its turn streams under an older one.

    So "the rid went backwards" cannot be the signal for a new session, or a
    session would be cut in half at every approval.
    """
    turn = {"rid": 4, "method": "run_turn", "params": {"prompt": "hi"}}
    approval = {"rid": 5, "method": "approval_decision", "params": {"approved": True}}
    event = {"rid": 4, "type": "event", "event": {"type": "text_chunk", "text": "ok"}}

    entries = (
        exchange("2026-08-05T04:01:01", "2026-08-05T04:01:01", "cli", "super", NEEDS_UNLOCK)
        + exchange("2026-08-05T04:01:05", "2026-08-05T04:01:05", "cli", "super", turn)
        + exchange("2026-08-05T04:01:06", "2026-08-05T04:01:06", "cli", "super", approval)
        + exchange("2026-08-05T04:01:07", "2026-08-05T04:01:07", "super", "cli", event)
    )

    rows = convert(tmp_path, entries)

    assert {row["session"] for row in rows} == {"1"}


def test_a_receive_stamped_a_little_before_its_send_still_pairs(tmp_path):
    """Two clocks, one hop.

    The halves of a hop are stamped by two processes, and on the client seam
    one of them is a browser — whose clock is deliberately coarse and rounds
    down. A frame that crosses in well under a millisecond is then recorded as
    arriving before it left. It is still one hop, and reporting it as two
    halves that never met is what made a plain two-session log look as though
    it had lost entries.
    """
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:18.747230", "send", "super", "cli", START_RESULT),
            entry("2026-08-05T04:01:18.746000", "receive", "super", "cli", START_RESULT),
        ],
    )

    assert len(rows) == 1
    assert rows[0]["time sent"] == "2026-08-05T04:01:18.747230"
    assert rows[0]["time received"] == "2026-08-05T04:01:18.746000"
    # Paired, but how long it took is not something this log knows: the clocks
    # disagree by more than the hop. Blank says so; a negative number would not.
    assert rows[0]["latency (ms)"] == ""


def test_a_receive_long_before_its_send_is_still_a_separate_exchange(tmp_path):
    """The tolerance absorbs clock skew, not a different message."""
    rows = convert(
        tmp_path,
        [
            entry("2026-08-05T04:01:10", "receive", "gate", "super", PROXY_REPLY),
            entry("2026-08-05T04:01:20", "send", "gate", "super", PROXY_REPLY),
        ],
    )

    assert len(rows) == 2
    assert [row["latency (ms)"] for row in rows] == ["", ""]


def test_a_send_takes_the_rid_root_gave_its_receive(tmp_path):
    """The page sends a request with no rid, and root's receive carries the one it gave.

    The two halves are still one hop, and the row is filed under that rid
    rather than with the entries that have none.
    """
    sent = {"id": 4, "method": "list_jobs", "params": {}}
    received = {**sent, "rid": 31}
    reply = {"rid": 31, "id": 4, "type": "result", "ok": True, "result": {}}
    rows = convert(tmp_path, [
        entry("2026-08-05T04:01:01", "send", "cli", "super", sent),
        entry("2026-08-05T04:01:01.5", "receive", "cli", "super", received),
        *exchange("2026-08-05T04:01:02", "2026-08-05T04:01:02.5", "super", "cli", reply),
    ])

    assert [row["rid"] for row in rows] == ["31", "31"]
    assert all(row["time sent"] and row["time received"] for row in rows)
    assert rows[0]["latency (ms)"] == "500.000"


def test_each_start_of_a_child_supervisor_begins_a_session(tmp_path):
    """A child that numbered its own passes started each thaw at rid 1.

    Without the cut, two passes of one conversation fold into one group.
    """
    def thaw(minute: str, text: str) -> list[dict]:
        configure = {"type": "configure", "execution_root": "/conv/abc"}
        run_graph = {"type": "run_graph", "request": {"params": {"inputs": {"operator:input": [text]}}}}
        event = {"type": "workflow_event", "rid": 1, "event": {"type": "output", "text": text}}
        return (
            exchange(f"{minute}:01", f"{minute}:01", "root", "super", configure)
            + exchange(f"{minute}:02", f"{minute}:02", "root", "super", run_graph)
            + exchange(f"{minute}:03", f"{minute}:03", "super", "root", event)
        )

    rows = convert(tmp_path, thaw("2026-08-05T04:01", "first") + thaw("2026-08-05T04:09", "second"))

    by_session = {}
    for row in rows:
        by_session.setdefault(row["session"], []).append(row)
    assert sorted(by_session) == ["1", "2"]
    assert ["first" in row["message"] for row in by_session["1"] if row["rid"] == "1"] == [True]
    assert ["second" in row["message"] for row in by_session["2"] if row["rid"] == "1"] == [True]
