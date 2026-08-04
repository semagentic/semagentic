"""Gateway registry and runtime tests."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.agent import Agent, TextChunk, ToolResultEvent, TurnDone  # noqa: E402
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
from semagentic.runtime.tools import Tool, ToolRegistry  # noqa: E402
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


class GatewayEchoTool(Tool):
    name = "GatewayEcho"
    description = "Echoes a message from the gateway registry."

    def call(self, input: dict) -> str:
        return f"gateway:{input.get('message', '')}"


class StubGatewayClient:
    def __init__(self):
        self.calls = []

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        self.calls.append((rid, tool_name, input_dict))
        return ToolResultContent.text(f"gateway:{input_dict.get('message', '')}")

    def close(self) -> None:
        pass


def _collect(agent, prompt):
    events = list(agent.run(1, prompt))
    text = "".join(e.text for e in events if isinstance(e, TextChunk))
    tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
    done = [e for e in events if isinstance(e, TurnDone)]
    return text, tool_results, done


def test_default_registry_keeps_workspace_tools_only():
    names = ToolRegistry.default().names()
    assert "Read" in names
    assert "Write" in names
    assert "WebSearch" not in names
    assert "WebFetch" not in names


def test_gateway_registry_contains_web_tools():
    names = ToolRegistry.gateway_default().names()
    assert names == ["WebSearch", "WebFetch"]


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

        stub_client = StubGatewayClient()
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=ToolRegistry.default(),
            gateway_registry=ToolRegistry(),
            gateway_client=stub_client,
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda _rid, _n, _i: True,
        )
        agent.gateway_registry.register(GatewayEchoTool())

        text, tool_results, done = _collect(agent, "call the gateway tool")

        assert text == "done"
        assert [tr.name for tr in tool_results] == ["GatewayEcho"]
        assert tool_results[0].output == "gateway:hello"
        assert not tool_results[0].is_error
        assert stub_client.calls == [(1, "GatewayEcho", {"message": "hello"})]
        assert done[0].stop_reason == "end_turn"


if __name__ == "__main__":
    test_default_registry_keeps_workspace_tools_only()
    test_gateway_registry_contains_web_tools()
    test_agent_dispatches_gateway_tool_when_workspace_registry_does_not_own_it()
    print("all tests passed")
