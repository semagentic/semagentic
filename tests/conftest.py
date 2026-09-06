"""Shared test setup."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(autouse=True)
def quiet_log_by_default(monkeypatch):
    """Keep tests out of the developer's own log file.

    ``file`` is the compiled default, and most tests here start a supervisor or
    a gateway that logs as it works. Without this they would append to the
    ``logs/log.jsonl`` sitting in the repo, mixing test traffic into the file a
    developer is reading.

    Tests that assert on log contents call ``set_output_type("file")``
    themselves, and those win because this runs first.
    """
    from semagentic import logger

    monkeypatch.setattr(logger, "_OUTPUT_TYPE", logger._OUTPUT_NONE)


@pytest.fixture(autouse=True)
def semagentic_home_under_tmp(monkeypatch, tmp_path_factory):
    """Keep tests out of the developer's own install.

    ``~/.semagentic`` holds the install's settings and every agent's workspace.
    Starting a session reads those settings, mints an agent into the install if
    it is empty, and creates a folder the runtime may write in — so without this
    the suite would rewrite the developer's ``supervisor.json`` and work in the
    folder their own agent works in. ``reset_workspace`` deletes everything
    under it, which is the reason this is not optional.

    The home is set through the same seam a supervisor's ``--home`` uses. There
    is no environment variable for it, because the home locates the settings
    file and anything settable from outside would be choosing which install
    every other setting is read from.
    """
    from semagentic import home, system_settings

    home_dir = tmp_path_factory.mktemp("semagentic")
    monkeypatch.setattr(home, "_home", home_dir)
    # Loaded here rather than left to the first reader, so this suite runs on
    # the temporary install's settings from the start. A test wanting its own
    # calls ``set_system_settings``, and monkeypatch puts these back after.
    monkeypatch.setattr(system_settings, "_settings", system_settings.load())


@pytest.fixture(autouse=True)
def a_graph_to_run(semagentic_home_under_tmp):
    """Give the install one node, the way a user would before running anything.

    A session is a node's and the caller has to name one, so a suite that starts
    sessions needs a node declared for the same reason a user does. Tests about
    *which* node — or about a graph of several — declare their own over this one.
    """
    from support import declare_one_node

    declare_one_node()
