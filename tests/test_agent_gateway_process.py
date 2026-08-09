"""Agent tests for process-backed gateway dispatch."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.runtime.agent import Agent, ToolResultEvent, TurnDone  # noqa: E402
from semagentic.runtime.gateway_catalog import GatewayToolCatalog  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderKind,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.supervisor.gateway_link import SubprocessGatewayLink  # noqa: E402


class FakeKeyring:
    def __init__(self):
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        self.data.pop((service, username), None)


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


def test_agent_websearch_uses_gateway_process_path():
    old = secrets_mod.keyring
    fake = FakeKeyring()
    # Keep keychain keys empty so WebSearch falls back to DDG path and still routes through gateway process.
    secrets_mod.keyring = fake

    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
        turns = [
            [
                MessageStart(model="fake"),
                ToolUseStart(id="t1", name="WebSearch"),
                ToolUseDelta(partial_json='{"query":"x","engine":"ddg","max_results":1}'),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage()),
            ],
            [
                MessageStart(model="fake"),
                MessageStop(stop_reason="end_turn", usage=Usage()),
            ],
        ]

        # The catalog comes from the worker process over the wire — the runtime
        # never builds the credentialed registry itself. The supervisor starts
        # and registers; the agent only ever calls.
        link = SubprocessGatewayLink()
        link.start()
        link.register_session("session-under-test", "token-under-test", rid=0)
        catalog = GatewayToolCatalog.fetch(link, rid=1)
        assert catalog.names() == ["WebSearch", "WebFetch"]

        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=ToolRegistry.default(),
            gateway_catalog=catalog,
            gateway_link=link,
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda _rid, _n, _i: True,
        )

        try:
            events = list(agent.run(1, "search web"))
            results = [e for e in events if isinstance(e, ToolResultEvent)]
            done = [e for e in events if isinstance(e, TurnDone)]
            assert results and results[0].name == "WebSearch"
            assert link.is_running()
            assert link.pid != os.getpid()
            # Network may fail in CI/dev env, but tool invocation must have been attempted and surfaced.
            assert isinstance(results[0].output, str)
            assert done and done[0].stop_reason == "end_turn"
        finally:
            link.close(rid=0)
            secrets_mod.keyring = old


if __name__ == "__main__":
    test_agent_websearch_uses_gateway_process_path()
    print("all tests passed")
