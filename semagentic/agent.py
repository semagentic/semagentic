"""Agent loop.

Ties providers + tools + prompt together. The loop:

  1. Build a ``StreamRequest`` from history + tool defs and stream it.
  2. Assemble streamed ``ProviderEvent``s into an assistant ``Message``
     (text, thinking, and complete ``tool_use`` blocks).
  3. Persist the assistant message.
  4. If it contains ``tool_use`` blocks: execute each via the registry,
     persist a user message with the ``tool_result`` blocks, loop to step 1.
  5. Otherwise the turn is done.

A ``max_iterations`` cap prevents runaway tool-call loops, and a
degenerate-loop breaker stops a model that repeats the identical tool call.

``run`` is a generator that yields :class:`AgentEvent`s so the CLI can render
text, tool activity, and results as the turn unfolds.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Iterator, List, Optional

from .errors import ToolError
from .providers import (
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    StreamRequest,
    TextDelta,
    ThinkingDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
    build_provider,
)
from .tools import ToolRegistry
from .types import (
    Message,
    Role,
    Text,
    Thinking,
    ToolResult,
    ToolResultContent,
    ToolUse,
)


# -- events the loop emits to the CLI --------------------------------------

class AgentEvent:
    pass


@dataclass
class TextChunk(AgentEvent):
    text: str


@dataclass
class ThinkingChunk(AgentEvent):
    text: str


@dataclass
class ToolCallEvent(AgentEvent):
    id: str
    name: str
    input: dict


@dataclass
class ToolResultEvent(AgentEvent):
    id: str
    name: str
    output: str
    is_error: bool


@dataclass
class TurnDone(AgentEvent):
    stop_reason: Optional[str]
    usage: Usage


@dataclass
class Notice(AgentEvent):
    text: str


# Approval callback: (tool_name, input_dict) -> bool. Return False to deny.
Approver = Callable[[str, dict], bool]


@dataclass
class Agent:
    provider: Provider
    registry: ToolRegistry
    system: str
    model: str
    max_tokens: int = 8192
    thinking_budget: Optional[int] = None
    temperature: Optional[float] = None
    max_iterations: int = 200
    permissions: str = "ask"
    allowed_tools: Optional[List[str]] = None
    disallowed_tools: Optional[List[str]] = None
    approver: Optional[Approver] = None
    history: List[Message] = field(default_factory=list)

    @staticmethod
    def build(cfg, system: str, registry: ToolRegistry, approver: Optional[Approver] = None) -> "Agent":
        return Agent(
            provider=build_provider(cfg.model, cfg),
            registry=registry,
            system=system,
            model=cfg.model,
            max_tokens=cfg.max_tokens,
            thinking_budget=cfg.thinking_budget,
            temperature=cfg.temperature,
            max_iterations=cfg.max_iterations,
            permissions=cfg.permissions,
            allowed_tools=cfg.allowed_tools,
            disallowed_tools=cfg.disallowed_tools,
            approver=approver,
        )

    # -- public entry ---------------------------------------------------

    def run(self, user_input: str) -> Iterator[AgentEvent]:
        self.history.append(Message.user(user_input))
        yield from self._loop()

    def _loop(self) -> Iterator[AgentEvent]:
        cumulative = Usage()
        last_tool_signature = None
        repeat_count = 0
        effective_max = self.max_iterations if self.max_iterations > 0 else 10**9

        for _ in range(effective_max):
            req = StreamRequest(
                model=self.model,
                messages=list(self.history),
                tools=self.registry.defs(self.allowed_tools, self.disallowed_tools),
                system=self.system,
                max_tokens=self.max_tokens,
                thinking_budget=self.thinking_budget,
                temperature=self.temperature,
            )

            assistant_content, stop_reason, usage = yield from self._stream_and_assemble(req)
            cumulative.accumulate(usage)

            # Persist assistant message.
            self.history.append(Message(role=Role.ASSISTANT, content=assistant_content))

            tool_uses = [b for b in assistant_content if isinstance(b, ToolUse)]
            if not tool_uses:
                yield TurnDone(stop_reason=stop_reason, usage=cumulative)
                return

            # Degenerate-loop breaker: identical tool call repeated.
            sig = json.dumps([(t.name, t.input) for t in tool_uses], sort_keys=True, default=str)
            if sig == last_tool_signature:
                repeat_count += 1
            else:
                repeat_count = 0
                last_tool_signature = sig
            if repeat_count >= 3:
                yield Notice("Stopping: the model repeated the same tool call 3× in a row.")
                yield TurnDone(stop_reason="degenerate_loop", usage=cumulative)
                return

            # Execute each tool call, collect tool_result blocks.
            result_blocks: List[ToolResult] = []
            for tu in tool_uses:
                yield ToolCallEvent(id=tu.id, name=tu.name, input=tu.input)
                content, is_error = self._dispatch(tu)
                result_blocks.append(
                    ToolResult(tool_use_id=tu.id, content=content, is_error=is_error)
                )
                yield ToolResultEvent(
                    id=tu.id, name=tu.name, output=content.to_text(), is_error=is_error
                )

            # Persist tool results as a user message, then loop.
            self.history.append(Message(role=Role.USER, content=list(result_blocks)))

        yield Notice(f"Stopping: hit max_iterations ({self.max_iterations}).")
        yield TurnDone(stop_reason="max_iterations", usage=cumulative)

    # -- streaming assembly --------------------------------------------

    def _stream_and_assemble(self, req: StreamRequest):
        """Consume provider events, streaming text/thinking to the CLI and
        building the final assistant content blocks. Returns
        (content_blocks, stop_reason, usage)."""
        content: List = []
        text_buf: List[str] = []
        think_buf: List[str] = []
        pending_tool = None  # {"id","name","buf":[]}
        stop_reason = None
        usage = Usage()

        def flush_text():
            if text_buf:
                content.append(Text(text="".join(text_buf)))
                text_buf.clear()

        def flush_thinking():
            if think_buf:
                content.append(Thinking(content="".join(think_buf)))
                think_buf.clear()

        def finalize_tool():
            nonlocal pending_tool
            if pending_tool is None:
                return
            raw = "".join(pending_tool["buf"]).strip()
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = {"__raw__": raw}
            content.append(
                ToolUse(id=pending_tool["id"], name=pending_tool["name"], input=parsed)
            )
            pending_tool = None

        for ev in self.provider.stream(req):
            if isinstance(ev, MessageStart):
                continue
            if isinstance(ev, TextDelta):
                finalize_tool()
                text_buf.append(ev.text)
                yield TextChunk(text=ev.text)
            elif isinstance(ev, ThinkingDelta):
                think_buf.append(ev.text)
                yield ThinkingChunk(text=ev.text)
            elif isinstance(ev, ToolUseStart):
                flush_text()
                flush_thinking()
                finalize_tool()
                pending_tool = {"id": ev.id, "name": ev.name, "buf": []}
            elif isinstance(ev, ToolUseDelta):
                if pending_tool is not None:
                    pending_tool["buf"].append(ev.partial_json)
            elif isinstance(ev, ContentBlockStop):
                finalize_tool()
            elif isinstance(ev, MessageStop):
                stop_reason = ev.stop_reason
                if ev.usage is not None:
                    usage = ev.usage

        # End of stream: flush whatever's left.
        finalize_tool()
        flush_text()
        flush_thinking()
        return content, stop_reason, usage

    # -- tool dispatch --------------------------------------------------

    def _dispatch(self, tu: ToolUse):
        tool = self.registry.get(tu.name)
        if tool is None:
            return ToolResultContent.text(f"unknown tool: {tu.name}"), True

        input_dict = tu.input if isinstance(tu.input, dict) else {}

        # Permission gate.
        if self.permissions == "plan" and tool.requires_approval(input_dict):
            return (
                ToolResultContent.text(
                    f"[plan mode] refused to run mutating tool '{tu.name}'."
                ),
                True,
            )
        if self.permissions == "ask" and tool.requires_approval(input_dict):
            approved = self.approver(tu.name, input_dict) if self.approver else False
            if not approved:
                return ToolResultContent.text(f"User denied running '{tu.name}'."), True

        try:
            return tool.call_multimodal(input_dict), False
        except ToolError as e:
            return ToolResultContent.text(str(e)), True
        except Exception as e:  # defensive: surface any tool crash to the model
            return ToolResultContent.text(f"tool '{tu.name}' crashed: {e}"), True
