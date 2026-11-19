"""Process-to-process structured JSONL logging utilities.

One process writes the log; every other process hands its entries to that one.

Several processes appending to one file is not available to this install: it
needs a shared filesystem, which a containerized runtime does not have, and an
atomic append, which Windows does not give — there ``O_APPEND`` is a seek
followed by a write, so two large entries overwrite each other.

The writer is the supervisor, being the process present in every deployment and
the one that outlives every session. Entries reach it two ways:

* **Children stream upward.** A driven child process calls
  :func:`force_stream_output` and emits each entry as one JSON line on stderr;
  its parent drains that pipe. This needs no environment variable and no log
  mount, which is what keeps the sandbox environment to the short list the
  architecture allows (§4.3).
* **The client sends downward.** It is the one process above the supervisor,
  and the one absent from the host in remote mode, so it hands entries to the
  transport it already holds via :func:`set_sink`.

Redaction stays where the entry is produced. A secret must never cross a
boundary in order to be scrubbed on the far side.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import os
from pathlib import Path
import shutil
import sys
import threading
from typing import Any, Callable, Optional

from .constants import DEFAULT_LOG_OUTPUT_TYPE, LOG_OUTPUT_FILE, LOG_OUTPUT_NONE

_PACIFIC = ZoneInfo("America/Los_Angeles")
_STATUS_SEND = "send"
_STATUS_RECEIVE = "receive"
_STATUS_FATAL = "fatal"
_STATUSES = {_STATUS_SEND, _STATUS_RECEIVE, _STATUS_FATAL}
_OUTPUT_FILE = LOG_OUTPUT_FILE
_OUTPUT_STREAM = "stream"
_OUTPUT_NONE = LOG_OUTPUT_NONE


def _now_utc() -> str:
    """The moment an entry was observed, to the microsecond.

    Sub-second precision is what makes the log orderable. Entries arrive at the
    writer from several processes and over two pipes per child, so the order
    they reach the file is arrival order, not the order the events happened:
    the gateway writes its reply to stdout and its entry about that reply to
    stderr, and the supervisor's main thread is already waiting on the first
    while a drain thread has yet to be scheduled for the second.

    The timestamp is therefore the only key that recovers what happened when,
    and whole seconds cannot separate hops that take microseconds — they would
    collapse an entire session onto one or two values and leave
    ``tools/log_to_csv.py`` reporting every latency as zero.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def now_stamp() -> str:
    """This process's clock, in the shape the log is written in.

    Public because the supervisor puts its own reading on the replies it
    sends: a browser is on a machine of its own and stamps its half of the log
    from a clock nobody disciplined against this one, so it is told what this
    one says and shifts its entries onto it.
    """
    return _now_utc()


def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)

def _to_pacific(s: str) -> datetime:
    return _parse_utc(s).astimezone(_PACIFIC)


# Serialises the file write.
#
# One *process* writes the log now, but it writes from more than one thread:
# its main loop, and a drain thread for every child it started. ``O_APPEND`` is
# an atomic append on Linux and a seek followed by a write on Windows, where
# two threads settle on the same offset and one entry lands on top of another.
#
# A lock is sufficient only because every writer is in this process, which is
# the property the rest of this module exists to establish.
_FILE_LOCK = threading.Lock()
_EXECUTION_LOG_ROOT: Optional[Path] = None


def set_execution_log_root(root: Optional[Path]) -> None:
    """Choose this process's execution root, or ``None`` for root's log."""
    global _EXECUTION_LOG_ROOT
    _EXECUTION_LOG_ROOT = Path(root) if root is not None else None


def process_log_path() -> Path:
    """Where this process would write, if it is the one that writes.

    ``log_path`` is relative to this process's root unless it is absolute.
    Root writes ``root_log.jsonl``; an execution supervisor writes
    ``<instance-id>_log.jsonl``.

    :mod:`semagentic.system_settings` is imported here rather than at the top of
    the file. This module runs in the sandboxed runtime, which streams its
    entries to the supervisor and never asks where a file goes, so the install's
    settings stay out of the sandbox image (architecture §1.2).
    """
    from .system_settings import system_settings

    settings = system_settings()
    root = _EXECUTION_LOG_ROOT
    filename = "root_log.jsonl" if root is None else f"{root.name}_log.jsonl"
    path = settings.resolved_log_dir(root) / filename
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


# Since this module is used by many processes in the system while the log
# must only be written by the supervisor process, this option is used by 
# its child processes to force their output to be on a certain channel e.g.
# both the gateway and the agent processes would set it to "stream" so that
# the logging messages are sent to the supervisor via stderr. On the other
# hand, the supervisor process must not use this option, but instead writes
# wherever ``_OUTPUT_TYPE`` says.
_FORCED_OUTPUT: Optional[str] = None

# Whether the supervisor writes the log file at all. Compiled in rather than
# configured: it decides whether there is a record of a run to read afterwards,
# which is not something a run should be able to turn off for itself.
# :func:`set_output_type` moves it for one process, which is how a test that
# reads the log declares it wants one.
_OUTPUT_TYPE: str = DEFAULT_LOG_OUTPUT_TYPE


def set_output_type(output_type: Optional[str]) -> None:
    """Point this process's log output at ``file`` or ``none``.

    Anything unrecognised — ``None`` included — restores the compiled default
    rather than failing, since a bad value here must not be the reason a
    session cannot start.
    """
    global _OUTPUT_TYPE
    chosen = str(output_type or "").strip().lower()
    _OUTPUT_TYPE = chosen if chosen in {_OUTPUT_FILE, _OUTPUT_NONE} else DEFAULT_LOG_OUTPUT_TYPE


def force_stream_output() -> None:
    """Emit entries as JSON lines on stderr, for this process's parent.

    Called from a module's ``__main__`` guard rather than from ``main``, so a
    test driving the same function in-process keeps its own output mode.
    """
    global _FORCED_OUTPUT
    _FORCED_OUTPUT = _OUTPUT_STREAM


# Passed on a child's command line by a parent that keeps none of its entries.
NO_LOG_FLAG = "--no-log"


def child_output(argv: list[str]) -> None:
    """Choose a child's output from its command line.

    A child streams its entries to its parent unless the parent passed
    :data:`NO_LOG_FLAG`, in which case it makes none. The parent would drop
    them unread, so building, redacting and encoding each one is wasted work.
    Called from a ``__main__`` guard, like :func:`force_stream_output`.
    """
    if NO_LOG_FLAG in argv:
        set_output_type(_OUTPUT_NONE)
    else:
        force_stream_output()


def discarding() -> bool:
    """Whether this process's entries go nowhere.

    True when there is no sink and the output is ``none``. Every entry point
    checks it first, so such a process makes no entries at all, and it passes
    :data:`NO_LOG_FLAG` to the children it starts.
    """
    return _SINK is None and _output_type() == _OUTPUT_NONE


def _output_type() -> str:
    """Where this process's entries go.

    ``file`` writes ``logs/log.jsonl``; ``none`` writes nothing. With no sink,
    ``none`` also means no entries are made (:func:`discarding`). A sink still
    receives them, so a client can send its entries to a supervisor that
    writes none of its own.
    """
    if _FORCED_OUTPUT is not None:
        return _FORCED_OUTPUT
    return _OUTPUT_TYPE


# Where this process's entries go instead of its own output, if anywhere.
Sink = Callable[[dict], None]
_SINK: Optional[Sink] = None


def set_sink(sink: Optional[Sink]) -> None:
    """Hand this process's entries to ``sink`` rather than writing them.

    The client uses this to send entries to the supervisor. It takes an
    already-redacted entry, because scrubbing happens before an entry leaves
    the process that produced it and a sink is a way out of that process.
    """
    global _SINK
    _SINK = sink


def clear_log() -> None:
    if _output_type() != _OUTPUT_FILE:
        return
    try:
        # Under the same lock ``_emit_local`` writes with: an unlink racing a
        # drain thread's open file leaves that thread appending to an inode no
        # directory entry points at, and the entries it writes never appear in
        # the file this call is meant to reset to empty.
        with _FILE_LOCK:
            process_log_path().unlink(missing_ok=True)
    except Exception:
        return


def remove_log_dir(path: Path) -> None:
    """Delete ``path`` — the log's directory — without racing a drain thread.

    ``reset_project`` empties the state folder, log directory included, and
    is reachable over RPC while a session's drain threads may still be
    writing. Removing it under the same lock is what :func:`clear_log` does
    for the single log file; this is the same guard for the directory a
    caller outside this module is about to delete wholesale.
    """
    with _FILE_LOCK:
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(path, ignore_errors=True)


# Keys whose values must never reach the log. The session token is the live
# example: it is what proves a caller may spend the user's credentials, so a
# log file containing one is a credential store nobody meant to create. The
# provider auth headers are here because the same frames carry them once the
# gateway injects a key, and a diagnostics bundle that leaks one is worse than
# no bundle at all (architecture §6.5).
_REDACTED = "<redacted>"
_SECRET_KEYS = {
    "token",
    "session_token",
    "api_key",
    "apikey",
    "authorization",
    "x-api-key",
    "passphrase",
    "password",
    "secret",
}


def _redact(value: Any) -> Any:
    """Copy ``value`` with every secret-named field masked, and image bytes left out.

    Matches on the key rather than the shape of the value, because a secret is
    identified by what it is *for*, not by looking like one. Returns a copy:
    the caller is logging a live payload and must get it back unchanged.

    An image travels as base64 in a ``data`` field beside its type, from a tool
    to the runtime and from root to the relay. Its bytes are logged as their
    length: a map is hundreds of kilobytes, and the log is for reading.
    """
    if isinstance(value, dict):
        is_image = "media_type" in value or "content_type" in value
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in _SECRET_KEYS:
                out[k] = _REDACTED
            elif k == "code" and isinstance(v, dict) and isinstance(v.get("files"), dict):
                out[k] = _redact({**v, "files": _REDACTED})
            elif is_image and k == "data" and isinstance(v, str):
                out[k] = f"<{len(v)} characters of base64>"
            else:
                out[k] = _redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def log_fatal(process: str, error: str) -> None:
    """Record an unrecoverable failure in ``process``.

    The last thing a process does before its creator tears it down, so it goes
    through the same write path as everything else — which never raises, and
    therefore cannot turn a fatal into a second, worse fatal.

    ``fatal`` is a boolean, never a category string: a reader needs to know
    *whether* this ended the process, and ``error`` already carries the text
    explaining why.

    ``rid`` is null, and written rather than omitted. Every other message
    belongs to a turn and carries its id; this one is a process recording its
    own death, which belongs to no turn — so the null is the answer rather than
    a missing field, and a reader never has to decide which it is looking at.

    ``from`` and ``to`` are the same process for the same reason: nothing was
    sent anywhere, so there is no hop and no counterpart to pair this with.
    """
    _write_entry(
        {
            "time": _now_utc(),
            "status": _STATUS_FATAL,
            "from": process,
            "to": process,
            "message": {"rid": None, "fatal": True, "error": error},
        }
    )


def message_entry(
    sender_process: str,
    receiver_process: str,
    message_body: Any,
    status: str,
    tag: str = "",
) -> Optional[dict]:
    """Build one ordinary transport entry, or ``None`` for an invalid status.

    ``tag`` names the conversation the entry belongs to, for the processes that
    serve more than one at a time and whose entries would otherwise reach root
    with nothing to route them by. Omitted rather than written empty when there
    is none, because most entries reach a log that holds one conversation and a
    field that is blank on all of them says nothing.
    """
    if status not in {_STATUS_SEND, _STATUS_RECEIVE}:
        return None
    # Marked by whoever made the frame, which is how the audio of a voice call
    # stays out of every log it passes on its way through the processes.
    if isinstance(message_body, dict) and message_body.get("unlogged") is True:
        return None

    # Do not invent a turn id. A missing ``rid`` is legitimate for some process
    # lifecycle frames, and a synthetic ``-1`` hides the fact that the caller
    # failed to carry the workflow pass through the boundary. When a real rid is
    # present, it stays intact; otherwise the log records the raw message and the
    # decoder can tell which path dropped it.
    entry = {
        "time": _now_utc(),
        "status": status,
        "from": sender_process,
        "to": receiver_process,
        "message": message_body,
    }
    if tag:
        entry["tag"] = tag
    return entry


def log_message(
    sender_process: str,
    receiver_process: str,
    message_body: Any,
    status: str,
    tag: str = "",
) -> None:
    if discarding():
        return
    entry = message_entry(sender_process, receiver_process, message_body, status, tag)
    if entry is not None:
        _write_entry(entry)


def write_entry(entry: dict) -> None:
    """Record an entry produced by another process.

    Re-redacts, because the sender is on the far side of a boundary and the
    scrub is one line here. Never re-stamps: ``time`` belongs to the process
    that observed the event, and restamping on arrival would fold the drain's
    latency into the number ``tools/log_to_csv.py`` reports as the hop's.
    """
    if not isinstance(entry, dict):
        return
    if "message" not in entry or entry.get("status") not in _STATUSES:
        return
    _write_entry(entry)


def write_entry_to(path: Path, entry: dict) -> None:
    """Append one already-formed entry to a root-owned audit log file."""
    if not isinstance(entry, dict):
        return
    if "message" not in entry or entry.get("status") not in _STATUSES:
        return
    try:
        entry = {**entry, "message": _redact(entry["message"])}
        payload = (json.dumps(entry, ensure_ascii=True) + "\n").encode("utf-8")
        with _FILE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
    except Exception:
        return


def _write_entry(entry: dict) -> None:
    if discarding():
        return
    try:
        # Inside the try, with everything else that could fail: redaction is
        # part of writing the entry, and a logger that threw while scrubbing a
        # secret would take down the path it was protecting.
        entry = {**entry, "message": _redact(entry["message"])}

        # Read once. A sink installed between here and the emit would otherwise
        # decide half of this call.
        sink = _SINK
        if sink is not None:
            sink(entry)
            return
        _emit_local(entry)
    except Exception:
        # Logging should never break runtime communication paths.
        return


def _emit_local(entry: dict) -> None:
    output_type = _output_type()

    if output_type == _OUTPUT_NONE:
        return

    line = json.dumps(entry, ensure_ascii=True)

    if output_type == _OUTPUT_STREAM:
        # Whole, never abbreviated: the parent's copy is the only one that
        # survives, and a body trimmed here cannot be reassembled there.
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
        return

    path = process_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (line + "\n").encode("utf-8")
    with _FILE_LOCK:
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
