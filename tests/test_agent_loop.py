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

from semagentic.runtime.agent import MAX_TOKENS, SENT_NOTHING, Agent, Notice, TextChunk, ToolResultEvent, TurnDone  # noqa: E402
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
    ThinkingDelta,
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
from semagentic.runtime.types import Message, Role, ToolResult, ToolResultContent, ToolUse  # noqa: E402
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


class RecordingProvider(ScriptedProvider):
    """A scripted provider that keeps each request it is given."""

    def __init__(self, turns):
        super().__init__(turns)
        self.requests = []

    def stream(self, req, rid: int):
        self.requests.append(req)
        yield from super().stream(req, rid)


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


def test_asks_approval_says_what_dispatch_would_do():
    def agent(permissions):
        return Agent(
            provider=ScriptedProvider([]),
            registry=ToolRegistry.default(),
            system="test",
            model="fake",
            permissions=permissions,
        )

    assert agent("ask").asks_approval("Write", {}) is True
    assert agent("ask").asks_approval("Read", {}) is False
    assert agent("plan").asks_approval("Write", {}) is False
    assert agent("auto").asks_approval("Write", {}) is False


def test_an_emit_on_any_port_ends_the_turn_without_a_follow_up_completion():
    """Outward or to another task: either way the turn ends with the Emit.

    The provider is scripted for one completion, so a follow-up request would
    fail the test by running out of turns.
    """
    for port in ("output", "triage"):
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
                ToolUseDelta(partial_json='{"port": "%s", "content": "Hello"}' % port),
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

            assert [result.name for result in tool_results] == ["Emit"], port
            assert done[0].stop_reason == "end_turn", port


def test_a_local_address_is_not_forced_on_a_hosted_provider():
    """Anthropic is one hosted service, so a node's address is not its to take."""
    cfg = AgentConfig(model="claude-opus-5-5", base_url="http://localhost:8000/v1")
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


def test_compaction_never_separates_a_tool_call_from_its_result():
    """A provider rejects a tool result whose call is not in the request.

    Every size here makes a different cut: the first split, the cut made room
    for the preserved user turn, and the secondary pass that drops by size.
    """
    def history(pairs: int) -> list:
        messages = [Message.user("# Inputs\n\nfacts on the game, please")]
        for i in range(pairs):
            messages.append(Message(role=Role.ASSISTANT, content=[
                ToolUse(id=f"a{i}", name="WebFetch", input={"url": f"https://x/{i}"}),
                ToolUse(id=f"b{i}", name="WebSearch", input={"query": f"q{i}"}),
            ]))
            messages.append(Message(role=Role.USER, content=[
                ToolResult(tool_use_id=f"a{i}", content=ToolResultContent.text("page " * 40)),
                ToolResult(tool_use_id=f"b{i}", content=ToolResultContent.text("hit " * 40)),
            ]))
        return messages

    for pairs in range(2, 20):
        for max_chars in (4_000, 8_000, 1_000_000):
            for force in (False, True):
                cm = ContextManager(mode="compaction", max_history_messages=8, max_history_chars=max_chars)
                compacted, _ = cm.compact_history(history(pairs), force=force)
                called, answered = set(), set()
                for m in compacted:
                    for b in m.content:
                        if isinstance(b, ToolUse):
                            called.add(b.id)
                        elif isinstance(b, ToolResult):
                            assert b.tool_use_id in called, (pairs, max_chars, force, b.tool_use_id)
                            answered.add(b.tool_use_id)
                assert called == answered, (pairs, max_chars, force)


def test_context_budget_adapts_from_model_metadata_only_when_unset():
    def agent(max_history_chars):
        return Agent(
            provider=ContextAwareProvider(),
            registry=ToolRegistry.default(),
            system="test",
            model="fake",
            permissions="auto",
            approver=lambda _rid, _n, _i: True,
            max_history_chars=max_history_chars,
        )

    unset = agent(None)
    notices = [e.text for e in unset.run(1, "hello") if isinstance(e, Notice)]
    assert any("adapted history budget" in n for n in notices)
    assert unset.context_manager.max_history_chars > 120_000

    # A budget the user set is used as given, whatever the model reports.
    chosen = agent(50_000)
    notices = [e.text for e in chosen.run(1, "hello") if isinstance(e, Notice)]
    assert not any("adapted history budget" in n for n in notices)
    assert chosen.context_manager.max_history_chars == 50_000


if __name__ == "__main__":
    test_write_then_read_cycle()
    test_denied_mutation_is_reported_to_model()
    test_sandbox_blocks_escape()
    test_vllm_prefix_routes_to_openai_provider()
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
        None, 32768, CONTEXT_COMPACTION,
    )

    cfg.apply_overrides({"max_tokens": 2048, "thinking_budget": 0, "context_management": "default"})

    assert cfg.max_tokens == 2048
    # Zero rather than absent: the editor's Thinking switch is this field, and
    # off has to be said or the model falls back to its own default.
    assert cfg.thinking_budget == 0
    assert cfg.context_management == CONTEXT_DEFAULT


def _reply(text: str) -> list:
    return [MessageStart(model="fake"), TextDelta(text=text), MessageStop(stop_reason="end_turn", usage=Usage())]


def _emit(port: str, content: str) -> list:
    return [
        MessageStart(model="fake"),
        ToolUseStart(id="emit-1", name="Emit"),
        ToolUseDelta(partial_json='{"port": "%s", "content": "%s"}' % (port, content)),
        ContentBlockStop(),
        MessageStop(stop_reason="tool_use", usage=Usage()),
    ]


def _planner(d: str, turns: list) -> Agent:
    """A task whose one output port leads to another task, as a trip planner's `plan` does."""
    WorkspacePath.set_root(d)
    spec = NodeSpec(name="planner", outputs=(Port("plan"),))
    registry = ToolRegistry.default()
    registry.register(EmitTool(spec, Mailbox(Path(d), "planner")))
    return Agent(provider=ScriptedProvider(turns), registry=registry, system="test", model="fake",
                 permissions="auto")


def test_a_task_with_an_output_port_requires_a_tool_call():
    with tempfile.TemporaryDirectory() as d:
        provider = RecordingProvider([_emit("plan", "# The balanced plan")])
        agent = _planner(d, [])
        agent.provider = provider

        list(agent.run(1, "plan a trip"))

        assert [req.tool_required for req in provider.requests] == [True]


def test_a_task_with_no_output_port_can_answer_in_text():
    provider = RecordingProvider([_reply("done")])
    agent = Agent(provider=provider, registry=ToolRegistry.default(), system="test", model="fake",
                  permissions="auto")

    list(agent.run(1, "hello"))

    assert [req.tool_required for req in provider.requests] == [False]


def test_a_reply_written_outside_emit_is_asked_for_once_and_then_sent():
    with tempfile.TemporaryDirectory() as d:
        agent = _planner(d, [_reply("# The balanced plan"), _emit("plan", "# The balanced plan")])

        events = list(agent.run(1, "plan a trip"))

        notices = [e.text for e in events if isinstance(e, Notice)]
        assert any("nothing was sent" in text for text in notices)
        asked = agent.history[2]
        assert asked.role.value == "user" and "`plan`" in asked.content[0].text
        assert "needs an answer" in asked.content[0].text
        assert [e.name for e in events if isinstance(e, ToolResultEvent)] == ["Emit"]
        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == ["end_turn"]


def test_a_reply_written_outside_emit_twice_ends_the_turn_as_sent_nothing():
    with tempfile.TemporaryDirectory() as d:
        agent = _planner(d, [_reply("# The plan"), _reply("Here it is again: # The plan")])

        events = list(agent.run(1, "plan a trip"))

        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == [SENT_NOTHING]
        assert any("without answering" in e.text for e in events if isinstance(e, Notice))


def test_a_response_with_nothing_in_it_is_reminded_to_answer_too():
    with tempfile.TemporaryDirectory() as d:
        agent = _planner(d, [_reply(""), _emit("plan", "Nothing to add to the plan.")])

        events = list(agent.run(1, "anything new?"))

        assert [e.name for e in events if isinstance(e, ToolResultEvent)] == ["Emit"]
        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == ["end_turn"]


def test_saying_nothing_after_the_reminder_is_finishing_without_an_answer():
    with tempfile.TemporaryDirectory() as d:
        agent = _planner(d, [_reply("Nothing new to report."), _reply("")])

        events = list(agent.run(1, "anything?"))

        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == [SENT_NOTHING]


def test_a_response_cut_off_at_max_tokens_ends_the_turn_without_a_reminder():
    with tempfile.TemporaryDirectory() as d:
        cut_off = [MessageStart(model="fake"), ThinkingDelta(text="Let me plan the route..."),
                   MessageStop(stop_reason="max_tokens", usage=Usage())]
        provider = ScriptedProvider([cut_off, _emit("plan", "never reached")])
        agent = _planner(d, [])
        agent.provider = provider

        events = list(agent.run(1, "plan a trip"))

        assert provider._i == 1
        assert len(agent.history) == 2
        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == [MAX_TOKENS]


def test_a_task_with_no_output_ports_is_not_asked_to_emit():
    with tempfile.TemporaryDirectory() as d:
        WorkspacePath.set_root(d)
        agent = Agent(provider=ScriptedProvider([_reply("All done.")]), registry=ToolRegistry.default(),
                      system="test", model="fake", permissions="auto")

        events = list(agent.run(1, "hi"))

        assert [e.stop_reason for e in events if isinstance(e, TurnDone)] == ["end_turn"]
        assert not [e for e in events if isinstance(e, Notice)]
