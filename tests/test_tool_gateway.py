"""Gateway catalog and runtime dispatch tests.

The process boundary these tests exist to protect is asserted separately, in
``test_secret_process_boundary.py``.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.agent import Agent, TextChunk, ToolResultEvent, TurnDone  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    GatewayCatalogError,
    GatewayClientError,
    SecretStoreError,
)
from semagentic.runtime.gateway_catalog import (  # noqa: E402
    GatewayToolCatalog,
    GatewayToolDescriptor,
)
from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderKind,
    TextDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.types import ToolResultContent  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402


class ScriptedProvider(Provider):
    kind = ProviderKind.OLLAMA

    def __init__(self, turns):
        self._turns = list(turns)
        self._i = 0

    def stream(self, req, rid: int):
        turn = self._turns[self._i]
        self._i += 1
        for ev in turn:
            yield ev


class StubGatewayLink:
    def __init__(self, tools=None, error=None):
        self.calls = []
        self._tools = tools
        self._error = error

    def describe(self, rid: int):
        self.calls.append((rid, "describe", {}))
        if self._error is not None:
            raise self._error
        return self._tools

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        self.calls.append((rid, tool_name, input_dict))
        return ToolResultContent.text(f"gateway:{input_dict.get('message', '')}")

    # No ``close``: the runtime's view of the gateway does not have one, so a
    # stub that offered it would let a test pass that production cannot.


def _echo_catalog() -> GatewayToolCatalog:
    return GatewayToolCatalog(
        [
            GatewayToolDescriptor(
                name="GatewayEcho",
                description="Echoes a message from the gateway.",
                input_schema={"type": "object", "properties": {"message": {"type": "string"}}},
            )
        ]
    )


def _collect(agent, prompt):
    events = list(agent.run(1, prompt))
    text = "".join(e.text for e in events if isinstance(e, TextChunk))
    tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
    done = [e for e in events if isinstance(e, TurnDone)]
    return text, tool_results, done


def test_default_registry_keeps_workspace_tools_only():
    names = ToolRegistry.default().names()
    assert "ReadFiles" in names
    assert "WriteFiles" in names
    assert "WebSearch" not in names
    assert "WebFetch" not in names


def test_runtime_registry_cannot_build_the_credentialed_registry():
    # The removed helper is what dragged semagentic.secrets into this process.
    assert not hasattr(ToolRegistry, "gateway_default")


def test_catalog_exposes_defs_and_names_for_the_model():
    catalog = _echo_catalog()
    assert catalog.names() == ["GatewayEcho"]
    assert catalog.has("GatewayEcho")
    assert not catalog.has("Nope")

    defs = catalog.defs()
    assert [d.name for d in defs] == ["GatewayEcho"]
    assert defs[0].input_schema["type"] == "object"

    assert catalog.defs(allowed=["ReadFiles"]) == []
    assert catalog.defs(disallowed=["GatewayEcho"]) == []


def test_catalog_descriptors_cannot_be_executed_in_process():
    descriptor = _echo_catalog().get("GatewayEcho")
    assert not hasattr(descriptor, "call")
    assert not hasattr(descriptor, "call_multimodal")


def test_empty_catalog_is_rejected():
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog([])
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog.from_wire([])


def test_catalog_from_wire_rejects_malformed_rows():
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog.from_wire({"name": "GatewayEcho"})  # not a list
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog.from_wire([{"description": "d", "input_schema": {}}])  # no name
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog.from_wire([{"name": "X", "input_schema": {}}])  # no description
    with pytest.raises(GatewayCatalogError):
        GatewayToolCatalog.from_wire([{"name": "X", "description": "d"}])  # no schema


def test_catalog_fetch_round_trips_wire_rows():
    client = StubGatewayLink(
        tools=[
            {
                "name": "WebSearch",
                "description": "Search the web.",
                "input_schema": {"type": "object", "properties": {}},
                "requires_approval": True,
                "parallelizable": True,
            }
        ]
    )
    catalog = GatewayToolCatalog.fetch(client, rid=7)
    assert catalog.names() == ["WebSearch"]
    assert catalog.requires_approval("WebSearch", {}) is True
    assert catalog.preapproved("WebSearch") is False
    assert catalog.get("WebSearch").parallelizable is True
    # The turn that asked is carried down to the gateway, not invented there.
    assert client.calls == [(7, "describe", {})]


def test_catalog_fetch_wraps_a_known_transport_failure():
    client = StubGatewayLink(error=GatewayClientError("worker stopped unexpectedly"))
    with pytest.raises(GatewayCatalogError) as excinfo:
        GatewayToolCatalog.fetch(client, rid=2)
    assert "worker stopped unexpectedly" in str(excinfo.value)
    # Recoverable on its own, but not when it means the session cannot start.
    assert excinfo.value.recoverable is False


def test_catalog_fetch_lets_an_unknown_failure_through_untouched():
    # Translating it would dress an unknown error as a known one. It belongs at
    # the fatal boundary, as itself.
    client = StubGatewayLink(error=RuntimeError("something nobody declared"))
    with pytest.raises(RuntimeError):
        GatewayToolCatalog.fetch(client, rid=3)


def test_catalog_fetch_preserves_secret_store_failure():
    # SecretStoreError carries its own fatal wire code; wrapping it would lose
    # the "your keychain is broken" message the CLI shows.
    client = StubGatewayLink(error=SecretStoreError("keychain access failed"))
    with pytest.raises(SecretStoreError):
        GatewayToolCatalog.fetch(client, rid=4)


def test_agent_dispatches_gateway_tool_when_workspace_registry_does_not_own_it():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
        turns = [
            [
                MessageStart(model="fake"),
                ToolUseStart(id="t1", name="GatewayEcho"),
                ToolUseDelta(partial_json='{"message": "hello"}'),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage()),
            ],
            [
                MessageStart(model="fake"),
                TextDelta(text="done"),
                MessageStop(stop_reason="end_turn", usage=Usage()),
            ],
        ]

        stub_client = StubGatewayLink()
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=ToolRegistry.default(),
            gateway_catalog=_echo_catalog(),
            gateway_link=stub_client,
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda _rid, _n, _i: True,
        )

        text, tool_results, done = _collect(agent, "call the gateway tool")

        assert text == "done"
        assert [tr.name for tr in tool_results] == ["GatewayEcho"]
        assert tool_results[0].output == "gateway:hello"
        assert not tool_results[0].is_error
        assert stub_client.calls == [(1, "GatewayEcho", {"message": "hello"})]
        assert done[0].stop_reason == "end_turn"


def _gated_agent(permissions: str, *, preapproved: bool, asked: list) -> tuple[Agent, StubGatewayLink]:
    """An agent with one gateway tool that needs approval, and an approver that says no."""
    catalog = GatewayToolCatalog([
        GatewayToolDescriptor(
            name="GatewayEcho", description="d", input_schema={"type": "object"},
            requires_approval=True, preapproved=preapproved,
        )
    ])
    turns = [
        [MessageStart(model="fake"), ToolUseStart(id="t1", name="GatewayEcho"),
         ToolUseDelta(partial_json='{"message": "hello"}'), ContentBlockStop(),
         MessageStop(stop_reason="tool_use", usage=Usage())],
        [MessageStart(model="fake"), TextDelta(text="done"), MessageStop(stop_reason="end_turn", usage=Usage())],
    ]
    link = StubGatewayLink()
    agent = Agent(
        provider=ScriptedProvider(turns),
        registry=ToolRegistry.default(),
        gateway_catalog=catalog,
        gateway_link=link,
        system="test",
        model="fake",
        permissions=permissions,
        approver=lambda _rid, name, _input: asked.append(name) or False,
    )
    return agent, link


def test_ask_mode_runs_a_preapproved_tool_without_asking():
    asked = []
    agent, link = _gated_agent("ask", preapproved=True, asked=asked)

    _, tool_results, _ = _collect(agent, "go")

    assert not tool_results[0].is_error
    assert link.calls == [(1, "GatewayEcho", {"message": "hello"})]
    assert asked == []


def test_ask_mode_asks_before_a_tool_that_was_not_preapproved():
    asked = []
    agent, link = _gated_agent("ask", preapproved=False, asked=asked)

    _, tool_results, _ = _collect(agent, "go")

    assert tool_results[0].is_error
    assert link.calls == []
    assert asked == ["GatewayEcho"]


def test_auto_mode_runs_a_tool_without_asking():
    asked = []
    agent, link = _gated_agent("auto", preapproved=False, asked=asked)

    _, tool_results, _ = _collect(agent, "go")

    assert not tool_results[0].is_error
    assert link.calls == [(1, "GatewayEcho", {"message": "hello"})]
    assert asked == []


def test_overlap_safe_calls_in_one_response_run_together():
    """Three searches asked for at once take about as long as one.

    Their calls are reported first and their results after, in the order the
    model asked. A call that is not overlap-safe waits for them.
    """
    import threading
    import time

    from semagentic.runtime.agent import ToolCallEvent

    class SlowLink(StubGatewayLink):
        def __init__(self):
            super().__init__()
            self.running = 0
            self.peak = 0
            self._count = threading.Lock()

        def invoke(self, rid, tool_name, input_dict):
            with self._count:
                self.running += 1
                self.peak = max(self.peak, self.running)
            time.sleep(0.2)
            with self._count:
                self.running -= 1
            return super().invoke(rid, tool_name, input_dict)

    catalog = GatewayToolCatalog([
        GatewayToolDescriptor(name="Search", description="d", input_schema={"type": "object"}, parallelizable=True),
        GatewayToolDescriptor(name="Post", description="d", input_schema={"type": "object"}),
    ])

    def use(i, name):
        return [ToolUseStart(id=f"t{i}", name=name), ToolUseDelta(partial_json='{"message": "%d"}' % i), ContentBlockStop()]

    turns = [
        [MessageStart(model="fake"), *use(1, "Search"), *use(2, "Search"), *use(3, "Search"), *use(4, "Post"),
         MessageStop(stop_reason="tool_use", usage=Usage())],
        [MessageStart(model="fake"), TextDelta(text="done"), MessageStop(stop_reason="end_turn", usage=Usage())],
    ]
    link = SlowLink()
    agent = Agent(
        provider=ScriptedProvider(turns),
        registry=ToolRegistry.default(),
        gateway_catalog=catalog,
        gateway_link=link,
        system="test",
        model="fake",
        permissions="auto",
    )

    started = time.monotonic()
    events = list(agent.run(1, "go"))
    elapsed = time.monotonic() - started

    order = [(type(e).__name__, e.id) for e in events if isinstance(e, (ToolCallEvent, ToolResultEvent))]
    assert order == [
        ("ToolCallEvent", "t1"), ("ToolCallEvent", "t2"), ("ToolCallEvent", "t3"),
        ("ToolResultEvent", "t1"), ("ToolResultEvent", "t2"), ("ToolResultEvent", "t3"),
        ("ToolCallEvent", "t4"), ("ToolResultEvent", "t4"),
    ]
    assert link.peak == 3
    assert sorted(input_dict["message"] for _rid, _name, input_dict in link.calls) == ["1", "2", "3", "4"]
    # Three at once and one after: two sleeps' worth, where one at a time is four.
    assert elapsed < 0.6


def test_what_a_node_is_told_it_has_is_what_it_is_given():
    """The briefing and the API offer are one list, so they cannot disagree.

    A system prompt naming a tool the provider was never offered is an
    invitation to call it, and a refusal the model has no way to understand.
    """
    agent = Agent(
        provider=ScriptedProvider([]),
        registry=ToolRegistry.default(),
        gateway_catalog=_echo_catalog(),
        gateway_link=StubGatewayLink(),
        system="test",
        model="fake",
        permissions="auto",
        allowed_tools=["ReadFiles"],
    )

    assert agent.tool_names() == ["ReadFiles"]
    assert [d.name for d in agent._tool_defs()] == agent.tool_names()


def test_the_granted_list_is_taken_literally():
    """``Emit`` is a name on the list like any other, with nothing added behind it.

    What a workflow file says a task may call is what it may call. An `Emit` the
    runtime slipped in would make the file describe something other than what
    runs; a task that needs one is given one where the file is written, and
    `GraphSpec.problems` reports a task left without it.
    """
    from semagentic.graph.spec import NodeSpec, Port
    from semagentic.runtime.tools.emit import EmitTool

    spec = NodeSpec.from_dict("talker", {"kind": "agent"})
    spec.outputs = (Port(name="out", description="somewhere"),)
    registry = ToolRegistry.default()
    registry.register(EmitTool(spec, None))

    assert registry.names(["Emit"]) == ["Emit"]
    assert registry.names(["ReadFiles", "Emit"]) == ["ReadFiles", "Emit"]
    assert registry.names([]) == []
    assert "Emit" not in registry.names(None, ["Emit"])


def test_a_tool_a_node_was_not_granted_does_not_run():
    """The grant is enforced where the call happens, not only where it is offered.

    A model can name a tool it was never advertised — that is how a node with no
    use for the web reaches the web. Filtering the definitions it is sent is the
    hint; this is the rule.
    """
    from semagentic.runtime.types import ToolUse

    agent = Agent(
        provider=ScriptedProvider([]),
        registry=ToolRegistry.default(),
        gateway_catalog=_echo_catalog(),
        gateway_link=StubGatewayLink(),
        system="test",
        model="fake",
        permissions="auto",
        allowed_tools=[],
    )

    content, is_error = agent._dispatch(1, ToolUse(id="t", name="ListFiles", input={"path": "."}))
    assert is_error
    text = str(content.to_wire())
    assert "not one of this node's tools" in text
    assert "\n" not in text, "a refusal must not be a directory listing"

    # Recoverable, so the turn carries on and the node can still do its job.
    content, is_error = agent._dispatch(1, ToolUse(id="t", name="Nope", input={}))
    assert is_error and "unknown tool" in str(content.to_wire())


def test_a_granted_tool_still_runs(tmp_path):
    """The gate refuses what was not granted and nothing else."""
    from semagentic.runtime.types import ToolUse

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    WorkspacePath.set_root(tmp_path)
    agent = Agent(
        provider=ScriptedProvider([]),
        registry=ToolRegistry.default(),
        gateway_link=StubGatewayLink(),
        system="test",
        model="fake",
        permissions="auto",
        allowed_tools=["ListFiles"],
    )

    content, is_error = agent._dispatch(1, ToolUse(id="t", name="ListFiles", input={"path": "."}))
    assert not is_error
    assert "a.txt" in str(content.to_wire())


def test_agent_advertises_workspace_and_gateway_tools_together():
    agent = Agent(
        provider=ScriptedProvider([]),
        registry=ToolRegistry.default(),
        gateway_catalog=_echo_catalog(),
        gateway_link=StubGatewayLink(),
        system="test",
        model="fake",
        permissions="auto",
    )
    names = agent.tool_names()
    assert "ReadFiles" in names
    assert "GatewayEcho" in names


if __name__ == "__main__":
    test_default_registry_keeps_workspace_tools_only()
    test_runtime_registry_cannot_build_the_credentialed_registry()
    test_catalog_exposes_defs_and_names_for_the_model()
    test_agent_dispatches_gateway_tool_when_workspace_registry_does_not_own_it()
    print("all tests passed")
