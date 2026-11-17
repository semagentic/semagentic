"""Gemini provider — ``POST /v1/interactions`` with SSE streaming.

Translates canonical messages to the Interactions API's steps, streams the
Server-Sent-Events response, and yields canonical ``ProviderEvent``s.

Every request sets ``store: false``. This API stores requests by default, and
the agent loop resends the whole conversation on every call, so the requests
have no need of a copy at Google.

In this mode the API requires each ``thought`` step back as it was received.
A signature appears only on a ``thought`` step, so a ``Thinking`` block carries
all of it. Thinking cannot be turned off on the curated models, and the API has
no temperature setting, so ``StreamRequest.temperature`` is not sent.
"""

from __future__ import annotations

import json
from typing import Iterator, List

from ...constants import GEMINI_BASE_URL
from ..errors import EigenError, ProviderError, error_code
from ..live_providers.gemini import gemini_schema
from ..types import (
    Image,
    ImageBlock,
    Message,
    Role,
    Text,
    TextBlock,
    Thinking,
    ToolResult,
    ToolUse,
)
from . import (
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderEvent,
    ProviderKind,
    StreamRequest,
    THINKING_CAPABILITIES,
    TextDelta,
    ThinkingDelta,
    ThinkingSignatureDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from .requester import HttpRequester

_requester = HttpRequester()


class GeminiProvider(Provider):
    kind = ProviderKind.GOOGLE

    def __init__(self):
        # Authentication is injected by the gateway, never by this adapter.
        self.base_url = GEMINI_BASE_URL

    # -- wire translation ---------------------------------------------------

    def _tools_to_wire(self, tools) -> list:
        wire = []
        for tool in tools:
            declared = {"type": "function", "name": tool.name, "description": tool.description}
            schema = gemini_schema(tool.input_schema or {})
            if schema.get("properties"):
                declared["parameters"] = schema
            wire.append(declared)
        return wire

    def _messages_to_steps(self, messages: List[Message]) -> list:
        steps = []
        # A result names its tool here, and a canonical ToolResult holds only the call's id.
        tool_names = {}
        for m in messages:
            if m.role is Role.SYSTEM:
                continue  # system is passed separately
            if m.role is Role.ASSISTANT:
                for b in m.content:
                    if isinstance(b, Text) and b.text:
                        steps.append({"type": "model_output", "content": [{"type": "text", "text": b.text}]})
                    elif isinstance(b, Thinking) and b.signature and b.provider == self.kind.value:
                        steps.append(_thought_step(b))
                    elif isinstance(b, ToolUse):
                        tool_names[b.id] = b.name
                        steps.append({"type": "function_call", "id": b.id, "name": b.name, "arguments": b.input})
                continue

            for b in m.content:
                if isinstance(b, ToolResult):
                    steps.append(_result_step(b, tool_names.get(b.tool_use_id, "")))
            content = [_content_part(b) for b in m.content if isinstance(b, (Text, Image))]
            if content:
                steps.append({"type": "user_input", "content": content})
        return steps

    def _headers(self) -> dict:
        return {"Accept": "text/event-stream"}

    def _body(self, req: StreamRequest) -> dict:
        generation_config = {"thinking_summaries": "auto"}
        if req.max_tokens:
            generation_config["max_output_tokens"] = req.max_tokens
        thinking_level = _thinking_level(req)
        if thinking_level:
            generation_config["thinking_level"] = thinking_level

        body = {
            "model": req.model,
            "input": self._messages_to_steps(req.messages),
            "stream": True,
            "store": False,
            "generation_config": generation_config,
        }
        if req.system:
            body["system_instruction"] = req.system
        if req.tools:
            body["tools"] = self._tools_to_wire(req.tools)
        return body

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        body = self._body(req)
        usage = Usage()
        stop_reason = None
        finished = False
        called_tool = False
        # What a function_call step started with, sent if no arguments follow it.
        start_arguments = None
        yield MessageStart(model=req.model)

        for line in _requester.post_stream(
            f"{self.base_url}/interactions", self._headers(), body, chunk_timeout=req.chunk_timeout, rid=rid
        ):
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue
            etype = ev.get("event_type")

            if etype == "step.start":
                step = ev.get("step") or {}
                if step.get("type") == "function_call":
                    called_tool = True
                    start_arguments = step.get("arguments")
                    yield ToolUseStart(id=str(step.get("id") or ""), name=str(step.get("name") or ""))
                else:
                    yield from self._step_start_events(step)

            elif etype == "step.delta":
                delta = ev.get("delta") or {}
                arguments = _arguments_in(delta)
                if arguments is not None:
                    start_arguments = None
                    yield ToolUseDelta(partial_json=arguments)
                else:
                    yield from self._delta_events(delta)

            elif etype == "step.stop":
                if start_arguments:
                    yield ToolUseDelta(partial_json=json.dumps(start_arguments))
                start_arguments = None
                yield ContentBlockStop()

            elif etype == "interaction.completed":
                interaction = ev.get("interaction") or {}
                _apply_usage(usage, interaction.get("usage") or {})
                stop_reason = _stop_reason(interaction, called_tool)
                finished = True

            elif etype == "error":
                raise ProviderError(f"gemini stream error: {_error_text(ev.get('error') or {})}", code="providers.gemini.stream_error")

        if not finished:
            raise ProviderError("gemini stream ended before the response finished", code="providers.gemini.stream_ended_before_finished")
        yield MessageStop(stop_reason=stop_reason, usage=usage)

    def _step_start_events(self, step: dict) -> Iterator[ProviderEvent]:
        """What a thought or model_output step already holds when it starts."""
        if step.get("type") == "thought":
            for part in step.get("summary") or []:
                if part.get("text"):
                    yield ThinkingDelta(text=part["text"])
            if step.get("signature"):
                yield ThinkingSignatureDelta(signature=step["signature"], provider=self.kind.value)
        elif step.get("type") == "model_output":
            for part in step.get("content") or []:
                if part.get("text"):
                    yield TextDelta(text=part["text"])

    def _delta_events(self, delta: dict) -> Iterator[ProviderEvent]:
        dtype = delta.get("type")
        if dtype == "text" and delta.get("text"):
            yield TextDelta(text=delta["text"])
        elif dtype == "thought_summary":
            text = (delta.get("content") or {}).get("text")
            if text:
                yield ThinkingDelta(text=text)
        elif dtype == "thought_signature" and delta.get("signature"):
            yield ThinkingSignatureDelta(signature=delta["signature"], provider=self.kind.value)

    def list_models(self, rid: int) -> List[str]:
        try:
            data = _requester.post_json(f"{self.base_url}/models?pageSize=1000", self._headers(), method="GET", rid=rid)
            return sorted(m["name"].removeprefix("models/") for m in data.get("models", []))
        except EigenError as e:
            raise ProviderError(str(e), code=error_code(e)) from e


def _thought_step(block: Thinking) -> dict:
    step = {"type": "thought", "signature": block.signature}
    if block.content:
        step["summary"] = [{"type": "text", "text": block.content}]
    return step


def _result_step(block: ToolResult, name: str) -> dict:
    if block.content.is_blocks():
        result = [_content_part(b) for b in block.content.value if isinstance(b, (TextBlock, ImageBlock))]
    else:
        result = [{"type": "text", "text": block.content.to_text()}]
    step = {"type": "function_result", "name": name, "call_id": block.tool_use_id, "result": result}
    if block.is_error:
        step["is_error"] = True
    return step


def _content_part(block) -> dict:
    if isinstance(block, (Text, TextBlock)):
        return {"type": "text", "text": block.text}
    return {"type": "image", "data": block.source.data, "mime_type": block.source.media_type}


def _thinking_level(req: StreamRequest) -> str | None:
    """The ``thinking_level`` for ``req``, or ``None`` for the model's default.

    A level set on the request is sent as it is. A model in the table must list
    it; any other model is left to the API, which refuses a level the model does
    not have. Without a level, the budget is mapped: the API has levels and no
    token budget, so a positive budget on a model outside the table is the
    nearest low level, and zero is its lowest. Not every model has ``minimal``.
    """
    budget = req.thinking_budget
    capabilities = THINKING_CAPABILITIES.get(req.model)
    if req.thinking_level:
        if budget is not None:
            raise ProviderError(
                f"{req.model} was given both thinking_level and thinking_budget; set one", code="providers.gemini.level_and_budget"
            )
        if capabilities is not None and req.thinking_level not in capabilities.levels:
            raise ProviderError(
                f"{req.model} has no thinking level {req.thinking_level!r}; use one of "
                f"{', '.join(capabilities.levels) or 'none'}", code="providers.gemini.unknown_thinking_level"
            )
        return req.thinking_level
    if budget is None:
        return None
    if capabilities is not None:
        if budget <= 0 and not capabilities.can_disable:
            raise ProviderError(
                f"{req.model} cannot turn thinking off; leave thinking_budget unset", code="providers.gemini.thinking_always_on"
            )
        if budget > 0 and not capabilities.supports_budget:
            raise ProviderError(
                f"{req.model} does not take a numeric thinking budget; leave thinking_budget unset", code="providers.gemini.no_numeric_thinking_budget"
            )
    return "minimal" if budget <= 0 else "low"


def _arguments_in(delta: dict) -> str | None:
    """The piece of a tool call's arguments ``delta`` holds, if that is what it holds.

    Google's pages name this delta two ways: ``arguments_delta`` with ``arguments``,
    and ``arguments`` with ``partial_arguments``.
    """
    if delta.get("type") not in ("arguments_delta", "arguments"):
        return None
    arguments = delta.get("arguments")
    if arguments is None:
        arguments = delta.get("partial_arguments")
    if arguments is None:
        return ""
    return arguments if isinstance(arguments, str) else json.dumps(arguments)


def _stop_reason(interaction: dict, called_tool: bool) -> str:
    status = interaction.get("status")
    if status in ("incomplete", "requires_continuation"):
        return "max_tokens"
    if status in ("completed", "requires_action"):
        return "tool_use" if called_tool else "end_turn"
    detail = _error_text(interaction.get("error") or {})
    raise ProviderError(f"gemini interaction ended as {status}: {detail}", code="providers.gemini.interaction_not_completed")


def _error_text(error: dict) -> str:
    """The provider's own words for a failure, with its code when it gave one."""
    message = str(error.get("message") or "no detail given")
    code = error.get("code")
    return f"{message} ({code})" if code else message


def _apply_usage(usage: Usage, data: dict) -> None:
    # This API counts cached tokens inside ``total_input_tokens`` and thought tokens
    # outside ``total_output_tokens``. The canonical ``Usage`` keeps cached tokens
    # apart and counts reasoning as output, as the Responses API reports them.
    cached = int(data.get("total_cached_tokens") or 0)
    thoughts = int(data.get("total_thought_tokens") or 0)
    usage.input_tokens = int(data.get("total_input_tokens") or 0) - cached
    usage.output_tokens = int(data.get("total_output_tokens") or 0) + thoughts
    usage.cache_read_input_tokens = cached
    usage.reasoning_output_tokens = thoughts
