"""OpenAI provider.

Uses ``POST /v1/responses`` for all OpenAI-provider model routes.

Emits canonical ``ProviderEvent`` values so the agent loop remains
provider-agnostic.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse
from typing import Iterator, List

from ...constants import OPENAI_BASE_URL
from ..errors import EigenError, ProviderError, error_code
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

DEFAULT_BASE_URL = OPENAI_BASE_URL

_requester = HttpRequester()


class OpenAIProvider(Provider):
    kind = ProviderKind.OPENAI

    def __init__(self, base_url: str | None = None):
        # Keep provider startup side-effect free: resolve secrets lazily
        # only when a request actually needs OpenAI auth.
        self.api_key: str | None = None
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")

    # -- wire translation ---------------------------------------------------

    def _tools_to_responses_wire(self, tools) -> list:
        return [
            {
                "type": "function",
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema or {"type": "object", "properties": {}},
            }
            for t in tools
        ]

    def _messages_to_responses_input(self, messages: List[Message], system: str | None) -> list:
        out = []
        if system:
            out.append({"role": "system", "content": system})

        for m in messages:
            if m.role is Role.SYSTEM:
                out.append({"role": "system", "content": m.text()})
                continue

            if m.role is Role.ASSISTANT:
                text_parts = []
                for b in m.content:
                    if isinstance(b, Text):
                        text_parts.append(b.text)
                    elif isinstance(b, ToolUse):
                        out.append(
                            {
                                "type": "function_call",
                                "call_id": b.id,
                                "name": b.name,
                                "arguments": json.dumps(b.input),
                            }
                        )
                    elif isinstance(b, Thinking):
                        # Opaque reasoning items are server-owned; replaying assistant
                        # visible text and prior function calls is sufficient.
                        pass
                if text_parts:
                    out.append({"role": "assistant", "content": "".join(text_parts)})
                continue

            text_parts = [b.text for b in m.content if isinstance(b, Text)]
            if text_parts:
                out.append({"role": "user", "content": "".join(text_parts)})

            for tr in [b for b in m.content if isinstance(b, ToolResult)]:
                out.append(
                    {
                        "type": "function_call_output",
                        "call_id": tr.tool_use_id,
                        "output": tr.content.to_text(),
                    }
                )

        return out

    def _headers(self) -> dict:
        return {"Accept": "text/event-stream"}

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        model = strip_prefix(req.model)
        yield from self._stream_responses(req, model, rid=rid)

    def _stream_responses(self, req: StreamRequest, model: str, rid: int) -> Iterator[ProviderEvent]:
        body = {
            "model": model,
            "input": self._messages_to_responses_input(req.messages, req.system),
            "stream": True,
        }
        if req.tools:
            body["tools"] = self._tools_to_responses_wire(req.tools)
        if req.max_tokens:
            body["max_output_tokens"] = req.max_tokens
        if req.temperature is not None:
            body["temperature"] = req.temperature

        reasoning = _reasoning_from_budget(req.thinking_budget)
        if reasoning is not None:
            body["reasoning"] = reasoning

        url = f"{self.base_url}/responses"
        usage = Usage()
        stop_reason = None
        # Set by ``response.completed`` or ``response.incomplete``. A stream
        # that ends without either did not finish, whatever it sent before.
        finished = False
        emitted_structured_tool = False
        call_state: dict[str, dict] = {}
        emitted_tool_call_keys: set[str] = set()
        emitted_tool_signatures: dict[str, int] = {}
        yield MessageStart(model=model)

        for line in _requester.post_stream(
            url, self._headers(), body, chunk_timeout=req.chunk_timeout, rid=rid
        ):
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]" or not payload:
                continue
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue

            et = ev.get("type")

            # A failed response arrives as a stream like any other: HTTP 200,
            # then ``error`` and ``response.failed`` in place of a completion.
            # Exhausted credits and server faults both come this way, so these
            # are the provider's refusal of the call, not an empty answer.
            if et == "error":
                raise ProviderError(f"openai stream error: {_responses_error_text(ev.get('error') or ev)}", code="providers.openai.stream_error")
            if et == "response.failed":
                response = ev.get("response") or {}
                raise ProviderError(f"openai response failed: {_responses_error_text(response.get('error') or {})}", code="providers.openai.response_failed")

            if et == "response.output_text.delta":
                delta = str(ev.get("delta") or "")
                if delta:
                    yield TextDelta(text=delta)
                continue

            if et in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
                delta = ev.get("delta") or ev.get("text")
                if delta:
                    yield ThinkingDelta(text=str(delta))
                continue

            if et == "response.output_item.added":
                item = ev.get("item") or {}
                _seed_function_call_state(call_state, item)
                continue

            if et == "response.function_call_arguments.delta":
                item_id = str(ev.get("item_id") or "")
                if item_id:
                    st = call_state.setdefault(
                        item_id,
                        {
                            "name": "",
                            "call_id": item_id,
                            "args_parts": [],
                            "emitted": False,
                        },
                    )
                    delta = ev.get("delta")
                    if delta:
                        st["args_parts"].append(str(delta))
                continue

            if et == "response.function_call_arguments.done":
                item_id = str(ev.get("item_id") or "")
                if item_id:
                    st = call_state.setdefault(
                        item_id,
                        {
                            "name": "",
                            "call_id": item_id,
                            "args_parts": [],
                            "emitted": False,
                        },
                    )
                    args = ev.get("arguments")
                    if args and not st["args_parts"]:
                        st["args_parts"].append(str(args))
                    if not st["emitted"]:
                        for out_ev in _emit_function_call_once(
                            st,
                            emitted_tool_call_keys,
                            emitted_tool_signatures,
                            "stream",
                        ):
                            yield out_ev
                            emitted_structured_tool = True
                continue

            if et == "response.output_item.done":
                item = ev.get("item") or {}
                if item.get("type") == "function_call":
                    st = _seed_function_call_state(call_state, item)
                    if not st["args_parts"] and item.get("arguments"):
                        st["args_parts"].append(str(item.get("arguments") or ""))
                    if not st["emitted"]:
                        for out_ev in _emit_function_call_once(
                            st,
                            emitted_tool_call_keys,
                            emitted_tool_signatures,
                            "stream",
                        ):
                            yield out_ev
                            emitted_structured_tool = True
                continue

            if et in ("response.completed", "response.incomplete"):
                response = ev.get("response") or {}
                _apply_responses_usage(usage, response.get("usage") or {})

                for item in response.get("output") or []:
                    if item.get("type") == "function_call":
                        st = _seed_function_call_state(call_state, item)
                        if not st["args_parts"] and item.get("arguments"):
                            st["args_parts"].append(str(item.get("arguments") or ""))
                        if not st["emitted"]:
                            for out_ev in _emit_function_call_once(
                                st,
                                emitted_tool_call_keys,
                                emitted_tool_signatures,
                                "completed",
                            ):
                                yield out_ev
                                emitted_structured_tool = True

                stop_reason = _map_responses_stop_reason(response, emitted_structured_tool)
                finished = True
                continue

        if not finished:
            raise ProviderError("openai stream ended before the response finished", code="providers.openai.openai_stream_ended_before")

        yield MessageStop(stop_reason=stop_reason, usage=usage)

    def list_models(self, rid: int) -> List[str]:
        try:
            data = _gateway_json(f"{self.base_url}/models", self._headers(), method="GET", rid=rid)
            return sorted(m["id"] for m in data.get("data", []))
        except EigenError as e:
            raise ProviderError(str(e), code=error_code(e)) from e

    def get_model_max_context(self, model: str, rid: int) -> int | None:
        """Best-effort context-length discovery from OpenAI-compatible `/models`.

        vLLM commonly exposes `max_model_len`; other providers may expose
        alternative keys or none at all.
        """
        data = _gateway_json(f"{self.base_url}/models", self._headers(), method="GET", rid=rid)
        return max_context_from_models(data, model)


def max_context_from_models(data, model: str) -> int | None:
    """The context length a server's `/models` listing gives for ``model``, if it gives one.

    vLLM names it `max_model_len`; other servers use other keys or none.
    """
    target = strip_prefix(model)
    rows = data.get("data") if isinstance(data, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("id") not in (target, model):
            continue
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        for source in (row, meta):
            for key in ("max_model_len", "max_context_length", "context_length"):
                val = source.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                    return val
        return None
    return None


def _responses_error_text(error: dict) -> str:
    """The provider's own words for a failed response, with its code when it gave one."""
    message = str(error.get("message") or "no detail given")
    code = error.get("code") or error.get("type")
    return f"{message} ({code})" if code else message


def _map_responses_stop_reason(response: dict, emitted_structured_tool: bool) -> str:
    status = response.get("status")
    if status == "incomplete":
        details = response.get("incomplete_details") or {}
        if details.get("reason") == "max_output_tokens":
            return "max_tokens"
    if emitted_structured_tool:
        return "tool_use"
    return "end_turn"


def _apply_responses_usage(usage: Usage, payload: dict) -> None:
    # The Responses API counts cached tokens inside ``input_tokens``; the
    # canonical ``Usage`` keeps them apart, as Anthropic reports them.
    input_tokens = int(payload.get("input_tokens", 0) or 0)
    input_details = payload.get("input_tokens_details") or {}
    if "cached_tokens" in input_details:
        cached = int(input_details.get("cached_tokens") or 0)
        usage.cache_read_input_tokens = cached
        input_tokens -= cached
    usage.input_tokens = input_tokens
    usage.output_tokens = int(payload.get("output_tokens", 0) or 0)
    details = payload.get("output_tokens_details") or {}
    if "reasoning_tokens" in details:
        usage.reasoning_output_tokens = int(details.get("reasoning_tokens") or 0)


def _tool_call_dedupe_key(state: dict) -> str | None:
    call_id = str(state.get("call_id") or "").strip()
    if call_id:
        return f"call_id:{call_id}"

    name = str(state.get("name") or "").strip()
    args = "".join(state.get("args_parts") or []).strip() or "{}"
    if name:
        return f"sig:{name}:{args}"
    return None


def _tool_call_signature(state: dict) -> str | None:
    name = str(state.get("name") or "").strip()
    if not name:
        return None

    args_raw = "".join(state.get("args_parts") or []).strip() or "{}"
    try:
        parsed = json.loads(args_raw)
        args_norm = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    except json.JSONDecodeError:
        args_norm = args_raw
    return f"{name}:{args_norm}"


def _emit_function_call_once(
    state: dict,
    emitted_keys: set[str],
    emitted_signatures: dict[str, int],
    source: str,
) -> list[ProviderEvent]:
    call_id = str(state.get("call_id") or "")
    sig = _tool_call_signature(state)

    # Some OpenAI-compatible backends replay the same call in
    # response.completed with a chatcmpl-tool-* id after a streamed call_* id.
    if source == "completed" and call_id.startswith("chatcmpl-tool-") and sig:
        if emitted_signatures.get(sig, 0) > 0:
            state["emitted"] = True
            return []

    key = _tool_call_dedupe_key(state)
    if key and key in emitted_keys:
        state["emitted"] = True
        return []

    out = _finalize_function_call_events(state)
    state["emitted"] = True
    if key:
        emitted_keys.add(key)
    if sig:
        emitted_signatures[sig] = emitted_signatures.get(sig, 0) + 1
    return out


def _seed_function_call_state(state: dict[str, dict], item: dict) -> dict:
    item_id = str(item.get("id") or "")
    if not item_id:
        item_id = f"function_call_{len(state)}"

    st = state.setdefault(
        item_id,
        {
            "name": "",
            "call_id": item_id,
            "args_parts": [],
            "emitted": False,
        },
    )
    if item.get("name"):
        st["name"] = str(item.get("name") or "")
    if item.get("call_id"):
        st["call_id"] = str(item.get("call_id") or "")
    return st


def _finalize_function_call_events(state: dict) -> list[ProviderEvent]:
    args = "".join(state.get("args_parts") or []).strip() or "{}"
    return [
        ToolUseStart(id=str(state.get("call_id") or "call_0"), name=str(state.get("name") or "")),
        ToolUseDelta(partial_json=args),
        ContentBlockStop(),
    ]


def _gateway_json(url: str, headers: dict, *, method: str = "GET", rid: int) -> dict:
    return _requester.post_json(url, headers, body=None, method=method, rid=rid)


def _reasoning_from_budget(thinking_budget: int | None) -> dict | None:
    """Map semagentic thinking budget to Responses reasoning effort.

    The runtime uses a coarse optional thinking budget; map it to low/no
    reasoning guidance without forcing a model-specific high-effort policy.

    A budget of zero is *said*, as an effort of none, rather than left unsaid:
    saying nothing leaves the model's own default, which for a reasoning model
    is to reason. That is the whole difference between "no budget" and "no
    thinking", and it is why one field carries both.
    """
    if thinking_budget is None:
        return None
    if thinking_budget <= 0:
        return {"effort": "none"}
    return {"effort": "low"}


