"""Tool gateway worker process.

Runs credentialed tools out-of-process and communicates over JSON lines on
stdin/stdout.
"""

from __future__ import annotations

import json
import sys

from ..runtime.tools import ToolRegistry


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def main() -> int:
    registry = ToolRegistry.gateway_default()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"id": None, "ok": False, "error": "invalid JSON request"})
            continue

        rid = req.get("id")
        method = req.get("method")

        if method == "ping":
            _emit({"id": rid, "ok": True, "result": "pong"})
            continue

        if method == "shutdown":
            _emit({"id": rid, "ok": True, "result": "bye"})
            return 0

        if method != "invoke":
            _emit({"id": rid, "ok": False, "error": f"unknown method: {method}"})
            continue

        tool_name = req.get("tool")
        input_dict = req.get("input")
        if not isinstance(tool_name, str):
            _emit({"id": rid, "ok": False, "error": "'tool' must be a string"})
            continue
        if not isinstance(input_dict, dict):
            input_dict = {}

        tool = registry.get(tool_name)
        if tool is None:
            _emit({"id": rid, "ok": False, "error": f"unknown tool: {tool_name}"})
            continue

        try:
            content = tool.call_multimodal(input_dict)
            _emit({"id": rid, "ok": True, "content": content.to_wire()})
        except Exception as e:
            _emit({"id": rid, "ok": False, "error": str(e)})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())