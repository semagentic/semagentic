"""Fireworks provider — open-weight models over ``POST /inference/v1/chat/completions``.

Chat completions is the API on which Fireworks documents sending a model's earlier
reasoning back, as ``reasoning_content`` on each assistant message. Kimi K3 was
trained with that reasoning in its history, and Fireworks says its quality becomes
unstable without it.

  * The address is fixed. The gateway sends this account's key to this host, and a
    task's ``base_url`` box may still hold a local address when an id is typed.
  * The key is ``FIREWORKS_API_KEY``, chosen by the gateway from the host.
  * ``reasoning_history`` is not sent. Its supported values differ by model, and
    leaving it out gives each model its own default.
  * A model's context window is not asked for. See :meth:`get_model_max_context`.
"""

from __future__ import annotations

import json
from typing import Iterator, List

from ...constants import FIREWORKS_BASE_URL
from ..errors import ProviderError
from ..types import (
    Message,
    Role,
    Text,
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
    TextDelta,
    ThinkingDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from .requester import HttpRequester

_requester = HttpRequester()


class FireworksProvider(Provider):
    kind = ProviderKind.FIREWORKS

    def __init__(self):
        self.base_url = FIREWORKS_BASE_URL

    # -- wire translation ---------------------------------------------------

    def _tools_to_wire(self, tools) -> list:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema or {"type": "object", "properties": {}},
                },
            }
            for t in tools
        ]

    def _messages_to_wire(self, messages: List[Message], system: str | None) -> list:
        out = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            if m.role is Role.SYSTEM:
                out.append({"role": "system", "content": m.text()})
            elif m.role is Role.ASSISTANT:
                message = _assistant_to_wire(m)
                if message is not None:
                    out.append(message)
            else:
                # A tool message has to follow the assistant message that made the
                # call, so any text sent alongside the results goes after them.
                for b in m.content:
                    if isinstance(b, ToolResult):
                        out.append({"role": "tool", "tool_call_id": b.tool_use_id, "content": b.content.to_text()})
                text = "".join(b.text for b in m.content if isinstance(b, Text))
                if text:
                    out.append({"role": "user", "content": text})
        return out

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        body = {
            "model": req.model,
            "messages": self._messages_to_wire(req.messages, req.system),
            "stream": True,
        }
        if req.tools:
            body["tools"] = self._tools_to_wire(req.tools)
            if req.tool_required:
                body["tool_choice"] = "required"
        if req.max_tokens:
            body["max_tokens"] = req.max_tokens
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.thinking_budget is not None:
            body["reasoning_effort"] = "low" if req.thinking_budget > 0 else "none"

        usage = Usage()
        finish_reason = None
        # Each call arrives in pieces keyed by its index, and the agent takes one
        # whole call at a time, so calls are held until the stream ends.
        calls: dict[int, dict] = {}
        yield MessageStart(model=req.model)

        for line in _requester.post_stream(
            f"{self.base_url}/chat/completions",
            {"Accept": "text/event-stream"},
            body,
            chunk_timeout=req.chunk_timeout,
            rid=rid,
        ):
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]" or not payload:
                continue
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue

            if chunk.get("error"):
                raise ProviderError(f"fireworks stream error: {_error_text(chunk['error'])}", code="providers.fireworks.stream_error")

            # Usage comes on the chunk that finishes or on one after it, depending
            # on the route, so it is read from whichever chunk carries it.
            if chunk.get("usage"):
                _apply_usage(usage, chunk["usage"])

            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    yield ThinkingDelta(text=delta["reasoning_content"])
                if delta.get("content"):
                    yield TextDelta(text=delta["content"])
                for position, piece in enumerate(delta.get("tool_calls") or []):
                    _add_call_piece(calls, position, piece)
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        if finish_reason is None:
            raise ProviderError("fireworks stream ended before the response finished", code="providers.fireworks.stream_ended_early")

        # A response cut off at the limit may have cut a call's arguments short, and
        # the agent would otherwise run that call on what arrived.
        if finish_reason == "length":
            yield MessageStop(stop_reason="max_tokens", usage=usage)
            return

        for _, call in sorted(calls.items()):
            yield ToolUseStart(id=call["id"], name=call["name"])
            yield ToolUseDelta(partial_json="".join(call["arguments"]) or "{}")
            yield ContentBlockStop()
        yield MessageStop(stop_reason="tool_use" if calls else "end_turn", usage=usage)

    def get_model_max_context(self, model: str, rid: int) -> int | None:
        """Unknown, which leaves a model outside the known list on the default history budget.

        Fireworks documents no ``/models`` route on its inference API.
        """
        return None


def _assistant_to_wire(message: Message) -> dict | None:
    """One assistant message, with its reasoning, or None when it holds nothing to send.

    A signed block comes from another provider, after a task changed model with its
    history kept. Fireworks issues no signatures, so its own blocks are all unsigned.
    """
    text, reasoning, tool_calls = [], [], []
    for b in message.content:
        if isinstance(b, Text):
            text.append(b.text)
        elif isinstance(b, Thinking) and b.signature is None:
            reasoning.append(b.content)
        elif isinstance(b, ToolUse):
            tool_calls.append({
                "id": b.id,
                "type": "function",
                "function": {"name": b.name, "arguments": json.dumps(b.input)},
            })
    content = "".join(text)
    reasoning_content = "".join(reasoning)
    if not (content or reasoning_content or tool_calls):
        return None
    out = {"role": "assistant", "content": content or (None if tool_calls else "")}
    if reasoning_content:
        out["reasoning_content"] = reasoning_content
    if tool_calls:
        out["tool_calls"] = tool_calls
    return out


def _add_call_piece(calls: dict[int, dict], position: int, piece: dict) -> None:
    call = calls.setdefault(piece.get("index", position), {"id": "", "name": "", "arguments": []})
    function = piece.get("function") or {}
    if piece.get("id"):
        call["id"] = piece["id"]
    if function.get("name"):
        call["name"] = function["name"]
    if function.get("arguments"):
        call["arguments"].append(function["arguments"])


def _apply_usage(usage: Usage, payload: dict) -> None:
    # ``prompt_tokens`` includes cached tokens; the canonical ``Usage`` keeps them apart.
    input_tokens = int(payload.get("prompt_tokens") or 0)
    cached = (payload.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is not None:
        usage.cache_read_input_tokens = int(cached)
        input_tokens -= int(cached)
    usage.input_tokens = input_tokens
    usage.output_tokens = int(payload.get("completion_tokens") or 0)
    details = payload.get("completion_tokens_details") or payload.get("output_tokens_details") or {}
    if details.get("reasoning_tokens") is not None:
        usage.reasoning_output_tokens = int(details["reasoning_tokens"])


def _error_text(error) -> str:
    """The provider's own words for a failure, with its code when it gave one."""
    if not isinstance(error, dict):
        return str(error)
    message = str(error.get("message") or "no detail given")
    code = error.get("code") or error.get("type")
    return f"{message} ({code})" if code else message
