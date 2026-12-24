"""Import and exercise the visitor memory playbook without a model provider."""

from pathlib import Path

import pytest

from semagentic.root import project
from semagentic.root.project_file import read_project
from semagentic.supervisor.workspace import check_graph, grants_needing_review
from test_graph_runner import _run_counting
from test_memory_flow import FakeProcess, Root, message

PLAYBOOK = Path(__file__).parents[1] / "playbook/trip_planner_memory/trip_planner_memory.yaml"
PLANS = ("budget", "balanced", "splurge")


@pytest.fixture
def trip(tmp_path):
    project.open_project(project.init_project(tmp_path / "trip", source=PLAYBOOK))
    return read_project()


def test_only_the_concierge_receives_the_returning_visitors_memory(trip):
    assert not check_graph()["problems"]
    assert not grants_needing_review(trip.graph)
    assert trip.channels["chat_server"].builtin
    [entry] = trip.graph.open_inputs()
    root = Root()
    try:
        def start(chat, account):
            root.conversations.submit(message(chat, account), entry)
            return FakeProcess.instances[-1]

        first = start("first", "alex")
        grant = root.grant(first, "concierge")
        assert grant and grant.instructions.strip()
        for name in trip.graph.nodes.keys() - {"concierge"}:
            assert root.grant(first, name) is None
        root.conversations.end("chat_server", "first")
        root.conversations.wait_for_ended()

        assert root.grant(start("return", "alex"), "concierge").folder == grant.folder
        assert root.grant(start("separate", "sam"), "concierge").folder != grant.folder
    finally:
        root.conversations.close()


def test_each_planner_gets_the_same_brief_and_all_plans_reach_one_comparison(trip):
    script = {f"{name}-planner": [(f"{name}_plan", name)] for name in PLANS}
    script["concierge"] = lambda turn: [("brief", "Kyoto")] if turn == 1 else [("output", "Comparison")]
    result, recorded, _ = _run_counting(trip.graph, script, {"concierge:input": ["Compare options"]})
    assert [out["text"] for out in result["outputs"]] == ["Comparison"]
    _, comparison = recorded.inboxes["concierge"]
    for name in PLANS:
        assert recorded.inboxes[f"{name}-planner"][0]["brief"] == ["Kyoto"]
        assert comparison[f"{name}_plan"] == [name]
