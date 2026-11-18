"""The versioned single-file workflow format."""

from __future__ import annotations

import json

import pytest

from semagentic.graph.spec import GraphSpec, NodeSpec
from semagentic.graph.workflow_config import load_workflow, write_workflow
from semagentic.runtime.errors import GraphError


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
    assert "format: semagentic.workflow" in path.read_text(encoding="utf-8")
    assert "version: 0.1" in path.read_text(encoding="utf-8")


def test_workflow_rejects_unknown_version(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text("format: semagentic.workflow\nversion: 0.2\n", encoding="utf-8")

    with pytest.raises(GraphError, match="unsupported workflow version"):
        load_workflow(path)


def test_legacy_document_search_grants_load_and_save_with_the_current_name(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        """\
format: semagentic.workflow
version: 0.1
defaults:
  disallowed_tools: [SourceSearch]
nodes:
  - name: analyst
    prompt: Search the project documents.
    config:
      allowed_tools: [Emit, SourceSearch, WebSearch]
    sources:
      - name: docs
        index: {}
""",
        encoding="utf-8",
    )

    graph = load_workflow(path)
    assert graph.nodes["analyst"].config["allowed_tools"] == ["Emit", "DocumentSearch", "WebSearch"]
    assert graph.defaults["disallowed_tools"] == ["DocumentSearch"]

    write_workflow(graph, path)
    assert "SourceSearch" not in path.read_text(encoding="utf-8")


def test_workflow_rejects_unsafe_yaml(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        "format: semagentic.workflow\nversion: 0.1\nvalue: !!python/object/apply:os.system ['echo bad']\n",
        encoding="utf-8",
    )

    with pytest.raises(GraphError, match="not valid YAML"):
        load_workflow(path)


def test_workflow_rejects_duplicate_nodes(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        """
format: semagentic.workflow
version: 0.1
nodes:
  - name: same
    prompt: one
  - name: same
    prompt: two
""",
        encoding="utf-8",
    )

    with pytest.raises(GraphError, match="duplicate node"):
        load_workflow(path)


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
