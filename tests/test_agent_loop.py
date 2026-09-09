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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.agent import Agent, Notice, TextChunk, ToolResultEvent, TurnDone  # noqa: E402
from semagentic.config import (  # noqa: E402
    CONTEXT_COMPACTION,
    CONTEXT_DEFAULT,
    AgentConfig,
    context_mode,
)
from semagentic.runtime.context_manager import ContextManager  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderKind,
    StreamRequest,
    TextDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
    build_provider,
    kind_from_model,
    strip_prefix,
)
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.tools.emit import EmitTool  # noqa: E402
from semagentic.runtime.types import Message, Role, ToolResult, ToolResultContent  # noqa: E402
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import NodeSpec, Port  # noqa: E402


class ScriptedProvider(Provider):
    """Yields a pre-baked sequence of event-lists, one list per streamed
    turn. Lets us drive the loop deterministically."""

    kind = ProviderKind.OLLAMA

    def __init__(self, turns):
        self._turns = list(turns)
        self._i = 0

    def stream(self, req, rid: int):
        turn = self._turns[self._i]
        self._i += 1
        for ev in turn:
            yield ev


class OverflowThenSuccessProvider(Provider):
    """Raises a context-overflow-style provider error once, then succeeds."""

    kind = ProviderKind.OPENAI

    def __init__(self):
        self._calls = 0

    def stream(self, req, rid: int):
        self._calls += 1
        if self._calls == 1:
            raise ProviderError("maximum context length exceeded")
        yield MessageStart(model="fake")
        yield TextDelta(text="Recovered after compaction")
        yield MessageStop(stop_reason="end_turn", usage=Usage(input_tokens=1, output_tokens=1))


class ContextAwareProvider(Provider):
    kind = ProviderKind.OPENAI

    def get_model_max_context(self, model: str, rid: int):
        return 262_144

    def stream(self, req, rid: int):
        yield MessageStart(model="fake")
        yield TextDelta(text="ok")
        yield MessageStop(stop_reason="end_turn", usage=Usage())


def _collect(agent, prompt):
    events = list(agent.run(1, prompt))
    text = "".join(e.text for e in events if isinstance(e, TextChunk))
    tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
    done = [e for e in events if isinstance(e, TurnDone)]
    return text, tool_results, done


def test_write_then_read_cycle():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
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
            approver=lambda _rid, _n, _i: True,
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
        WorkspacePath.set_root(d)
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
            approver=lambda _rid, _n, _i: False,   # deny everything
        )
        _, tool_results, done = _collect(agent, "write a file")
        assert tool_results[0].is_error
        assert "denied" in tool_results[0].output.lower()
        assert not (Path(d) / "x.txt").exists()
        assert done[0].stop_reason == "end_turn"


def test_external_emit_ends_the_turn_without_a_follow_up_completion():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
        spec = NodeSpec(
            name="operator",
            can_interact=True,
            outputs=(Port("triage"), Port("output")),
        )
        registry = ToolRegistry.default()
        registry.register(EmitTool(spec, Mailbox(Path(d), "operator")))
        turns = [[
            MessageStart(model="fake"),
            ToolUseStart(id="emit-1", name="Emit"),
            ToolUseDelta(partial_json='{"port": "output", "content": "Hello"}'),
            ContentBlockStop(),
            MessageStop(stop_reason="tool_use", usage=Usage()),
        ]]
        agent = Agent(
            provider=ScriptedProvider(turns),
            registry=registry,
            system="test",
            model="fake",
            permissions="auto",
        )

        _, tool_results, done = _collect(agent, "hey")

        assert [result.name for result in tool_results] == ["Emit"]
        assert done[0].stop_reason == "end_turn"


def test_sandbox_blocks_escape():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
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
            approver=lambda _rid, _n, _i: True,
        )
        _, tool_results, _ = _collect(agent, "read the password file")
        assert tool_results[0].is_error
        assert "sandbox" in tool_results[0].output.lower()


def test_vllm_prefix_routes_to_openai_provider():
    assert kind_from_model("vllm/Qwen2.5-Coder-32B-Instruct") is ProviderKind.OPENAI
    assert strip_prefix("vllm/Qwen2.5-Coder-32B-Instruct") == "Qwen2.5-Coder-32B-Instruct"
    assert kind_from_model("qwen3.5") is ProviderKind.OLLAMA


def test_sglang_prefix_routes_to_openai_provider():
    """An engine the picker offers has to be an engine the runtime routes.

    Without a rule of its own an `sglang/` id falls through to the local Ollama
    default, which is a request to a server that is not serving it.
    """
    assert kind_from_model("sglang/Qwen3.6-35B-A3B-NVFP4") is ProviderKind.OPENAI
    assert strip_prefix("sglang/Qwen3.6-35B-A3B-NVFP4") == "Qwen3.6-35B-A3B-NVFP4"


def test_a_node_is_dialled_at_the_address_it_names():
    """`base_url` is the node's, which is what lets two nodes differ.

    An engine listens where it was started, so no port can be inferred from a
    prefix: a graph may hold a vLLM on 8000 and an SGLang on 30000, and one
    environment variable cannot be both.
    """
    with mock.patch.dict(os.environ, {}, clear=True):
        here = AgentConfig(model="vllm/Qwen3.6", base_url="http://localhost:8000/v1")
        there = AgentConfig(model="sglang/Qwen3.6", base_url="http://localhost:30000/v1")
        assert build_provider(here.model, here).base_url == "http://localhost:8000/v1"
        assert build_provider(there.model, there).base_url == "http://localhost:30000/v1"

        # The local Ollama provider is addressed the same way.
        ollama = AgentConfig(model="ollama/qwen3.5", base_url="http://otherbox:11434")
        assert build_provider(ollama.model, ollama).base_url == "http://otherbox:11434"


def test_a_node_that_names_no_address_gets_the_providers_own():
    """An empty string is unset: a client clearing a box has named no address,
    not an address of ``""``. Either way the answer is the hosted API, because
    nothing here guesses a port for a server it was never told about.
    """
    for cfg in (AgentConfig(model="vllm/Qwen3.6"), AgentConfig(model="vllm/Qwen3.6", base_url="")):
        assert build_provider(cfg.model, cfg).base_url == "https://api.openai.com/v1"

    cfg = AgentConfig(model="gpt-5.6-luna")
    assert build_provider(cfg.model, cfg).base_url == "https://api.openai.com/v1"


def test_the_shell_cannot_redirect_a_nodes_model_requests(monkeypatch):
    """Where an API key is sent is not something the environment may decide."""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://elsewhere/v1")

    cfg = AgentConfig(model="gpt-5.6-luna")
    assert build_provider(cfg.model, cfg).base_url == "https://api.openai.com/v1"


def test_a_local_address_is_not_forced_on_a_hosted_provider():
    """Anthropic is one hosted service, so a node's address is not its to take."""
    cfg = AgentConfig(model="claude-opus-5", base_url="http://localhost:8000/v1")
    assert build_provider(cfg.model, cfg).kind is ProviderKind.ANTHROPIC


def test_context_overflow_triggers_compaction_and_retry():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
        agent = Agent(
            provider=OverflowThenSuccessProvider(),
            registry=ToolRegistry.default(),
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda _rid, _n, _i: True,
            max_history_messages=10,
            max_history_chars=600,
            context_overflow_retries=1,
        )

        # Seed enough history to ensure compaction has material to drop.
        for i in range(18):
            agent.history.append(
                Message.user(f"old-message-{i}: " + ("x" * 80))
            )

        events = list(agent.run(1, "latest request"))
        text = "".join(e.text for e in events if isinstance(e, TextChunk))
        notices = [e.text for e in events if isinstance(e, Notice)]

        assert "Recovered after compaction" in text
        assert any("overflow" in n.lower() for n in notices)
        assert len(agent.history) < 20
        assert any("[Context manager]" in m.text() for m in agent.history)


def test_compaction_preserves_latest_user_text_turn():
    cm = ContextManager(mode="auto", max_history_messages=8, max_history_chars=1_000)

    history = [Message.user("original user question that must survive")]
    # Simulate many tool-loop turns where later user messages contain only tool results.
    for i in range(20):
        history.append(Message.assistant(f"assistant turn {i}"))
        history.append(
            Message(
                role=Role.USER,
                content=[ToolResult(tool_use_id=f"t{i}", content=ToolResultContent.text("ok"))],
            )
        )

    compacted, removed = cm.compact_history(history, force=True)
    assert removed > 0
    assert any(
        m.role is Role.USER and any(getattr(b, "text", "") == "original user question that must survive" for b in m.content)
        for m in compacted
    )


def test_context_budget_adapts_from_model_metadata():
    agent = Agent(
        provider=ContextAwareProvider(),
        registry=ToolRegistry.default(),
        system="test",
        model="fake",
        permissions="auto",
        approver=lambda _rid, _n, _i: True,
        max_history_chars=120_000,
    )

    events = list(agent.run(1, "hello"))
    notices = [e.text for e in events if isinstance(e, Notice)]
    assert any("adapted history budget" in n for n in notices)
    assert agent.context_manager.max_history_chars > 120_000


if __name__ == "__main__":
    test_write_then_read_cycle()
    test_denied_mutation_is_reported_to_model()
    test_sandbox_blocks_escape()
    test_vllm_prefix_routes_to_openai_provider()
    test_sglang_prefix_routes_to_openai_provider()
    test_a_node_is_dialled_at_the_address_it_names()
    test_a_node_that_names_no_address_keeps_the_install_wide_one()
    test_a_local_address_is_not_forced_on_a_hosted_provider()
    test_context_overflow_triggers_compaction_and_retry()
    test_compaction_preserves_latest_user_text_turn()
    test_context_budget_adapts_from_model_metadata()
    print("all tests passed")


def test_a_node_written_before_these_names_still_compacts():
    """`auto` and `off` were what the two context modes used to be called.

    A node spec is a file the user wrote and nobody migrates it, so the older
    spelling has to keep meaning what it meant. Normalised in `ContextManager`
    itself rather than only where a config is resolved, because every decision
    it makes is one comparison — a mode it did not recognise would read as "not
    compaction" and turn the policy off without saying so.
    """
    assert ContextManager(mode="auto").mode == CONTEXT_COMPACTION
    assert ContextManager(mode="off").mode == CONTEXT_DEFAULT
    assert ContextManager(mode="compaction").mode == CONTEXT_COMPACTION
    assert ContextManager(mode="").mode == CONTEXT_COMPACTION

    cfg = AgentConfig()
    cfg.apply_overrides({"context_management": "auto"})
    assert context_mode(cfg.context_management) == CONTEXT_COMPACTION


def test_thinking_is_one_field_and_not_two():
    """Whether a model reasons and how much are one question, so one field.

    A boolean beside the budget adds no outcome it cannot express — unset is
    the model's own default, ``0`` is none, a positive number is a budget — and
    two fields can disagree: off with a budget of 4096 says two things and
    honours one. This is asserted structurally because that is the shape being
    protected; the behaviour it produces is checked in
    ``tests/test_openai_responses_protocol.py``.
    """
    request = StreamRequest(model="m", messages=[], tools=[], system="")

    assert not hasattr(request, "thinking")
    assert not hasattr(AgentConfig(), "thinking")
    assert "thinking" not in AgentConfig.settable_fields()
    assert AgentConfig().thinking_budget is None


def test_the_new_model_options_are_settable_from_a_spec():
    """What the editor writes into a node's `config` has to land in the config.

    These are the keys the page sends, spelled as `AgentConfig` spells them —
    a settable field is derived from the dataclass, so this is what stands
    between a renamed field and a setting that silently does nothing.
    """
    cfg = AgentConfig()
    assert (cfg.thinking_budget, cfg.max_tokens, cfg.context_management) == (
        None, 8192, CONTEXT_COMPACTION,
    )

    cfg.apply_overrides({"max_tokens": 2048, "thinking_budget": 0, "context_management": "default"})

    assert cfg.max_tokens == 2048
    # Zero rather than absent: the editor's Thinking switch is this field, and
    # off has to be said or the model falls back to its own default.
    assert cfg.thinking_budget == 0
    assert cfg.context_management == CONTEXT_DEFAULT
