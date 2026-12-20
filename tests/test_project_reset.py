"""Resetting a project, which is what a client's Danger Zone asks for.

Everything semagentic keeps in the project folder goes at once: the workflow,
the sources, the settings, and under ``<project>/.semagentic`` each node's mount
point and what it wrote there, the logs and channel state. That is a different
act from :func:`~semagentic.supervisor.workspace.remove_node`, which takes one
node out of a graph and deliberately leaves its mount point — this is the user
saying the project should be as ``semagentic init`` made it.

The project's identity stays, because it names the keychain store. So does the
state folder itself, because every state path in the supervisor is resolved
against it, and so does any file in the project that semagentic did not put
there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.home import INSTANCE_FILE, project_root, semagentic_home  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402
from semagentic.supervisor.models import recent_models, remember_model  # noqa: E402
from semagentic.supervisor.settings import (  # noqa: E402
    SystemSettings,
    apply_system_settings,
    config_path,
    system_settings,
)
from semagentic.root.server import Root  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    node_source_dir,
    node_workspace,
    read_graph,
    reset_project,
)

from support import declare_one_node  # noqa: E402
from test_supervisor_transport import (  # noqa: E402
    FakeBackend,
    FakeGateway,
    ScriptedTransport,
)


def _through_supervisor(*requests) -> list:
    """Serve these requests against a supervisor whose sandbox is a fake."""
    transport = ScriptedTransport(list(requests))
    Root(
        FakeBackend(),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=FakeBackend,
    ).serve()
    return transport.sent


# What a reset leaves in the state folder: who the project is, and the file that
# keeps the folder out of git.
_KEPT = {INSTANCE_FILE, ".gitignore"}


def _left() -> set:
    return {entry.name for entry in semagentic_home().iterdir()}


def test_the_state_the_workflow_the_sources_and_the_settings_go_and_identity_stays():
    """A node's work goes, and so does what the user authored and set."""
    name = declare_one_node()
    work = node_workspace(name)
    work.mkdir(parents=True, exist_ok=True)
    (work / "notes.md").write_text("what the node wrote", encoding="utf-8")
    node_source_dir(name).mkdir(parents=True, exist_ok=True)
    (node_source_dir(name) / "data.csv").write_text("1\n", encoding="utf-8")
    apply_system_settings(SystemSettings(audit_mode=True))
    remember_model("qwen3.5")

    result = reset_project()

    root = project_root()
    assert semagentic_home().is_dir()
    assert _left() == _KEPT
    assert result["project"] == str(root)
    assert {".semagentic/mount", "workflow.yaml", "docs", "system"} <= set(result["removed"])
    # The project is as ``init`` makes one: an empty workflow, empty sources
    # and the known models list this build ships.
    assert read_graph().nodes == {}
    assert list((root / "docs").iterdir()) == []
    assert [entry.name for entry in (root / "system").iterdir()] == ["known_models.yaml"]
    assert recent_models()["models"] == []


def test_the_running_process_drops_the_settings_the_reset_deleted():
    """The file is gone, so the process must not keep answering with what it said."""
    apply_system_settings(SystemSettings(audit_mode=True))
    assert config_path().is_file()

    reset_project()

    assert system_settings().audit_mode is False


def test_a_file_semagentic_did_not_create_is_left_alone():
    """``init`` accepts a folder holding the user's own files, so a reset keeps them."""
    root = project_root()
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (root / "README.md").write_text("mine", encoding="utf-8")

    result = reset_project()

    assert (root / ".git" / "HEAD").is_file()
    assert (root / "README.md").read_text(encoding="utf-8") == "mine"
    assert not {".git", "README.md"} & set(result["removed"])


def test_a_state_folder_that_is_not_there_does_not_stop_the_reset():
    """What is missing is already gone, and the rest of the project is still reset."""
    import shutil

    declare_one_node()
    shutil.rmtree(semagentic_home())

    result = reset_project()

    assert result["removed"] == ["system", "docs", "workflow.yaml"]
    assert read_graph().nodes == {}


def test_a_symlink_out_of_the_state_folder_is_unlinked_rather_than_followed():
    """What is in the project goes; what a link points at is not the project's."""
    outside = semagentic_home().parent / "not-the-install"
    outside.mkdir()
    (outside / "keep.txt").write_text("someone else's", encoding="utf-8")
    (semagentic_home() / "elsewhere").symlink_to(outside, target_is_directory=True)

    reset_project()

    assert _left() == _KEPT
    assert (outside / "keep.txt").is_file()


def test_a_symlinked_sources_folder_is_unlinked_rather_than_followed():
    import shutil

    outside = project_root().parent / "shared-sources"
    outside.mkdir()
    (outside / "keep.txt").write_text("someone else's", encoding="utf-8")
    sources = project_root() / "docs"
    shutil.rmtree(sources)
    sources.symlink_to(outside, target_is_directory=True)

    reset_project()

    assert sources.is_dir() and not sources.is_symlink()
    assert (outside / "keep.txt").is_file()


def test_a_client_can_reset_the_project():
    declare_one_node()

    sent = _through_supervisor({"rid": 1, "method": "reset_project", "params": {}})

    assert sent[0]["ok"] is True, sent[0]
    assert read_graph().nodes == {}
    assert (semagentic_home() / "proxy" / "state" / "sessions.json").is_file()


def test_it_is_refused_while_a_session_is_running():
    """A running node's workspace is mounted into its sandbox.

    Deleting the files under a live container leaves it writing into a folder
    nothing will read, so the user is told to end the session rather than having
    it ended for them.
    """
    declare_one_node()

    sent = _through_supervisor(
        {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
        {"rid": 2, "method": "reset_project", "params": {}},
    )

    assert sent[0]["ok"] is True, sent[0]
    assert sent[1]["ok"] is False
    assert sent[1]["code"] == "root.server.session_still_open"
    assert "solo" in read_graph().nodes


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root is not refused by the permissions this makes",
)
def test_a_file_that_will_not_go_is_reported_and_the_workflow_is_still_there():
    """The project is the user's files, so a refusal is theirs to fix."""
    declare_one_node()
    stuck = semagentic_home() / "stuck"
    stuck.mkdir()
    (stuck / "file.txt").write_text("held", encoding="utf-8")
    stuck.chmod(0o500)
    try:
        with pytest.raises(GraphError) as problem:
            reset_project()
        assert "stuck" in str(problem.value)
        assert "solo" in read_graph().nodes
    finally:
        stuck.chmod(0o700)
