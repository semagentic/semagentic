"""The versioned single-file workflow format."""

from __future__ import annotations

import json

import pytest
import yaml

from semagentic import __version__
from semagentic.graph.spec import GraphSpec, NodeSpec
from semagentic.graph.workflow_config import load_workflow, read_workflow, write_workflow
from semagentic.runtime.errors import GraphError

MAJOR = int(__version__.split(".")[0])


def test_workflow_round_trips_prompts_defaults_and_settings(tmp_path):
    graph = GraphSpec(
        nodes={
            "drafter": NodeSpec(
                name="drafter",
                prompt="You draft the brief.\nKeep the source text intact.\n",
                config={"model": "local"},
            )
        },
        defaults={"max_tokens": 123},
    )

    path = write_workflow(graph, tmp_path / "workflow.yaml")
    rebuilt = load_workflow(path)

    assert rebuilt.nodes["drafter"].prompt == graph.nodes["drafter"].prompt
    assert rebuilt.nodes["drafter"].config == {"model": "local"}
    assert rebuilt.defaults == {"max_tokens": 123}
    document = yaml.safe_load(path.read_bytes())
    assert document["format"] == "semagentic.workflow"
    assert document["version"] == __version__


@pytest.mark.parametrize("version", [
    f"{MAJOR}.0.0", f"{MAJOR}.20.7", f"{MAJOR}.1.0rc2", f"{MAJOR}.2.3-beta.1+build.7",
])
def test_workflow_loads_same_major_and_stamps_the_running_release_on_write(tmp_path, version):
    path = tmp_path / "workflow.yaml"
    path.write_text(f"format: semagentic.workflow\nversion: {version}\n", encoding="utf-8")

    graph = load_workflow(path)
    assert yaml.safe_load(path.read_bytes())["version"] == version
    write_workflow(graph, path, execution=True)
    assert yaml.safe_load(path.read_bytes())["version"] == __version__
    assert read_workflow(path, execution=True)[1] == graph


@pytest.mark.parametrize("version", [None, 0.1, 0.2, "0.1", "latest", f"{MAJOR}.2.x", f"{MAJOR + 1}.0.0"])
def test_workflow_rejects_unknown_version(tmp_path, version):
    path = tmp_path / "workflow.yaml"
    document = {"format": "semagentic.workflow"}
    if version is not None:
        document["version"] = version
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(GraphError) as raised:
        load_workflow(path)
    assert raised.value.code == "graph.workflow_config.unsupported_workflow_version_expected"


def test_workflow_rejects_unsafe_yaml(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        f"format: semagentic.workflow\nversion: {__version__}\nvalue: !!python/object/apply:os.system ['echo bad']\n",
        encoding="utf-8",
    )

    with pytest.raises(GraphError) as raised:
        load_workflow(path)
    assert raised.value.code == "graph.workflow_config.not_valid_yaml"


def test_workflow_rejects_duplicate_nodes(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        f"""
format: semagentic.workflow
version: {__version__}
nodes:
  - name: same
    prompt: one
  - name: same
    prompt: two
""",
        encoding="utf-8",
    )

    with pytest.raises(GraphError) as raised:
        load_workflow(path)
    assert raised.value.code == "graph.workflow_config.duplicate_node"


def test_workflow_writer_does_not_emit_json_sidecars(tmp_path):
    write_workflow(GraphSpec(), tmp_path / "workflow.yaml")

    assert (tmp_path / "workflow.yaml").is_file()
    assert not (tmp_path / "graph.json").exists()
    assert not (tmp_path / "nodes").exists()
    assert not (tmp_path / "prompts").exists()


def test_workflow_document_is_not_json_by_accident(tmp_path):
    write_workflow(GraphSpec(), tmp_path / "workflow.yaml")

    with pytest.raises(json.JSONDecodeError):
        json.loads((tmp_path / "workflow.yaml").read_text(encoding="utf-8"))
