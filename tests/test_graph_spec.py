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
from semagentic.graph.problems import Problem  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402


def _node(name, **spec) -> NodeSpec:
    """A spec plus its prompt, which is a file beside it rather than a key in it."""
    prompt = spec.pop("prompt", "do the work")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return node


def _graph(nodes, edges=()) -> GraphSpec:
    return GraphSpec(nodes={n.name: n for n in nodes}, edges=tuple(edges)).derive_ports()


def _pipeline() -> GraphSpec:
    """An interactive front door, then researcher ─draft─▶ critic and scorer.

    One edge name leaving one node twice is one output port, which is what makes
    this fan-out rather than two unrelated sends. The front door is what gives
    the workflow a way in and a way out: only an interactive task has ports onto
    the outside, so a worker with a dangling one would have nowhere to put it.
    """
    return _graph(
        [
            _node("operator", can_interact=True),
            _node("researcher"),
            _node("critic"),
            _node("scorer"),
        ],
        [
            Edge("brief", "operator", "researcher"),
            Edge("draft", "researcher", "critic"),
            Edge("draft", "researcher", "scorer"),
            Edge("review", "critic", "operator"),
            Edge("score", "scorer", "operator"),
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


def test_a_workflow_name_is_kept_through_a_load_and_a_save():
    graph = GraphSpec.from_authored({"nodes": [], "name": "  GameDay bot  "})

    assert graph.settings.name == "GameDay bot"
    assert graph.to_authored()["name"] == "GameDay bot"


def test_a_graph_without_a_name_is_unnamed():
    assert GraphSpec.from_authored({"nodes": []}).settings.name == ""


def test_a_workflow_name_that_is_not_a_string_is_refused():
    with pytest.raises(GraphError) as e:
        GraphSpec.from_authored({"nodes": [], "name": 7})

    assert e.value.code == "graph.workflow_settings.name_must_string"


def test_a_graph_without_an_input_uses_chat_server():
    assert GraphSpec.from_authored({"nodes": []}).settings.input == "chat_server"
    assert WorkflowSettings().input == "chat_server"


def test_a_channel_input_is_kept_as_it_is():
    assert GraphSpec.from_authored({"nodes": [], "input": "telegram"}).settings.input == "telegram"


def test_a_graph_without_an_idle_timeout_waits_five_minutes():
    assert GraphSpec.from_authored({"nodes": []}).settings.idle_timeout_minutes == 5


@pytest.mark.parametrize("authored", [3, 3.0, "3"])
def test_an_idle_timeout_is_whole_minutes(authored):
    graph = GraphSpec.from_authored({"nodes": [], "idle_timeout_minutes": authored})

    assert graph.settings.idle_timeout_minutes == 3
    assert graph.to_authored()["idle_timeout_minutes"] == 3


@pytest.mark.parametrize("authored", [1, 60])
def test_an_idle_timeout_may_be_either_end_of_its_range(authored):
    graph = GraphSpec.from_authored({"nodes": [], "idle_timeout_minutes": authored})

    assert graph.settings.idle_timeout_minutes == authored


@pytest.mark.parametrize("authored", [2.5, "2.5", 0, -1, 61, True, "soon", None])
def test_an_idle_timeout_that_is_not_whole_minutes_from_1_to_60_is_refused(authored):
    with pytest.raises(GraphError) as e:
        GraphSpec.from_authored({"nodes": [], "idle_timeout_minutes": authored})

    assert "idle_timeout_minutes" in str(e.value)


def test_a_graph_without_a_suspended_timeout_ends_a_frozen_chat_after_ninety_minutes():
    assert GraphSpec.from_authored({"nodes": []}).settings.suspended_timeout_minutes == 90


@pytest.mark.parametrize("authored", [90, 90.0, "90"])
def test_a_suspended_timeout_is_whole_minutes(authored):
    graph = GraphSpec.from_authored({"nodes": [], "suspended_timeout_minutes": authored})

    assert graph.settings.suspended_timeout_minutes == 90
    assert graph.to_authored()["suspended_timeout_minutes"] == 90


@pytest.mark.parametrize("authored", [60, 300])
def test_a_suspended_timeout_may_be_either_end_of_its_range(authored):
    graph = GraphSpec.from_authored({"nodes": [], "suspended_timeout_minutes": authored})

    assert graph.settings.suspended_timeout_minutes == authored


@pytest.mark.parametrize("authored", [2.5, 0, -1, 59, 301, True, "never", None])
def test_a_suspended_timeout_that_is_not_whole_minutes_from_60_to_300_is_refused(authored):
    with pytest.raises(GraphError) as e:
        GraphSpec.from_authored({"nodes": [], "suspended_timeout_minutes": authored})

    assert "suspended_timeout_minutes" in str(e.value)


def test_a_graph_without_a_saved_conversations_limit_keeps_sixty_four():
    assert GraphSpec.from_authored({"nodes": []}).settings.max_saved_conversations == 64


@pytest.mark.parametrize("authored", [7, 7.0, "7", 256])
def test_a_saved_conversations_limit_is_a_whole_number(authored):
    graph = GraphSpec.from_authored({"nodes": [], "max_saved_conversations": authored})

    assert graph.settings.max_saved_conversations == int(authored)
    assert graph.to_authored()["max_saved_conversations"] == int(authored)


@pytest.mark.parametrize("authored", [2.5, 0, -1, 257, True, "many", None])
def test_a_saved_conversations_limit_that_is_not_a_whole_number_to_256_is_refused(authored):
    with pytest.raises(GraphError) as e:
        GraphSpec.from_authored({"nodes": [], "max_saved_conversations": authored})

    assert e.value.code == "graph.workflow_settings.max_saved_conversations_must"


# -- schedules --------------------------------------------------------------

_DIGEST = {"name": "digest", "repeat": "weekday", "at": "07:00", "timezone": "America/Los_Angeles"}

# What a task that publishes is granted.
_PUBLISHES = {"config": {"allowed_tools": ["Emit", "PublishFiles"]}}


def _scheduled(tasks=None, edges=None, **settings) -> GraphSpec:
    """A chat beside a scheduled chain, with nothing wrong with it.

    ``research`` runs on a schedule and sends its notes to ``summary``, which
    publishes. The chat's ``operator`` reads what ``summary`` publishes and listens
    to it finishing a turn. ``tasks`` replaces or
    adds tasks by name, and ``edges`` replaces the connections.
    """
    nodes = {
        "research": {"schedules": [_DIGEST]},
        "summary": _PUBLISHES,
        "operator": {"can_interact": True, "uses_files_from": ["summary"], "listens_to": ["summary:finish_turn"]},
    }
    nodes.update(tasks or {})
    authored = {
        "nodes": [{"name": name, "spec": spec, "prompt": "do the work"} for name, spec in nodes.items()],
        "edges": [{"name": "notes", "from": "research", "to": "summary"}] if edges is None else edges,
        "input": "discord",
    }
    authored.update(settings)
    return GraphSpec.from_authored(authored)


def test_each_problem_carries_the_code_of_its_kind_and_the_values_in_it():
    graph = _scheduled({
        "research": {"schedules": [_DIGEST], "can_interact": True},
        "operator": {"can_interact": True, "uses_files_from": ["research", "ghost"],
                     "listens_to": ["summary:finish_turn", "ghost:finish_turn"]},
        "blank": {"can_interact": True},
    })
    graph.nodes["blank"].prompt = ""

    problems = graph.problems()
    found = {(p.code, tuple(sorted(p.params.items()))) for p in problems}

    assert all(isinstance(p, Problem) and p.code for p in problems)
    assert ("prompt_missing", (("task", "blank"),)) in found
    assert ("scheduled_interactive", (("task", "research"),)) in found
    assert ("files_not_published", (("source", "research"), ("task", "operator"))) in found
    assert ("files_no_task", (("source", "ghost"), ("task", "operator"))) in found
    assert ("listens_no_task", (("event", "finish_turn"), ("source", "ghost"), ("task", "operator"))) in found
    # Still the sentence, for everything that reports problems as text.
    assert graph.describe()["problems"] == problems
    assert [d["code"] for d in graph.describe()["problem_details"]] == [p.code for p in problems]


def test_tool_grants_belong_to_tasks_and_have_no_workflow_permission_mode():
    graph = GraphSpec.from_authored({"nodes": []})
    assert graph.schedules() == []
    assert "permissions" not in graph.to_authored()
    assert "permissions" not in graph.describe()


def test_a_schedule_round_trips_through_the_authored_form_and_names_its_task():
    every_two_weeks = {**_DIGEST, "repeat": "week", "every": 2, "on": "Monday", "starting": "2026-11-02",
                       "message": "Summarize."}
    graph = _scheduled({"research": {"schedules": [every_two_weeks]}})
    again = GraphSpec.from_authored(graph.to_authored())

    assert again.schedules() == graph.schedules()
    schedule = again.schedules()[0]
    assert (schedule.task, schedule.repeat, schedule.every, schedule.on, schedule.at, schedule.starting) == (
        "research", "week", 2, "monday", "07:00", "2026-11-02")
    assert [str(ref) for ref in again.nodes["operator"].listens_to] == ["summary:finish_turn"]


def test_a_schedule_is_written_with_only_the_fields_its_repeat_uses():
    hourly = _scheduled({"research": {"schedules": [{"name": "digest", "repeat": "hour", "timezone": "UTC"}]}})

    assert set(hourly.nodes["research"].to_dict()["schedules"][0]) == {"name", "repeat", "timezone", "message", "enabled"}


def test_yaml_s_readings_of_an_unquoted_time_and_date_are_taken_as_written():
    """YAML 1.1 reads ``7:00`` as 420 and ``2026-11-02`` as a date."""
    import datetime

    graph = _scheduled({"research": {"schedules": [{**_DIGEST, "repeat": "day", "at": 420, "every": 2,
                                                    "starting": datetime.date(2026, 11, 2)}]}})
    schedule = graph.schedules()[0]

    assert (schedule.at, schedule.starting) == ("07:00", "2026-11-02")


@pytest.mark.parametrize("schedule", [
    {**_DIGEST, "name": "Digest"},
    {**_DIGEST, "name": ""},
    {**_DIGEST, "cron": "0 7 * * 1-5"},
    {**_DIGEST, "repeat": "fortnight"},
    {**_DIGEST, "at": "7 am"},
    {**_DIGEST, "at": "24:00"},
    {**_DIGEST, "repeat": "hour"},
    {**_DIGEST, "repeat": "hour", "every": 2, "at": "", "starting": "2026-11-02"},
    {**_DIGEST, "repeat": "weekday", "every": 2, "starting": "2026-11-02"},
    {**_DIGEST, "repeat": "day", "every": 11, "starting": "2026-11-02"},
    {**_DIGEST, "every": 2, "starting": "2026-11-02"},
    {**_DIGEST, "repeat": "day", "every": 2},
    {**_DIGEST, "repeat": "day", "starting": "2026-11-02"},
    {**_DIGEST, "repeat": "week", "on": "funday"},
    {**_DIGEST, "repeat": "month", "on": 29},
    {**_DIGEST, "on": "monday"},
    {**_DIGEST, "timezone": None},
    {**_DIGEST, "message": 3},
    {**_DIGEST, "enabled": "yes"},
    "digest",
])
def test_a_schedule_that_is_not_shaped_as_one_is_refused(schedule):
    with pytest.raises(GraphError):
        _scheduled({"research": {"schedules": [schedule]}})


def test_two_schedules_on_one_task_with_one_name_are_refused():
    with pytest.raises(GraphError):
        _scheduled({"research": {"schedules": [_DIGEST, {**_DIGEST, "at": "08:00"}]}})


@pytest.mark.parametrize("spec, publishes", [
    ({"config": {"allowed_tools": ["PublishFiles"]}}, True),
    ({"config": {"allowed_tools": ["ReadFiles", "WriteFiles"]}}, False),
    # Publishing needs an explicit grant.
    ({}, False),
    ({"config": {"allowed_tools": ["PublishFiles"], "disallowed_tools": ["PublishFiles"]}}, False),
    ({"kind": "function", "config": {"allowed_tools": ["PublishFiles"]}}, False),
])
def test_a_task_publishes_only_when_its_allowed_tools_names_publishfiles(spec, publishes):
    assert NodeSpec.from_dict("summary", spec).publishes is publishes


def test_a_task_may_listen_to_any_other_task_finishing_a_turn_whether_or_not_it_publishes():
    graph = _scheduled({"operator": {"can_interact": True, "uses_files_from": ["summary"],
                                     "listens_to": ["summary:finish_turn", "helper:finish_turn"]},
                        "helper": {}},
                       edges=[{"name": "notes", "from": "research", "to": "summary"},
                              {"name": "help", "from": "operator", "to": "helper"},
                              {"name": "back", "from": "helper", "to": "operator"}])

    assert graph.problems() == []
    assert graph.listeners("helper", "finish_turn") == {"operator"}


def test_a_task_may_listen_to_a_task_without_using_its_files():
    graph = _scheduled({"operator": {"can_interact": True, "listens_to": ["summary:finish_turn"]}})

    assert graph.problems() == []


def test_every_task_that_says_so_publishes_including_a_conversation_s():
    graph = _scheduled({"operator": {"can_interact": True, "uses_files_from": ["summary"],
                                     "listens_to": ["summary:finish_turn"], **_PUBLISHES}})

    assert graph.publishing_tasks() == {"summary", "operator"}
    assert graph.problems() == []


def test_an_event_wakes_the_conversation_tasks_listening_to_it_and_no_background_task():
    graph = _scheduled({"watch": {"schedules": [{**_DIGEST, "name": "watch"}], "uses_files_from": ["summary"],
                                  "listens_to": ["summary:finish_turn"]},
                        "helper": {"uses_files_from": ["summary"], "listens_to": ["summary:finish_turn"]}},
                       edges=[{"name": "notes", "from": "research", "to": "summary"},
                              {"name": "help", "from": "operator", "to": "helper"},
                              {"name": "back", "from": "helper", "to": "operator"}])

    assert graph.problems() == []
    assert graph.listeners("summary", "finish_turn") == {"operator", "helper"}
    assert graph.listeners("summary", "other") == frozenset()


def test_a_task_may_use_a_task_s_files_without_listening_to_it():
    graph = _scheduled({"operator": {"can_interact": True, "uses_files_from": ["summary"]}})

    assert graph.problems() == []
    assert graph.listeners("summary", "finish_turn") == frozenset()


@pytest.mark.parametrize("uses", ["summary", ["Summary"], [3]])
def test_a_uses_files_from_that_is_not_a_list_of_task_names_is_refused(uses):
    with pytest.raises(GraphError):
        _scheduled({"operator": {"can_interact": True, "uses_files_from": uses}})


@pytest.mark.parametrize("listens", ["summary:finish_turn", ["summary"], ["Summary:finish_turn"], ["summary:"], [3]])
def test_a_listens_to_that_is_not_a_list_of_events_is_refused(listens):
    with pytest.raises(GraphError):
        _scheduled({"operator": {"can_interact": True, "listens_to": listens}})


def test_schedules_in_the_workflow_s_settings_are_refused_unless_there_are_none():
    with pytest.raises(GraphError):
        _scheduled(schedules=[_DIGEST])

    assert _scheduled(schedules=[]).problems() == []


def test_a_scheduled_chain_beside_a_chat_on_any_channel_has_no_problems():
    assert _scheduled().problems() == []
    assert _scheduled(input="chat_server").problems() == []


def test_a_scheduled_task_s_chain_is_everything_connected_to_it_and_the_rest_is_the_conversation():
    graph = _scheduled(
        {"filer": {}},
        edges=[{"name": "notes", "from": "research", "to": "summary"},
               {"name": "file", "from": "filer", "to": "summary"}],
    )

    assert graph.chain("research") == {"research", "summary", "filer"}
    assert graph.background_tasks() == {"research", "summary", "filer"}
    assert graph.conversation_tasks() == {"operator"}


def test_a_workflow_that_is_only_a_scheduled_chain_needs_no_interactive_task():
    only_chain = GraphSpec.from_authored({
        "nodes": [{"name": "research", "spec": {"schedules": [_DIGEST]}, "prompt": "do the work"},
                  {"name": "summary", "prompt": "do the work"}],
        "edges": [{"name": "notes", "from": "research", "to": "summary"}],
    })

    assert only_chain.problems() == []


@pytest.mark.parametrize("tasks, edges, code", [
    # A connection into the scheduled task.
    ({}, [{"name": "notes", "from": "research", "to": "summary"},
          {"name": "again", "from": "summary", "to": "research"}], "scheduled_has_senders"),
    # The scheduled task is interactive.
    ({"research": {"schedules": [_DIGEST], "can_interact": True}}, None, "scheduled_interactive"),
    # An interactive task in the chain, when the chat has one of its own.
    ({"summary": {**_PUBLISHES, "can_interact": True}}, None, "interactive_in_scheduled_run"),
    # Two scheduled tasks in one chain.
    ({"watch": {"schedules": [{**_DIGEST, "name": "late"}]}},
     [{"name": "notes", "from": "research", "to": "summary"},
      {"name": "tips", "from": "watch", "to": "summary"}], "scheduled_tasks_connected"),
    # Two schedules with one name, on two tasks.
    ({"watch": {"schedules": [_DIGEST]}}, None, "schedule_name_duplicate"),
    # Two schedules on one task.
    ({"research": {"schedules": [_DIGEST, {**_DIGEST, "name": "late"}]}}, None, "schedule_too_many"),
    # Listening to a task that is not there.
    ({"operator": {"can_interact": True, "uses_files_from": ["summary"],
                   "listens_to": ["summary:finish_turn", "gone:finish_turn"]}}, None, "listens_no_task"),
    # Listening to a task in the listener's own chain.
    ({"research": {"schedules": [_DIGEST], **_PUBLISHES},
      "summary": {**_PUBLISHES, "listens_to": ["research:finish_turn"]}}, None, "listens_within_run"),
    # Listening to an event there is not.
    ({"operator": {"can_interact": True, "uses_files_from": ["summary"],
                   "listens_to": ["summary:finish_turn", "summary:breaking"]}}, None, "listens_unknown_event"),
    # A task that listens to its own event.
    ({"operator": {"can_interact": True, "uses_files_from": ["summary"],
                   "listens_to": ["summary:finish_turn", "operator:finish_turn"],
                   **_PUBLISHES}}, None, "listens_own_event"),
    # Using the files of a task that publishes nothing.
    ({"operator": {"can_interact": True, "uses_files_from": ["summary", "helper"],
                   "listens_to": ["summary:finish_turn"]}, "helper": {}},
     [{"name": "notes", "from": "research", "to": "summary"},
      {"name": "help", "from": "operator", "to": "helper"},
      {"name": "back", "from": "helper", "to": "operator"}], "files_not_published"),
    # Using its own files.
    ({"operator": {"can_interact": True, "uses_files_from": ["summary", "operator"],
                   "listens_to": ["summary:finish_turn"], **_PUBLISHES}}, None, "files_own"),
    # Using the files of a task in its own chain.
    ({"research": {"schedules": [_DIGEST], **_PUBLISHES},
      "summary": {**_PUBLISHES, "uses_files_from": ["research"]}}, None, "files_within_run"),
])
def test_an_invalid_schedule_or_cross_task_grant_is_reported(tasks, edges, code):
    assert [p.code for p in _scheduled(tasks, edges).problems()] == [code]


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

    assert any(p.code == "task_name_invalid" for p in _node("../escape").problems())


def test_an_agent_node_without_a_prompt_is_refused():
    """Its own objective is the whole of its system prompt, so there is no default."""
    problems = NodeSpec.from_dict("researcher", {"kind": "agent"}).problems()

    assert any(p.code == "prompt_missing" and p.params["task"] == "researcher" for p in problems)


def test_a_task_granted_no_way_to_emit_is_reported():
    """`allowed_tools` is literal, so a list without `Emit` silences the task.

    It would run, end its turn and deliver nothing, on every turn — a failure
    with no error in it. Checking the authored graph is the only moment anyone
    can be told.
    """
    spec = NodeSpec.from_dict("op", {"kind": "agent", "config": {"allowed_tools": ["ReadFiles"]}})
    spec.prompt = "do the work"
    spec.outputs = (Port(name="triage", description="to triage"),)

    problems = spec.problems()
    assert any(p.code == "emit_not_allowed" and p.params["ports"] == "triage" for p in problems)

    # Naming it is enough, and so is granting everything by naming nothing.
    spec.config["allowed_tools"] = ["ReadFiles", "Emit"]
    assert not spec.problems()
    spec.config.pop("allowed_tools")
    assert not spec.problems()


def test_withholding_emit_is_reported_the_same_way():
    spec = NodeSpec.from_dict("op", {"kind": "agent", "config": {"disallowed_tools": ["Emit"]}})
    spec.prompt = "do the work"
    spec.outputs = (Port(name="triage", description="to triage"),)

    assert any(p.code == "emit_withheld" and p.params["ports"] == "triage" for p in spec.problems())


def test_a_task_with_no_outputs_is_not_asked_to_emit():
    """It has nothing to emit on, so `Emit` is not registered for it either."""
    spec = NodeSpec.from_dict("sink", {"kind": "agent", "config": {"allowed_tools": []}})
    spec.prompt = "do the work"

    assert not spec.problems()


def test_a_function_node_needs_an_entrypoint_naming_a_callable():
    assert any(p.code == "entrypoint_missing" for p in NodeSpec.from_dict("scorer", {"kind": "function"}).problems())
    assert any(
        p.code == "entrypoint_no_callable"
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
    assert excinfo.value.code == "graph.spec.task_unknown_kind_expected"


def test_an_unknown_kind_is_refused_by_name():
    with pytest.raises(GraphError) as excinfo:
        NodeSpec.from_dict("odd", {"kind": "oracle"})

    assert "oracle" in str(excinfo.value)
    assert excinfo.value.code == "graph.spec.task_unknown_kind_expected"


def test_an_edge_named_like_a_communication_port_is_refused():
    """One port cannot be fed from inside the workflow and from outside it.

    Which the author meant is not for the graph to guess, so it says both are
    claimed rather than silently keeping one.
    """
    graph = _graph(
        [_node("front", can_interact=True), _node("worker")],
        [Edge("input", "worker", "front")],
    )

    assert any(p.code == "port_clash" and p.params == {"task": "front", "side": "input", "port": "input"}
               for p in graph.problems())


# -- what an edge is --------------------------------------------------------

def test_an_edge_end_that_still_carries_a_port_is_refused():
    """The port is the edge's own name, so an endpoint is a task and nothing more."""
    with pytest.raises(GraphError) as excinfo:
        Edge.from_dict({"name": "draft", "from": "researcher", "to": "critic:draft"})

    assert excinfo.value.code == "graph.spec.edge_task_name_not"


def test_an_edge_without_a_name_is_refused():
    with pytest.raises(GraphError) as excinfo:
        Edge.from_dict({"from": "researcher", "to": "critic"})

    assert excinfo.value.code == "graph.spec.edge_needs_name_port"


def test_an_edge_names_the_port_at_both_of_its_ends():
    """A port is not declared beside an edge; it is the edge, named."""
    graph = _graph([_node("researcher", can_interact=True), _node("critic")],
                   [Edge("draft", "researcher", "critic")])

    assert graph.nodes["researcher"].output_names() == ["draft", "output"]
    assert graph.nodes["critic"].input_names() == ["draft"]
    assert graph.problems() == []


@pytest.mark.parametrize("name", ["plan budget", "Plan-Budget", "a/b", "../../x", "-draft", "x" * 65])
def test_an_edge_name_that_is_not_a_port_name_is_refused(name):
    """The name is a folder in each end's inbox, outbox and queue, so it has a node name's rule."""
    graph = _graph([_node("researcher", can_interact=True), _node("critic")],
                   [Edge(name, "researcher", "critic")])

    assert any(p.code == "connection_name_invalid" for p in graph.problems())


def test_a_hyphenated_edge_name_is_a_port_name():
    graph = _graph([_node("researcher", can_interact=True), _node("critic")],
                   [Edge("plan-budget", "researcher", "critic")])

    assert graph.problems() == []


def test_an_edge_naming_a_node_that_is_not_in_the_graph_is_refused():
    graph = _graph([_node("researcher")], [Edge("draft", "researcher", "nobody")])

    assert any(p.code == "connection_no_task" and p.params["missing"] == "nobody" for p in graph.problems())


def test_the_same_edge_twice_is_refused():
    """Two copies of one edge would deliver the same envelope twice."""
    edge = Edge("draft", "researcher", "critic")
    graph = _graph([_node("researcher", can_interact=True), _node("critic")], [edge, edge])

    assert any(p.code == "connection_duplicate" for p in graph.problems())


def test_a_cycle_is_allowed_because_feedback_is_ordinary():
    """A reviewer sending work back is an edge like any other.

    The drafter starts on its open input and comes round again on the wired one,
    so neither turn waits on the other.
    """
    graph = _graph(
        [_node("drafter", can_interact=True), _node("reviewer")],
        [Edge("work", "drafter", "reviewer"), Edge("revision", "reviewer", "drafter")],
    )

    assert graph.problems() == []
    assert graph.nodes["drafter"].input_names() == ["revision", "input"]


# -- topology ---------------------------------------------------------------

def test_one_edge_name_leaving_a_node_twice_is_one_output_port():
    """Fan-out: the producer emits once and each consumer gets a copy."""
    graph = _pipeline()

    assert len(graph.edges_from("researcher")) == 2
    assert graph.nodes["researcher"].output_names() == ["draft"]
    assert graph.upstream("critic") == ["researcher"]


def test_two_edge_names_arriving_at_a_node_are_two_input_ports():
    """A join: the node waits for both, and nothing had to declare that."""
    graph = _graph(
        [_node("front", can_interact=True), _node("lookup"), _node("policy"), _node("resolve")],
        [
            Edge("go", "front", "lookup"), Edge("go", "front", "policy"),
            Edge("record", "lookup", "resolve"), Edge("options", "policy", "resolve"),
            Edge("outcome", "resolve", "front"),
        ],
    )

    assert graph.nodes["resolve"].input_names() == ["record", "options"]


def test_one_edge_name_arriving_from_two_places_is_one_input_port():
    """Either supplier gives the node a turn, which is how feedback shares a queue."""
    graph = _graph(
        [_node("planner", can_interact=True), _node("reviewer"), _node("drafter")],
        [
            Edge("work", "planner", "drafter"), Edge("work", "reviewer", "drafter"),
            Edge("ask", "planner", "reviewer"), Edge("done", "drafter", "planner"),
        ],
    )

    assert graph.nodes["drafter"].input_names() == ["work"]


def test_the_open_inputs_are_the_ones_a_pass_must_supply():
    assert _pipeline().open_inputs() == ["operator:input"]


def test_an_interactive_node_has_its_two_ports_by_being_interactive():
    """Nobody declares them. The flag is the whole of what brings them about."""
    graph = _graph([_node("operator", can_interact=True)])

    assert graph.nodes["operator"].input_names() == ["input"]
    assert graph.nodes["operator"].output_names() == ["output"]
    assert graph.open_inputs() == ["operator:input"]
    assert graph.sink_outputs() == [("operator", "output")]


def test_an_interactive_node_keeps_its_open_ports_beside_its_wired_ones():
    graph = _graph(
        [_node("operator", can_interact=True), _node("triage")],
        [Edge("investigate", "operator", "triage"), Edge("outcome", "triage", "operator")],
    )

    operator = graph.nodes["operator"]
    assert operator.input_names() == ["outcome", "input"]
    assert operator.output_names() == ["investigate", "output"]


def test_the_open_outputs_are_the_passs_result():
    """Only the front door's. A worker has no port onto the outside at all, so
    there is nowhere for its answer to go but back into the workflow."""
    assert _pipeline().sink_outputs() == [("operator", "output")]


def test_the_report_of_a_graph_holds_no_node_s_prompt():
    """It describes the graph, not the nodes in it.

    One reading answers what is in the graph and what is wrong with it at once,
    so a client cannot be shown one and run the other — but a node's objective
    is its own, and a report every client reads is not where it travels.
    """
    report = _pipeline().describe()

    assert [n["name"] for n in report["nodes"]] == ["critic", "operator", "researcher", "scorer"]
    assert report["nodes"][2]["outputs"] == ["draft"]   # researcher
    assert {(e["name"], e["from"], e["to"]) for e in report["edges"]} == {
        ("brief", "operator", "researcher"),
        ("draft", "researcher", "critic"),
        ("draft", "researcher", "scorer"),
        ("review", "critic", "operator"),
        ("score", "scorer", "operator"),
    }
    assert report["problems"] == []
    assert report["open_inputs"] == ["operator:input"]
    assert report["outputs"] == ["operator:output"]
    assert "do the work" not in json.dumps(report)


def test_the_report_names_what_is_wrong_rather_than_refusing_to_describe_it():
    """A graph being authored is unrunnable most of the time, and still drawn."""
    report = _graph([_node("critic", can_interact=True)],
                    [Edge("draft", "ghost", "critic")]).describe()

    assert [n["name"] for n in report["nodes"]] == ["critic"]
    assert any(p["code"] == "connection_no_task" and p["params"]["missing"] == "ghost"
               for p in report["problem_details"])


def test_a_pass_may_only_fill_an_open_input():
    """A wired port has a supplier the graph named; a pass is not a second one."""
    graph = _pipeline()

    assert graph.problems() == []                               # authoring is fine
    assert graph.problems(seeded=("operator:input",)) == []      # supplied, fine
    problem, = graph.problems(seeded=("critic:draft",))
    assert problem.code == "input_not_open"
    assert problem.params == {"endpoint": "critic:draft", "inputs": "operator:input"}


def test_a_workflow_with_no_interactive_task_is_refused():
    """It has no interface at all.

    Every port that is not an edge belongs to an interactive task, so a workflow
    without one consumes everything it produces inside itself. It would run
    perfectly well and then tell nobody anything, which is why this is checked
    rather than left to be discovered by running it.
    """
    graph = _graph([_node("a"), _node("b")], [Edge("x", "a", "b")])

    assert any(p.code == "no_interactive_task" for p in graph.problems())


def test_one_interactive_task_is_enough_to_make_a_workflow():
    graph = _graph([_node("a", can_interact=True), _node("b")],
                   [Edge("x", "a", "b"), Edge("y", "b", "a")])

    assert graph.problems() == []


def test_an_empty_workflow_is_not_yet_a_broken_one():
    """A graph nobody has authored anything in is where every editor starts."""
    assert _graph([]).problems() == []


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

    assert excinfo.value.code == "graph.spec.not_valid_json"


def test_a_spec_round_trips_through_the_copy_left_in_a_workspace():
    """The runtime reads this back out of its own workspace, so it has to survive.

    Everything but the prompt, which travels as the file beside it — the same
    split the authored pair has, so neither file holds the other's half.
    """
    spec = _node("researcher", kind="agent", prompt="", can_interact=True, config={"model": "m"})
    # As the graph derived them. The runtime has no graph to work them out from,
    # so the copy in the workspace is where they have to be written down.
    spec.inputs = (Port("brief"),)
    spec.outputs = (Port("draft"),)

    written = spec.to_workspace_dict()
    rebuilt = NodeSpec.from_dict("researcher", written)

    assert "prompt" not in written
    assert rebuilt.kind is NodeKind.AGENT
    assert rebuilt.can_interact is True
    assert rebuilt.inputs == (Port("brief"),)
    assert rebuilt.outputs == (Port("draft"),)
    assert rebuilt == spec


def test_the_authored_file_holds_no_ports_at_all():
    """The wiring is the graph's to remember and the communication ports are the
    flag's, so a node file that repeated either would be a second copy going
    stale the moment somebody moved an edge."""
    spec = _node("researcher", can_interact=True)
    spec.outputs = (Port("draft"),)

    written = spec.to_dict()
    assert "inputs" not in written
    assert "outputs" not in written
    assert "open_inputs" not in written
    assert written["can_interact"] is True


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
            "spec": {"kind": "agent", "can_interact": True, "config": {"model": "m"}},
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
    problems = NodeSpec.from_authored({"name": "../etc", "spec": {}}).problems()
    assert any(p.code == "task_name_invalid" for p in problems)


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
        "critic", "operator", "researcher", "scorer",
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
    graph = _graph([_node("critic", open_outputs=["review"])], [Edge("draft", "ghost", "critic")])

    write_graph(graph, tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts")

    assert any("ghost" in p for p in
               load_graph(tmp_path / "graph.json", tmp_path / "nodes", tmp_path / "prompts").problems())


def test_two_nodes_under_one_name_are_refused():
    """A name is a node's identity: one name is one spec, one prompt, one workspace."""
    with pytest.raises(GraphError) as excinfo:
        GraphSpec.from_authored({"nodes": [{"name": "critic", "spec": {}}] * 2})

    assert "critic" in str(excinfo.value)
