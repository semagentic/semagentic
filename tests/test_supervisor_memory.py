"""The supervisor's own file: what this install runs with.

``~/.semagentic/memory/supervisor.json`` outlives every session and every node.
Everything in it is configuration, and reaches its reader through the
environment. That is what lets a setting cross a process boundary without the
gateway or the runtime knowing this file exists, and it is why an explicit
variable still wins: the file only fills in what nothing has set.

There is nothing here to *remember*. Which node runs is the user's graph to say,
per run, so this file carries settings and only settings.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.supervisor.memory import (  # noqa: E402
    SETTINGS,
    SupervisorMemory,
    apply_settings_to_environment,
    config_path,
    memory_dir,
    semagentic_home,
)
from semagentic.supervisor.workspace import workspace_root  # noqa: E402


@pytest.fixture(autouse=True)
def environment_restored_afterwards(monkeypatch, tmp_path):
    """Keep a setting applied here from reaching a later test.

    Applying to the real environment is the behaviour under test — that is how a
    setting reaches its reader — so it cannot be faked out. Swapping in a copy
    for the length of the test gives the applying somewhere real to happen and
    still leaves the process as it was: without it, an image name set here is
    the image a container test later fails to find.
    """
    monkeypatch.setattr(os, "environ", dict(os.environ))
    # Somewhere with no ``.env.local``, so these read the file under test and
    # not the one a developer keeps in the repo.
    monkeypatch.chdir(tmp_path)


def _write(data: dict) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(data), encoding="utf-8")


# -- where it lives --------------------------------------------------------

def test_everything_this_install_keeps_is_under_one_folder(monkeypatch):
    monkeypatch.delenv("SEMAGENTIC_HOME", raising=False)
    monkeypatch.delenv("AGENT_WORKSPACE_ROOT", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/someone")))

    home = Path("/home/someone/.semagentic")
    assert semagentic_home() == home
    assert memory_dir() == home / "memory"
    assert config_path() == home / "memory" / "supervisor.json"
    assert workspace_root() == home / "workspace"


# -- configuration ---------------------------------------------------------

def test_a_setting_in_the_file_reaches_the_code_that_reads_the_variable(monkeypatch):
    monkeypatch.delenv("AGENT_RUNTIME_IMAGE", raising=False)
    _write({"runtime_image": "semagentic/runtime:pinned"})

    apply_settings_to_environment()

    from semagentic.supervisor.launcher import ContainerLauncher

    assert ContainerLauncher().image == "semagentic/runtime:pinned"


def test_graph_autosave_interval_setting_reaches_the_supervisor(monkeypatch):
    monkeypatch.delenv("AUTO_SAVE_INTERVAL_SECONDS", raising=False)
    _write({"auto_save_interval_seconds": "12.5"})

    apply_settings_to_environment()

    from semagentic.supervisor.dispatcher import auto_save_interval_seconds

    assert os.environ["AUTO_SAVE_INTERVAL_SECONDS"] == "12.5"
    assert auto_save_interval_seconds() == 12.5


def test_workflow_run_history_limit_reaches_the_supervisor(monkeypatch):
    monkeypatch.delenv("WORKFLOW_RUN_HISTORY_LIMIT", raising=False)
    _write({"workflow_run_history_limit": "7"})

    apply_settings_to_environment()

    from semagentic.supervisor.dispatcher import workflow_run_history_limit

    assert os.environ["WORKFLOW_RUN_HISTORY_LIMIT"] == "7"
    assert workflow_run_history_limit() == 7


def test_the_file_wins_over_the_shell(monkeypatch):
    """A value nobody declared is not an input."""
    monkeypatch.setenv("AGENT_RUNTIME_IMAGE", "semagentic/runtime:from-the-shell")
    _write({"runtime_image": "semagentic/runtime:from-the-file"})

    apply_settings_to_environment()

    assert os.environ["AGENT_RUNTIME_IMAGE"] == "semagentic/runtime:from-the-file"


def test_the_env_file_fills_in_what_the_install_file_leaves_unset(tmp_path):
    _write({"runtime_image": "semagentic/runtime:from-the-file"})
    (tmp_path / ".env.local").write_text(
        "AGENT_RUNTIME_IMAGE=ignored\nCONTAINER_CLI=podman\n", encoding="utf-8"
    )

    apply_settings_to_environment()

    assert os.environ["CONTAINER_CLI"] == "podman"                          # only it says so
    assert os.environ["AGENT_RUNTIME_IMAGE"] == "semagentic/runtime:from-the-file"


def test_a_variable_no_file_declares_is_cleared(monkeypatch):
    """Left standing, it would reach every child as if it had been configured."""
    monkeypatch.setenv("AGENT_RUNTIME_IMAGE", "semagentic/runtime:from-the-shell")
    monkeypatch.setenv("DEBUG_AGENT_RUNTIME_SOURCE", "/tmp/semagentic-runtime")
    _write({})

    apply_settings_to_environment()

    assert "AGENT_RUNTIME_IMAGE" not in os.environ
    assert "DEBUG_AGENT_RUNTIME_SOURCE" not in os.environ

    from semagentic.supervisor.launcher import _DEFAULT_IMAGE, ContainerLauncher

    assert ContainerLauncher().image == _DEFAULT_IMAGE


def test_an_empty_value_is_not_a_setting(monkeypatch):
    """Absent and blank mean the same thing: fall through to the default."""
    monkeypatch.delenv("CONTAINER_CLI", raising=False)
    _write({"container_cli": ""})

    apply_settings_to_environment()

    assert "CONTAINER_CLI" not in os.environ


def test_settings_name_variables_the_code_actually_reads():
    """A key that names no real variable is a setting that silently does nothing."""
    sources = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (REPO_ROOT / "semagentic").rglob("*.py")
    )
    missing = [v for v in SETTINGS.values() if v not in sources]

    assert missing == []


def test_no_debug_variable_is_a_setting():
    """The prefix says a variable is not what a user configures.

    A key here for one would say the opposite — and each is unusable as a
    setting anyway: the supervisor overwrites the gateway's bind address on
    every gateway it starts, and where the runtime runs is the tier the design
    is about rather than a preference.
    """
    assert [v for v in SETTINGS.values() if v.startswith("DEBUG_")] == []


# -- the file itself -------------------------------------------------------

def test_a_malformed_file_does_not_stop_a_session(monkeypatch):
    """It holds defaults; a stray character must not be fatal."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text("{not json", encoding="utf-8")
    monkeypatch.delenv("AGENT_RUNTIME_IMAGE", raising=False)

    memory = SupervisorMemory.load()

    assert memory.data == {}
    memory.apply_to_environment()  # does not raise


def test_saving_keeps_keys_this_version_does_not_know():
    """A newer version's key, or a user's note, must survive being rewritten."""
    _write({"log_output_type": "none", "written_by_a_later_version": {"keep": True}})

    memory = SupervisorMemory.load()
    memory.data["log_output_type"] = "file"
    memory.save()

    on_disk = json.loads(config_path().read_text(encoding="utf-8"))
    assert on_disk["log_output_type"] == "file"
    assert on_disk["written_by_a_later_version"] == {"keep": True}


def test_nothing_here_says_which_node_runs():
    """The removal is the point: a remembered agent was the last privileged node.

    A supervisor that knew which node to start would be choosing one, and in a
    graph no node is the one it would choose — the user's graph says, per run.
    """
    from semagentic.supervisor import server as server_mod

    assert not hasattr(SupervisorMemory, "agent_zero")
    assert "agent_zero" not in SETTINGS
    assert not hasattr(server_mod.Supervisor, "agent_id")
