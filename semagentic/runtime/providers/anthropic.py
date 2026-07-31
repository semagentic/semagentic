"""Anthropic provider — ``POST /v1/messages`` with SSE streaming.

Translates canonical messages to Anthropic's wire format, streams the
Server-Sent-Events response, and yields canonical ``ProviderEvent``s.

Extended thinking is supported: when ``thinking_budget`` is set the request
enables ``thinking`` and the stream's ``thinking_delta`` frames surface as
``ThinkingDelta`` events.
"""

from __future__ import annotations

import json
import os
from typing import Iterator, List

from ..errors import ProviderError
from ...secrets import get_secret, SecretStoreError, secret_name_from_env
from ..types import (
    Image,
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
from ._http import post_json, post_stream

API_VERSION = "2023-06-01"
DEFAULT_BASE_URL = "https://api.anthropic.com"


class AnthropicProvider(Provider):
    kind = ProviderKind.ANTHROPIC

    def __init__(self, base_url: str | None = None):
        # Keep provider startup side-effect free: resolve secrets lazily
        # only when an authenticated Anthropic request is executed.
        self.api_key: str | None = None
        self.base_url = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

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
                    blk = {"type": "thinking", "thinking": b.content}
                    if b.signature:
                        blk["signature"] = b.signature
                    content.append(blk)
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
        headers = {
            "anthropic-version": API_VERSION,
            "accept": "text/event-stream",
        }
        if self._requires_anthropic_api_key():
            api_key = self._resolve_api_key()
            if not api_key:
                raise ProviderError("ANTHROPIC_API_KEY is not set")
            headers["x-api-key"] = api_key
            return headers

        # For Anthropic-compatible local hosts, auth can be optional.
        if self.api_key:
            headers["x-api-key"] = self.api_key
        return headers

    def _resolve_api_key(self) -> str:
        if self.api_key is not None:
            return self.api_key
        try:
            self.api_key = get_secret(secret_name_from_env("ANTHROPIC_API_KEY")) or ""
        except SecretStoreError:
            self.api_key = ""
        return self.api_key

    def _requires_anthropic_api_key(self) -> bool:
        return self.base_url.startswith("https://api.anthropic.com")

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest) -> Iterator[ProviderEvent]:
        body = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            "messages": self._messages_to_wire(req.messages),
            "stream": True,
        }
        if req.system:
            body["system"] = req.system
        if req.tools:
            body["tools"] = [t.to_wire() for t in req.tools]
        if req.thinking_budget:
            body["thinking"] = {"type": "enabled", "budget_tokens": req.thinking_budget}
        if req.temperature is not None and not req.thinking_budget:
            body["temperature"] = req.temperature

        url = f"{self.base_url}/v1/messages"
        usage = Usage()
        stop_reason = None

        for line in post_stream(url, self._headers(), body):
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
                usage.input_tokens += int(u.get("input_tokens", 0) or 0)
                usage.cache_read_input_tokens = _opt_add(
                    usage.cache_read_input_tokens, u.get("cache_read_input_tokens")
                )
                usage.cache_creation_input_tokens = _opt_add(
                    usage.cache_creation_input_tokens, u.get("cache_creation_input_tokens")
                )
                yield MessageStart(model=model)

            elif etype == "content_block_start":
                block = ev.get("content_block", {})
                if block.get("type") == "tool_use":
                    yield ToolUseStart(id=block.get("id", ""), name=block.get("name", ""))

            elif etype == "content_block_delta":
                delta = ev.get("delta", {})
                dtype = delta.get("type")
                if dtype == "text_delta":
                    yield TextDelta(text=delta.get("text", ""))
                elif dtype == "thinking_delta":
                    yield ThinkingDelta(text=delta.get("thinking", ""))
                elif dtype == "input_json_delta":
                    yield ToolUseDelta(partial_json=delta.get("partial_json", ""))

            elif etype == "content_block_stop":
                yield ContentBlockStop()

            elif etype == "message_delta":
                stop_reason = ev.get("delta", {}).get("stop_reason") or stop_reason
                u = ev.get("usage", {})
                usage.output_tokens += int(u.get("output_tokens", 0) or 0)

            elif etype == "message_stop":
                yield MessageStop(stop_reason=stop_reason, usage=usage)

            elif etype == "error":
                raise ProviderError(f"anthropic stream error: {ev.get('error')}")

    def list_models(self) -> List[str]:
        try:
            data = post_json(f"{self.base_url}/v1/models", self._headers(), method="GET")
            return sorted(m["id"] for m in data.get("data", []))
        except Exception as e:
            raise ProviderError(str(e))


def _opt_add(a, b):
    if b is None:
        return a
    return (a or 0) + int(b)
