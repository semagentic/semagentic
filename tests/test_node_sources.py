"""Host document folders, their lifecycle, and the runtime file boundary."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.index.store import index_path  # noqa: E402
from semagentic.runtime.errors import GraphError, SandboxError  # noqa: E402
from semagentic.runtime.tools.read import ReadTool  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.supervisor import workspace  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    node_source_dir,
    remove_node,
    rename_node,
    save_graph,
)

NODE = "runner"


def _authored(name: str = NODE) -> dict:
    return {
        "nodes": [{"name": name, "spec": {"kind": "agent"}, "prompt": f"You are {name}."}],
        "edges": [],
    }


# -- the folder an author fills --------------------------------------------

def test_saving_a_graph_makes_each_node_a_source_folder():
    """Made at authoring time, because it is the author who has to fill it."""
    saved = save_graph(_authored())

    folder = node_source_dir(NODE)
    assert folder.is_dir()
    assert saved["sources"] == [str(folder)]


def test_read_tool_cannot_open_a_document_in_the_host_folder(tmp_path, monkeypatch):
    save_graph(_authored())
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(WorkspacePath, "root", workspace)
    document = node_source_dir(NODE) / "guide.md"
    document.write_text("Task documents.\n", encoding="utf-8")

    with pytest.raises(SandboxError, match="escapes"):
        ReadTool().call({"path": str(document)})


# -- the folder is the node's name -----------------------------------------

def test_renaming_a_node_takes_its_sources_along():
    save_graph(_authored())
    (node_source_dir(NODE) / "report.py").write_text("print('hi')\n", encoding="utf-8")

    result = rename_node({"from": NODE, "to": "reporter"})

    assert not node_source_dir(NODE).exists()
    moved = node_source_dir("reporter")
    assert result["source"] == str(moved)
    assert (moved / "report.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_a_rename_stops_before_writing_when_the_name_is_taken():
    """Nothing moves half-way: there is no one operation that moves both folders."""
    save_graph(_authored())
    node_source_dir("reporter").mkdir()
    (node_source_dir("reporter") / "theirs.py").write_text("theirs", encoding="utf-8")

    with pytest.raises(GraphError) as raised:
        rename_node({"from": NODE, "to": "reporter"})
    assert raised.value.code == "supervisor.workspace.already_source_folder_left"

    assert node_source_dir(NODE).is_dir(), "the node being renamed still has its own"


def test_removing_a_node_deletes_its_sources_and_indexes_before_reusing_its_name():
    save_graph(_authored())
    folder = node_source_dir(NODE)
    (folder / "report.py").write_text("print('hi')\n", encoding="utf-8")
    index = index_path(NODE, "docs")
    index.parent.mkdir(parents=True)
    index.touch()

    result = remove_node({"name": NODE})

    assert result["source"] == str(folder)
    assert not folder.exists()
    assert not index.parent.exists()
    save_graph(_authored())
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("error", [GraphError("save failed", code="test.save_failed"), RuntimeError("save failed")])
def test_deleting_a_node_restores_its_sources_if_the_workflow_cannot_be_written(monkeypatch, error):
    save_graph(_authored())
    source_file = node_source_dir(NODE) / "report.py"
    source_file.touch()
    index = index_path(NODE, "docs")
    index.parent.mkdir(parents=True)
    index.touch()

    def fail(*args):
        raise error

    monkeypatch.setattr(workspace, "write_workflow", fail)
    with pytest.raises(type(error)) as raised:
        remove_node({"name": NODE})

    assert raised.value is error
    assert NODE in workspace.read_graph().nodes
    assert source_file.is_file()
    assert index.is_file()
