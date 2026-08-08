"""Tests for structured inter-process JSONL logging."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
import importlib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import semagentic.logger as logger_mod  # noqa: E402


def _reload_logger():
    return importlib.reload(logger_mod)


def test_process_logging_writes_required_fields(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    payload = {"id": 7, "method": "run_turn", "params": {"prompt": "hello"}}
    logger.log_message("cli", "super", payload, "send")

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1

    raw = lines[0]
    assert raw.startswith('{"time":')
    entry = json.loads(raw)
    assert entry["from"] == "cli"
    assert entry["to"] == "super"
    assert entry["message"] == payload
    assert entry["status"] == "send"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", entry["time"]) is not None


def test_session_tokens_never_reach_the_log(monkeypatch, tmp_path):
    """A log that records session tokens is a credential store by accident.

    The token is what proves a caller may spend the user's credentials, and the
    supervisor logs every frame it exchanges with the gateway — so the scrub
    has to happen in the logger, not at each call site that might forget.
    """
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    payload = {
        "rid": 0,
        "method": "register_session",
        "session_id": "abc123",
        "token": "super-secret-token",
        "headers": {"Authorization": "Bearer sk-live-key", "Accept": "text/event-stream"},
    }
    logger.log_message("super", "gate", payload, "send")

    raw = log_path.read_text(encoding="utf-8")
    assert "super-secret-token" not in raw
    assert "sk-live-key" not in raw

    entry = json.loads(raw)
    assert entry["message"]["token"] == "<redacted>"
    assert entry["message"]["headers"]["Authorization"] == "<redacted>"
    # Redaction is targeted: everything that is not a secret survives, or the
    # log stops being useful for the debugging it exists for.
    assert entry["message"]["session_id"] == "abc123"
    assert entry["message"]["method"] == "register_session"
    assert entry["message"]["headers"]["Accept"] == "text/event-stream"


def test_redaction_leaves_the_caller_payload_untouched(monkeypatch, tmp_path):
    # The caller is logging a live frame on its way to another process. A
    # scrub that mutated it in place would send "<redacted>" over the wire.
    logger = _reload_logger()
    monkeypatch.setenv("LOG_PATH", str(tmp_path / "ipc.jsonl"))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    payload = {"token": "still-needed", "nested": [{"password": "hunter2"}]}
    logger.log_message("super", "gate", payload, "send")

    assert payload["token"] == "still-needed"
    assert payload["nested"][0]["password"] == "hunter2"


def test_process_logging_ignores_invalid_status(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "super", {"id": 1}, "invalid")

    assert not log_path.exists()


def test_process_logging_defaults_to_print(monkeypatch, tmp_path, capsys):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.delenv("LOG_OUTPUT_TYPE", raising=False)
    monkeypatch.setenv("LOG_PATH", str(log_path))

    logger.log_message("cli", "super", {"id": 1}, "send")

    captured = capsys.readouterr()
    text = captured.err.strip()
    assert "SEND cli -> super" in text
    assert 'body: {"id": 1}' in text
    assert not log_path.exists()


def test_clear_log_removes_file_in_file_mode(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "super", {"id": 1}, "send")
    assert log_path.exists()

    logger.clear_log()

    assert not log_path.exists()


def test_default_file_mode_path_is_workspace_logs_log_jsonl(monkeypatch, tmp_path):
    logger = _reload_logger()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_PATH", raising=False)
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "super", {"id": 1}, "send")

    expected = tmp_path / "logs" / "log.jsonl"
    assert expected.exists()


def test_process_log_path_creates_default_logs_directory(monkeypatch, tmp_path):
    logger = _reload_logger()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_PATH", raising=False)

    path = logger.process_log_path()

    assert path == tmp_path / "logs" / "log.jsonl"
    assert (tmp_path / "logs").exists()


def test_file_mode_clears_once_then_appends_within_session(monkeypatch, tmp_path):
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger = _reload_logger()
    log_path.write_text("old line\n", encoding="utf-8")
    logger.log_message("cli", "super", {"id": 1}, "send")
    logger.log_message("cli", "super", {"id": 2}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 3

    # Still same session/process: no second clear.
    logger.log_message("cli", "super", {"id": 3}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert json.loads(lines[-1])["message"]["id"] == 3


def test_file_mode_clears_again_after_module_reload(monkeypatch, tmp_path):
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger = _reload_logger()
    logger.log_message("cli", "super", {"id": 1}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 1

    # Simulate new process/session by module reload (flag resets to 0).
    logger = _reload_logger()
    logger.log_message("cli", "super", {"id": 2}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[-1])["message"]["id"] == 2
