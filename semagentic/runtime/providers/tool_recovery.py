"""Shared helpers for recovering tool calls from plain text JSON output."""

from __future__ import annotations

import json
import re

from ..types import ToolDef


_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def recover_tool_from_text(text: str, tools: list[ToolDef]):
    """Best-effort recovery when a model emits tool JSON as plain text.

    Returns ``(tool_name, args)`` when a tool call can be inferred.
    """
    text = text.strip()
    if not text or not tools:
        return None

    candidates = _FENCED.findall(text)
    if not candidates and text.startswith("{") and text.endswith("}"):
        candidates = [text]

    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        name = obj.get("name") or obj.get("tool")
        args = obj.get("arguments", obj.get("input"))

        if isinstance(name, str) and isinstance(args, dict):
            if any(t.name == name for t in tools):
                return name, args

        if args is None:
            args = obj
        if not isinstance(args, dict):
            continue

        inferred = _infer_tool_for_args(args, tools)
        if inferred is not None:
            return inferred, args
    return None


def _infer_tool_for_args(args: dict, tools: list[ToolDef]) -> str | None:
    """Infer a tool name from argument keys using JSON-schema-like hints."""
    keys = set(args.keys())
    if not keys:
        return None

    best_name = None
    best_score = -1
    tie = False

    for tool in tools:
        schema = tool.input_schema or {}
        props = schema.get("properties") if isinstance(schema, dict) else {}
        if not isinstance(props, dict):
            props = {}
        prop_keys = set(props.keys())

        required = schema.get("required") if isinstance(schema, dict) else []
        if not isinstance(required, list):
            required = []
        req_keys = {k for k in required if isinstance(k, str)}

        if req_keys and not req_keys.issubset(keys):
            continue
        if prop_keys and not keys.issubset(prop_keys):
            continue

        score = len(keys & prop_keys) + len(req_keys)
        if score > best_score:
            best_name = tool.name
            best_score = score
            tie = False
        elif score == best_score and score >= 0:
            tie = True

    if best_score < 0 or tie:
        return None
    return best_name
