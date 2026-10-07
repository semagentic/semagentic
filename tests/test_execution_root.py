"""Root-authored paths and child-supervisor execution paths stay separate."""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.supervisor import workspace  # noqa: E402


def test_execution_root_moves_only_execution_paths(tmp_path):
    authored = workspace.authored_graph_file()
    run = tmp_path / "conv" / "r_opaque"

    workspace.set_execution_root(run)
    try:
        assert workspace.graph_file() == run / "workflow.yaml"
        assert workspace.workspace_root() == run / "mount"
        assert workspace.node_workspace("operator") == run / "mount" / "operator"
        assert workspace.queue_root() == run / "queue"
        assert workspace.node_queue("operator", "input") == run / "queue" / "operator" / "input"
        assert workspace.authored_graph_file() == authored
    finally:
        workspace.set_execution_root(None)


def test_root_execution_paths_remain_at_install_root():
    from semagentic.home import project_root, semagentic_home

    workspace.set_execution_root(None)

    assert workspace.graph_file() == workspace.authored_graph_file()
    assert workspace.authored_graph_file() == project_root() / "workflow.yaml"
    assert workspace.workspace_root().parent == semagentic_home()