"""Ollama provider — local models via ``POST /api/chat`` (NDJSON streaming).

This is the backend for local models such as **Qwen 3.5**
(``ollama pull qwen3.5``), Llama, Gemma,
DeepSeek, etc. Default base URL ``http://localhost:11434``, no auth.

Ollama's ``/api/chat`` streams newline-delimited JSON objects, each with a
``message`` fragment and a ``done`` flag. Tool calls arrive on the structured
``message.tool_calls`` channel where ``function.arguments`` is already a JSON
object (not a string), each with an ``id`` the server assigns.

  * A tool's result goes back as a ``tool`` message naming the tool, as Ollama's
    docs show. A request's calls carry no id there.
  * Images travel as base64 in a message's ``images`` list, from the user and
    from a tool.
  * Reasoning comes back in ``message.thinking`` and is sent back the same way.
  * Thinking is asked for with ``think``: a level by name, ``false`` for none,
    ``true`` for some. A model that cannot think refuses ``true`` and any level.
  * Every request sends ``num_ctx``, the model's full context from ``/api/show``.
    Without it Ollama picks a size from the GPU's memory, as small as 4k, and cuts
    the start of a longer prompt, which is where the system prompt and the tools
    are. The same number is the context window the history budget is sized from.
"""

from __future__ import annotations

import json
import uuid
from typing import Iterator, List

from ...constants import OLLAMA_BASE_URL
from ..errors import EigenError, ProviderError
from ..types import (
    Image,
    ImageBlock,
    Message,
    Role,
    Text,
    Thinking,
    ToolResult,
    ToolUse,
)
from . import (
    ContentBlockStop,
    ThinkingCapabilities,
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
        # Each model's context length, asked once: None when the server did not say.
        self._windows: dict[str, int | None] = {}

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
        # A result names its tool, and only the call it answers says which.
        tool_names = {b.id: b.name for m in messages for b in m.content if isinstance(b, ToolUse)}
        for m in messages:
            if m.role is Role.SYSTEM:
                out.append({"role": "system", "content": m.text()})
                continue
            if m.role is Role.ASSISTANT:
                text_parts, thinking_parts, tool_calls = [], [], []
                for b in m.content:
                    if isinstance(b, Text):
                        text_parts.append(b.text)
                    elif isinstance(b, ToolUse):
                        tool_calls.append({"function": {"name": b.name, "arguments": b.input}})
                    elif isinstance(b, Thinking) and b.signature is None:
                        # A signed block was issued by a hosted provider, and only it reads one.
                        thinking_parts.append(b.content)
                msg = {"role": "assistant", "content": "".join(text_parts)}
                if thinking_parts:
                    msg["thinking"] = "".join(thinking_parts)
                if tool_calls:
                    msg["tool_calls"] = tool_calls
                out.append(msg)
            else:  # user
                # A tool message has to follow the assistant message that made the
                # call, so anything sent alongside the results goes after them.
                for b in m.content:
                    if isinstance(b, ToolResult):
                        out.append(_tool_message(b, tool_names.get(b.tool_use_id, "")))
                text = "".join(b.text for b in m.content if isinstance(b, Text))
                images = [b.source.data for b in m.content if isinstance(b, Image)]
                if text or images:
                    msg = {"role": "user", "content": text}
                    if images:
                        msg["images"] = images
                    out.append(msg)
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
        think = _think(req)
        if think is not None:
            body["think"] = think
        options = {}
        if req.temperature is not None:
            options["temperature"] = req.temperature
        if req.max_tokens:
            options["num_predict"] = req.max_tokens
        window = self.get_model_max_context(req.model, rid)
        if window:
            options["num_ctx"] = window
        if options:
            body["options"] = options

        url = f"{self.base_url}/api/chat"
        usage = Usage()
        emitted_structured_tool = False
        yield MessageStart(model=model)

        for line in _requester.post_stream(
            url, {}, body, chunk_timeout=req.chunk_timeout, rid=rid
        ):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            # A failure after the stream has started arrives as a line of its own.
            if ev.get("error"):
                raise ProviderError(f"ollama stream error: {ev['error']}", code="providers.ollama.stream_error")

            msg = ev.get("message", {}) or {}

            if msg.get("thinking"):
                yield ThinkingDelta(text=msg["thinking"])

            content = msg.get("content", "")
            if content:
                yield TextDelta(text=content)

            # Structured tool calls (the happy path).
            for tc in msg.get("tool_calls", []) or []:
                fn = tc.get("function", {}) or {}
                emitted_structured_tool = True
                # Ids name calls across the whole conversation, so one the server
                # did not give is made unique rather than numbered per reply.
                yield ToolUseStart(id=tc.get("id") or f"call_{uuid.uuid4().hex[:12]}", name=fn.get("name", ""))
                args = fn.get("arguments", {})
                if not isinstance(args, str):
                    args = json.dumps(args)
                yield ToolUseDelta(partial_json=args)
                yield ContentBlockStop()

            if ev.get("done"):
                _apply_usage(usage, ev)
                stop_reason = ev.get("done_reason") or "stop"
                if stop_reason == "stop":
                    stop_reason = "tool_use" if emitted_structured_tool else "end_turn"
                elif stop_reason == "length":
                    stop_reason = "max_tokens"
                yield MessageStop(stop_reason=stop_reason, usage=usage)
                return

        raise ProviderError("ollama stream ended before the response finished", code="providers.ollama.stream_ended_early")

    def list_models(self, rid: int) -> List[str]:
        data = _requester.post_json(f"{self.base_url}/api/tags", {}, method="GET", rid=rid)
        return sorted(m["name"] for m in data.get("models", []))

    def get_model_max_context(self, model: str, rid: int) -> int | None:
        """The model's full context length, from ``/api/show``, or None.

        Asked once per model. The agent asks this without handling a failure, so
        a failed lookup is None: the request then goes without ``num_ctx`` and the
        history budget stays at its default.
        """
        name = strip_prefix(model)
        if name not in self._windows:
            try:
                data = _requester.post_json(f"{self.base_url}/api/show", {}, {"model": name}, rid=rid)
            except (EigenError, ValueError):
                data = None
            self._windows[name] = context_length_from_show(data)
        return self._windows[name]


def context_length_from_show(data) -> int | None:
    """The context length an ``/api/show`` answer gives, under ``<family>.context_length``."""
    info = data.get("model_info") if isinstance(data, dict) else None
    for key, value in (info.items() if isinstance(info, dict) else []):
        if key.endswith(".context_length") and isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def thinking_from_show(data) -> ThinkingCapabilities | None:
    """The thinking control an ``/api/show`` answer describes, or None for none.

    ``thinking.values`` lists what ``think`` accepts: named levels, or ``true``
    and ``false`` for a switch. ``[false]`` alone is a model that cannot think,
    and a model with no ``thinking`` says nothing either way.
    """
    thinking = data.get("thinking") if isinstance(data, dict) else None
    values = thinking.get("values") if isinstance(thinking, dict) else None
    if not isinstance(values, list):
        return None
    levels = tuple(v for v in values if isinstance(v, str))
    can_disable = False in values
    if not levels and True not in values:
        return None
    default = thinking.get("default")
    return ThinkingCapabilities(
        "adaptive", can_disable, False,
        levels=levels, default_level=default if isinstance(default, str) and default in levels else None,
    )


def _think(req: StreamRequest):
    """The ``think`` value for ``req``, or None to leave the model's default.

    A level is sent by name. A budget has no exact match, so zero is ``false``
    and a positive one is ``true``.
    """
    if req.thinking_level:
        return req.thinking_level
    if req.thinking_budget is None:
        return None
    return req.thinking_budget > 0


def _tool_message(block: ToolResult, name: str) -> dict:
    msg = {"role": "tool", "content": block.content.to_text()}
    if name:
        msg["tool_name"] = name
    if block.content.is_blocks():
        images = [b.source.data for b in block.content.value if isinstance(b, ImageBlock)]
        if images:
            msg["images"] = images
    return msg


def _apply_usage(usage: Usage, ev: dict) -> None:
    # ``prompt_eval_count`` counts the whole prompt, the cached part included;
    # the canonical ``Usage`` keeps the cached part apart.
    prompt = int(ev.get("prompt_eval_count", 0) or 0)
    cached = ev.get("prompt_eval_cached_count")
    if cached is not None:
        usage.cache_read_input_tokens = int(cached)
        prompt -= int(cached)
    usage.input_tokens = prompt
    usage.output_tokens = int(ev.get("eval_count", 0) or 0)
