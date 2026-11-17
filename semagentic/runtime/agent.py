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

``run`` is a generator that yields :class:`AgentEvent`s so a client can render
text, tool activity, and results as the turn unfolds.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterator, List, Optional

from ..config import CONTEXT_COMPACTION, context_mode
from ..graph.spec import EMIT_TOOL
from .context_manager import DEFAULT_HISTORY_CHARS, ContextManager
from .errors import EigenError, GatewayClientError, GatewayLinkError, ProviderError
from .providers import (
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    RedactedThinkingStart,
    StreamRequest,
    TextDelta,
    ThinkingDelta,
    ThinkingSignatureDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
    build_provider,
)
from .gateway_catalog import GatewayToolCatalog
from .gateway_link import GatewayLink
from .tool_media import save_tool_images
from .tools import ToolRegistry
from .types import (
    Message,
    RedactedThinking,
    Role,
    Text,
    Thinking,
    ToolResult,
    ToolResultContent,
    ToolUse,
    ToolDef,
)


# -- events the loop emits to its client -----------------------------------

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
    app: Optional[dict] = None


@dataclass
class TurnDone(AgentEvent):
    stop_reason: Optional[str]
    usage: Usage


@dataclass
class Notice(AgentEvent):
    text: str


# The stop reason of a turn that ended without an answer sent with Emit, after
# the model was reminded once to send one.
SENT_NOTHING = "sent_nothing"

# The stop reason of a response cut off at max_tokens, as every provider reports it.
MAX_TOKENS = "max_tokens"


# Approval callback: (request_id, tool_name, input_dict) -> bool.
# Return False to deny.
Approver = Callable[[int, str, dict], bool]


@dataclass
class Agent:
    provider: Provider
    registry: ToolRegistry
    system: str
    model: str
    max_tokens: int = 32768
    thinking_budget: Optional[int] = None
    thinking_level: Optional[str] = None
    temperature: Optional[float] = None
    max_iterations: int = 200
    stream_chunk_timeout_secs: int = 120
    permissions: str = "ask"
    allowed_tools: Optional[List[str]] = None
    disallowed_tools: Optional[List[str]] = None
    # Credentialed tools, as descriptors only. The runtime advertises them and
    # gates them; the gateway process is the only place they execute.
    gateway_catalog: Optional[GatewayToolCatalog] = None
    # Injected, never constructed here. The agent loop is the part of this
    # process the model steers, so it gets a way to *call* the gateway and no
    # way to start, stop or reconfigure one.
    gateway_link: Optional[GatewayLink] = None
    approver: Optional[Approver] = None
    context_management: str = CONTEXT_COMPACTION
    max_history_messages: int = 80
    # ``None`` until someone sets it: the budget then comes from the model's
    # context window if the provider reports one, else the default.
    max_history_chars: Optional[int] = None
    context_overflow_retries: int = 2
    history: List[Message] = field(default_factory=list)
    context_manager: ContextManager = field(init=False, repr=False)
    _model_context_checked: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        self.context_manager = ContextManager(
            mode=self.context_management,
            max_history_messages=self.max_history_messages,
            max_history_chars=self.max_history_chars or DEFAULT_HISTORY_CHARS,
        )
        if self.gateway_catalog is not None and self.gateway_link is None:
            # Advertising a tool the model can name but this process cannot
            # reach is the silent half-capability failure GatewayCatalogError
            # exists to prevent, one step later in startup.
            raise GatewayLinkError(
                "an agent was given a credentialed-tool catalog but no gateway "
                "link; it would advertise tools it cannot call", code="runtime.agent.agent_given_credentialed_tool"
            )

    @staticmethod
    def build(
        cfg,
        system: str,
        registry: ToolRegistry,
        gateway_catalog: GatewayToolCatalog,
        gateway_link: GatewayLink,
        approver: Optional[Approver] = None,
    ) -> "Agent":
        # The catalog and link are required rather than defaulted: the caller
        # has to have talked to the gateway before it can build an agent, which
        # is what keeps "no catalog" from quietly becoming "no web tools".
        return Agent(
            provider=build_provider(cfg.model, cfg),
            registry=registry,
            gateway_catalog=gateway_catalog,
            gateway_link=gateway_link,
            system=system,
            model=cfg.model,
            max_tokens=cfg.max_tokens,
            thinking_budget=cfg.thinking_budget,
            thinking_level=getattr(cfg, "thinking_level", None),
            temperature=cfg.temperature,
            max_iterations=cfg.max_iterations,
            stream_chunk_timeout_secs=getattr(cfg, "stream_chunk_timeout_secs", 120),
            permissions=cfg.permissions,
            allowed_tools=cfg.allowed_tools,
            disallowed_tools=cfg.disallowed_tools,
            approver=approver,
            context_management=context_mode(getattr(cfg, "context_management", None)),
            max_history_messages=getattr(cfg, "max_history_messages", 80),
            max_history_chars=getattr(cfg, "max_history_chars", None),
            context_overflow_retries=getattr(cfg, "context_overflow_retries", 2),
        )

    # -- public entry ---------------------------------------------------

    def run(self, rid: int, user_input: str) -> Iterator[AgentEvent]:
        self.history.append(Message.user(user_input))
        yield from self._loop(rid)

    def _loop(self, rid: int) -> Iterator[AgentEvent]:
        cumulative = Usage()
        last_tool_signature = None
        repeat_count = 0
        effective_max = self.max_iterations if self.max_iterations > 0 else 10**9
        overflow_retries = 0
        # Whether this turn has already reminded the model to answer with Emit.
        asked_to_emit = False

        for _ in range(effective_max):
            budget_notice = self._maybe_adapt_context_budget_from_model_metadata(rid)
            if budget_notice:
                yield Notice(budget_notice)

            self.context_manager.mode = self.context_management
            removed_history, removed_for_size = self.context_manager.compact_history(
                self.history, force=False
            )
            if removed_for_size:
                self.history = removed_history
            
            if removed_for_size:
                yield Notice(
                    f"Context manager compacted {removed_for_size} old messages to keep history within limits."
                )

            req = StreamRequest(
                model=self.model,
                messages=list(self.history),
                tools=self._tool_defs(),
                system=self.system,
                max_tokens=self.max_tokens,
                thinking_budget=self.thinking_budget,
                thinking_level=self.thinking_level,
                temperature=self.temperature,
                chunk_timeout=self.stream_chunk_timeout_secs or None,
                tool_required=bool(self._emit_ports()),
            )

            try:
                assistant_content, stop_reason, usage = yield from self._stream_and_assemble(req, rid)
                overflow_retries = 0
            except ProviderError as e:
                if (
                    self.context_management == CONTEXT_COMPACTION
                    and self.context_manager.looks_like_context_overflow(str(e))
                    and overflow_retries < self.context_overflow_retries
                ):
                    removed_history, removed_for_overflow = self.context_manager.compact_history(
                        self.history, force=True
                    )
                    if removed_for_overflow:
                        self.history = removed_history
                        overflow_retries += 1
                        yield Notice(
                            "Provider reported context overflow; compacted history and retrying."
                        )
                        continue
                raise

            cumulative.accumulate(usage)

            # Persist assistant message.
            self.history.append(Message(role=Role.ASSISTANT, content=assistant_content))

            tool_uses = [b for b in assistant_content if isinstance(b, ToolUse)]
            if not tool_uses:
                ports = self._emit_ports()
                if ports and stop_reason == MAX_TOKENS:
                    # The model was stopped before it could call Emit, not
                    # unwilling to. A reminder is answered under the same
                    # limit, so the turn ends here with the limit named.
                    yield Notice(f"The response reached the output limit of {self.max_tokens} "
                                 "tokens before it called Emit, so nothing was sent.")
                    yield TurnDone(stop_reason=MAX_TOKENS, usage=cumulative)
                    return
                if ports and not asked_to_emit:
                    # A node answers every message it is given, and only an
                    # Emit is an answer: text written as a reply reaches nobody,
                    # however clearly the model was told. It is reminded once,
                    # which a server that caches the prompt answers without
                    # reading the conversation again.
                    asked_to_emit = True
                    self.history.append(Message.user(_unanswered_prompt(ports)))
                    yield Notice("The response did not call Emit, so nothing was sent. "
                                 "Reminding the model to answer with Emit.")
                    continue
                if ports:
                    yield Notice("Finished without answering: the response after the reminder "
                                 "did not call Emit either.")
                    yield TurnDone(stop_reason=SENT_NOTHING, usage=cumulative)
                    return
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

            # Execute the tool calls, collect tool_result blocks. Calls that are
            # safe to overlap run together; results are reported in the order
            # the model asked for them.
            result_blocks: List[ToolResult] = []
            turn_ended = False
            for group in self._call_groups(tool_uses):
                for tu in group:
                    yield ToolCallEvent(id=tu.id, name=tu.name, input=tu.input)
                for tu, (content, is_error) in zip(group, self._dispatch_group(rid, group)):
                    result_blocks.append(
                        ToolResult(tool_use_id=tu.id, content=content, is_error=is_error)
                    )
                    yield ToolResultEvent(
                        id=tu.id, name=tu.name, output=content.to_text(), is_error=is_error, app=content.app
                    )
                    content.app = None
                    tool = self.registry.get(tu.name)
                    if tool is not None and not is_error and tool.ends_turn(tu.input):
                        turn_ended = True

            # Persist tool results whether the next model call happens now or
            # after a later incoming message.
            self.history.append(Message(role=Role.USER, content=list(result_blocks)))
            if turn_ended:
                yield TurnDone(stop_reason="end_turn", usage=cumulative)
                return

        yield Notice(f"Stopping: hit max_iterations ({self.max_iterations}).")
        yield TurnDone(stop_reason="max_iterations", usage=cumulative)

    def _maybe_adapt_context_budget_from_model_metadata(self, rid: int) -> str | None:
        if self._model_context_checked:
            return None
        self._model_context_checked = True
        if self.context_management != CONTEXT_COMPACTION:
            return None
        # A budget someone set is theirs, and the model's size does not move it.
        if self.max_history_chars is not None:
            return None

        max_ctx = self.provider.get_model_max_context(self.model, rid)
        if not isinstance(max_ctx, int) or max_ctx <= 0:
            return None

        before = self.context_manager.max_history_chars
        after = self.context_manager.apply_model_context_budget(
            max_ctx,
            response_tokens_reserve=self.max_tokens,
        )
        if after > before:
            return (
                "Context manager adapted history budget from model metadata "
                f"(max_context={max_ctx} tokens, max_history_chars={after})."
            )
        return None

    # -- streaming assembly --------------------------------------------

    def _stream_and_assemble(self, req: StreamRequest, rid: int):
        """Consume provider events, streaming text/thinking to the client and
        building the final assistant content blocks. Returns
        (content_blocks, stop_reason, usage)."""
        content: List = []
        text_buf: List[str] = []
        think_buf: List[str] = []
        signature_buf: List[str] = []
        signature_provider = None
        pending_tool = None  # {"id","name","buf":[]}
        stop_reason = None
        usage = Usage()

        def flush_text():
            if text_buf:
                content.append(Text(text="".join(text_buf)))
                text_buf.clear()

        def flush_thinking():
            nonlocal signature_provider
            if think_buf or signature_buf:
                content.append(Thinking(
                    content="".join(think_buf),
                    signature="".join(signature_buf) if signature_buf else None,
                    provider=signature_provider,
                ))
                think_buf.clear()
                signature_buf.clear()
                signature_provider = None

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

        for ev in self.provider.stream(req, rid):
            if isinstance(ev, MessageStart):
                continue
            if isinstance(ev, TextDelta):
                finalize_tool()
                text_buf.append(ev.text)
                yield TextChunk(text=ev.text)
            elif isinstance(ev, ThinkingDelta):
                flush_text()
                think_buf.append(ev.text)
                yield ThinkingChunk(text=ev.text)
            elif isinstance(ev, ThinkingSignatureDelta):
                signature_buf.append(ev.signature)
                signature_provider = ev.provider
            elif isinstance(ev, RedactedThinkingStart):
                flush_text()
                flush_thinking()
                finalize_tool()
                content.append(RedactedThinking(data=ev.data))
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
                flush_text()
                flush_thinking()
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

    def _emit_ports(self) -> List[str]:
        """The output ports this agent answers on with Emit.

        Empty when it cannot call Emit, which is a node with no output ports:
        there, a reply is all there is.
        """
        emit = self.registry.get(EMIT_TOOL)
        if emit is None or EMIT_TOOL not in {tool.name for tool in self._tool_defs()}:
            return []
        return list(emit.spec.output_names())

    def _tool_defs(self) -> List[ToolDef]:
        defs = self.registry.defs(self.allowed_tools, self.disallowed_tools)
        if self.gateway_catalog is not None:
            defs.extend(self.gateway_catalog.defs(self.allowed_tools, self.disallowed_tools))
        return defs

    def tool_names(self) -> List[str]:
        """What this agent can call, which is what a status reply reports.

        Filtered by this agent's own grants, the same as :meth:`_tool_defs`: a
        name here that the model could not actually call would be a status reply
        describing some other agent.
        """
        names = list(self.registry.names(self.allowed_tools, self.disallowed_tools))
        if self.gateway_catalog is not None:
            names.extend(
                self.gateway_catalog.names(self.allowed_tools, self.disallowed_tools)
            )
        # Preserve order while deduplicating.
        return list(dict.fromkeys(names))

    def _runs_alongside(self, tu: ToolUse) -> bool:
        """Whether this call may run at the same time as its neighbours.

        Only a tool that declares itself safe to (read-only, no shared state),
        and only when it will not stop to ask for approval: an approval is a
        question put to a person, and they are asked one at a time.
        """
        if tu.name not in self.tool_names():
            return False
        input_dict = tu.input if isinstance(tu.input, dict) else {}
        tool = self.registry.get(tu.name)
        if tool is not None:
            return tool.parallelizable() and not tool.requires_approval(input_dict)
        descriptor = self.gateway_catalog.get(tu.name) if self.gateway_catalog is not None else None
        if descriptor is not None:
            return descriptor.parallelizable and not self.gateway_catalog.requires_approval(
                tu.name, input_dict
            )
        return False

    def _call_groups(self, tool_uses: List[ToolUse]) -> List[List[ToolUse]]:
        """The calls in the order asked, with each run of overlap-safe calls as one group.

        Any other call is a group of its own, so a call that changes something
        still happens after everything asked before it and before everything
        asked after it.
        """
        groups: List[List[ToolUse]] = []
        for tu in tool_uses:
            if self._runs_alongside(tu) and groups and self._runs_alongside(groups[-1][0]):
                groups[-1].append(tu)
            else:
                groups.append([tu])
        return groups

    def _dispatch_group(self, rid: int, group: List[ToolUse]) -> list:
        """Run a group's calls, together when there is more than one."""
        if len(group) == 1:
            return [self._dispatch(rid, group[0])]
        with ThreadPoolExecutor(max_workers=len(group), thread_name_prefix="tool") as pool:
            futures = [pool.submit(self._dispatch, rid, tu) for tu in group]
            return [future.result() for future in futures]

    def asks_approval(self, name: str, input_dict: dict) -> bool:
        """Whether calling ``name`` with this input would stop to ask a person."""
        if self.permissions != "ask":
            return False
        tool = self.registry.get(name)
        if tool is not None:
            return tool.requires_approval(input_dict)
        catalog = self.gateway_catalog
        return (
            catalog is not None
            and catalog.requires_approval(name, input_dict)
            and not catalog.preapproved(name)
        )

    def can_run_unattended(self, name: str, input_dict: dict) -> bool:
        """Whether calling ``name`` with this input would run with no person there to ask.

        Not if ``plan`` would refuse it, or if it would stop to ask.
        """
        if self.permissions == "plan":
            tool = self.registry.get(name)
            if tool is not None:
                return not tool.requires_approval(input_dict)
            catalog = self.gateway_catalog
            return catalog is None or not catalog.requires_approval(name, input_dict)
        return not self.asks_approval(name, input_dict)

    def _dispatch(self, rid: int, tu: ToolUse):
        input_dict = tu.input if isinstance(tu.input, dict) else {}

        # What this node was told it has is what it may call. Checked here and
        # not only where the tool definitions are built, because a model can name
        # a tool it was never offered — which is not hypothetical, it is how a
        # node with no use for the web reaches the web. Answered as a tool error
        # so the model can carry on and do the thing it was asked to do; a grant
        # it does not have is not a reason to end its turn, let alone the
        # conversation.
        if tu.name not in self.tool_names():
            known = self.registry.get(tu.name) is not None or (
                self.gateway_catalog is not None and self.gateway_catalog.has(tu.name)
            )
            if known:
                return (
                    ToolResultContent.text(
                        f"'{tu.name}' is not one of this node's tools. It has: "
                        + (", ".join(self.tool_names()) or "none")
                    ),
                    True,
                )
            return ToolResultContent.text(f"unknown tool: {tu.name}"), True

        # ``workspace_tool`` can only ever come from ``self.registry``, so the
        # in-process call below can only ever run a workspace tool. Credentialed
        # tools resolve to a descriptor with no ``call`` on it — there is no
        # branch here that could execute one locally.
        workspace_tool = self.registry.get(tu.name)
        if workspace_tool is not None:
            needs_approval = workspace_tool.requires_approval(input_dict)
        elif self.gateway_catalog is not None and self.gateway_catalog.has(tu.name):
            needs_approval = self.gateway_catalog.requires_approval(tu.name, input_dict)
        else:
            return ToolResultContent.text(f"unknown tool: {tu.name}"), True

        # Permission gate.
        if self.permissions == "plan" and needs_approval:
            return (
                ToolResultContent.text(
                    f"[plan mode] refused to run mutating tool '{tu.name}'."
                ),
                True,
            )
        if self.asks_approval(tu.name, input_dict):
            approved = self.approver(rid, tu.name, input_dict) if self.approver else False
            if not approved:
                return ToolResultContent.text(f"User denied running '{tu.name}'."), True

        try:
            if workspace_tool is not None:
                return workspace_tool.call_multimodal(input_dict), False
            # __post_init__ rejects a catalog without a link, and the branch
            # above proved this name is in the catalog, so there is no
            # "construct one now" fallback to write here — which is the point.
            content = self.gateway_link.invoke(rid, tu.name, input_dict)
            return save_tool_images(content, tu.name, EMIT_TOOL in self.tool_names()), False
        except EigenError as e:
            if not e.recoverable:
                raise
            if isinstance(e, GatewayClientError):
                return ToolResultContent.text(f"gateway error: {e}"), True
            return ToolResultContent.text(str(e)), True
        # Anything else is an unknown error. It is deliberately NOT caught here:
        # handing the model "tool X crashed: <internal detail>" and continuing
        # the loop turns a fatal into a recoverable one and leaks our internals
        # into the context window. It propagates to the supervisor's fatal
        # boundary, which tears the process down in an orderly fashion.

    # There is deliberately no ``close``. The agent owns no process: the
    # gateway belongs to the supervisor, and the registry's tools are ordinary
    # objects. Session teardown is the runtime server's job, not the loop's.


def _unanswered_prompt(ports: List[str]) -> str:
    """What the model is told when a response of its called no tool, Emit included."""
    names = ", ".join(f"`{name}`" for name in ports)
    return (
        "Nothing you wrote has been sent: only a message passed to Emit is delivered. Every "
        "message you are given needs an answer, even when the answer is that you have nothing "
        f"to add. Call Emit with one of your output ports ({names}) as `port` and your whole "
        "answer as `content`."
    )
