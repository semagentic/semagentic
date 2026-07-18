"""Offline end-to-end test of the agent loop.

Uses a scripted fake ``Provider`` that emits canonical ``ProviderEvent``s, so
we exercise the full assemble → dispatch → tool_result → loop cycle with real
tools (Write, Read) against a temp sandbox — no network, no API key.

Run: ``python -m pytest tests`` or just ``python tests/test_agent_loop.py``.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.agent import Agent, TextChunk, ToolResultEvent, TurnDone  # noqa: E402
from semagentic.providers import (  # noqa: E402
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
from semagentic.sandbox import Sandbox  # noqa: E402
from semagentic.tools import ToolRegistry  # noqa: E402


class ScriptedProvider(Provider):
    """Yields a pre-baked sequence of event-lists, one list per streamed
    turn. Lets us drive the loop deterministically."""

    kind = ProviderKind.OLLAMA

    def __init__(self, turns):
        self._turns = list(turns)
        self._i = 0

    def stream(self, req):
        turn = self._turns[self._i]
        self._i += 1
        for ev in turn:
            yield ev


def _collect(agent, prompt):
    events = list(agent.run(prompt))
    text = "".join(e.text for e in events if isinstance(e, TextChunk))
    tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
    done = [e for e in events if isinstance(e, TurnDone)]
    return text, tool_results, done


def test_write_then_read_cycle():
    with tempfile.TemporaryDirectory() as d:
        Sandbox.set_root(d)
        target = "note.txt"

        # Turn 1: model calls Write, then (turn 2) reads it back, then
        # (turn 3) answers in plain text with no tool call → loop ends.
        turns = [
            [  # turn 1: Write tool_use
                MessageStart(model="fake"),
                ToolUseStart(id="t1", name="Write"),
                ToolUseDelta(
                    partial_json='{"path": "%s", "content": "hello semagentic"}' % target
                ),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage(input_tokens=10, output_tokens=5)),
            ],
            [  # turn 2: Read tool_use
                MessageStart(model="fake"),
                ToolUseStart(id="t2", name="Read"),
                ToolUseDelta(partial_json='{"path": "%s"}' % target),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage(input_tokens=8, output_tokens=4)),
            ],
            [  # turn 3: final text answer, no tools
                MessageStart(model="fake"),
                TextDelta(text="Done. The file says: hello semagentic"),
                MessageStop(stop_reason="end_turn", usage=Usage(input_tokens=6, output_tokens=9)),
            ],
        ]

        registry = ToolRegistry.default()
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=registry,
            system="test",
            model="fake",
            permissions="auto",            # auto-approve Write
            approver=lambda n, i: True,
        )

        text, tool_results, done = _collect(agent, "make a note and read it")

        # The Write actually happened in the sandbox.
        assert (Path(d) / target).read_text() == "hello semagentic"
        # Both tools ran without error.
        assert [tr.name for tr in tool_results] == ["Write", "Read"]
        assert all(not tr.is_error for tr in tool_results)
        # The Read result surfaced the file content back to the loop.
        assert any("hello semagentic" in tr.output for tr in tool_results)
        # Final answer streamed and the turn ended cleanly.
        assert "hello semagentic" in text
        assert done and done[0].stop_reason == "end_turn"
        # Usage accumulated across all three turns (10+8+6 in, 5+4+9 out).
        assert done[0].usage.input_tokens == 24
        assert done[0].usage.output_tokens == 18


def test_denied_mutation_is_reported_to_model():
    with tempfile.TemporaryDirectory() as d:
        Sandbox.set_root(d)
        turns = [
            [
                MessageStart(model="fake"),
                ToolUseStart(id="t1", name="Write"),
                ToolUseDelta(partial_json='{"path": "x.txt", "content": "nope"}'),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage()),
            ],
            [
                MessageStart(model="fake"),
                TextDelta(text="Understood, I won't write it."),
                MessageStop(stop_reason="end_turn", usage=Usage()),
            ],
        ]
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=ToolRegistry.default(),
            system="test",
            model="fake",
            permissions="ask",
            approver=lambda n, i: False,   # deny everything
        )
        _, tool_results, done = _collect(agent, "write a file")
        assert tool_results[0].is_error
        assert "denied" in tool_results[0].output.lower()
        assert not (Path(d) / "x.txt").exists()
        assert done[0].stop_reason == "end_turn"


def test_sandbox_blocks_escape():
    with tempfile.TemporaryDirectory() as d:
        Sandbox.set_root(d)
        turns = [
            [
                MessageStart(model="fake"),
                ToolUseStart(id="t1", name="Read"),
                ToolUseDelta(partial_json='{"path": "/etc/passwd"}'),
                ContentBlockStop(),
                MessageStop(stop_reason="tool_use", usage=Usage()),
            ],
            [
                MessageStart(model="fake"),
                TextDelta(text="blocked"),
                MessageStop(stop_reason="end_turn", usage=Usage()),
            ],
        ]
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=ToolRegistry.default(),
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda n, i: True,
        )
        _, tool_results, _ = _collect(agent, "read the password file")
        assert tool_results[0].is_error
        assert "sandbox" in tool_results[0].output.lower()


if __name__ == "__main__":
    test_write_then_read_cycle()
    test_denied_mutation_is_reported_to_model()
    test_sandbox_blocks_escape()
    print("all tests passed")
