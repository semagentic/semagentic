"""The command-line workflow import path."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.graph.workflow_config import load_workflow, write_workflow  # noqa: E402
from semagentic.supervisor import server  # noqa: E402
from semagentic.supervisor.workspace import graph_file  # noqa: E402


def test_load_workflow_argument_replaces_the_installs_authored_graph(monkeypatch, tmp_path):
    source = tmp_path / "backup.yaml"
    write_workflow(
        GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="You help.", can_interact=True)}),
        source,
    )
    monkeypatch.setattr(server, "serve_clients", lambda _address: 0)

    assert server.main(["-l", str(source)]) == 0

    installed = load_workflow(graph_file())
    assert installed.nodes["operator"].prompt == "You help."
    assert installed.nodes["operator"].can_interact is True