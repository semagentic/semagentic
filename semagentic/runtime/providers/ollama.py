"""Ollama provider — local models via ``POST /api/chat`` (NDJSON streaming).

This is the backend for local models such as **Qwen 3.5**
(``ollama pull qwen3.5``), Llama, Gemma,
DeepSeek, etc. Default base URL ``http://localhost:11434``, no auth.

Ollama's ``/api/chat`` streams newline-delimited JSON objects, each with a
``message`` fragment and a ``done`` flag. Tool calls arrive on the structured
``message.tool_calls`` channel where ``function.arguments`` is already a JSON
object (not a string).
"""

from __future__ import annotations

import json
from typing import Iterator, List

from ...constants import OLLAMA_BASE_URL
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
from .requester import HttpRequester


_requester = HttpRequester()


class OllamaProvider(Provider):
    kind = ProviderKind.OLLAMA
    DEFAULT_BASE_URL = OLLAMA_BASE_URL

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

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
                text_parts, tool_calls = [], []
                for b in m.content:
                    if isinstance(b, Text):
                        text_parts.append(b.text)
                    elif isinstance(b, ToolUse):
                        tool_calls.append(
                            {"function": {"name": b.name, "arguments": b.input}}
                        )
                    elif isinstance(b, Thinking):
                        pass
                msg = {"role": "assistant", "content": "".join(text_parts)}
                if tool_calls:
                    msg["tool_calls"] = tool_calls
                out.append(msg)
            else:  # user
                text_parts = [b.text for b in m.content if isinstance(b, Text)]
                tool_results = [b for b in m.content if isinstance(b, ToolResult)]
                if text_parts:
                    out.append({"role": "user", "content": "".join(text_parts)})
                for tr in tool_results:
                    # Ollama accepts tool output as a role:"tool" message.
                    out.append({"role": "tool", "content": tr.content.to_text()})
        return out

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        model = strip_prefix(req.model)
        body = {
            "model": model,
            "messages": self._messages_to_wire(req.messages, req.system),
            "stream": True,
        }
        if req.tools:
            body["tools"] = self._tools_to_wire(req.tools)
        options = {}
        if req.temperature is not None:
            options["temperature"] = req.temperature
        if req.max_tokens:
            options["num_predict"] = req.max_tokens
        if options:
            body["options"] = options

        url = f"{self.base_url}/api/chat"
        usage = Usage()
        stop_reason = None
        emitted_structured_tool = False
        yield MessageStart(model=model)

        for line in _requester.post_stream(
            url, {}, body, chunk_timeout=req.chunk_timeout, rid=rid
        ):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            msg = ev.get("message", {}) or {}

            # Structured tool calls (the happy path).
            for i, tc in enumerate(msg.get("tool_calls", []) or []):
                fn = tc.get("function", {}) or {}
                emitted_structured_tool = True
                yield ToolUseStart(id=f"call_{i}", name=fn.get("name", ""))
                args = fn.get("arguments", {})
                if not isinstance(args, str):
                    args = json.dumps(args)
                yield ToolUseDelta(partial_json=args)
                yield ContentBlockStop()

            if msg.get("thinking"):
                yield ThinkingDelta(text=msg["thinking"])

            content = msg.get("content", "")
            if content:
                yield TextDelta(text=content)

            if ev.get("done"):
                usage.input_tokens = int(ev.get("prompt_eval_count", 0) or 0)
                usage.output_tokens = int(ev.get("eval_count", 0) or 0)
                stop_reason = ev.get("done_reason") or "stop"
                if stop_reason == "stop":
                    stop_reason = "tool_use" if emitted_structured_tool else "end_turn"
                elif stop_reason == "length":
                    stop_reason = "max_tokens"
                yield MessageStop(stop_reason=stop_reason, usage=usage)
                break

    def list_models(self, rid: int) -> List[str]:
        data = _requester.post_json(f"{self.base_url}/api/tags", {}, method="GET", rid=rid)
        return sorted(m["name"] for m in data.get("models", []))


