"""The versioned, portable authored workflow document."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ..runtime.errors import GraphError
from .spec import Edge, GraphSpec, NodeSpec
from .workflow_settings import WorkflowSettings

FORMAT = "semagentic.workflow"
VERSION = 0.1


def load_workflow(path: Path) -> GraphSpec:
    """Read one complete workflow document from ``path``."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"could not read the workflow at {path}: {e}")
    except yaml.YAMLError as e:
        raise GraphError(f"{path} is not valid YAML ({e})")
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
        raise GraphError(f"could not write the workflow at {destination}: {e}")
    return destination


def graph_from_document(raw: Any, where: str) -> GraphSpec:
    """The graph a parsed workflow document describes. ``where`` names it in an error."""
    if not isinstance(raw, dict):
        raise GraphError(f"{where} must hold a YAML object")
    if raw.get("format") != FORMAT:
        raise GraphError(f"{where}: 'format' must be '{FORMAT}'")
    version = raw.get("version")
    if version != VERSION:
        raise GraphError(f"{where}: unsupported workflow version {version!r}; expected {VERSION}")

    defaults = raw.get("defaults", {})
    if not isinstance(defaults, dict):
        raise GraphError(f"{where}: 'defaults' must be an object")
    settings = raw.get("settings", {})
    if not isinstance(settings, dict):
        raise GraphError(f"{where}: 'settings' must be an object")
    nodes = raw.get("nodes", [])
    if not isinstance(nodes, list):
        raise GraphError(f"{where}: 'nodes' must be a list")

    parsed = {}
    for item in nodes:
        if not isinstance(item, dict):
            raise GraphError(f"{where}: each node must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise GraphError(f"{where}: each node needs a name")
        if name in parsed:
            raise GraphError(f"{where}: duplicate node '{name}'")
        prompt = item.get("prompt", "")
        if not isinstance(prompt, str):
            raise GraphError(f"node '{name}': 'prompt' must be a string")
        structure = {key: value for key, value in item.items() if key not in ("name", "prompt")}
        spec = NodeSpec.from_dict(name, structure)
        spec.prompt = prompt
        parsed[name] = spec

    edges = raw.get("edges", [])
    if not isinstance(edges, list):
        raise GraphError(f"{where}: 'edges' must be a list")
    return GraphSpec(
        nodes=parsed,
        edges=tuple(Edge.from_dict(edge) for edge in edges),
        settings=WorkflowSettings.from_data(settings, where),
        defaults=dict(defaults),
    ).derive_ports()


def document_from_graph(graph: GraphSpec) -> dict:
    """The workflow document for ``graph``, as plain data ready to be written as YAML."""
    problems = [
        problem
        for name in sorted(graph.nodes)
        for problem in graph.nodes[name].problems(check_prompt=False)
    ]
    if problems:
        raise GraphError("; ".join(problems))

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