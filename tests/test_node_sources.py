"""Sources a node runs, and the read-only mount that hands them over.

A node's workspace is empty when it starts, which is fine for work it invents
and no use for work prepared before the run. ``workflow/<name>/`` is where an
author puts that — code to run, data to read — and it reaches the sandbox as
``/src``. These tests hold four claims about it.

**It is never copied.** One folder serves every run of the node, including two
conversations running it at once. That is the whole point, and it is why the
mount is read-only: writable, those two runs would be overwriting each other's
inputs somewhere no run root cleans up.

**Empty means absent.** Every node gets a folder made for it when the graph is
saved, and most stay empty. An empty one is not mounted, so a node with no
sources has no ``/src`` at all rather than an empty one, and its briefing says
nothing about sources it does not have.

**The supervisor decides, the launcher obeys.** Whether there is a mount is read
on the supervisor's side and handed over as a path, for the same reason the
workspace is: what a node may reach is not the sandbox's to work out.

**The folder is keyed on the node's name**, so it moves when the node is renamed
and is removed with the node.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.index.store import index_path  # noqa: E402
from semagentic.runtime.errors import GraphError, SandboxError  # noqa: E402
from semagentic.runtime.server import build_system_prompt  # noqa: E402
from semagentic.runtime.socket_gateway_link import GatewayEndpoint  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.supervisor.launcher import ContainerLauncher  # noqa: E402
from semagentic.supervisor import workspace  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    node_source_dir,
    remove_node,
    rename_node,
    save_graph,
    source_mount,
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
    # Reported too: an empty folder is not mounted, so an author never told
    # where it is has no way to find out why the node has no /src.
    assert saved["sources"] == [str(folder)]


def test_an_empty_source_folder_is_not_mounted():
    save_graph(_authored())

    assert source_mount(NODE) is None


def test_a_source_folder_with_anything_in_it_is_mounted():
    save_graph(_authored())
    (node_source_dir(NODE) / "report.py").write_text("print('hi')\n", encoding="utf-8")

    assert source_mount(NODE) == node_source_dir(NODE)


def test_a_dotfile_counts_as_contents():
    """A .gitkeep is a deliberate act; filtering it would silently drop the mount."""
    save_graph(_authored())
    (node_source_dir(NODE) / ".gitkeep").write_text("", encoding="utf-8")

    assert source_mount(NODE) == node_source_dir(NODE)


def test_a_missing_source_folder_is_not_mounted():
    """A folder that is not there holds nothing, which is the same answer."""
    assert source_mount("never-declared") is None


# -- what the container is given -------------------------------------------

@pytest.fixture
def session(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sources = tmp_path / "sources"
    sources.mkdir()
    endpoint = GatewayEndpoint("127.0.0.1", 8081, uuid.uuid4().hex, "token")
    return workspace, sources, endpoint


def test_the_sources_are_mounted_read_only(session):
    workspace, sources, endpoint = session
    cfg = AgentConfig(working_dir=str(workspace), source_dir=str(sources))

    argv = ContainerLauncher()._argv(cfg, endpoint)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]

    assert mounts == [f"{workspace}:/workspace", f"{sources}:/src:ro"]


def test_a_node_with_no_sources_gets_no_second_mount(session):
    """There is no empty /src to find: the flag is simply not there."""
    workspace, _, endpoint = session
    cfg = AgentConfig(working_dir=str(workspace))

    argv = ContainerLauncher()._argv(cfg, endpoint)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]

    assert mounts == [f"{workspace}:/workspace"]
    assert "/src" not in " ".join(argv)


def test_the_runtime_is_told_where_its_sources_are(session):
    """The host path means nothing inside the container; this is translated."""
    workspace, sources, endpoint = session
    cfg = AgentConfig(working_dir=str(workspace), source_dir=str(sources))

    inner, _ = ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert inner.source_dir == "/src"
    assert cfg.source_dir == str(sources), "the supervisor's own config is not rewritten"


def test_a_node_with_no_sources_is_told_of_none(session):
    workspace, _, endpoint = session
    cfg = AgentConfig(working_dir=str(workspace))

    inner, _ = ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert inner.source_dir == ""


# -- what the file tools may do with them ----------------------------------

@pytest.fixture
def rooted(tmp_path, monkeypatch):
    """A workspace and a source folder, as the two roots the guard is given."""
    root = tmp_path / "workspace"
    root.mkdir()
    sources = tmp_path / "src"
    sources.mkdir()
    (sources / "report.py").write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.setattr(WorkspacePath, "root", root.resolve())
    monkeypatch.setattr(WorkspacePath, "source", sources.resolve())
    return root.resolve(), sources.resolve()


def test_sources_can_be_read(rooted):
    _, sources = rooted

    assert WorkspacePath.check(str(sources / "report.py")) == sources / "report.py"


def test_sources_cannot_be_written(rooted):
    """Refused here to say why; the mount would refuse it anyway."""
    _, sources = rooted

    with pytest.raises(SandboxError, match="read-only"):
        WorkspacePath.check(str(sources / "report.py"), for_write=True)


def test_the_workspace_is_still_writable(rooted):
    root, _ = rooted

    assert WorkspacePath.check("notes.md", for_write=True) == root / "notes.md"


def test_neither_root_means_escape(rooted, tmp_path):
    outside = tmp_path / "elsewhere.txt"

    with pytest.raises(SandboxError, match="escapes"):
        WorkspacePath.check(str(outside))


def test_a_node_with_no_sources_has_one_root(tmp_path, monkeypatch):
    """Cleared rather than carried over: class state outlives a session."""
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(WorkspacePath, "root", root.resolve())
    WorkspacePath.set_source(None)

    assert WorkspacePath.source is None
    with pytest.raises(SandboxError, match="root is"):
        WorkspacePath.check(str(tmp_path / "src" / "report.py"))


# -- what the node is told -------------------------------------------------

def test_the_briefing_names_the_source_folder():
    prompt = build_system_prompt("do the work", [], source_dir="/src")

    assert "/src" in prompt
    assert "read-only" in prompt


def test_the_briefing_is_silent_when_there_are_none():
    """A prompt naming a folder that is not mounted would be telling it something false."""
    prompt = build_system_prompt("do the work", [])

    assert "/src" not in prompt
    assert "Sources" not in prompt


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

    with pytest.raises(Exception, match="source folder"):
        rename_node({"from": NODE, "to": "reporter"})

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
    with pytest.raises(type(error), match="save failed") as raised:
        remove_node({"name": NODE})

    assert raised.value is error
    assert NODE in workspace.read_graph().nodes
    assert source_file.is_file()
    assert index.is_file()
