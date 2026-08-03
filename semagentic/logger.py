"""Process-to-process structured JSONL logging utilities."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

_PST = timezone(timedelta(hours=-8), name="PST")
_STATUS_SEND = "send"
_STATUS_RECEIVE = "receive"
_OUTPUT_PRINT = "print"
_OUTPUT_FILE = "file"

_FILE_CLEARED_THIS_SESSION = False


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


def _now_pst() -> str:
    return datetime.now(_PST).strftime("%Y/%m/%d/%H/%M")


def _clear_on_first_file_write(path: Path) -> None:
    global _FILE_CLEARED_THIS_SESSION
    if _FILE_CLEARED_THIS_SESSION:
        return

    path.write_text("", encoding="utf-8")
    _FILE_CLEARED_THIS_SESSION = True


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


def log_message(sender_process: str, receiver_process: str, message_body: Any, status: str) -> None:
    if status not in {_STATUS_SEND, _STATUS_RECEIVE}:
        return

    entry = {
        "status": status,
        "sender_process": sender_process,
        "receiver_process": receiver_process,
        "message_body": message_body,
        "logged_time": _now_pst(),
    }

    try:
        line = json.dumps(entry, ensure_ascii=True)
        output_type = _output_type()

        if output_type == _OUTPUT_PRINT:
            print(
                _format_console_line(
                    sender_process=sender_process,
                    receiver_process=receiver_process,
                    status=status,
                    logged_time=entry["logged_time"],
                    message_body=message_body,
                ),
                file=sys.stderr,
                flush=True,
            )
            return

        path = process_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _clear_on_first_file_write(path)
        payload = (line + "\n").encode("utf-8")
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
    except Exception:
        # Logging should never break runtime communication paths.
        return
