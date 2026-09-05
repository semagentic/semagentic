"""Emptying the install, which is what a client's Danger Zone asks for.

Everything under ``~/.semagentic`` goes at once: the authored graph and every
node's spec and prompt, each node's workspace and what it wrote there, the log,
and the install's own settings and the ids it noticed. That is a different act
from :func:`~semagentic.supervisor.workspace.remove_node`, which takes one node
out of a graph and deliberately leaves its workspace — this is the user saying
the install should be as it was before they ran anything.

The folder itself stays. Every other path in the supervisor is resolved against
it, and on a host where it is a mount point deleting it is not the same as
emptying it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.home import semagentic_home  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402
from semagentic.supervisor.models import recent_models, remember_model  # noqa: E402
from semagentic.supervisor.server import Supervisor  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    graph_file,
    node_workspace,
    reset_workspace,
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
    Supervisor(
        FakeBackend(),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=FakeBackend,
    ).serve()
    return transport.sent


def test_everything_under_the_install_goes_and_the_folder_stays():
    """The graph, a node's work, and what the install noticed — all of it."""
    name = declare_one_node()
    work = node_workspace(name)
    work.mkdir(parents=True, exist_ok=True)
    (work / "notes.md").write_text("what the node wrote", encoding="utf-8")
    remember_model("qwen3.5")

    result = reset_workspace()

    home = semagentic_home()
    assert home.is_dir()
    assert list(home.iterdir()) == []
    assert result["home"] == str(home)
    assert "workflow.yaml" in result["removed"] and "workspace" in result["removed"]
    assert not graph_file().exists()
    assert recent_models() == {"models": []}


def test_an_install_that_is_not_there_is_already_reset():
    """Asked for a state, not for a deletion: a home with nothing in it is it."""
    import shutil

    shutil.rmtree(semagentic_home())

    assert reset_workspace() == {"home": str(semagentic_home()), "removed": []}


def test_a_symlink_out_of_the_install_is_unlinked_rather_than_followed():
    """What is under the folder goes; what it points at is not the install's."""
    outside = semagentic_home().parent / "not-the-install"
    outside.mkdir()
    (outside / "keep.txt").write_text("someone else's", encoding="utf-8")
    (semagentic_home() / "elsewhere").symlink_to(outside, target_is_directory=True)

    reset_workspace()

    assert list(semagentic_home().iterdir()) == []
    assert (outside / "keep.txt").is_file()


def test_a_client_can_empty_the_install():
    declare_one_node()

    sent = _through_supervisor({"rid": 1, "method": "reset_workspace", "params": {}})

    assert sent[0]["ok"] is True, sent[0]
    assert not (semagentic_home() / "workflow.yaml").exists()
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
        {"rid": 2, "method": "reset_workspace", "params": {}},
    )

    assert sent[0]["ok"] is True, sent[0]
    assert sent[1]["ok"] is False
    assert "end the session" in sent[1]["error"]
    assert graph_file().is_file()


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root is not refused by the permissions this makes",
)
def test_a_file_that_will_not_go_is_reported_rather_than_fatal():
    """The install is the user's files, so a refusal is theirs to fix."""
    stuck = semagentic_home() / "stuck"
    stuck.mkdir()
    (stuck / "file.txt").write_text("held", encoding="utf-8")
    stuck.chmod(0o500)
    try:
        with pytest.raises(GraphError) as problem:
            reset_workspace()
        assert "stuck" in str(problem.value)
    finally:
        stuck.chmod(0o700)
