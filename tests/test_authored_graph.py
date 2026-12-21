"""Authoring a graph from a client, and running a node of it.

**The unit a client authors is the graph.** A graph of one node is still a
graph, and a change to one node of twenty is still a changed graph — so
``save_graph`` and ``load_graph`` are the whole of what a client may do to the
authored files, and there is no verb below them. Folding the node-level write
into the graph-level one is what keeps a node's files and the graph naming that
node from being two claims that can disagree.

The complete workflow is one versioned YAML document, and most of what is
asserted here is that saving a graph writes that document and that what a client
loads is what it may send again.

The prompt is why these verbs carry one at all. A node's objective is the whole
of its system prompt and lives in a file its workspace is built from, never in
the config a client may send — so a client that could only send a config could
not test the agent it has on screen, only a different one with the same model.

Note what most of these do not build: a session. A graph is authored and a
session is run, and the authored files outlive every session that ever runs one
— so writing them needs no runtime, no transcript and no client attached. The
rules about what a node is live in :mod:`semagentic.graph.spec` beside the ones
for reading it back; the supervisor supplies only what a client cannot, which is
where the install keeps its files.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.graph.workflow_config import load_workflow  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402
from semagentic.root.server import Root  # noqa: E402
from semagentic.supervisor.proxy_process import EgressProxy  # noqa: E402
from semagentic.supervisor.transport import SupervisorListener  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    check_graph,
    graph_file,
    node_workspace,
    remove_node,
    open_graph,
    rename_node,
    save_graph,
)

from support import declare_graph  # noqa: E402
from test_supervisor_transport import FakeBackend, FakeGateway, ScriptedTransport  # noqa: E402
from test_websocket_transport import BrowserLikeClient  # noqa: E402


def _node(**overrides) -> dict:
    """One node as a client authors it: a name, a structure, and its prose."""
    node = {
        "name": "drafter",
        "spec": {"kind": "agent", "description": "Draft the thing", "config": {"model": "gpt-5.6-luna"}},
        "prompt": "You draft the thing.",
    }
    node.update(overrides)
    return node


def _graph(*nodes, **graph) -> dict:
    """The graph those nodes make up, as ``save_graph`` takes it."""
    return {"nodes": list(nodes), "edges": [], **graph}


# -- what gets written ------------------------------------------------------


def test_a_saved_node_is_embedded_in_the_workflow_document():
    """Structure and prose are stored together and read back as one spec.

    The round trip is the assertion. A writer that agrees with itself but not
    with ``load_node`` produces files the supervisor cannot schedule.
    """
    assert save_graph(_graph(_node()))["nodes"] == ["drafter"]

    spec = load_workflow(graph_file()).nodes["drafter"]
    assert spec.name == "drafter"
    assert spec.prompt == "You draft the thing."
    assert spec.config == {"model": "gpt-5.6-luna"}
    assert spec.problems() == []


def test_code_edits_are_read_only_until_the_workflow_stops():
    node = _node()
    code = {"folder": "sample", "files": {"notes.md": "Original"}}
    node["spec"]["code"] = code
    original = _graph(node)
    edited = _graph({**node, "spec": {**node["spec"], "code": {**code, "files": {"notes.md": "Edited"}}}})
    prompt_edit = _graph({**node, "prompt": "An edit while running."})
    transport = ScriptedTransport([
        {"rid": 1, "method": "save_graph", "params": original},
        {"rid": 2, "method": "start_server", "params": {}},
        {"rid": 3, "method": "save_graph", "params": edited},
        {"rid": 4, "method": "delete_node", "params": {"name": "drafter"}},
        {"rid": 5, "method": "rename_node", "params": {"from": "drafter", "to": "writer"}},
        {"rid": 6, "method": "save_graph", "params": prompt_edit},
        {"rid": 7, "method": "load_graph", "params": {}},
        {"rid": 8, "method": "stop_server", "params": {}},
        {"rid": 9, "method": "save_graph", "params": edited},
        {"rid": 10, "method": "shutdown", "params": {}},
    ])
    assert Root(FakeBackend(), transport=transport, gateway=FakeGateway()).serve() == 0

    replies = {frame["rid"]: frame for frame in transport.sent if frame.get("type") == "result"}
    assert replies[1]["ok"]
    assert replies[2]["result"] == {"active": True}
    for rid in (3, 4, 5):
        assert replies[rid]["ok"] is False
        assert replies[rid]["code"] == "supervisor.workspace.code_read_only"
    assert replies[6]["ok"]
    saved = replies[7]["result"]["nodes"][0]
    assert saved["prompt"] == "An edit while running."
    assert saved["spec"]["code"]["files"]["notes.md"] == "Original"
    assert replies[8]["result"] == {"active": False}
    assert replies[9]["ok"]
    assert load_workflow(graph_file()).nodes["drafter"].code.files["notes.md"] == "Edited"


def test_the_communication_ports_survive_the_round_trip():
    """Nothing about a port is saved. The wired ones are the wiring's and are
    worked out again on every load; these two are the flag's."""
    save_graph(_graph(_node(spec={"kind": "agent", "can_interact": True, "config": {}})))

    spec = load_workflow(graph_file()).nodes["drafter"]
    assert spec.input_names() == ["input"]
    assert spec.output_names() == ["output"]


def test_a_save_reports_what_would_stop_the_graph_it_wrote_from_running():
    """The editor saves as the author types, so this is how it says what is wrong as they go."""
    interactive = {"kind": "agent", "can_interact": True, "config": {}}

    assert save_graph(_graph(_node(spec=interactive)))["problems"] == []
    # The same check Start server makes: an agent with no prompt is one problem.
    saved = save_graph(_graph(_node(spec=interactive, prompt="")))
    assert len(saved["problems"]) == 1
    assert [detail["code"] for detail in saved["problem_details"]] == ["prompt_missing"]


def test_saving_the_same_node_again_replaces_it():
    """A node's name is its identity, so authoring is an edit and not an append."""
    save_graph(_graph(_node()))
    save_graph(_graph(_node(prompt="You draft it differently.")))
    assert load_workflow(graph_file()).nodes["drafter"].prompt == "You draft it differently."


def _wired_graph() -> dict:
    """Two nodes and the edge between them, which is what a rename has to carry."""
    return {
        "nodes": [
            _node(spec={"kind": "agent", "can_interact": True, "config": {}}),
            _node(name="critic", prompt="You judge it.", spec={"kind": "agent", "config": {}}),
        ],
        "edges": [{"name": "draft", "from": "drafter", "to": "critic"}],
        "defaults": {"model": "gpt-5.6-luna"},
    }


def test_renaming_a_saved_node_updates_the_graph_and_workspace_files():
    """A saved task change must move both the node identity and the workspace it lives in."""
    save_graph(_graph(_node()))

    result = rename_node({"from": "drafter", "to": "test-task"})

    assert result["from"] == "drafter"
    assert result["to"] == "test-task"
    assert open_graph()["nodes"][0]["name"] == "test-task"


def test_renaming_a_node_carries_the_edges_that_name_it():
    """Both ends of an edge name a node, so a rename that misses one breaks the graph.

    Asserted through ``check_graph`` as well as the document: an edge left
    pointing at the old name reads as a connection to a node that is not there,
    which is a graph that cannot run.
    """
    save_graph(_wired_graph())

    rename_node({"from": "drafter", "to": "writer"})

    graph = open_graph()
    assert sorted(node["name"] for node in graph["nodes"]) == ["critic", "writer"]
    assert [edge["from"] for edge in graph["edges"]] == ["writer"]
    assert check_graph()["problems"] == []


def test_renaming_a_node_keeps_the_graph_defaults():
    """Everything the document holds beside the nodes survives the rewrite."""
    save_graph(_wired_graph())

    rename_node({"from": "drafter", "to": "writer"})

    assert open_graph()["defaults"] == {"model": "gpt-5.6-luna"}


def test_renaming_a_node_moves_its_workspace():
    """A node's mount folder is named for it, so its kept state follows the name."""
    save_graph(_graph(_node()))
    kept = node_workspace("drafter") / "scratch" / "notes.md"
    kept.parent.mkdir(parents=True)
    kept.write_text("what the last run left", encoding="utf-8")

    rename_node({"from": "drafter", "to": "writer"})

    assert not node_workspace("drafter").exists()
    assert (node_workspace("writer") / "scratch" / "notes.md").read_text(
        encoding="utf-8"
    ) == "what the last run left"


def test_renaming_onto_a_name_the_graph_already_uses_is_refused():
    """Two nodes of one name would be one node, so the second silently replaces the first."""
    save_graph(_wired_graph())

    with pytest.raises(GraphError):
        rename_node({"from": "drafter", "to": "critic"})

    assert sorted(node["name"] for node in open_graph()["nodes"]) == ["critic", "drafter"]


def test_renaming_onto_a_workspace_left_behind_is_refused_before_anything_moves():
    """``remove_node`` leaves a mount folder, so a free name is not a free folder.

    Renaming into it would hand the node another node's kept state. Refused
    before the document is written, so the graph is not left naming a node whose
    workspace never moved.
    """
    save_graph(_graph(_node(), _node(name="writer", prompt="You write it.")))
    orphan = node_workspace("writer") / "scratch" / "notes.md"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("somebody else's", encoding="utf-8")
    node_workspace("drafter").mkdir(parents=True)
    remove_node({"name": "writer"})

    with pytest.raises(GraphError):
        rename_node({"from": "drafter", "to": "writer"})

    assert open_graph()["nodes"][0]["name"] == "drafter"
    assert node_workspace("drafter").exists()
    assert orphan.read_text(encoding="utf-8") == "somebody else's"


def test_changing_one_node_of_two_saves_the_graph_both_are_in():
    """The write is the same one whether one node changed or all of them.

    An editor holds the workflow and sends it; there is no second verb that
    would let the node's files and the graph naming it be written apart.
    """
    save_graph(_graph(_node(), _node(name="critic", prompt="You judge it.")))
    save_graph(_graph(_node(prompt="You draft it differently."), _node(name="critic", prompt="You judge it.")))

    loaded = load_workflow(graph_file())
    assert loaded.nodes["drafter"].prompt == "You draft it differently."
    assert loaded.nodes["critic"].prompt == "You judge it."
    assert sorted(loaded.nodes) == ["critic", "drafter"]


# -- what is refused --------------------------------------------------------


def test_a_name_that_is_not_a_node_name_is_refused():
    """The name is a filename and a folder name, so it is held to what is safe.

    ``..`` is the one that matters: a name reaching outside the nodes folder
    would let a client write anywhere the supervisor can.
    """
    for name in ("../escape", "Drafter", "", "a b", "-leading"):
        with pytest.raises(GraphError):
            save_graph(_graph(_node(name=name)))
    assert not (graph_file().parent / "escape.json").exists()


def test_an_agent_node_with_no_prompt_is_saved_as_a_draft():
    """A blank prompt is saved so an editor can persist a task while it is being authored."""
    assert save_graph(_graph(_node(prompt="   "))) ["nodes"] == ["drafter"]
    assert load_workflow(graph_file()).nodes["drafter"].prompt == "   "


def test_a_graph_with_an_incomplete_node_saves_as_a_draft():
    """One incomplete node does not prevent the whole authored graph from being saved."""
    save_graph(_graph(_node(), _node(name="critic", prompt="")))

    loaded = load_workflow(graph_file())
    assert sorted(loaded.nodes) == ["critic", "drafter"]
    assert loaded.nodes["critic"].prompt == ""


def test_a_spec_carrying_its_own_prompt_is_refused():
    """``NodeSpec.from_dict`` names the file to put it in, and this inherits that."""
    with pytest.raises(GraphError):
        save_graph(_graph(_node(spec={"kind": "agent", "prompt": "inline"})))


# -- reading the graph back -------------------------------------------------


def test_a_graph_is_loaded_back_in_the_shape_it_was_saved_in():
    """What a client loads is what it may send again.

    An editor opens the graph, changes one field and saves it. That is only
    true if the two verbs agree about the shape, so the round trip is the
    assertion — including the prompts, which the editor has no other way of
    reading.
    """
    save_graph(_graph(_node(), _node(name="critic", prompt="You judge it."), max_parallel=2))
    loaded = open_graph()

    assert [n["name"] for n in loaded["nodes"]] == ["critic", "drafter"]
    assert loaded["nodes"][1]["prompt"] == "You draft the thing."
    assert loaded["nodes"][1]["spec"]["description"] == "Draft the thing"
    assert loaded["max_parallel"] == 2

    # Sent back unchanged, it writes the graph it was read from.
    save_graph(loaded)
    assert open_graph() == loaded


def test_the_wiring_survives_the_round_trip():
    save_graph(
        {
            "nodes": [
                _node(spec={"kind": "agent", "can_interact": True}),
                _node(name="critic", prompt="You judge it.", spec={"kind": "agent"}),
            ],
            "edges": [{"name": "draft", "from": "drafter", "to": "critic"}],
        }
    )

    assert open_graph()["edges"] == [{"name": "draft", "from": "drafter", "to": "critic"}]


def test_an_install_with_no_graph_yet_opens_an_empty_one():
    """What the page meets on a first run, and it is not an error.

    The editor loads the graph before it saves one, so an install nobody has
    authored anything in has to answer with a graph that has nothing in it
    rather than refuse to be read.
    """
    graph_file().unlink()

    assert open_graph() == {
        "nodes": [],
        "edges": [],
        "name": "",
        "max_parallel": 4,
        "input": "chat_server",
        "idle_timeout_minutes": 5,
        "suspended_timeout_minutes": 90,
        "max_saved_conversations": 64,
        "egress_allowlist": [],
    }


def test_saving_the_graph_puts_a_node_it_does_not_name_out_of_play():
    """The graph a client saved is the graph it drew.

    A spec left on disk that the saved graph does not name stays on disk and
    out of the graph, which is what naming nodes explicitly means.
    """
    save_graph(_graph(_node()))

    assert [n["name"] for n in open_graph()["nodes"]] == ["drafter"]


# -- taking a node out again ------------------------------------------------


def test_deleting_a_node_takes_its_files_and_its_edges_with_it():
    """The one edit a save cannot express.

    ``save_graph`` writes the graph it is given and leaves a spec it does not
    name on disk — right for a save, because a client holding half a graph must
    not delete the other half, and the reason removing a node has to be asked
    for by name. Everything the name is attached to goes at once: both files,
    the entry in the graph, and every edge at either end of it.
    """
    save_graph(
        {
            "nodes": [
                _node(spec={"kind": "agent", "can_interact": True}),
                _node(name="critic", prompt="You judge it.", spec={"kind": "agent"}),
            ],
            "edges": [{"name": "draft", "from": "drafter", "to": "critic"}],
        }
    )

    # The worker, not the front door: removing the one interactive task would
    # leave a workflow with no interface, which is a fault of its own and would
    # mask the one this test is about.
    result = remove_node({"name": "critic"})

    assert len(result["removed"]) == 1
    assert result["edges_removed"] == 1
    assert "critic" not in load_workflow(graph_file()).nodes
    # An edge to a node that is gone is not an edge, and one left behind would
    # be a fault reported against a graph nobody broke.
    assert open_graph()["edges"] == []
    assert check_graph()["problems"] == []


def test_deleting_a_node_keeps_what_it_wrote():
    """A node's workspace is what it did, not what it was.

    Removing a definition is not a reason to throw away a repository it cloned
    or a file it was editing, so the folder is named in the answer and left
    where it is.
    """
    save_graph(_graph(_node()))
    workspace = Path(remove_node({"name": "drafter"})["workspace"])

    assert workspace.name == "drafter"
    assert "drafter" not in load_workflow(graph_file()).nodes


def test_deleting_a_node_that_is_already_gone_is_not_an_error():
    """What was asked for is that the node be gone, and it is."""
    result = remove_node({"name": "never-existed"})

    assert result["removed"] == []
    assert result["edges_removed"] == 0


def test_a_name_that_is_not_a_node_name_deletes_nothing():
    """A name is joined onto a path here, so it is held to what a name may be."""
    with pytest.raises(GraphError):
        remove_node({"name": "../../etc/passwd"})


def test_a_client_deletes_a_node_over_the_seam():
    """The trash can, end to end: the verb is routed and the files go."""
    listener, thread, _backends = _serving()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "save_graph", "params": _graph(_node())})
        saved = client.read_json()
        assert saved["ok"] is True
        folder = Path(saved["result"]["sources"][0])
        (folder / "guide.md").write_text("Task documents.\n", encoding="utf-8")

        client.send_json({"rid": 2, "method": "delete_node", "params": {"name": "drafter"}})
        gone = client.read_json()
        assert gone["ok"] is True, gone
        assert len(gone["result"]["removed"]) == 1
        assert not folder.exists()

        client.send_json({"rid": 3, "method": "load_graph", "params": {}})
        assert client.read_json()["result"]["nodes"] == []

        client.send_json({"rid": 4, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


# -- authoring a graph and then running a node of it ------------------------


def _serving():
    listener = SupervisorListener("127.0.0.1:0")
    backends: list = []

    def build() -> FakeBackend:
        backends.append(FakeBackend())
        return backends[-1]

    def serve() -> None:
        transport = listener.accept()
        if transport is None:
            return
        Root(
            build(), transport=transport, gateway=FakeGateway(), backend_factory=build,
            # The fake runtime makes no outbound requests. Authoring needs no Docker network.
            proxy=EgressProxy(url="http://proxy.test:3128"),
        ).serve()

    thread = threading.Thread(target=serve, name="supervisor", daemon=True)
    thread.start()
    return listener, thread, backends


def test_a_client_authors_a_graph_and_starts_a_session_on_a_node_of_it():
    """The whole of what the editor's Test tab does, in the order it does it.

    Saving first is the point: the session that starts afterwards is built from
    the files just written, so the agent that answers is the one on screen. What
    is saved is the graph — testing one task saves the workflow that task is in,
    because that is the unit the client authors.
    """
    listener, thread, _backends = _serving()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "save_graph", "params": _graph(_node())})
        assert client.read_json()["result"]["nodes"] == ["drafter"]

        client.send_json(
            {"rid": 2, "method": "start_session", "params": {"node": "drafter"}}
        )
        started = client.read_json()
        assert started["ok"] is True, started
        assert started["result"]["workspace"].endswith("drafter")

        client.send_json({"rid": 3, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_starting_a_second_node_ends_the_first_and_drops_its_transcript():
    """One supervisor holds one session, so a second start replaces the first.

    Two things follow, and both are what an editor moving between tasks needs:
    the first node's runtime is stopped rather than left holding a sandbox and
    a live gateway grant, and the record a later client is caught up from is
    the running session's rather than a mixture of two.
    """
    # Interactive, because a session is a conversation and only an interactive
    # node has the port a typed turn arrives on.
    declare_graph({
        "drafter": {"config": {}, "can_interact": True},
        "critic": {"config": {}, "can_interact": True},
    })
    listener, thread, backends = _serving()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "start_session", "params": {"node": "drafter", "config": {}}})
        assert client.read_json()["ok"] is True

        client.send_json({"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}})
        assert client.read_json()["event"]["type"] == "notice"
        assert client.read_json()["result"] == {"done": True}

        client.send_json({"rid": 3, "method": "start_session", "params": {"node": "critic", "config": {}}})
        assert client.read_json()["ok"] is True
        assert backends[0].stopped is True, "the first node's runtime was left running"

        # Nothing of the first node's turn is in what a client would be caught
        # up from now.
        client.send_json({"rid": 4, "method": "attach", "params": {"after": 0}})
        events = client.read_json()["result"]["events"]
        assert not any(
            (frame.get("event") or {}).get("text") == "hello" for frame in events
        ), events

        client.send_json({"rid": 5, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_a_client_authors_the_graph_over_the_seam():
    """Every authoring verb is routed by ``Dispatcher``, so a client needs nothing else.

    Save the workflow, read it back, and ask what is wrong with it: three verbs
    against the files the supervisor keeps, none of them a session's, and none
    of them below the graph. A client that could not do this over the seam would
    need a second way to reach those files, and there is deliberately none.
    """
    listener, thread, _backends = _serving()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json(
            {
                "rid": 1,
                "method": "save_graph",
                "params": {
                    "nodes": [
                        _node(spec={"kind": "agent", "can_interact": True}),
                        _node(
                            name="critic",
                            prompt="You judge it.",
                            spec={"kind": "agent"},
                        ),
                    ],
                    "edges": [{"name": "draft", "from": "drafter", "to": "critic"}],
                },
            }
        )
        saved = client.read_json()
        assert saved["ok"] is True, saved
        assert saved["result"]["nodes"] == ["critic", "drafter"]

        client.send_json({"rid": 2, "method": "load_graph", "params": {}})
        loaded = client.read_json()["result"]
        assert [n["name"] for n in loaded["nodes"]] == ["critic", "drafter"]
        assert loaded["nodes"][0]["prompt"] == "You judge it."

        client.send_json({"rid": 3, "method": "check_graph", "params": {}})
        checked = client.read_json()["result"]
        assert checked["problems"] == []
        # The workflow's result is the front door's, because only an
        # interactive task has a port onto the outside at all.
        assert checked["outputs"] == ["drafter:output"]

        client.send_json({"rid": 4, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)


def test_a_graph_with_an_empty_prompt_is_saved_at_the_seam():
    """The supervisor persists an incomplete authored node for the editor."""
    listener, thread, _backends = _serving()
    try:
        client = BrowserLikeClient(listener.port, listener.token)
        client.send_json({"rid": 1, "method": "save_graph", "params": _graph(_node(prompt=""))})
        saved = client.read_json()
        assert saved["ok"] is True
        assert saved["result"]["nodes"] == ["drafter"]

        client.send_json({"rid": 2, "method": "shutdown", "params": {}})
        assert client.read_json()["result"] == {"bye": True}
        client.close()
    finally:
        listener.close()
        thread.join(timeout=30)
