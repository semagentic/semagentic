"""OpenAI provider.

Uses ``POST /v1/responses`` for all OpenAI-provider model routes.

Emits canonical ``ProviderEvent`` values so the agent loop remains
provider-agnostic.
"""

from __future__ import annotations

import json
import os
from urllib.parse import urlparse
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

DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAIProvider(Provider):
    kind = ProviderKind.OPENAI

    def __init__(self, base_url: str | None = None):
        # Keep provider startup side-effect free: resolve secrets lazily
        # only when a request actually needs OpenAI auth.
        self.api_key: str | None = None
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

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
        headers = {"Accept": "text/event-stream"}

        if self._requires_openai_api_key():
            api_key = self._resolve_api_key()
            if not api_key:
                raise ProviderError("OPENAI_API_KEY is not set")
            headers["Authorization"] = f"Bearer {api_key}"
            return headers

        # For OpenAI-compatible local hosts (for example vLLM), auth is optional.
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _resolve_api_key(self) -> str:
        if self.api_key is not None:
            return self.api_key
        try:
            self.api_key = get_secret(secret_name_from_env("OPENAI_API_KEY")) or ""
        except SecretStoreError:
            self.api_key = ""
        return self.api_key

    def _requires_openai_api_key(self) -> bool:
        host = (urlparse(self.base_url).hostname or "").lower()
        return host == "api.openai.com"

    # -- streaming ----------------------------------------------------------

    def stream(self, req: StreamRequest) -> Iterator[ProviderEvent]:
        model = strip_prefix(req.model)
        yield from self._stream_responses(req, model)

    def _stream_responses(self, req: StreamRequest, model: str) -> Iterator[ProviderEvent]:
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
        emitted_structured_tool = False
        call_state: dict[str, dict] = {}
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

            et = ev.get("type")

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
                        for out_ev in _finalize_function_call_events(st):
                            yield out_ev
                        st["emitted"] = True
                        emitted_structured_tool = True
                continue

            if et == "response.output_item.done":
                item = ev.get("item") or {}
                if item.get("type") == "function_call":
                    st = _seed_function_call_state(call_state, item)
                    if not st["args_parts"] and item.get("arguments"):
                        st["args_parts"].append(str(item.get("arguments") or ""))
                    if not st["emitted"]:
                        for out_ev in _finalize_function_call_events(st):
                            yield out_ev
                        st["emitted"] = True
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
                            for out_ev in _finalize_function_call_events(st):
                                yield out_ev
                            st["emitted"] = True
                            emitted_structured_tool = True

                stop_reason = _map_responses_stop_reason(response, emitted_structured_tool)
                continue

        if stop_reason is None:
            stop_reason = "tool_use" if emitted_structured_tool else "end_turn"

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
    usage.input_tokens = int(payload.get("input_tokens", 0) or 0)
    usage.output_tokens = int(payload.get("output_tokens", 0) or 0)
    details = payload.get("output_tokens_details") or {}
    if "reasoning_tokens" in details:
        usage.reasoning_output_tokens = int(details.get("reasoning_tokens") or 0)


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


def _reasoning_from_budget(thinking_budget: int | None) -> dict | None:
    """Map semagentic thinking budget to Responses reasoning effort.

    The runtime uses a coarse optional thinking budget; map it to low/no
    reasoning guidance without forcing a model-specific high-effort policy.
    """
    if thinking_budget is None:
        return None
    if thinking_budget <= 0:
        return {"effort": "none"}
    return {"effort": "low"}


