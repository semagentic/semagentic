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


@pytest.fixture(autouse=True)
def semagentic_home_under_tmp(monkeypatch, tmp_path_factory):
    """Keep tests out of the developer's own install.

    ``~/.semagentic`` holds the supervisor's memory and every agent's
    workspace. Starting a session reads that memory, mints an agent into it if
    it is empty, and creates a folder the runtime may write in — so without
    this the suite would rewrite the developer's ``supervisor.json`` and work
    in the folder their own agent works in.
    """
    home = tmp_path_factory.mktemp("semagentic")
    monkeypatch.setenv("SEMAGENTIC_HOME", str(home))

    # And keep the writing out of the developer's log file. The variable above
    # cannot do it for a supervisor this suite starts: that process composes
    # its settings from the files and clears what they do not declare, so the
    # answer has to be in a file it will read. The install file, specifically —
    # a ``.env.local`` in the repo says ``file`` and loses to this.
    memory = home / "memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "supervisor.json").write_text('{"log_output_type": "none"}', encoding="utf-8")
