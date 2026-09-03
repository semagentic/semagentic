"""Handing the user from one node to the next.

An edge carries work between two nodes that never run together; a handoff
carries the *user* as well, and it is decided in the middle of a turn by the
node holding them. These tests are about that difference: what the supervisor
does with the event, what refuses it, and what survives the move.

Nothing here reaches a real runtime. The event a handoff is made of is one the
backend yields, so a scripted backend is enough to make one — and what is being
asserted is the supervisor's half in every case.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from semagentic.graph.layout import inbox_dir  # noqa: E402
from semagentic.supervisor.dispatcher import HANDOFF_PORT  # noqa: E402
from semagentic.supervisor.server import Supervisor  # noqa: E402
from semagentic.supervisor.workspace import node_workspace  # noqa: E402
from support import declare_graph  # noqa: E402
from test_supervisor_transport import FakeBackend, FakeGateway, ScriptedTransport  # noqa: E402


class HandoffBackend(FakeBackend):
    """A backend whose first turn hands the user on, and whose later ones do not.

    One handoff rather than one per turn: carrying it out restarts the session
    on the target node, and a backend that asked again would hand the user
    round the graph forever.
    """

    def __init__(self, target: str, work_state=None):
        super().__init__()
        self.target = target
        self.work_state = work_state
        self.handed = False

    def run_turn(self, rid: int, prompt: str):
        self.prompts.append(prompt)
        yield {"type": "notice", "text": "turn"}
        if self.handed:
            return
        self.handed = True
        yield {
            "type": "user_handoff",
            "target_node": self.target,
            "work_state": self.work_state,
        }


def _two_nodes(**target_spec) -> None:
    declare_graph({"greeter": {}, "expert": dict(target_spec)})


def _events(transport, rid: int) -> list:
    return [f["event"] for f in transport.sent if f.get("rid") == rid and f.get("type") == "event"]


def _run(backend, node: str = "greeter"):
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": node, "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown", "params": {}},
        ]
    )
    Supervisor(backend, transport=transport, gateway=FakeGateway()).serve()
    return transport


def test_a_handoff_moves_the_session_to_the_named_node():
    _two_nodes()
    backend = HandoffBackend("expert")

    transport = _run(backend)

    assert [e["type"] for e in _events(transport, 2)] == ["notice", "context_switch"]
    switch = _events(transport, 2)[-1]
    assert switch["from_node"] == "greeter"
    assert switch["to_node"] == "expert"


def test_the_agents_request_is_not_shown_to_the_client():
    """A handoff is the supervisor's to act on, not the client's to draw.

    The client is told a ``context_switch`` happened, which is a different
    statement from the agent having said it should — one is a fact about the
    session and the other is a request that had still to be refused or met.
    """
    _two_nodes()

    transport = _run(HandoffBackend("expert"))

    assert not any(e["type"] == "user_handoff" for e in _events(transport, 2))


def test_the_work_arrives_in_the_targets_inbox():
    _two_nodes()

    _run(HandoffBackend("expert", work_state={"topic": "turbines"}))

    delivered = sorted(inbox_dir(node_workspace("expert"), HANDOFF_PORT).glob("*.json"))
    assert len(delivered) == 1

    import json

    envelope = json.loads(delivered[0].read_text(encoding="utf-8"))
    assert envelope["from"] == {"node": "greeter", "port": HANDOFF_PORT}
    assert envelope["meta"]["from"] == "greeter"
    assert envelope["meta"]["work_state"] == {"topic": "turbines"}


def test_the_targets_context_policy_travels_with_the_delivery():
    """Read off the target's spec, never sent by the source.

    A node given a narrow prompt should not be widened by whoever hands to it,
    so how much of the conversation arrives is the receiving node's to say.
    """
    _two_nodes(context_sharing="summary")

    _run(HandoffBackend("expert"))

    import json

    delivered = sorted(inbox_dir(node_workspace("expert"), HANDOFF_PORT).glob("*.json"))
    envelope = json.loads(delivered[0].read_text(encoding="utf-8"))
    assert envelope["meta"]["context_sharing"] == "summary"


def test_a_node_that_does_not_take_users_refuses_the_handoff():
    _two_nodes(can_interact=False)
    backend = HandoffBackend("expert")

    transport = _run(backend)

    events = _events(transport, 2)
    assert [e["type"] for e in events] == ["notice", "notice"]
    assert "does not take users" in events[-1]["text"]
    # And the session is where it was: nothing was delivered, and the node the
    # user is talking to did not change.
    assert not inbox_dir(node_workspace("expert"), HANDOFF_PORT).exists()


def test_a_target_the_graph_does_not_name_refuses_the_handoff():
    """Refused and said, rather than raised.

    A handoff that failed is a turn that ended somewhere. Letting the error out
    would end the session over an agent naming a node that is not there.
    """
    _two_nodes()

    transport = _run(HandoffBackend("nobody"))

    events = _events(transport, 2)
    assert events[-1]["type"] == "notice"
    assert "nobody" in events[-1]["text"]
    assert transport.sent[-1] == {"rid": 3, "type": "result", "ok": True, "result": {"bye": True}}


def test_a_handoff_in_an_interactive_session_ends_it():
    """The interactive node is a graph of one, so there is nowhere to move to.

    Recorded as the end of the session rather than refused, so a prompt tested
    on its own and then run in a graph does not need the agent to behave
    differently in the two.
    """
    declare_graph({"greeter": {}})

    transport = _run(HandoffBackend("greeter"), node="")

    events = _events(transport, 2)
    assert events[-1] == {"type": "session_ended", "reason": "handoff"}


def test_the_user_keeps_their_identity_across_the_move():
    """One person's traversal of a graph is one thread in the log.

    The gateway credential is deliberately not kept with it: the node now
    running is a different sandbox with a different grant.
    """
    _two_nodes()
    gateway = FakeGateway()
    transport = ScriptedTransport(
        [
            {"rid": 1, "method": "start_session", "params": {"node": "greeter", "config": {}}},
            {"rid": 2, "method": "run_turn", "params": {"prompt": "hello"}},
            {"rid": 3, "method": "shutdown", "params": {}},
        ]
    )
    supervisor = Supervisor(HandoffBackend("expert"), transport=transport, gateway=gateway)
    supervisor.serve()

    session = supervisor.dispatcher.session
    assert session.node_history == ["greeter", "expert"]
    assert session.user_id is not None
    # Two registrations, two different session ids: the credential does not
    # survive the move even though the user does.
    assert len(gateway.sessions) == 2
    assert gateway.sessions[0][0] != gateway.sessions[1][0]
