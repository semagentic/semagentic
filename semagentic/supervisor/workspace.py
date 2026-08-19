"""Where the install keeps the graph, and where each node's files live.

This module is what turns ``~/.semagentic`` into paths. It is deliberately the
only place that does: :mod:`semagentic.graph` holds the shapes and the rules but
is handed every path, because deciding what a node can reach is the supervisor's
job and never the sandbox's.

The whole tree, and what is in each folder, is written out once in
:mod:`semagentic.graph.layout` — that docstring is the canonical layout, and
this module is the half of it that resolves ``~/.semagentic`` into paths. What
follows is only what is particular to this end of it.

**A node's name is its identity**, and it names all of these at once:
``nodes/critic.json`` is a node called ``critic``, with a prompt at
``prompts/critic.md`` and a workspace of its own. Nothing is minted and nothing
is remembered between runs — the files say which nodes exist.

**The spec lives outside the workspace, and a copy goes in.** A node can write in
its workspace, so a spec it could rewrite is a scope it could widen: the authored
file stays where the node cannot reach it, and
:func:`semagentic.graph.layout.prepare_workspace` puts a copy inside for the
runtime to read. The copy is rewritten from the authored file before every run,
so editing the copy achieves nothing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ..graph.layout import prepare_workspace
from ..graph.spec import GraphSpec, NodeSpec, load_graph
from ..runtime.errors import EigenError
from .memory import semagentic_home

WORKSPACE_ROOT_ENV = "AGENT_WORKSPACE_ROOT"

GRAPH_FILE = "graph.json"
NODES_DIR = "nodes"
PROMPTS_DIR = "prompts"
DEFAULTS_FILE = "defaults.json"


def workspace_root() -> Path:
    """The folder the per-node workspaces sit under."""
    override = os.environ.get(WORKSPACE_ROOT_ENV)
    if override:
        return Path(override).expanduser()
    return semagentic_home() / "workspace"


def node_workspace(name: str) -> Path:
    """The folder node ``name`` works in. Does not create it."""
    return workspace_root() / name


def graph_file() -> Path:
    return semagentic_home() / GRAPH_FILE


def nodes_dir() -> Path:
    return semagentic_home() / NODES_DIR


def prompts_dir() -> Path:
    return semagentic_home() / PROMPTS_DIR


def defaults_path() -> Path:
    """What every node's config starts from, before its own spec says otherwise."""
    return semagentic_home() / DEFAULTS_FILE


def read_graph(graph_path: Optional[str] = None) -> GraphSpec:
    """Load the install's graph, or one named explicitly.

    A named graph brings its own ``nodes/`` and ``prompts/`` alongside it, so a
    graph can be kept with the project it is for rather than only in the
    install. Workspaces are unaffected: they are the supervisor's to hand out
    and stay under the install, whoever wrote the graph.
    """
    if graph_path:
        path = Path(graph_path).expanduser()
        if not path.is_file():
            raise EigenError(f"there is no graph at {path}")
        return load_graph(path, path.parent / NODES_DIR, path.parent / PROMPTS_DIR)
    return load_graph(graph_file(), nodes_dir(), prompts_dir())


def prepare_node_workspace(spec: NodeSpec) -> Path:
    """Create and fill in the workspace ``spec``'s node will run in.

    Done before the runtime starts rather than by the runtime itself. The
    container backend bind-mounts this path, and a path the daemon finds missing
    it creates as root, leaving the node a workspace it cannot write to. A
    runtime started as a plain process needs the folder just as much: it roots
    its file tools there.
    """
    path = node_workspace(spec.name)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise EigenError(f"could not create the workspace for node '{spec.name}' at {path}: {e}")
    return prepare_workspace(path, spec)
