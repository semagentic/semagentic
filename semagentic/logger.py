"""Process-to-process structured JSONL logging utilities."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import os
from pathlib import Path
import sys
from typing import Any

_PACIFIC = ZoneInfo("America/Los_Angeles")
_STATUS_SEND = "send"
_STATUS_RECEIVE = "receive"
_STATUS_FATAL = "fatal"
_OUTPUT_PRINT = "print"
_OUTPUT_FILE = "file"


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)

def _to_pacific(s: str) -> datetime:
    return _parse_utc(s).astimezone(_PACIFIC)


def _default_log_path() -> Path:
    return Path.cwd() / "logs" / "log.jsonl"


def process_log_path() -> Path:
    raw = os.environ.get("LOG_PATH", "").strip()
    if raw:
        path = Path(raw)
    else:
        path = _default_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


def _output_type() -> str:
    raw = os.environ.get("LOG_OUTPUT_TYPE", _OUTPUT_PRINT).strip().lower()
    if raw in {_OUTPUT_PRINT, _OUTPUT_FILE}:
        return raw
    return _OUTPUT_PRINT


def clear_log() -> None:
    if _output_type() != _OUTPUT_FILE:
        return
    try:
        process_log_path().unlink(missing_ok=True)
    except Exception:
        return


def _compact_body(message_body: Any, limit: int = 160) -> str:
    try:
        body = json.dumps(message_body, ensure_ascii=True)
    except Exception:
        body = str(message_body)
    if len(body) > limit:
        return body[:limit] + f"... (+{len(body) - limit} chars)"
    return body


def _format_console_line(*, sender_process: str, receiver_process: str, status: str, logged_time: str, message_body: Any) -> str:
    body = _compact_body(message_body)
    header = f"LOG [{logged_time} PST] {status.upper()} {sender_process} -> {receiver_process}"
    return f"{header}\n  body: {body}"


def log_fatal(process: str, error: str) -> None:
    """Record an unrecoverable failure in ``process``.

    The last thing a process does before its creator tears it down, so it goes
    through the same write path as everything else — which never raises, and
    therefore cannot turn a fatal into a second, worse fatal.

    ``fatal`` is a boolean, never a category string: a reader needs to know
    *whether* this ended the process, and ``error`` already carries the text
    explaining why.
    """
    _write_entry(
        {
            "time": _now_utc(),
            "status": _STATUS_FATAL,
            "from": process,
            "to": process,
            "message": {"fatal": True, "error": error},
        }
    )


def log_message(sender_process: str, receiver_process: str, message_body: Any, status: str) -> None:
    if status not in {_STATUS_SEND, _STATUS_RECEIVE}:
        return

    _write_entry(
        {
            "time": _now_utc(),
            "status": status,
            "from": sender_process,
            "to": receiver_process,
            "message": message_body,
        }
    )


def _write_entry(entry: dict) -> None:
    sender_process = entry["from"]
    receiver_process = entry["to"]
    status = entry["status"]
    message_body = entry["message"]

    try:
        line = json.dumps(entry, ensure_ascii=True)
        output_type = _output_type()

        if output_type == _OUTPUT_PRINT:
            print(
                _format_console_line(
                    sender_process=sender_process,
                    receiver_process=receiver_process,
                    status=status,
                    logged_time=entry["time"],
                    message_body=message_body,
                ),
                file=sys.stderr,
                flush=True,
            )
            return

        path = process_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (line + "\n").encode("utf-8")
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
    except Exception:
        # Logging should never break runtime communication paths.
        return
