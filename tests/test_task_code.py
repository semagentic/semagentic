"""An authored code folder is portable and becomes local tools in a task session."""

from dataclasses import replace

import pytest

from semagentic.config import AgentConfig
from semagentic.graph.layout import node_file, prepare_workspace
from semagentic.graph.spec import GraphSpec, NodeSpec
from semagentic.graph.workflow_config import load_workflow, write_workflow
from semagentic.home import project_root, semagentic_home
from semagentic.logger import _redact
from semagentic.runtime import code_tool
from semagentic.runtime.errors import GraphError, ToolError
from semagentic.runtime.server import RuntimeServer
from semagentic.runtime.types import ToolUse
from semagentic.supervisor.workspace import (
    authored_graph_file,
    code_mount,
    prepare_workflow_code,
    read_graph,
    remove_node,
    rename_node,
    reset_project,
    snapshot_graph,
)

ENTRYPOINT = """\
from pathlib import Path
from helper import offset

Path("imported.txt").write_text("loaded")

def add(a, b):
    print("This is not a protocol frame.")
    return {"sum": a + b + offset}
"""

ADD_REGISTRATION = {
    "function": "add",
    "description": "Add two numbers.",
    "inputs": [{"name": "a", "type": "number"}, {"name": "b", "type": "number"}],
    "outputSchema": {
        "type": "object", "properties": {"sum": {"type": "number"}}, "required": ["sum"],
    },
}


def _task(**changes):
    bundle = {
        "folder": "math",
        "files": {"tools.py": ENTRYPOINT, "helper.py": "offset = 1\n", "docs/guide.md": "Usage"},
        "entrypoint": "tools.py",
        "description": "Math operations for this workflow.",
        "tools": [ADD_REGISTRATION],
        **changes,
    }
    spec = NodeSpec.from_dict("analyst", {"config": {"allowed_tools": ["ReadFiles"]}, "code": bundle})
    spec.prompt = "Use the task's math tools."
    return spec


class _Gateway:
    def describe(self, rid):
        return [{"name": "WebSearch", "description": "Search", "input_schema": {"type": "object"}}]


def test_code_round_trips_with_the_workflow_and_the_automatic_grant(tmp_path):
    spec = _task()
    path = tmp_path / "workflow.yaml"
    write_workflow(GraphSpec(nodes={spec.name: spec}), path)
    loaded = load_workflow(path).nodes[spec.name]

    assert loaded.code == spec.code
    assert loaded.config["allowed_tools"] == ["ReadFiles", "CodeTool"]
    assert _redact(loaded.to_dict())["code"]["files"] == "<redacted>"
    assert not (tmp_path / "imported.txt").exists()


def test_conversations_use_one_shared_code_folder_without_copying_its_files(tmp_path, monkeypatch):
    from semagentic.supervisor import workspace

    spec = _task()
    graph = GraphSpec(nodes={spec.name: spec})
    write_workflow(graph, authored_graph_file())
    prepare_workflow_code(graph)
    first = tmp_path / "first" / "workflow.yaml"
    second = tmp_path / "second" / "workflow.yaml"
    snapshot_graph(first)
    snapshot_graph(second)

    monkeypatch.setattr(workspace, "_execution_root", first.parent)
    first_spec = read_graph(str(first)).nodes[spec.name]
    shared = code_mount(first_spec)
    assert shared == project_root() / "code" / spec.name
    assert not (semagentic_home() / "code").exists()
    assert first_spec.code is None
    assert first_spec.shared_code
    assert "from helper import offset" not in first.read_text(encoding="utf-8")
    assert (shared / "helper.py").read_text(encoding="utf-8") == "offset = 1\n"
    prepared = prepare_workspace(tmp_path / "task", spec)
    assert "from helper import offset" not in node_file(prepared).read_text(encoding="utf-8")

    monkeypatch.setattr(workspace, "_execution_root", second.parent)
    assert code_mount(read_graph(str(second)).nodes[spec.name]) == shared
    assert code_mount(spec) == shared

    changed = _task(files={"tools.py": ENTRYPOINT, "helper.py": "offset = 2\n"})
    graph = GraphSpec(nodes={changed.name: changed})
    write_workflow(graph, authored_graph_file())
    assert (code_mount(first_spec) / "helper.py").read_text(encoding="utf-8") == "offset = 1\n"
    prepare_workflow_code(graph)
    snapshot_graph(second)
    assert code_mount(read_graph(str(second)).nodes[spec.name]) == shared
    assert code_mount(first_spec) == shared
    assert (shared / "helper.py").read_text(encoding="utf-8") == "offset = 2\n"
    assert not (shared / "docs" / "guide.md").exists()
    assert list(shared.parent.iterdir()) == [shared]

    prepare_workflow_code(GraphSpec())
    assert not shared.exists()


def test_a_prepared_code_folder_follows_task_rename_and_deletion():
    spec = _task()
    write_workflow(GraphSpec(nodes={spec.name: spec}), authored_graph_file())
    folder = code_mount(spec)

    rename_node({"from": spec.name, "to": "reviewer"})

    renamed = folder.with_name("reviewer")
    assert not folder.exists()
    assert (renamed / "tools.py").is_file()
    assert code_mount(read_graph().nodes["reviewer"]) == renamed

    remove_node({"name": "reviewer"})
    assert not renamed.exists()


def test_preparation_and_reset_keep_user_owned_code_folders():
    spec = _task()
    user_code = project_root() / "code" / spec.name
    user_code.mkdir(parents=True)
    keep = user_code / "keep.py"
    keep.write_text("value = 1\n", encoding="utf-8")

    with pytest.raises(GraphError) as error:
        code_mount(spec)
    assert error.value.code == "supervisor.workspace.code_folder_conflict"

    managed = replace(spec, name="reviewer")
    prepare_workflow_code(GraphSpec(nodes={managed.name: managed}))
    assert keep.is_file()
    assert (user_code.with_name(managed.name) / "tools.py").is_file()

    assert "code/reviewer" in reset_project()["removed"]
    assert keep.read_text(encoding="utf-8") == "value = 1\n"


@pytest.mark.parametrize("changes", [
    {"folder": ".hidden"},
    {"files": {"../tools.py": ENTRYPOINT}},
    {"files": {"lib/.hidden/tools.py": ENTRYPOINT}},
    {"files": {"tools.py": ENTRYPOINT, "not-code.txt": "bad"}},
    {"entrypoint": "docs/guide.md"},
])
def test_unsafe_or_unsupported_upload_paths_are_refused(changes):
    with pytest.raises(GraphError):
        _task(**changes)


def test_a_syntax_error_reports_file_line_and_column_and_keeps_the_saved_workflow(tmp_path):
    spec = _task()
    path = tmp_path / "workflow.yaml"
    write_workflow(GraphSpec(nodes={spec.name: spec}), path)
    invalid = _task(files={"tools.py": "pass\nx =\n"})

    with pytest.raises(GraphError, match=r"tools\.py:2:\d+:") as error:
        write_workflow(GraphSpec(nodes={invalid.name: invalid}), path)

    assert error.value.code == "graph.task_code.python_syntax"
    assert load_workflow(path).nodes[spec.name].code == spec.code


@pytest.mark.parametrize("call_style", ["keywords", "dictionary"])
def test_task_code_is_registered_without_execution_and_runs_only_after_approval(tmp_path, call_style):
    code = (ENTRYPOINT if call_style == "keywords" else ENTRYPOINT.replace("add(a, b)", "add(args)")
            .replace("a + b", 'args["a"] + args["b"]'))
    spec = _task(files={"tools.py": code, "helper.py": "offset = 1\n"},
                 tools=[{**ADD_REGISTRATION, "callStyle": call_style}])
    workspace = prepare_workspace(tmp_path / "task", spec)
    cfg = AgentConfig(working_dir=str(workspace), code_dir=str(code_mount(spec)), permissions="ask", allowed_tools=["ReadFiles"])
    runtime = RuntimeServer()
    approvals = []

    def approve(rid, name, arguments):
        approvals.append(name)
        return len(approvals) > 1

    runtime.start_session(cfg, approve, _Gateway(), rid=1)
    try:
        assert runtime.status().tool_names == ["ReadFiles", "CodeTool__add"]
        definition = runtime.registry.get("CodeTool__add").to_def()
        assert "Math operations for this workflow." in definition.description
        assert definition.input_schema["required"] == ["a", "b"]
        assert definition.input_schema["properties"] == {"a": {"type": "number"}, "b": {"type": "number"}}
        marker = workspace / "imported.txt"
        assert not marker.exists()

        call = ToolUse(id="add", name="CodeTool__add", input={"a": 2, "b": 3})
        denied, failed = runtime.node.agent._dispatch(1, call)
        assert failed and "User denied" in denied.to_text()
        assert not marker.exists()

        result, failed = runtime.node.agent._dispatch(1, call)
        assert not failed and result.to_text() == '{"sum": 6}'
        assert marker.is_file()
        assert approvals == ["CodeTool__add", "CodeTool__add"]
        runtime.update_config(replace(cfg, permissions="auto"))
        result, failed = runtime.node.agent._dispatch(1, call)
        assert not failed and result.to_text() == '{"sum": 6}'
        assert approvals == ["CodeTool__add", "CodeTool__add"]

        # Workspace updates do not publish code. The next start reads the shared folder.
        changed = _task(files={**spec.code.files, "helper.py": "offset = 100\n"}, tools=spec.code.tools)
        prepare_workspace(workspace, changed)
        result, failed = runtime.node.agent._dispatch(1, call)
        assert not failed and result.to_text() == '{"sum": 6}'

        runtime.start_session(replace(cfg, code_dir=str(code_mount(changed))), approve, _Gateway(), rid=2)
        result, failed = runtime.node.agent._dispatch(2, call)
        assert not failed and result.to_text() == '{"sum": 105}'
    finally:
        runtime.stop_session()


def test_a_code_tool_timeout_closes_the_subprocess_and_keeps_the_shared_bundle(tmp_path, monkeypatch):
    spec = _task(files={"tools.py": ENTRYPOINT.replace("from helper import offset", "import time\noffset = 0")
                        .replace("return {", "time.sleep(5)\n    return {")})
    local = code_tool.LocalCodeServer()
    bundle = code_mount(spec)
    tool, = local.start(bundle, str(tmp_path))
    monkeypatch.setattr(code_tool, "CALL_TIMEOUT", 0.1)
    try:
        with pytest.raises(ToolError, match="timed out"):
            tool.call({"a": 2, "b": 3})
        assert local._process is None
        assert (bundle / "tools.py").is_file()
    finally:
        local.close()
