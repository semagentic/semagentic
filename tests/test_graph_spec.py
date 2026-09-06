"""The graph the user authors, and what makes one runnable.

These files are written by hand while nothing is running, so the validator is
the only thing standing between a typo and a run that half-starts. Each test
here is one refusal, and each refusal has to name what is wrong rather than
raise where the user cannot see it.

The other half is the topology: the dependency order a run follows, which inputs
a run has to supply, and which outputs are its result.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.graph.spec import (  # noqa: E402
    Edge,
    GraphSpec,
    NodeKind,
    NodeSpec,
    Port,
    load_graph,
    load_node,
    valid_node_name,
    write_graph,
    write_node,
)
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402


def _node(name, **spec) -> NodeSpec:
    """A spec plus its prompt, which is a file beside it rather than a key in it."""
    prompt = spec.pop("prompt", "do the work")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return node


def _graph(nodes, edges=()) -> GraphSpec:
    return GraphSpec(nodes={n.name: n for n in nodes}, edges=tuple(edges))


def _pipeline() -> GraphSpec:
    """researcher ─draft─▶ critic ─review─▶ ·, with scorer sharing the draft."""
    return _graph(
        [
            _node("researcher", inputs=["brief"], outputs=["draft"]),
            _node("critic", inputs=["draft"], outputs=["review"]),
            _node("scorer", inputs=["draft"], outputs=["score"]),
        ],
        [
            Edge("researcher", "draft", "critic", "draft"),
            Edge("researcher", "draft", "scorer", "draft"),
        ],
    )


def test_a_graph_authors_its_egress_allowlist():
    graph = GraphSpec.from_authored({
        **_pipeline().to_authored(),
        "egress_allowlist": ["Docs.Example.com", "*.wikipedia.org"],
    })

    assert graph.settings.egress_allowlist == ("docs.example.com", "*.wikipedia.org")
    assert graph.to_authored()["egress_allowlist"] == ["docs.example.com", "*.wikipedia.org"]


def test_a_graph_without_an_egress_allowlist_narrows_nothing():
    assert GraphSpec.from_authored({"nodes": []}).settings.egress_allowlist == ()


def test_an_egress_allowlist_that_is_not_a_list_is_refused():
    """A single host typed where a list belongs would otherwise be read as
    one entry per character."""
    with pytest.raises(GraphError):
        GraphSpec.from_authored({"nodes": [], "egress_allowlist": "docs.example.com"})


# -- what a node is ---------------------------------------------------------

def test_a_port_may_be_written_as_a_name_or_an_object():
    spec = NodeSpec.from_dict(
        "researcher",
        {"inputs": ["brief"], "outputs": [{"name": "draft", "description": "the text"}]},
    )

    assert spec.input_names() == ["brief"]
    assert spec.outputs[0].description == "the text"


def test_a_name_is_held_to_what_is_safe_as_a_folder():
    # It names the spec file, the workspace folder and both ends of every edge.
    assert valid_node_name("critic-2")
    assert not valid_node_name("../escape")
    assert not valid_node_name("Critic")
    assert not valid_node_name("")

    assert _node("../escape").problems()


def test_an_agent_node_without_a_prompt_is_refused():
    """Its own objective is the whole of its system prompt, so there is no default."""
    problems = NodeSpec.from_dict("researcher", {"kind": "agent"}).problems()

    assert any("prompt" in p for p in problems)


def test_a_function_node_needs_an_entrypoint_naming_a_callable():
    assert any("entrypoint" in p for p in NodeSpec.from_dict("scorer", {"kind": "function"}).problems())
    assert any(
        "callable" in p
        for p in NodeSpec.from_dict("scorer", {"kind": "function", "entrypoint": "fn/score.py"}).problems()
    )
    assert NodeSpec.from_dict(
        "scorer", {"kind": "function", "entrypoint": "fn/score.py:score"}
    ).problems() == []


def test_a_tool_call_is_not_a_kind_of_node():
    """Calling a tool is what an agent does inside its turn, not a node."""
    with pytest.raises(GraphError) as excinfo:
        NodeSpec.from_dict("fetch", {"kind": "tool"})

    assert "tool" in str(excinfo.value)
    assert "agent" in str(excinfo.value)      # and what the kinds actually are


def test_an_unknown_kind_is_refused_by_name():
    with pytest.raises(GraphError) as excinfo:
        NodeSpec.from_dict("odd", {"kind": "oracle"})

    assert "oracle" in str(excinfo.value)
    assert "agent" in str(excinfo.value)   # and what it could have been


def test_two_ports_of_a_node_may_not_share_a_name():
    problems = _node("researcher", outputs=["draft", "draft"]).problems()

    assert any("duplicate" in p for p in problems)


# -- what an edge is --------------------------------------------------------

def test_an_edge_that_is_not_node_colon_port_is_refused():
    with pytest.raises(GraphError):
        Edge.from_dict({"from": "researcher", "to": "critic:draft"})


def test_an_edge_to_a_port_no_node_has_is_refused_by_name():
    graph = _graph(
        [_node("researcher", outputs=["draft"]), _node("critic", inputs=["draft"])],
        [Edge("researcher", "draft", "critic", "brief")],
    )

    problems = graph.problems()

    assert len(problems) == 1
    assert "critic" in problems[0] and "brief" in problems[0]
    assert "draft" in problems[0]      # and what it does have


def test_an_edge_from_an_output_no_node_has_is_refused():
    graph = _graph(
        [_node("researcher", outputs=["draft"]), _node("critic", inputs=["draft"])],
        [Edge("researcher", "summary", "critic", "draft")],
    )

    assert any("summary" in p for p in graph.problems())


def test_an_edge_naming_a_node_that_is_not_in_the_graph_is_refused():
    graph = _graph(
        [_node("researcher", outputs=["draft"])],
        [Edge("researcher", "draft", "nobody", "draft")],
    )

    assert any("nobody" in p for p in graph.problems())


def test_the_same_edge_twice_is_refused():
    """Two copies of one edge would deliver the same envelope twice."""
    edge = Edge("researcher", "draft", "critic", "draft")
    graph = _graph(
        [_node("researcher", outputs=["draft"]), _node("critic", inputs=["draft"])],
        [edge, edge],
    )

    assert any("duplicate edge" in p for p in graph.problems())


def test_a_cycle_is_refused():
    graph = _graph(
        [
            _node("a", inputs=["back"], outputs=["out"]),
            _node("b", inputs=["out"], outputs=["back"]),
        ],
        [Edge("a", "out", "b", "out"), Edge("b", "back", "a", "back")],
    )

    problems = graph.problems()

    assert any("cycle" in p for p in problems)
    with pytest.raises(GraphError):
        graph.order()


# -- topology ---------------------------------------------------------------

def test_the_order_respects_every_edge():
    order = _pipeline().order()

    assert order.index("researcher") < order.index("critic")
    assert order.index("researcher") < order.index("scorer")


def test_fan_out_is_two_edges_from_one_port():
    graph = _pipeline()

    assert len(graph.edges_from("researcher")) == 2
    assert graph.upstream("critic") == ["researcher"]


def test_the_inputs_no_edge_feeds_are_what_a_run_must_supply():
    assert _pipeline().open_inputs() == ["researcher:brief"]


def test_the_outputs_no_edge_carries_away_are_the_runs_result():
    assert _pipeline().sink_outputs() == [("critic", "review"), ("scorer", "score")]


def test_the_report_of_a_graph_holds_no_node_s_prompt():
    """It describes the graph, not the nodes in it.

    One reading answers what is in the graph and what is wrong with it at once,
    so a client cannot be shown one and run the other — but a node's objective
    is its own, and a report every client reads is not where it travels.
    """
    report = _pipeline().describe()

    assert [n["name"] for n in report["nodes"]] == ["critic", "researcher", "scorer"]
    assert report["nodes"][1]["outputs"] == ["draft"]
    assert report["edges"] == [{"from": "researcher:draft", "to": "critic:draft"},
                               {"from": "researcher:draft", "to": "scorer:draft"}]
    assert report["problems"] == []
    assert report["open_inputs"] == ["researcher:brief"]
    assert report["outputs"] == ["critic:review", "scorer:score"]
    assert "do the work" not in json.dumps(report)


def test_the_report_names_what_is_wrong_rather_than_refusing_to_describe_it():
    """A graph being authored is unrunnable most of the time, and still drawn."""
    report = _graph([_node("critic", inputs=["draft"])],
                    [Edge("ghost", "draft", "critic", "draft")]).describe()

    assert [n["name"] for n in report["nodes"]] == ["critic"]
    assert any("ghost" in p for p in report["problems"])


def test_a_required_input_with_no_edge_and_no_seed_is_refused_for_a_run():
    graph = _pipeline()

    assert graph.problems() == []                              # authoring is fine
    assert graph.problems(seeded=("researcher:brief",)) == []   # supplied, fine
    assert any("brief" in p for p in graph.problems(seeded=("something:else",)))


def test_an_input_that_is_not_required_needs_nothing():
    graph = _graph([_node("solo", inputs=[{"name": "hint", "required": False}])])

    assert graph.problems(seeded=("nothing:here",)) == []


# -- loading ----------------------------------------------------------------

def test_a_prompt_is_the_file_named_after_the_node(tmp_path):
    """No key points at it: one node, one spec, one prompt, found by name."""
    (tmp_path / "nodes").mkdir()
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "researcher.md").write_text("cite your sources", encoding="utf-8")
    (tmp_path / "nodes" / "researcher.json").write_text(
        json.dumps({"outputs": ["draft"]}), encoding="utf-8"
    )

    spec = load_node(tmp_path / "nodes" / "researcher.json", tmp_path / "prompts")

    assert spec.prompt == "cite your sources"
    assert spec.name == "researcher"


def test_a_node_with_no_prompt_file_has_no_prompt(tmp_path):
    """Legal for a function or tool node, and refused for an agent by ``problems``."""
    (tmp_path / "nodes").mkdir()
    (tmp_path / "prompts").mkdir()
    (tmp_path / "nodes" / "scorer.json").write_text(
        json.dumps({"kind": "function", "entrypoint": "fn/s.py:go"}), encoding="utf-8"
    )

    spec = load_node(tmp_path / "nodes" / "scorer.json", tmp_path / "prompts")

    assert spec.prompt == ""
    assert spec.problems() == []


def test_a_prompt_written_into_the_spec_file_is_refused_and_says_where_it_goes(tmp_path):
    """Ignoring the key would leave a prompt the user wrote and nothing applied."""
    (tmp_path / "researcher.json").write_text(json.dumps({"prompt": "here"}), encoding="utf-8")

    with pytest.raises(GraphError) as excinfo:
        load_node(tmp_path / "researcher.json")

    assert "prompts/researcher.md" in str(excinfo.value)


def test_a_graph_naming_a_node_with_no_spec_says_which(tmp_path):
    (tmp_path / "nodes").mkdir()
    (tmp_path / "graph.json").write_text(json.dumps({"nodes": ["missing"]}), encoding="utf-8")

    with pytest.raises(GraphError) as excinfo:
        load_graph(tmp_path / "graph.json", tmp_path / "nodes")

    assert "missing" in str(excinfo.value)


def test_a_graph_that_names_no_nodes_takes_every_spec_it_finds(tmp_path):
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    for name in ("researcher", "critic"):
        (nodes / f"{name}.json").write_text(json.dumps({}), encoding="utf-8")
    (tmp_path / "graph.json").write_text("{}", encoding="utf-8")

    graph = load_graph(tmp_path / "graph.json", nodes)

    assert sorted(graph.nodes) == ["critic", "researcher"]


def test_naming_nodes_keeps_a_spec_on_disk_out_of_the_graph(tmp_path):
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    for name in ("researcher", "retired"):
        (nodes / f"{name}.json").write_text(json.dumps({}), encoding="utf-8")
    (tmp_path / "graph.json").write_text(json.dumps({"nodes": ["researcher"]}), encoding="utf-8")

    assert sorted(load_graph(tmp_path / "graph.json", nodes).nodes) == ["researcher"]


def test_a_graph_that_is_not_json_says_so_rather_than_raising_a_decoder_error(tmp_path):
    (tmp_path / "graph.json").write_text("{oops", encoding="utf-8")

    with pytest.raises(GraphError) as excinfo:
        load_graph(tmp_path / "graph.json", tmp_path)

    assert "not valid JSON" in str(excinfo.value)


def test_a_spec_round_trips_through_the_copy_left_in_a_workspace():
    """The runtime reads this back out of its own workspace, so it has to survive.

    Everything but the prompt, which travels as the file beside it — the same
    split the authored pair has, so neither file holds the other's half.
    """
    spec = _node(
        "researcher",
        kind="agent",
        inputs=[{"name": "brief", "required": False}],
        outputs=["draft"],
        config={"model": "m"},
    )

    written = spec.to_dict()
    rebuilt = NodeSpec.from_dict("researcher", written)

    assert "prompt" not in written
    assert rebuilt.kind is NodeKind.AGENT
    assert rebuilt.inputs == (Port("brief", required=False),)
    assert rebuilt == _node("researcher", kind="agent", prompt="",
                            inputs=[{"name": "brief", "required": False}],
                            outputs=["draft"], config={"model": "m"})


# -- authoring --------------------------------------------------------------


def test_a_node_authored_whole_is_the_node_its_two_files_read_back_as(tmp_path):
    """One object in, the same spec out as ``load_node`` hands back from the pair.

    A node is authored and sent in one piece, and kept as a spec file with a
    prompt beside it. Both ways of arriving at a node are the same node, which
    is what lets one be written from the other without a translation.
    """
    spec = NodeSpec.from_authored(
        {
            "name": "drafter",
            "spec": {"kind": "agent", "outputs": ["draft"], "config": {"model": "m"}},
            "prompt": "You draft it.",
        }
    )
    (tmp_path / "nodes").mkdir()
    (tmp_path / "prompts").mkdir()
    write_node(spec, tmp_path / "nodes", tmp_path / "prompts")

    assert load_node(tmp_path / "nodes" / "drafter.json", tmp_path / "prompts") == spec
    assert spec.prompt == "You draft it."
    assert spec.problems() == []


def test_a_prompt_sent_inside_the_spec_is_refused_the_same_way_a_file_is():
    """The refusal is the spec's, wherever the spec came from."""
    with pytest.raises(GraphError) as excinfo:
        NodeSpec.from_authored({"name": "drafter", "spec": {"prompt": "inline"}})

    assert "prompts/drafter.md" in str(excinfo.value)


def test_a_name_that_is_not_a_node_name_is_refused_before_it_is_a_path():
    """``problems`` is what refuses it, and ``write_node`` is what asks."""
    assert any("name" in p for p in NodeSpec.from_authored({"name": "../etc", "spec": {}}).problems())


def test_a_whole_graph_is_written_and_read_back_as_the_same_graph(tmp_path):
    """``write_graph`` is ``load_graph``'s other half, so the round trip is the test.

    An editor holds every node whole and saves them together; the supervisor
    reads them back as a graph file naming its nodes, with each node's two files
    beside it. Both readings have to be the same graph or a saved workflow is
    not the one that runs.
    """
    graph = _pipeline()

    write_graph(graph, tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts")
    reread = load_graph(tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts")

    assert reread.to_authored() == graph.to_authored()
    assert json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))["nodes"] == [
        "critic", "researcher", "scorer",
    ]
    assert (tmp_path / "prompts" / "critic.md").read_text(encoding="utf-8") == "do the work"


def test_a_graph_sent_whole_is_the_graph_that_comes_back(tmp_path):
    """What a client is handed is what it may send again, unchanged."""
    form = _pipeline().to_authored()

    assert GraphSpec.from_authored(form).to_authored() == form


def test_an_incomplete_node_does_not_stop_the_whole_save(tmp_path):
    """An editor can save a graph while one node is still being authored."""
    graph = _graph([_node("researcher", outputs=["draft"]), _node("critic", prompt="  ")])

    write_graph(graph, tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts")

    assert (tmp_path / "graph.json").exists()
    assert (tmp_path / "nodes" / "researcher.json").exists()
    assert (tmp_path / "nodes" / "critic.json").exists()


def test_a_graph_may_be_saved_while_it_is_still_wrong(tmp_path):
    """An editor that could not save until the graph was finished would be no editor.

    What is wrong *between* nodes is reported by ``problems``, not refused by
    the writer — unlike a node that could not be read back at all.
    """
    graph = _graph([_node("critic", inputs=["draft"])], [Edge("ghost", "draft", "critic", "draft")])

    write_graph(graph, tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts")

    assert any("ghost" in p for p in
               load_graph(tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts").problems())


def test_two_nodes_under_one_name_are_refused():
    """A name is a node's identity: one name is one spec, one prompt, one workspace."""
    with pytest.raises(GraphError) as excinfo:
        GraphSpec.from_authored({"nodes": [{"name": "critic", "spec": {}}] * 2})

    assert "critic" in str(excinfo.value)
