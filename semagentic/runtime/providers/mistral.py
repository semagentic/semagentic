"""Mistral provider — Mistral's hosted models over ``POST /v1/chat/completions``.

  * A model id is ``mistral/<name>``, and ``<name>`` is what the API is sent.
    Mistral's names are bare, like many Ollama tags of its open-weight models,
    so the prefix is what tells the two apart.
  * The address is fixed, and the key is ``MISTRAL_API_KEY``, which the gateway
    adds to requests for this host.
  * A reasoning model streams its reasoning as ``thinking`` chunks inside
    ``delta.content``, then its answer as plain strings. Mistral says to send the
    reasoning back with each assistant message, so it is replayed, with the
    signature a chunk may carry.
  * Depth of thinking is ``reasoning_effort``. A level is sent as chosen, and a
    budget is mapped: zero is ``none``, a positive budget is ``low``.
"""

from __future__ import annotations

import json
from typing import Iterator, List

from ...constants import MISTRAL_BASE_URL
from ..errors import EigenError, ProviderError, error_code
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
    THINKING_CAPABILITIES,
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderEvent,
    ProviderKind,
    StreamRequest,
    TextDelta,
    ThinkingDelta,
    ThinkingSignatureDelta,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from .requester import HttpRequester

_requester = HttpRequester()

MODEL_PREFIX = "mistral/"


class MistralProvider(Provider):
    kind = ProviderKind.MISTRAL

    def __init__(self):
        self.base_url = MISTRAL_BASE_URL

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
                message = _assistant_to_wire(m, self.kind.value)
                if message is not None:
                    out.append(message)
            else:
                # A tool message has to follow the assistant message that made the
                # call, so anything sent alongside the results goes after them.
                for b in m.content:
                    if isinstance(b, ToolResult):
                        out.append({"role": "tool", "tool_call_id": b.tool_use_id, "content": _result_content(b)})
                parts = [_content_part(b) for b in m.content if isinstance(b, (Text, Image))]
                if any(part["type"] != "text" for part in parts):
                    out.append({"role": "user", "content": parts})
                elif parts:
                    out.append({"role": "user", "content": "".join(part["text"] for part in parts)})
        return out

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        body = {
            "model": req.model.removeprefix(MODEL_PREFIX),
            "messages": self._messages_to_wire(req.messages, req.system),
            "stream": True,
        }
        if req.tools:
            body["tools"] = self._tools_to_wire(req.tools)
        if req.max_tokens:
            body["max_tokens"] = req.max_tokens
        if req.temperature is not None:
            body["temperature"] = req.temperature
        effort = _reasoning_effort(req)
        if effort:
            body["reasoning_effort"] = effort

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

            if chunk.get("error") or chunk.get("object") == "error":
                raise ProviderError(f"mistral stream error: {_error_text(chunk.get('error') or chunk)}", code="providers.mistral.stream_error")

            if chunk.get("usage"):
                _apply_usage(usage, chunk["usage"])

            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                yield from _content_events(delta.get("content"), self.kind.value)
                for position, piece in enumerate(delta.get("tool_calls") or []):
                    _add_call_piece(calls, position, piece)
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        if finish_reason is None:
            raise ProviderError("mistral stream ended before the response finished", code="providers.mistral.stream_ended_early")
        if finish_reason == "error":
            raise ProviderError("mistral ended the response with an error", code="providers.mistral.response_error")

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

    def list_models(self, rid: int) -> List[str]:
        try:
            data = _requester.post_json(f"{self.base_url}/models", {}, method="GET", rid=rid)
            return sorted(MODEL_PREFIX + m["id"] for m in data.get("data", []))
        except EigenError as e:
            raise ProviderError(str(e), code=error_code(e)) from e

    def get_model_max_context(self, model: str, rid: int) -> int | None:
        """The ``max_context_length`` Mistral reports for ``model``, or None.

        The agent asks this without handling a failure, so a failed lookup is
        None: the history budget then stays at its default.
        """
        try:
            data = _requester.post_json(f"{self.base_url}/models/{model.removeprefix(MODEL_PREFIX)}", {}, method="GET", rid=rid)
        except (EigenError, ValueError):
            return None
        length = data.get("max_context_length") if isinstance(data, dict) else None
        return length if isinstance(length, int) and length > 0 else None


def _reasoning_effort(req: StreamRequest) -> str | None:
    """The ``reasoning_effort`` for ``req``, or None to leave the model's default.

    A level set on the request is sent as it is. A model in the table must list
    it; any other is left to the API. Without a level, a budget is mapped. A
    model in the table that cannot turn thinking off, or takes no budget, refuses
    one here rather than at the API.
    """
    budget = req.thinking_budget
    capabilities = THINKING_CAPABILITIES.get(req.model)
    if req.thinking_level:
        if budget is not None:
            raise ProviderError(
                f"{req.model} was given both thinking_level and thinking_budget; set one", code="providers.mistral.level_and_budget"
            )
        if capabilities is not None and req.thinking_level not in capabilities.levels:
            raise ProviderError(
                f"{req.model} has no thinking level {req.thinking_level!r}; use one of "
                f"{', '.join(capabilities.levels) or 'none'}", code="providers.mistral.unknown_thinking_level"
            )
        return req.thinking_level
    if budget is None:
        return None
    if capabilities is not None:
        if budget <= 0 and not capabilities.can_disable:
            raise ProviderError(
                f"{req.model} cannot turn thinking off; leave thinking_budget unset", code="providers.mistral.thinking_always_on"
            )
        if budget > 0 and not capabilities.supports_budget:
            raise ProviderError(
                f"{req.model} does not take a numeric thinking budget; leave thinking_budget unset", code="providers.mistral.no_numeric_thinking_budget"
            )
    return "none" if budget <= 0 else "low"


def _content_events(content, provider: str) -> Iterator[ProviderEvent]:
    """The events in one ``delta.content``: a string of answer, or a list of chunks.

    Reasoning arrives as a list holding ``thinking`` chunks. The chunk that ends
    it may carry the first piece of the answer as a ``text`` chunk beside it.
    """
    if isinstance(content, str):
        if content:
            yield TextDelta(text=content)
        return
    for chunk in content or []:
        if not isinstance(chunk, dict):
            continue
        if chunk.get("type") == "thinking":
            for inner in chunk.get("thinking") or []:
                if isinstance(inner, dict) and inner.get("type") == "text" and inner.get("text"):
                    yield ThinkingDelta(text=inner["text"])
            if chunk.get("signature"):
                yield ThinkingSignatureDelta(signature=chunk["signature"], provider=provider)
        elif chunk.get("type") == "text" and chunk.get("text"):
            yield TextDelta(text=chunk["text"])


def _assistant_to_wire(message: Message, provider: str) -> dict | None:
    """One assistant message, with its reasoning, or None when it holds nothing to send.

    Reasoning is sent back as ``thinking`` chunks. A block another provider
    signed is left out, because only the signer accepts its signature; a task can
    change model with its history kept.
    """
    chunks, tool_calls = [], []
    for b in message.content:
        if isinstance(b, Text) and b.text:
            chunks.append({"type": "text", "text": b.text})
        elif isinstance(b, Thinking) and (b.signature is None or b.provider == provider):
            chunk = {"type": "thinking", "thinking": [{"type": "text", "text": b.content}]}
            if b.signature:
                chunk["signature"] = b.signature
            chunks.append(chunk)
        elif isinstance(b, ToolUse):
            tool_calls.append({
                "id": b.id,
                "type": "function",
                "function": {"name": b.name, "arguments": json.dumps(b.input)},
            })
    if not (chunks or tool_calls):
        return None
    if all(chunk["type"] == "text" for chunk in chunks):
        content = "".join(chunk["text"] for chunk in chunks) or None
    else:
        content = chunks
    out = {"role": "assistant", "content": content if content is not None or tool_calls else ""}
    if tool_calls:
        out["tool_calls"] = tool_calls
    return out


def _result_content(block: ToolResult):
    """A tool's result: its text, or its text and images as chunks."""
    if block.content.is_blocks() and any(isinstance(b, ImageBlock) for b in block.content.value):
        return [_content_part(b) for b in block.content.value if isinstance(b, (TextBlock, ImageBlock))]
    return block.content.to_text()


def _content_part(block) -> dict:
    if isinstance(block, (Text, TextBlock)):
        return {"type": "text", "text": block.text}
    return {"type": "image_url", "image_url": f"data:{block.source.media_type};base64,{block.source.data}"}


def _add_call_piece(calls: dict[int, dict], position: int, piece: dict) -> None:
    call = calls.setdefault(piece.get("index", position), {"id": "", "name": "", "arguments": []})
    function = piece.get("function") or {}
    if piece.get("id"):
        call["id"] = piece["id"]
    if function.get("name"):
        call["name"] = function["name"]
    arguments = function.get("arguments")
    # The API may give the arguments as an object rather than a JSON string.
    if isinstance(arguments, dict):
        call["arguments"].append(json.dumps(arguments))
    elif arguments:
        call["arguments"].append(arguments)


def _apply_usage(usage: Usage, payload: dict) -> None:
    # ``prompt_tokens`` includes cached tokens; the canonical ``Usage`` keeps them apart.
    input_tokens = int(payload.get("prompt_tokens") or 0)
    cached = (payload.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is not None:
        usage.cache_read_input_tokens = int(cached)
        input_tokens -= int(cached)
    usage.input_tokens = input_tokens
    usage.output_tokens = int(payload.get("completion_tokens") or 0)


def _error_text(error) -> str:
    """The provider's own words for a failure, with its code when it gave one."""
    if not isinstance(error, dict):
        return str(error)
    message = str(error.get("message") or "no detail given")
    code = error.get("code") or error.get("type")
    return f"{message} ({code})" if code else message
