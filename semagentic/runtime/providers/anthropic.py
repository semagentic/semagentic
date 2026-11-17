"""Anthropic provider — ``POST /v1/messages`` with SSE streaming.

Translates canonical messages to Anthropic's wire format, streams the
Server-Sent-Events response, and yields canonical ``ProviderEvent``s.

Thinking text, signatures and redacted blocks are preserved for follow-up
requests. Manual budgets are supported on models that accept them; Opus 5.5
uses always-on adaptive thinking with no numeric budget.
"""

from __future__ import annotations

import json
from typing import Iterator, List

from ...constants import ANTHROPIC_BASE_URL
from ..errors import EigenError, ProviderError, error_code
from ..types import (
    Image,
    Message,
    RedactedThinking,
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
    RedactedThinkingStart,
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

API_VERSION = "2023-06-01"
DEFAULT_BASE_URL = ANTHROPIC_BASE_URL

_requester = HttpRequester()


class AnthropicProvider(Provider):
    kind = ProviderKind.ANTHROPIC

    def __init__(self, base_url: str | None = None):
        # Authentication is injected by the gateway, never by this adapter.
        self.api_key: str | None = None
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")

    # -- wire translation ---------------------------------------------------

    def _messages_to_wire(self, messages: List[Message]) -> list:
        out = []
        for m in messages:
            if m.role is Role.SYSTEM:
                continue  # system is passed separately
            content = []
            for b in m.content:
                if isinstance(b, Text):
                    content.append({"type": "text", "text": b.text})
                elif isinstance(b, Thinking):
                    # Issued by another provider, so this API would refuse it.
                    if b.provider:
                        continue
                    blk = {"type": "thinking", "thinking": b.content}
                    if b.signature:
                        blk["signature"] = b.signature
                    content.append(blk)
                elif isinstance(b, RedactedThinking):
                    content.append(b.to_wire())
                elif isinstance(b, ToolUse):
                    content.append(
                        {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
                    )
                elif isinstance(b, ToolResult):
                    content.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": b.tool_use_id,
                            "content": b.content.to_wire(),
                            **({"is_error": True} if b.is_error else {}),
                        }
                    )
                elif isinstance(b, Image):
                    content.append({"type": "image", "source": b.source.to_wire()})
            out.append({"role": m.role.value, "content": content})
        return out

    def _headers(self) -> dict:
        return {"Accept": "text/event-stream", "anthropic-version": API_VERSION}

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        thinking = THINKING_CAPABILITIES.get(req.model)
        if req.thinking_level and thinking is not None and req.thinking_level not in thinking.levels:
            raise ProviderError(
                f"{req.model} takes no thinking level {req.thinking_level!r}; leave thinking_level unset",
                code="providers.anthropic.unknown_thinking_level",
            )
        if thinking is not None:
            if req.thinking_budget == 0 and not thinking.can_disable:
                raise ProviderError(
                    f"{req.model} requires always-on adaptive thinking; "
                    "leave thinking_budget unset and thinking enabled", code="providers.anthropic.requires_always_adaptive_thinking"
                )
            if req.thinking_budget and not thinking.supports_budget:
                raise ProviderError(
                    f"{req.model} requires adaptive thinking without a numeric budget; "
                    "leave thinking_budget unset", code="providers.anthropic.requires_adaptive_thinking_without"
                )
        if req.model in ("claude-opus-5-5", "claude-fable-5-2"):
            if req.temperature is not None and req.temperature != 1:
                raise ProviderError(
                    f"{req.model} does not support custom temperature; leave temperature unset", code="providers.anthropic.does_not_support_custom"
                )
        body = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            "messages": self._messages_to_wire(req.messages),
            "stream": True,
            # Automatic prompt caching: the API caches the request up to its
            # last cacheable block, and the next request that starts with the
            # same tools, system prompt and messages reads that prefix back.
            # The agent loop resends the whole conversation on every call, so
            # each call after the first reads everything but the newest turn.
            "cache_control": {"type": "ephemeral"},
        }
        if req.system:
            body["system"] = req.system
        if req.tools:
            body["tools"] = [t.to_wire() for t in req.tools]
        if req.thinking_budget:
            body["thinking"] = {"type": "enabled", "budget_tokens": req.thinking_budget}
        elif req.thinking_budget == 0:
            body["thinking"] = {"type": thinking.off_mode if thinking else "disabled"}
        if req.temperature is not None and not req.thinking_budget:
            body["temperature"] = req.temperature

        url = f"{self.base_url}/v1/messages"
        usage = Usage()
        stop_reason = None
        finished = False

        for line in _requester.post_stream(
            url, self._headers(), body, chunk_timeout=req.chunk_timeout, rid=rid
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
            etype = ev.get("type")

            if etype == "message_start":
                model = ev.get("message", {}).get("model", req.model)
                u = ev.get("message", {}).get("usage", {})
                _apply_usage(usage, u)
                yield MessageStart(model=model)

            elif etype == "content_block_start":
                block = ev.get("content_block", {})
                if block.get("type") == "tool_use":
                    yield ToolUseStart(id=block.get("id", ""), name=block.get("name", ""))
                elif block.get("type") == "redacted_thinking":
                    yield RedactedThinkingStart(data=block["data"])

            elif etype == "content_block_delta":
                delta = ev.get("delta", {})
                dtype = delta.get("type")
                if dtype == "text_delta":
                    yield TextDelta(text=delta.get("text", ""))
                elif dtype == "thinking_delta":
                    yield ThinkingDelta(text=delta.get("thinking", ""))
                elif dtype == "signature_delta":
                    yield ThinkingSignatureDelta(signature=delta["signature"])
                elif dtype == "input_json_delta":
                    yield ToolUseDelta(partial_json=delta.get("partial_json", ""))

            elif etype == "content_block_stop":
                yield ContentBlockStop()

            elif etype == "message_delta":
                stop_reason = ev.get("delta", {}).get("stop_reason") or stop_reason
                u = ev.get("usage", {})
                _apply_usage(usage, u)

            elif etype == "message_stop":
                finished = True

            elif etype == "error":
                raise ProviderError(f"anthropic stream error: {ev.get('error')}", code="providers.anthropic.stream_error")

        if not finished:
            raise ProviderError("anthropic stream ended before the response finished", code="providers.anthropic.anthropic_stream_ended_before")
        yield MessageStop(stop_reason=stop_reason, usage=usage)

    def list_models(self, rid: int) -> List[str]:
        try:
            data = _requester.post_json(f"{self.base_url}/v1/models", self._headers(), method="GET", rid=rid)
            return sorted(m["id"] for m in data.get("data", []))
        except EigenError as e:
            raise ProviderError(str(e), code=error_code(e)) from e


def _apply_usage(usage: Usage, data: dict) -> None:
    for key in ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"):
        if key in data:
            setattr(usage, key, int(data[key] or 0))
