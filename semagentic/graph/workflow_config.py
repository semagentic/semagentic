"""The versioned, portable authored workflow document."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ..runtime.errors import GraphError
from .spec import Edge, GraphSpec, NodeSpec, normalize_tool_config
from .workflow_settings import WorkflowSettings

FORMAT = "semagentic.workflow"
VERSION = 0.1


def load_workflow(path: Path) -> GraphSpec:
    """Read one complete workflow document from ``path``."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"could not read the workflow at {path}: {e}", code="graph.workflow_config.could_not_read_workflow")
    except yaml.YAMLError as e:
        raise GraphError(f"{path} is not valid YAML ({e})", code="graph.workflow_config.not_valid_yaml")
    return graph_from_document(raw, str(path))


def write_workflow(graph: GraphSpec, path: Path) -> Path:
    """Write a complete workflow document atomically and return its path."""
    document = document_from_graph(graph)
    destination = Path(path)
    temporary = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            yaml.safe_dump(document, stream, sort_keys=False, allow_unicode=False, width=100)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except (OSError, yaml.YAMLError) as e:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        raise GraphError(f"could not write the workflow at {destination}: {e}", code="graph.workflow_config.could_not_write_workflow")
    return destination


def graph_from_document(raw: Any, where: str) -> GraphSpec:
    """The graph a parsed workflow document describes. ``where`` names it in an error."""
    if not isinstance(raw, dict):
        raise GraphError(f"{where} must hold a YAML object", code="graph.workflow_config.must_hold_yaml_object")
    if raw.get("format") != FORMAT:
        raise GraphError(f"{where}: 'format' must be '{FORMAT}'", code="graph.workflow_config.format_must")
    version = raw.get("version")
    if version != VERSION:
        raise GraphError(f"{where}: unsupported workflow version {version!r}; expected {VERSION}", code="graph.workflow_config.unsupported_workflow_version_expected")

    defaults = raw.get("defaults", {})
    if not isinstance(defaults, dict):
        raise GraphError(f"{where}: 'defaults' must be an object", code="graph.workflow_config.defaults_must_object")
    settings = raw.get("settings", {})
    if not isinstance(settings, dict):
        raise GraphError(f"{where}: 'settings' must be an object", code="graph.workflow_config.settings_must_object")
    nodes = raw.get("nodes", [])
    if not isinstance(nodes, list):
        raise GraphError(f"{where}: 'nodes' must be a list", code="graph.workflow_config.nodes_must_list")

    parsed = {}
    for item in nodes:
        if not isinstance(item, dict):
            raise GraphError(f"{where}: each node must be an object", code="graph.workflow_config.node_must_object")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise GraphError(f"{where}: each node needs a name", code="graph.workflow_config.node_needs_name")
        if name in parsed:
            raise GraphError(f"{where}: duplicate node '{name}'", code="graph.workflow_config.duplicate_node")
        prompt = item.get("prompt", "")
        if not isinstance(prompt, str):
            raise GraphError(f"node '{name}': 'prompt' must be a string", code="graph.workflow_config.node_prompt_must_string")
        structure = {key: value for key, value in item.items() if key not in ("name", "prompt")}
        spec = NodeSpec.from_dict(name, structure)
        spec.prompt = prompt
        parsed[name] = spec

    edges = raw.get("edges", [])
    if not isinstance(edges, list):
        raise GraphError(f"{where}: 'edges' must be a list", code="graph.workflow_config.edges_must_list")
    return GraphSpec(
        nodes=parsed,
        edges=tuple(Edge.from_dict(edge) for edge in edges),
        settings=WorkflowSettings.from_data(settings, where),
        defaults=normalize_tool_config(defaults),
    ).derive_ports()


def document_from_graph(graph: GraphSpec) -> dict:
    """The workflow document for ``graph``, as plain data ready to be written as YAML."""
    problems = [
        problem
        for name in sorted(graph.nodes)
        for problem in graph.nodes[name].problems(check_prompt=False)
    ]
    if problems:
        raise GraphError("; ".join(problems), code="graph.workflow_config.node_problems")

    nodes = []
    for name in sorted(graph.nodes):
        spec = graph.nodes[name]
        node = spec.to_dict()
        node.pop("name", None)
        node["name"] = name
        node["prompt"] = spec.prompt
        nodes.append(node)
    return {
        "format": FORMAT,
        "version": VERSION,
        "defaults": graph.defaults,
        "settings": graph.settings.to_dict(),
        "nodes": nodes,
        "edges": [edge.to_dict() for edge in graph.edges],
    }
