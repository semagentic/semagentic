"""Bundled stdio MCP wrapper for an authored Python entrypoint."""

from __future__ import annotations

import json
import math
import runpy
import sys
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
_SCALAR_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}


def describe_tool(tool: dict) -> dict:
    return {key: tool[key] for key in ("name", "description", "inputSchema", "outputSchema") if key in tool}


def _matches_type(value, kind):
    if isinstance(kind, list):
        return any(_matches_type(value, option) for option in kind)
    if kind == "number":
        return type(value) is int or (type(value) is float and math.isfinite(value))
    if kind is None:
        return True
    return isinstance(kind, str) and kind in _SCALAR_TYPES and type(value) is _SCALAR_TYPES[kind]


def _check(value, schema, path):
    """Check the basic object, array and scalar fields of a tool schema."""
    if not _matches_type(value, schema.get("type")) or ("enum" in schema and value not in schema["enum"]):
        raise ValueError(f"{path} does not match its declared schema")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{path} is missing {key}")
        for key, item in value.items():
            subschema = properties.get(key, schema.get("additionalProperties", True))
            if subschema is False:
                raise ValueError(f"{path} has an unexpected field {key}")
            if isinstance(subschema, dict):
                _check(item, subschema, f"{path}.{key}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for number, item in enumerate(value):
            _check(item, schema["items"], f"{path}[{number}]")


class Server:
    def __init__(self, entrypoint: Path, manifest: dict):
        self.entrypoint = entrypoint
        self.description = manifest["description"]
        self.tools = {tool["name"]: tool for tool in manifest["tools"]}
        self.module = None

    def request(self, method, params):
        if method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "semagentic-task-code", "version": "0.1"},
                **({"instructions": self.description} if self.description else {}),
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [describe_tool(tool) for tool in self.tools.values()]}
        if method == "tools/call":
            return self.call(self.tools[params["name"]], params.get("arguments", {}))
        raise NotImplementedError(method)

    def call(self, tool, arguments):
        try:
            _check(arguments, tool["inputSchema"], "arguments")
            # Listing tools reads only the manifest. The first approved call
            # is the first time any author code executes, including imports.
            if self.module is None:
                self.module = runpy.run_path(str(self.entrypoint))
            function = self.module.get(tool["function"])
            if not callable(function):
                raise ValueError(f"{tool['function']} is not a callable in {self.entrypoint.name}")
            result = function(**arguments) if tool["callStyle"] == "keywords" else function(arguments)
            if "outputSchema" in tool:
                _check(result, tool["outputSchema"], "result")
            text = result if isinstance(result, str) else json.dumps(result, allow_nan=False)
        except (ArithmeticError, ImportError, LookupError, OSError, RuntimeError, SyntaxError, TypeError, ValueError) as error:
            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        content = {"content": [{"type": "text", "text": text}]}
        if isinstance(result, dict):
            content["structuredContent"] = result
        return content


def main():
    folder, entrypoint, manifest_path = sys.argv[1:]
    server = Server(Path(entrypoint), json.loads(Path(manifest_path).read_text(encoding="utf-8")))
    sys.path[:0] = list(dict.fromkeys((str(server.entrypoint.parent), folder)))
    # Ordinary prints by author code go to stderr. The saved stream carries
    # just one UTF-8 JSON-RPC message per line.
    wire, sys.stdout = sys.stdout, sys.stderr
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        response = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            response["result"] = server.request(message["method"], message.get("params", {}))
        except NotImplementedError:
            response["error"] = {"code": -32601, "message": "Method not found"}
        except (KeyError, TypeError):
            response["error"] = {"code": -32602, "message": "Invalid params"}
        print(json.dumps(response, allow_nan=False), file=wire, flush=True)


if __name__ == "__main__":
    main()
