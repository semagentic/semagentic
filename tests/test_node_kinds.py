"""A node is usually an agent, and does not have to be.

A python function the user wrote — or had a coding agent write offline — is a
node too. What makes that work is that the two kinds differ only in what runs:
same workspace, same inbox and outbox, same session, same events. These tests
run a function node through the real runtime, and hold the tool an agent node
produces its output with.

Calling a tool is not a kind of node. It is what an agent does inside its turn,
so it is reached through the agent loop and not through the graph.

The runtime is driven directly rather than through a backend, because what is
under test is what happens inside the sandbox.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.graph.envelope import Envelope  # noqa: E402
from semagentic.graph.layout import inbox_dir, outbox_dir, prepare_workspace  # noqa: E402
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import NodeSpec  # noqa: E402
from semagentic.runtime.errors import GraphError, ToolError  # noqa: E402
from semagentic.runtime.server import RuntimeServer  # noqa: E402
from semagentic.runtime.tools.emit import EmitTool  # noqa: E402
from support import RunningGateway, SESSION_ID, TOKEN  # noqa: E402


def _no_approval(rid, name, input_dict):
    return False


def _prepare(tmp_path, name, **spec):
    """A node's workspace, and its mailbox, laid out as the supervisor would."""
    prompt = spec.pop("prompt", "")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    workspace = prepare_workspace(tmp_path / name, node)
    return node, workspace, Mailbox(workspace, name)


def _run(workspace, gateway, prompt: str = ""):
    """Start a session on that workspace and run one turn, returning its events."""
    runtime = RuntimeServer()
    cfg = AgentConfig(working_dir=str(workspace), permissions="auto")
    runtime.start_session(cfg, _no_approval, gateway.link, rid=1)
    try:
        return list(runtime.run_turn(1, prompt)), runtime
    finally:
        pass


# -- what a node is asked to do ---------------------------------------------


def test_a_node_with_an_output_port_is_asked_to_produce_on_it(tmp_path):
    """The turn carries what arrived and where the answer goes."""
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "critic", inputs=["draft"], outputs=["verdict"], prompt="You judge it."
    )
    mailbox.deliver(Envelope.new("drafter", "out", 1, text="the draft"), "draft")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "the draft" in turn
    assert "Produce your result with the Emit tool on:" in turn
    assert "- verdict" in turn
    assert "Do the work this node is for, then produce your result" in turn


def test_a_task_is_told_it_will_run_again(tmp_path):
    """Without this a turn looks like the only one a task will get.

    An agent that cannot know it will be run again has to do everything it can
    in the turn it has — answer a question it cannot yet answer, and hand work
    onward in the same breath as asking for what that work needs.
    """
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "operator", can_interact=True, prompt="You take the call."
    )
    mailbox.deliver(Envelope.new("user", "input", 1, text="my microwave sparks"), "input")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "will run you again" in turn
    assert "If you emitted nothing at all, nothing is lost" in turn
    # Not "produce your result", which would contradict waiting: a task that has
    # asked a question has nothing to say until it is answered.
    assert "then produce your result with the Emit tool" not in turn


def test_the_ways_a_turn_ends_are_not_written_as_things_to_emit(tmp_path):
    """A task read them as ports and tried to emit on one.

    A short capitalised name in a list beside a list of ports reads as another
    port. The endings are described rather than named, and the one that involves
    no tool says so.
    """
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "operator", can_interact=True, prompt="You take the call."
    )
    mailbox.deliver(Envelope.new("user", "input", 1, text="hello"), "input")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "They are not things to do" in turn
    assert "There is no tool for this and nothing to emit" in turn
    for named in ("**Answered**", "**Delegated**", "**Waiting**"):
        assert named not in turn


def test_an_interactive_task_is_told_that_speech_is_an_emit(tmp_path):
    """Otherwise it writes the reply as ordinary text, which reaches nobody.

    A reply written outside the tool reads exactly like a reply, so nothing
    about the turn shows the task that it went nowhere. It is told twice
    because the two are different facts: that emitting is what reaches the
    counterpart, and which port does it.
    """
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "operator", can_interact=True, prompt="You take the call."
    )
    mailbox.deliver(Envelope.new("user", "input", 1, text="i want your manager"), "input")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "what you say in your own message does not reach them" in turn
    assert "Emit tool on 'result'" in turn
    assert "what you say in your own message reaches nobody" in turn


def test_the_inbox_paths_are_named_as_something_to_read(tmp_path):
    """A bare path reads as a naming convention rather than an affordance.

    A task shown only where a message arrived completed the pattern in the
    wrong direction and wrote a file to send its reply, in a mailbox nobody
    harvests. The paths are for reading a message the preview cut short, and
    the briefing has to say so where they appear.
    """
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "operator", can_interact=True, prompt="You take the call.",
        inputs=["input"], outputs=["result"],
    )
    mailbox.deliver(Envelope.new("user", "input", 1, text="hello"), "input")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "for the Read tool" in turn
    assert "produced with Emit, never by writing a file" in turn
    # And the path itself is still there, or a message longer than the preview
    # could not be read at all.
    assert "inbox/input/" in turn


def test_a_task_is_told_which_of_its_ports_come_back_to_it(tmp_path):
    """A connection that goes away and one that comes round read the same in a
    spec. Which it is decides whether dispatching work starts a loop."""
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "operator", prompt="p",
        inputs=["conclude"],
        outputs=[{"name": "triage", "returns": ["conclude"]}],
    )
    mailbox.deliver(Envelope.new("triage", "conclude", 1, text="category 3"), "conclude")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "comes back to you on 'conclude'" in turn


def test_a_node_with_no_output_port_is_still_told_to_work(tmp_path):
    """A graph run passes an empty prompt, so the turn is all a node is asked.

    The last node of a chain is the one with nothing downstream, and a node
    handed its inbox and no instruction has nothing to answer with but the text
    it was given — which reads as the node ignoring its objective.
    """
    from semagentic.runtime.nodes import AgentNode

    node, workspace, mailbox = _prepare(
        tmp_path, "reader", inputs=["draft"], prompt="You summarise it."
    )
    mailbox.deliver(Envelope.new("drafter", "out", 1, text="the draft"), "draft")

    turn = AgentNode(node, mailbox, agent=None)._turn("")

    assert "the draft" in turn
    assert "Do the work this node is for." in turn
    assert "Emit" not in turn


# -- function nodes ---------------------------------------------------------

SCORE_FN = '''
def score(inputs):
    """Count the drafts and say how long each is — a node with no model in it."""
    drafts = inputs["draft"]
    return {"score": str(sum(len(d["text"]) for d in drafts))}
'''


def test_a_function_node_runs_its_own_code_and_emits_what_it_returns(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/score.py:score",
        inputs=["draft"], outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "score.py").write_text(SCORE_FN, encoding="utf-8")
    mailbox.deliver(Envelope.new("researcher", "draft", 1, text="12345"), "draft")

    gw = RunningGateway()
    try:
        events, _ = _run(workspace, gw)
    finally:
        gw.close(rid=0)

    (produced,) = mailbox.outbox("score")
    assert produced.text == "5"
    # The same events an agent node's turn produces, so one renderer serves both.
    assert [e["type"] for e in events] == ["tool_call", "tool_result", "turn_done"]
    assert events[0]["name"] == "fn/score.py:score"


def test_a_function_node_with_one_output_may_return_the_value_itself(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go", outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text("def go(inputs):\n    return 'plain'\n", encoding="utf-8")

    gw = RunningGateway()
    try:
        _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert [e.text for e in mailbox.outbox("score")] == ["plain"]


def test_a_function_node_returning_something_that_is_not_text_writes_json(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go", outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text(
        "def go(inputs):\n    return {'score': {'n': 3}}\n", encoding="utf-8"
    )

    gw = RunningGateway()
    try:
        _run(workspace, gw)
    finally:
        gw.close(rid=0)

    (produced,) = mailbox.outbox("score")
    assert json.loads(produced.text) == {"n": 3}
    assert produced.content_type == "application/json"


def test_a_function_that_raises_fails_its_node_and_says_why(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go", outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text(
        "def go(inputs):\n    raise ValueError('bad data')\n", encoding="utf-8"
    )

    gw = RunningGateway()
    try:
        with pytest.raises(GraphError) as excinfo:
            _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert "bad data" in str(excinfo.value)
    assert "scorer" in str(excinfo.value)


def test_a_function_node_cannot_load_code_from_outside_its_workspace(tmp_path):
    """Its entrypoint is a path, and every path a node names is checked."""
    outside = tmp_path / "outside.py"
    outside.write_text("def go(inputs):\n    return 'escaped'\n", encoding="utf-8")
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint=f"{outside}:go", outputs=["score"],
    )

    gw = RunningGateway()
    try:
        with pytest.raises(Exception) as excinfo:
            _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert "escape" in str(excinfo.value) or "outside" in str(excinfo.value)
    assert mailbox.outbox("score") == []


def test_a_function_node_returning_a_port_it_does_not_have_is_refused(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go", outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text(
        "def go(inputs):\n    return {'nonesuch': 'x'}\n", encoding="utf-8"
    )

    gw = RunningGateway()
    try:
        with pytest.raises(GraphError) as excinfo:
            _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert "nonesuch" in str(excinfo.value)


def test_a_function_node_is_given_its_inputs_as_plain_data(tmp_path):
    """Code written for one of these imports nothing from this project."""
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go",
        inputs=["draft"], outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text(
        "import json\n"
        "def go(inputs):\n"
        "    return json.dumps(sorted(inputs['draft'][0]))\n",
        encoding="utf-8",
    )
    mailbox.deliver(Envelope.new("researcher", "draft", 1, text="hi"), "draft")

    gw = RunningGateway()
    try:
        _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert json.loads(mailbox.outbox("score")[0].text) == [
        "content_type", "id", "node", "port", "text"
    ]


# -- required inputs --------------------------------------------------------

def test_a_node_runs_on_whatever_it_was_given(tmp_path):
    """Whether a node has enough to work on is the supervisor's question.

    Firing is decided where the wiring is known, and a sandbox knows only its own
    workspace. A node handed an empty inbox runs and produces nothing, which is
    an ordinary outcome rather than a refusal.
    """
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go",
        inputs=["draft"], outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text(
        "def go(inputs):\n    return {'score': str(len(inputs.get('draft') or []))}\n",
        encoding="utf-8",
    )

    gw = RunningGateway()
    try:
        _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert [mailbox.text_of(e, "score", box=outbox_dir) for e in mailbox.outbox("score")] == ["0"]


def test_an_input_that_is_not_required_may_be_empty(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "scorer", kind="function", entrypoint="fn/f.py:go",
        inputs=[{"name": "hint", "required": False}], outputs=["score"],
    )
    (workspace / "fn").mkdir()
    (workspace / "fn" / "f.py").write_text("def go(inputs):\n    return 'ran'\n", encoding="utf-8")

    gw = RunningGateway()
    try:
        _run(workspace, gw)
    finally:
        gw.close(rid=0)

    assert [e.text for e in mailbox.outbox("score")] == ["ran"]


# -- what an agent node produces its output with ----------------------------

def test_emit_writes_an_envelope_on_a_declared_port(tmp_path):
    node, workspace, mailbox = _prepare(tmp_path, "researcher", prompt="p", outputs=["draft"])
    tool = EmitTool(node, mailbox)

    tool.call({"port": "draft", "content": "the answer", "content_type": "text/markdown"})

    (produced,) = mailbox.outbox("draft")
    assert produced.text == "the answer"
    assert produced.content_type == "text/markdown"
    assert produced.node == "researcher"


def test_emit_refuses_a_port_the_node_does_not_have(tmp_path):
    """A wrong port is a tool error the model reads and corrects, rather than a
    message that goes nowhere and a consumer that waits for it."""
    node, workspace, mailbox = _prepare(tmp_path, "researcher", prompt="p", outputs=["draft"])
    tool = EmitTool(node, mailbox)

    with pytest.raises(ToolError) as excinfo:
        tool.call({"port": "review", "content": "x"})

    assert "review" in str(excinfo.value)
    assert "draft" in str(excinfo.value)   # and what it could have named


def test_emit_names_the_ports_in_what_the_model_is_shown(tmp_path):
    node, workspace, mailbox = _prepare(
        tmp_path, "researcher", prompt="p",
        outputs=[{"name": "draft", "description": "the section"}],
    )
    tool = EmitTool(node, mailbox)

    assert "draft" in tool.description
    assert "the section" in tool.description
    assert tool.input_schema()["properties"]["port"]["enum"] == ["draft"]


def test_emitting_twice_produces_two_messages_a_reader_can_order(tmp_path):
    node, workspace, mailbox = _prepare(tmp_path, "researcher", prompt="p", outputs=["draft"])
    tool = EmitTool(node, mailbox)

    tool.call({"port": "draft", "content": "first"})
    tool.call({"port": "draft", "content": "second"})

    assert [e.text for e in mailbox.outbox("draft")] == ["first", "second"]


def test_a_node_with_no_output_ports_is_given_no_emit_tool(tmp_path):
    """Advertising a tool with nothing to produce on would be a tool that fails."""
    node, workspace, mailbox = _prepare(tmp_path, "sink", prompt="p", inputs=[{"name": "x", "required": False}])

    gw = RunningGateway()
    try:
        runtime = RuntimeServer()
        runtime.start_session(
            AgentConfig(working_dir=str(workspace), model="gpt-4o"), _no_approval, gw.link, rid=1
        )
        names = runtime.registry.names()
    finally:
        gw.close(rid=0)

    assert "Emit" not in names


def test_a_node_with_output_ports_is_given_one(tmp_path):
    node, workspace, mailbox = _prepare(tmp_path, "researcher", prompt="p", outputs=["draft"])

    gw = RunningGateway()
    try:
        runtime = RuntimeServer()
        runtime.start_session(
            AgentConfig(working_dir=str(workspace), model="gpt-4o"), _no_approval, gw.link, rid=1
        )
        names = runtime.registry.names()
        status = runtime.status()
    finally:
        gw.close(rid=0)

    assert "Emit" in names
    assert status.node == "researcher"
    assert status.kind == "agent"
