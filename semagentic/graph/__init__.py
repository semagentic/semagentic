"""The graph: what a node is, what travels between two of them, and where it sits.

A node has a scope and an objective, consumes inputs on named ports and produces
outputs on named ports. An edge carries what one node produced on an output port
to another node's input port. Most nodes are agents; a node is not required to be
one (:class:`~semagentic.graph.spec.NodeKind`).

This package is the vocabulary the two halves of the system share, so it is the
one place both may import. That constrains it: the runtime ships inside the
sandbox image, so nothing here may import the supervisor, the gateway, the secret
store or the client — see ``tests/test_process_boundaries.py``. It holds data
shapes, the rules for validating them, and the file layout they live in, and
nothing that starts a process or reads a credential.

It also does not know where the project keeps its files. Every loader here is
handed a path. ``semagentic.supervisor.workspace`` is what turns the project
folder into those paths, because deciding what an agent can reach is
the supervisor's job and never the sandbox's.
"""

from __future__ import annotations

from .envelope import Envelope, read_envelopes, write_envelope
from .layout import (
    delete_history,
    empty_inbox,
    prepare_workspace,
    read_history,
    read_node_spec,
    read_prompt,
    write_history,
)
from .mailbox import Mailbox
from .spec import (
    Edge,
    GraphSpec,
    NodeKind,
    NodeSpec,
    Port,
    delete_node,
    load_graph,
    load_node,
    valid_node_name,
    write_graph,
    write_node,
)
from .workflow_settings import WorkflowSettings

__all__ = [
    "Edge",
    "Envelope",
    "GraphSpec",
    "Mailbox",
    "NodeKind",
    "NodeSpec",
    "Port",
    "WorkflowSettings",
    "delete_node",
    "load_graph",
    "load_node",
    "delete_history",
    "empty_inbox",
    "read_history",
    "write_history",
    "prepare_workspace",
    "read_envelopes",
    "read_node_spec",
    "read_prompt",
    "valid_node_name",
    "write_envelope",
    "write_graph",
    "write_node",
]
