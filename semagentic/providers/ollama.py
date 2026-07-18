"""Ollama provider — local models via ``POST /api/chat`` (NDJSON streaming).

This is the backend for local models such as **Qwen 3.5**
(``ollama pull qwen3.5``), Llama, Gemma,
DeepSeek, etc. Default base URL ``http://localhost:11434``, no auth.

Ollama's ``/api/chat`` streams newline-delimited JSON objects, each with a
``message`` fragment and a ``done`` flag. Tool calls arrive on the structured
``message.tool_calls`` channel where ``function.arguments`` is already a JSON
object (not a string). Smaller models sometimes emit a tool call as a JSON
blob inside ``content`` instead — we recover those with a fenced-``json`` /
bare-object heuristic.
"""

from __future__ import annotations

import json
import re
from typing import Iterator, List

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


class OllamaProvider(Provider):
    kind = ProviderKind.OLLAMA
    DEFAULT_BASE_URL = "http://localhost:11434"

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        self._tool_names: set[str] = set()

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

    def stream(self, req: StreamRequest) -> Iterator[ProviderEvent]:
        model = strip_prefix(req.model)
        self._tool_names = {t.name for t in req.tools}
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
        content_accum: list[str] = []
        emitted_structured_tool = False
        yield MessageStart(model=model)

        for line in post_stream(url, {}, body):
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
                content_accum.append(content)
                yield TextDelta(text=content)

            if ev.get("done"):
                usage.input_tokens = int(ev.get("prompt_eval_count", 0) or 0)
                usage.output_tokens = int(ev.get("eval_count", 0) or 0)
                stop_reason = ev.get("done_reason") or "stop"
                # Fallback: recover a tool call the model emitted as JSON text.
                if not emitted_structured_tool:
                    recovered = _recover_tool_from_text("".join(content_accum), self._tool_names)
                    if recovered is not None:
                        name, args = recovered
                        yield ToolUseStart(id="call_0", name=name)
                        yield ToolUseDelta(partial_json=json.dumps(args))
                        yield ContentBlockStop()
                        stop_reason = "tool_use"
                if stop_reason == "stop":
                    stop_reason = "tool_use" if emitted_structured_tool else "end_turn"
                yield MessageStop(stop_reason=stop_reason, usage=usage)
                break

    def list_models(self) -> List[str]:
        data = post_json(f"{self.base_url}/api/tags", {}, method="GET")
        return sorted(m["name"] for m in data.get("models", []))


_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _recover_tool_from_text(text: str, tool_names: set[str]):
    """Recognise a tool call a small model emitted as a JSON blob in the
    content stream instead of via the structured channel. Returns
    ``(name, arguments)`` or ``None``."""
    text = text.strip()
    if not text:
        return None
    candidates = _FENCED.findall(text)
    if not candidates and text.startswith("{") and text.endswith("}"):
        candidates = [text]
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        name = obj.get("name")
        args = obj.get("arguments", obj.get("input", {}))
        if name in tool_names and isinstance(args, dict):
            return name, args
    return None
