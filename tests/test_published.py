"""Published files: what a task publishes, and how every conversation reads it.

A task granted ``PublishFiles`` publishes into a folder of its own. The tasks
that use its files read them through a read-only mount. These tests hold six
claims about it.

**Root replaces a version whole.** A pass writes into a publishing folder, in
its conversation's folder, that starts as a copy of the current version. When
the pass succeeds, what changed is copied into the next version and the
``current`` link switches to it. Nothing is ever half-published, and root
never follows a link the task left.

**The supervisor decides the mounts, the launcher obeys.** A reader gets each
folder it is granted at ``/published/<task>``, read-only. A publisher gets its
staging folder at ``/publish``, read-write. Every other task gets neither.

**PublishFiles is the one way in.** The file tools read the staging folder and
never write it. ``PublishFiles`` copies a file into it.

**A runner runs one part of the graph.** A conversation runs the tasks outside
every chain. A scheduled run runs one chain and starts it with the schedule's
text. An event starts each listener with a turn of its own.

**The node is told what it has.** The system prompt names the folders, and
every turn says when each was last published.

**The folder is keyed on the task's name**, so it moves when the task is
renamed, and the tasks that read it follow.
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.graph.layout import PUBLISHED_CURRENT, published_at  # noqa: E402
from semagentic.graph.spec import Edge, GraphSpec  # noqa: E402
from semagentic.graph.workflow_config import load_workflow  # noqa: E402
from semagentic.root import published  # noqa: E402
from semagentic.runtime import nodes  # noqa: E402
from semagentic.runtime.errors import SandboxError, ToolError  # noqa: E402
from semagentic.runtime.server import build_system_prompt  # noqa: E402
from semagentic.runtime.socket_gateway_link import GatewayEndpoint  # noqa: E402
from semagentic.runtime.tools.publish import PublishFilesTool  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.supervisor.launcher import ContainerLauncher  # noqa: E402
from semagentic.supervisor.runner import GraphRunner  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    authored_graph_file,
    published_dir,
    publishing_dir,
    remove_node,
    rename_node,
    save_graph,
)
from test_graph_runner import FakeGateway, Recorder, ScriptedBackend, _spec  # noqa: E402

FIRST = datetime(2026, 10, 28, 12, 5, 1, tzinfo=timezone.utc)
SECOND = datetime(2026, 10, 28, 18, 5, 1, tzinfo=timezone.utc)
THIRD = datetime(2026, 10, 29, 0, 5, 1, tzinfo=timezone.utc)


def _publish(task: str, files: dict, now: datetime, root: Path) -> frozenset:
    """One pass of ``task`` in the conversation folder ``root`` that wrote ``files`` and succeeded at ``now``."""
    published.stage([task], root)
    for name, text in files.items():
        (publishing_dir(task, root) / name).write_text(text, encoding="utf-8")
    return published.publish([task], root, now)


def _current(task: str) -> Path:
    return published_dir(task) / PUBLISHED_CURRENT


@pytest.fixture
def conv(tmp_path) -> Path:
    """A conversation's folder, which a task's publishing folder sits in."""
    folder = tmp_path / "conv"
    folder.mkdir()
    return folder


# -- root replaces a version whole ----------------------------------------

def test_a_task_that_has_never_published_is_staged_an_empty_folder(conv):
    published.stage(["research"], conv)

    assert publishing_dir("research", conv).is_dir()
    assert list(publishing_dir("research", conv).iterdir()) == []
    assert published_at(published_dir("research")) is None


def test_publishing_makes_what_was_written_current_and_says_when(conv):
    assert _publish("research", {"notes.md": "rates rose"}, FIRST, conv) == {"research"}

    assert (_current("research") / "notes.md").read_text(encoding="utf-8") == "rates rose"
    assert published_at(published_dir("research")) == FIRST
    # Copied rather than moved: a running sandbox still has the folder mounted.
    assert (publishing_dir("research", conv) / "notes.md").read_text(encoding="utf-8") == "rates rose"


def test_a_pass_that_changed_nothing_publishes_nothing(conv):
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)

    assert published.publish(["research"], conv, SECOND) == frozenset()
    assert published_at(published_dir("research")) == FIRST


def test_a_task_that_wrote_nothing_and_never_published_publishes_nothing(conv):
    published.stage(["research"], conv)

    assert published.publish(["research"], conv, FIRST) == frozenset()
    assert not _current("research").exists()


def test_a_pass_is_staged_a_copy_of_the_last_version_and_leaves_that_version_alone(conv):
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)

    published.stage(["research"], conv)
    (publishing_dir("research", conv) / "notes.md").write_text("rates fell", encoding="utf-8")

    assert (_current("research") / "notes.md").read_text(encoding="utf-8") == "rates rose"


def test_the_current_and_the_one_before_it_are_kept_and_older_versions_go(conv):
    _publish("research", {"notes.md": "one"}, FIRST, conv)
    _publish("research", {"notes.md": "two"}, SECOND, conv)
    _publish("research", {"notes.md": "three"}, THIRD, conv)

    versions = sorted(entry.name for entry in published_dir("research").iterdir() if entry.name != PUBLISHED_CURRENT)
    assert len(versions) == 2
    assert os.readlink(_current("research")) == versions[-1]
    assert published_at(published_dir("research")) == THIRD


def test_two_versions_in_one_second_are_kept_apart(conv):
    _publish("research", {"notes.md": "one"}, FIRST, conv)
    _publish("research", {"notes.md": "two"}, FIRST, conv)

    assert (_current("research") / "notes.md").read_text(encoding="utf-8") == "two"
    assert len([entry for entry in published_dir("research").iterdir() if entry.name != PUBLISHED_CURRENT]) == 2


def test_a_link_the_task_left_is_published_as_a_link_and_not_followed(tmp_path, conv):
    outside = tmp_path / "outside.txt"
    outside.write_text("not the task's", encoding="utf-8")
    published.stage(["research"], conv)
    (publishing_dir("research", conv) / "escape").symlink_to(outside)
    published.publish(["research"], conv, FIRST)

    published.stage(["research"], conv)

    assert (publishing_dir("research", conv) / "escape").is_symlink()
    assert (_current("research") / "escape").is_symlink()


def test_a_current_link_that_leads_out_of_the_folder_is_no_version(tmp_path, conv):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("secret", encoding="utf-8")
    published_dir("research").mkdir(parents=True)
    _current("research").symlink_to(elsewhere)

    published.stage(["research"], conv)

    assert list(publishing_dir("research", conv).iterdir()) == []


def test_refreshing_puts_the_current_version_back_in_the_same_folder(conv):
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)
    folder = publishing_dir("research", conv)
    before = folder.stat().st_ino
    (folder / "notes.md").write_text("half done", encoding="utf-8")
    (folder / "draft.md").write_text("scratch", encoding="utf-8")

    published.refresh(["research"], conv)

    assert folder.stat().st_ino == before
    assert sorted(entry.name for entry in folder.iterdir()) == ["notes.md"]
    assert (folder / "notes.md").read_text(encoding="utf-8") == "rates rose"


def test_a_conversation_behind_another_s_publish_is_refreshed_to_it(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    published.stage(["research"], second)
    _publish("research", {"notes.md": "from the first"}, FIRST, first)

    published.refresh(["research"], second)

    assert (publishing_dir("research", second) / "notes.md").read_text(encoding="utf-8") == "from the first"


def test_the_later_of_two_conversations_publishing_replaces_the_earlier(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    published.stage(["research"], first)
    published.stage(["research"], second)
    (publishing_dir("research", first) / "notes.md").write_text("first", encoding="utf-8")
    (publishing_dir("research", second) / "notes.md").write_text("second", encoding="utf-8")

    published.publish(["research"], first, FIRST)
    published.publish(["research"], second, SECOND)

    assert (_current("research") / "notes.md").read_text(encoding="utf-8") == "second"


def test_a_scheduled_run_that_is_over_drops_its_folder(conv):
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)

    published.discard(["research"], conv)

    assert not publishing_dir("research", conv).exists()
    assert (_current("research") / "notes.md").read_text(encoding="utf-8") == "rates rose"


# -- what the container is given -------------------------------------------

@pytest.fixture
def session(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    endpoint = GatewayEndpoint("127.0.0.1", 8081, uuid.uuid4().hex, "token")
    return workspace, endpoint


def _mounts(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]


def test_each_published_folder_a_task_reads_is_mounted_read_only_under_its_task(session, tmp_path):
    workspace, endpoint = session
    research, summary = tmp_path / "research", tmp_path / "summary"
    cfg = AgentConfig(working_dir=str(workspace), published_dirs={"summary": str(summary), "research": str(research)})

    argv = ContainerLauncher()._argv(cfg, endpoint)
    inner, _ = ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert _mounts(argv) == [
        f"{workspace}:/workspace",
        f"{research}:/published/research:ro",
        f"{summary}:/published/summary:ro",
    ]
    assert inner.published_dirs == {"research": "/published/research", "summary": "/published/summary"}


def test_a_task_that_publishes_gets_its_folder_read_write_at_publish(session, tmp_path):
    workspace, endpoint = session
    staging = tmp_path / "staging"
    cfg = AgentConfig(working_dir=str(workspace), publish_dir=str(staging))

    argv = ContainerLauncher()._argv(cfg, endpoint)
    inner, _ = ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert _mounts(argv) == [f"{workspace}:/workspace", f"{staging}:/publish"]
    assert inner.publish_dir == "/publish"


def test_a_task_that_neither_reads_nor_publishes_gets_neither_mount(session):
    workspace, endpoint = session

    argv = ContainerLauncher()._argv(AgentConfig(working_dir=str(workspace)), endpoint)

    assert _mounts(argv) == [f"{workspace}:/workspace"]


# -- what the file tools may do with them ----------------------------------

@pytest.fixture
def rooted(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    reading = tmp_path / "published" / "research"
    (reading / "v1").mkdir(parents=True)
    (reading / "v1" / "notes.md").write_text("rates rose", encoding="utf-8")
    (reading / PUBLISHED_CURRENT).symlink_to("v1")
    publishing = tmp_path / "publish"
    publishing.mkdir()
    monkeypatch.setattr(WorkspacePath, "root", root.resolve())
    WorkspacePath.set_published({"research": str(reading)})
    WorkspacePath.set_publish(str(publishing))
    yield reading.resolve(), publishing.resolve()
    WorkspacePath.set_published(None)
    WorkspacePath.set_publish(None)


def test_a_published_file_can_be_read_through_the_current_link(rooted):
    reading, _ = rooted

    assert WorkspacePath.check(str(reading / PUBLISHED_CURRENT / "notes.md")) == reading / "v1" / "notes.md"


def test_a_published_file_cannot_be_written(rooted):
    reading, _ = rooted

    with pytest.raises(SandboxError, match="read-only"):
        WorkspacePath.check(str(reading / PUBLISHED_CURRENT / "notes.md"), for_write=True)


def test_the_folder_a_task_publishes_in_can_be_read_but_not_written_by_file_tools(rooted):
    _, publishing = rooted
    (publishing / "brief.md").write_text("old", encoding="utf-8")

    assert WorkspacePath.check(str(publishing / "brief.md")) == publishing / "brief.md"
    with pytest.raises(SandboxError):
        WorkspacePath.check(str(publishing / "brief.md"), for_write=True)


def test_publishfiles_copies_a_workspace_file_into_the_publishing_folder_under_its_name(rooted):
    _, publishing = rooted
    (publishing / "brief.md").write_text("old", encoding="utf-8")
    (WorkspacePath.root / "drafts").mkdir()
    (WorkspacePath.root / "drafts" / "brief.md").write_text("new", encoding="utf-8")

    PublishFilesTool().call({"path": "drafts/brief.md"})

    assert (publishing / "brief.md").read_text(encoding="utf-8") == "new"
    assert (WorkspacePath.root / "drafts" / "brief.md").read_text(encoding="utf-8") == "new"


def test_publishfiles_publishes_a_file_already_in_the_publishing_folder_as_it_is(rooted):
    _, publishing = rooted
    (publishing / "brief.md").write_text("old", encoding="utf-8")

    PublishFilesTool().call({"path": str(publishing / "brief.md")})

    assert (publishing / "brief.md").read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("path", ["missing.md", "."])
def test_publishfiles_refuses_what_is_not_a_file(rooted, path):
    with pytest.raises(ToolError):
        PublishFilesTool().call({"path": path})


def test_publishfiles_refuses_a_file_outside_what_the_node_was_given(rooted, tmp_path):
    (tmp_path / "secret.md").write_text("no", encoding="utf-8")

    with pytest.raises(SandboxError):
        PublishFilesTool().call({"path": str(tmp_path / "secret.md")})


def test_publishfiles_refuses_when_the_node_has_no_folder_to_publish_in(rooted):
    (WorkspacePath.root / "brief.md").write_text("new", encoding="utf-8")
    WorkspacePath.set_publish(None)

    with pytest.raises(ToolError):
        PublishFilesTool().call({"path": "brief.md"})


# -- what the node is told -------------------------------------------------

def test_the_briefing_names_the_folders_it_reads_and_the_one_it_publishes_in():
    prompt = build_system_prompt("do the work", [], published_dirs={"research": "/published/research"},
                                 publish_dir="/publish")

    assert f"/published/research/{PUBLISHED_CURRENT}/" in prompt
    assert "/publish " in prompt


def test_the_briefing_is_silent_about_published_files_when_there_are_none():
    prompt = build_system_prompt("do the work", [])

    assert "/published" not in prompt
    assert "/publish" not in prompt


def test_each_turn_says_when_each_folder_it_reads_was_last_published(tmp_path, monkeypatch):
    research, summary = tmp_path / "research", tmp_path / "summary"
    research.mkdir()
    summary.mkdir()
    (research / PUBLISHED_CURRENT).symlink_to("20261028T120501Z")
    monkeypatch.setattr(WorkspacePath, "published", {"research": research, "summary": summary})

    note = nodes._published_note()

    assert "2026-10-28T12:05+00:00" in note
    assert f"{summary}/{PUBLISHED_CURRENT}/" in note


def test_a_turn_says_nothing_of_published_files_when_it_reads_none(monkeypatch):
    monkeypatch.setattr(WorkspacePath, "published", {})

    assert nodes._published_note() == ""


# -- a runner runs one part of the graph -----------------------------------

class _Recording(ScriptedBackend):
    """A scripted sandbox that also keeps the config it was started with and the turns it was given."""

    configs: dict = {}
    prompts: dict = {}

    def start_session(self, cfg, approver, endpoint, rid, network=None):
        super().start_session(cfg, approver, endpoint, rid, network)
        _Recording.configs[self.node] = cfg

    def run_turn(self, rid, prompt):
        _Recording.prompts.setdefault(self.node, []).append(prompt)
        yield from super().run_turn(rid, prompt)


def _chat_beside_chain() -> GraphSpec:
    return GraphSpec(
        nodes={
            "operator": _spec("operator", can_interact=True, uses_files_from=["summary"]),
            "research": _spec("research", schedules=[{"name": "daily", "repeat": "day", "at": "07:00", "timezone": "UTC"}]),
            "summary": _spec("summary", config={"allowed_tools": ["PublishFiles"]}),
        },
        edges=(Edge("notes", "research", "summary"),),
    ).derive_ports()


def _runner(graph: GraphSpec, tasks, script) -> GraphRunner:
    _Recording.configs, _Recording.prompts = {}, {}
    recorder = Recorder()
    return GraphRunner(
        graph=graph,
        backend_factory=lambda: _Recording(script, recorder, None, {}),
        gateway=FakeGateway(),
        config_for=lambda spec: AgentConfig(),
        send=lambda node, event: None,
        tasks=tasks,
    )


def test_a_conversation_s_pass_runs_none_of_the_chain_and_mounts_what_its_tasks_read():
    graph = _chat_beside_chain()
    runner = _runner(graph, graph.conversation_tasks(), {"operator": [("output", "hello")]})

    result = runner.run(1, {"operator:input": ["hi"]})
    runner.close(1)

    assert [node["node"] for node in result["nodes"]] == ["operator"]
    cfg = _Recording.configs["operator"]
    assert cfg.published_dirs == {"summary": str(published_dir("summary"))}
    assert published_dir("summary").is_dir()
    assert cfg.publish_dir == ""


def _here() -> Path:
    """The folder a runner in this test process takes its publishing folders from."""
    return publishing_dir("any").parent.parent


def test_a_scheduled_pass_runs_its_chain_from_the_schedule_s_text_and_only_its_publishers_publish():
    graph = _chat_beside_chain()
    published.stage(graph.publishing_tasks(), _here())
    runner = _runner(graph, graph.chain("research"), {"research": [("notes", "rates rose")]})

    result = runner.run(1, {}, {"research": "Started by the schedule."})
    runner.close(1)

    assert sorted(node["node"] for node in result["nodes"]) == ["research", "summary"]
    assert _Recording.prompts["research"] == ["Started by the schedule."]
    assert {name: cfg.publish_dir for name, cfg in _Recording.configs.items()} == {
        "research": "",
        "summary": str(publishing_dir("summary")),
    }


def test_a_task_that_publishes_does_not_start_without_a_folder_staged_for_it():
    graph = _chat_beside_chain()
    runner = _runner(graph, graph.chain("research"), {"research": [("notes", "rates rose")]})

    result = runner.run(1, {}, {"research": "Started by the schedule."})
    runner.close(1)

    assert sorted((node["node"], node["status"]) for node in result["nodes"]) == [
        ("research", "ok"), ("summary", "failed")]


def _publisher_and_listener() -> GraphSpec:
    """A scheduled task that notifies, and a conversation where the listener is downstream of the entry task."""
    return GraphSpec(
        nodes={
            "scout": _spec("scout", config={"allowed_tools": ["PublishFiles"]},
                           schedules=[{"name": "daily", "repeat": "day", "at": "07:00", "timezone": "UTC"}]),
            "operator": _spec("operator", can_interact=True),
            "writer": _spec("writer", uses_files_from=["scout"], listens_to=["scout:finish_turn"]),
        },
        edges=(Edge("draft", "operator", "writer"), Edge("reply", "writer", "operator")),
    ).derive_ports()


def test_a_woken_listener_takes_a_turn_of_its_own_with_nothing_on_its_ports():
    graph = _publisher_and_listener()
    runner = _runner(graph, graph.conversation_tasks(), {"writer": [("reply", "new figures are out")],
                                                         "operator": [("output", "new figures are out")]})

    result = runner.run(1, {}, {"writer": "scout finished."})
    runner.close(1)

    assert _Recording.prompts["writer"] == ["scout finished."]
    assert sorted(node["node"] for node in result["nodes"]) == ["operator", "writer"]
    assert result["outputs"]


def test_a_conversation_task_that_publishes_is_given_its_folder():
    graph = GraphSpec(nodes={"operator": _spec("operator", can_interact=True,
                                               config={"allowed_tools": ["Emit", "PublishFiles"]})}).derive_ports()
    published.stage(graph.publishing_tasks(), _here())
    runner = _runner(graph, graph.conversation_tasks(), {"operator": [("output", "noted")]})

    runner.run(1, {"operator:input": ["remember this"]})
    runner.close(1)

    assert _Recording.configs["operator"].publish_dir == str(publishing_dir("operator"))


# -- the folder is the task's name -----------------------------------------

def _authored_chain() -> dict:
    return {
        "nodes": [
            {"name": "operator", "spec": {"can_interact": True, "uses_files_from": ["research"],
                                          "listens_to": ["research:finish_turn"]}, "prompt": "o"},
            {"name": "research", "spec": {"config": {"allowed_tools": ["PublishFiles"]},
                                          "schedules": [{"name": "daily", "repeat": "day", "at": "07:00", "timezone": "UTC"}]},
             "prompt": "r"},
        ],
        "edges": [],
    }


def test_renaming_a_task_moves_what_it_published_and_its_readers_follow(conv):
    save_graph(_authored_chain())
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)

    rename_node({"from": "research", "to": "scout"})

    assert not published_dir("research").exists()
    assert (_current("scout") / "notes.md").read_text(encoding="utf-8") == "rates rose"
    operator = load_workflow(authored_graph_file()).nodes["operator"]
    assert operator.uses_files_from == ("scout",)
    assert [str(ref) for ref in operator.listens_to] == ["scout:finish_turn"]


def test_removing_a_task_leaves_what_it_published_and_its_readers_stop_listening(conv):
    save_graph(_authored_chain())
    _publish("research", {"notes.md": "rates rose"}, FIRST, conv)

    result = remove_node({"name": "research"})

    assert result["published"] == str(published_dir("research"))
    assert (_current("research") / "notes.md").is_file()
    operator = load_workflow(authored_graph_file()).nodes["operator"]
    assert (operator.uses_files_from, operator.listens_to) == ((), ())
