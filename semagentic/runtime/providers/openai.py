"""OpenAI provider — ``POST /v1/chat/completions`` with SSE streaming.

Canonical messages are converted to OpenAI's role/tool_calls shape;
streamed ``choices[].delta`` frames — which
deliver ``tool_calls`` in fragments keyed by ``index`` — are reassembled and
re-emitted as canonical ``ProviderEvent``s.

The canonical ``ToolResult`` block becomes an OpenAI ``role: "tool"`` message
(matched to the originating call by ``tool_call_id``), and an assistant
``ToolUse`` becomes an assistant message carrying ``tool_calls``.
"""

from __future__ import annotations

import json
import os
from typing import Iterator, List

from ..errors import ProviderError
from ...secrets import get_secret, SecretStoreError, secret_name_from_env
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
    strip_prefix,
)
from ._http import post_json, post_stream
from .tool_recovery import recover_tool_from_text

DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAIProvider(Provider):
    kind = ProviderKind.OPENAI

    def __init__(self, base_url: str | None = None):
        try:
            api_key = get_secret(secret_name_from_env("OPENAI_API_KEY")) or ""
        except SecretStoreError:
            api_key = ""
        self.api_key = api_key
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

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
                continue
            if m.role is Role.ASSISTANT:
                text_parts = []
                tool_calls = []
                for b in m.content:
                    if isinstance(b, Text):
                        text_parts.append(b.text)
                    elif isinstance(b, Thinking):
                        pass  # OpenAI chat-completions has no reasoning echo slot
                    elif isinstance(b, ToolUse):
                        tool_calls.append(
                            {
                                "id": b.id,
                                "type": "function",
                                "function": {
                                    "name": b.name,
                                    "arguments": json.dumps(b.input),
                                },
                            }
                        )
                msg = {"role": "assistant", "content": "".join(text_parts) or None}
                if tool_calls:
                    msg["tool_calls"] = tool_calls
                out.append(msg)
            else:  # user
                # tool_results become individual role:"tool" messages;
                # everything else collapses to a single user text message.
                tool_results = [b for b in m.content if isinstance(b, ToolResult)]
                text_parts = [b.text for b in m.content if isinstance(b, Text)]
                if text_parts:
                    out.append({"role": "user", "content": "".join(text_parts)})
                for tr in tool_results:
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": tr.tool_use_id,
                            "content": tr.content.to_text(),
                        }
                    )
        return out

    def _headers(self) -> dict:
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY is not set")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
        }

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest) -> Iterator[ProviderEvent]:
        original_model = req.model
        model = strip_prefix(original_model)
        body = {
            "model": model,
            "messages": self._messages_to_wire(req.messages, req.system),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if req.tools:
            body["tools"] = self._tools_to_wire(req.tools)
        if req.max_tokens:
            body["max_completion_tokens"] = req.max_tokens
        if req.temperature is not None:
            body["temperature"] = req.temperature
        qwen_thinking = _qwen_thinking_setting(original_model, model, req.thinking_budget)
        if qwen_thinking is not None:
            # vLLM + Qwen models can emit long <think> traces by default.
            # Keep thinking optional: off by default, on only when budget is set.
            body["chat_template_kwargs"] = {"enable_thinking": qwen_thinking}

        url = f"{self.base_url}/chat/completions"
        usage = Usage()
        stop_reason = None
        content_accum: list[str] = []
        emitted_structured_tool = False
        in_think_block = False
        # tool_calls arrive fragmented by index; track open calls.
        open_calls: dict[int, str] = {}   # index -> tool id
        yield MessageStart(model=model)

        for line in post_stream(url, self._headers(), body):
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]" or not payload:
                continue
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue

            if ev.get("usage"):
                u = ev["usage"]
                usage.input_tokens = int(u.get("prompt_tokens", 0) or 0)
                usage.output_tokens = int(u.get("completion_tokens", 0) or 0)
                details = u.get("completion_tokens_details") or {}
                if "reasoning_tokens" in details:
                    usage.reasoning_output_tokens = int(details["reasoning_tokens"] or 0)

            for choice in ev.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("content"):
                    content = str(delta["content"])
                    parts, in_think_block = _split_think_content(content, in_think_block)
                    for is_thinking, chunk in parts:
                        if not chunk:
                            continue
                        if is_thinking:
                            yield ThinkingDelta(text=chunk)
                        else:
                            content_accum.append(chunk)
                            yield TextDelta(text=chunk)
                if delta.get("reasoning_content"):
                    yield ThinkingDelta(text=delta["reasoning_content"])
                for tc in delta.get("tool_calls", []) or []:
                    emitted_structured_tool = True
                    idx = tc.get("index", 0)
                    fn = tc.get("function", {}) or {}
                    if idx not in open_calls:
                        tid = tc.get("id") or f"call_{idx}"
                        open_calls[idx] = tid
                        yield ToolUseStart(id=tid, name=fn.get("name", ""))
                    if fn.get("arguments"):
                        yield ToolUseDelta(partial_json=fn["arguments"])
                if choice.get("finish_reason"):
                    stop_reason = _map_finish_reason(choice["finish_reason"])

        if not emitted_structured_tool:
            recovered = recover_tool_from_text("".join(content_accum), req.tools)
            if recovered is not None:
                name, args = recovered
                yield ToolUseStart(id="call_0", name=name)
                yield ToolUseDelta(partial_json=json.dumps(args))
                yield ContentBlockStop()
                if stop_reason in (None, "end_turn", "stop"):
                    stop_reason = "tool_use"

        yield MessageStop(stop_reason=stop_reason, usage=usage)

    def list_models(self) -> List[str]:
        try:
            data = post_json(f"{self.base_url}/models", self._headers(), method="GET")
            return sorted(m["id"] for m in data.get("data", []))
        except Exception as e:
            raise ProviderError(str(e))

    def get_model_max_context(self, model: str) -> int | None:
        """Best-effort context-length discovery from OpenAI-compatible `/models`.

        vLLM commonly exposes `max_model_len`; other providers may expose
        alternative keys or none at all.
        """
        target = strip_prefix(model)
        try:
            data = post_json(f"{self.base_url}/models", self._headers(), method="GET")
        except Exception:
            return None

        for row in data.get("data", []):
            rid = row.get("id")
            if rid not in (target, model):
                continue
            for key in ("max_model_len", "max_context_length", "context_length"):
                val = row.get(key)
                if isinstance(val, int) and val > 0:
                    return val
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            for key in ("max_model_len", "max_context_length", "context_length"):
                val = meta.get(key)
                if isinstance(val, int) and val > 0:
                    return val
            return None
        return None


def _map_finish_reason(fr: str) -> str:
    # Normalise to the Anthropic-style vocabulary the agent loop expects.
    return {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
        "function_call": "tool_use",
    }.get(fr, fr)


def _qwen_thinking_setting(
    original_model: str,
    stripped_model: str,
    thinking_budget: int | None,
) -> bool | None:
    """Return explicit thinking toggle for vLLM/Qwen, otherwise ``None``.

    Thinking is optional:
    - disabled by default (no budget)
    - enabled when a positive thinking budget is provided
    """
    if not (original_model.startswith("vllm/") and stripped_model.lower().startswith("qwen")):
        return None
    return bool(thinking_budget and thinking_budget > 0)


def _split_think_content(text: str, in_think_block: bool) -> tuple[list[tuple[bool, str]], bool]:
    """Split content into visible and thinking chunks using <think> tags.

    Returns ``(parts, new_state)`` where each part is ``(is_thinking, chunk)``.
    """
    parts: list[tuple[bool, str]] = []
    i = 0
    while i < len(text):
        if in_think_block:
            end = text.find("</think>", i)
            if end == -1:
                parts.append((True, text[i:]))
                i = len(text)
            else:
                if end > i:
                    parts.append((True, text[i:end]))
                i = end + len("</think>")
                in_think_block = False
        else:
            start = text.find("<think>", i)
            if start == -1:
                parts.append((False, text[i:]))
                i = len(text)
            else:
                if start > i:
                    parts.append((False, text[i:start]))
                i = start + len("<think>")
                in_think_block = True
    return parts, in_think_block
