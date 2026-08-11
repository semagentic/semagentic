"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def quiet_log_by_default(monkeypatch):
    """Keep tests out of the developer's own log file.

    ``file`` is the default output, and most tests here start a supervisor or a
    gateway that logs as it works. Without this they would append to the
    ``logs/log.jsonl`` sitting in the repo, mixing test traffic into the file a
    developer is reading.

    Tests that assert on log contents set ``LOG_OUTPUT_TYPE`` and ``LOG_PATH``
    themselves, and those wins because this runs first.
    """
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "none")
