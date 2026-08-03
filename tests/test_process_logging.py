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
    logger.log_message("cli", "supervisor", payload, "send")

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1

    raw = lines[0]
    assert raw.startswith('{"status":')
    entry = json.loads(raw)
    assert entry["sender_process"] == "cli"
    assert entry["receiver_process"] == "supervisor"
    assert entry["message_body"] == payload
    assert entry["status"] == "send"
    assert re.fullmatch(r"\d{4}/\d{2}/\d{2}/\d{2}/\d{2}", entry["logged_time"]) is not None


def test_process_logging_ignores_invalid_status(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "supervisor", {"id": 1}, "invalid")

    assert not log_path.exists()


def test_process_logging_defaults_to_print(monkeypatch, tmp_path, capsys):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.delenv("LOG_OUTPUT_TYPE", raising=False)
    monkeypatch.setenv("LOG_PATH", str(log_path))

    logger.log_message("cli", "supervisor", {"id": 1}, "send")

    captured = capsys.readouterr()
    text = captured.err.strip()
    assert "LOG [" in text
    assert "SEND cli -> supervisor" in text
    assert "\n  body: {\"id\": 1}" in text
    assert not log_path.exists()


def test_clear_log_removes_file_in_file_mode(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "supervisor", {"id": 1}, "send")
    assert log_path.exists()

    logger.clear_log()

    assert not log_path.exists()


def test_default_file_mode_path_is_workspace_logs_log_jsonl(monkeypatch, tmp_path):
    logger = _reload_logger()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_PATH", raising=False)
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger.log_message("cli", "supervisor", {"id": 1}, "send")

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
    logger.log_message("cli", "supervisor", {"id": 1}, "send")
    logger.log_message("cli", "supervisor", {"id": 2}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2

    # Still same session/process: no second clear.
    logger.log_message("cli", "supervisor", {"id": 3}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[-1])["message_body"]["id"] == 3


def test_file_mode_clears_again_after_module_reload(monkeypatch, tmp_path):
    log_path = tmp_path / "ipc.jsonl"
    monkeypatch.setenv("LOG_PATH", str(log_path))
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")

    logger = _reload_logger()
    logger.log_message("cli", "supervisor", {"id": 1}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 1

    # Simulate new process/session by module reload (flag resets to 0).
    logger = _reload_logger()
    logger.log_message("cli", "supervisor", {"id": 2}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["message_body"]["id"] == 2
