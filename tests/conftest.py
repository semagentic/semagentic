"""Shared test setup."""

from __future__ import annotations

import json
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


# Fixed, like the names the proxy had before projects scoped them: whatever a
# test leaves behind is reused by the next run rather than added to.
_RUN_INSTANCE = "pytest"


@pytest.fixture(autouse=True)
def semagentic_home_under_tmp(monkeypatch, tmp_path_factory):
    """Give every test a project of its own, made the way ``semagentic init`` makes one.

    A process has no project until one is set, and starting a session reads the
    project's settings, writes its workflow and creates folders the runtime may
    write in. ``reset_project`` deletes the workflow, the sources and the state.
    A fresh temporary project keeps all of that away from anything real.

    The project is set through the same seam ``semagentic serve`` uses. There
    is no environment variable for it, because the project locates the
    settings file and anything settable from outside would be choosing which
    project every other setting is read from.
    """
    from semagentic import home, system_settings
    from semagentic.root.project import init_project

    project = init_project(tmp_path_factory.mktemp("project"))
    # One instance id for every test. Docker names are scoped by it, so a
    # fresh id per test would give every test that touches the proxy a network
    # of its own, and Docker's subnet pool runs out long before the suite does.
    instance = project / ".semagentic" / "instance.json"
    instance.write_text(json.dumps({"id": _RUN_INSTANCE, "port": None}), encoding="utf-8")
    monkeypatch.setattr(home, "_project", project)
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
