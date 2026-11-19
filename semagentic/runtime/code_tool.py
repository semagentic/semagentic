"""A session's local MCP subprocess and its entries in the workspace tool registry."""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

from ..graph.task_code import CODE_TOOL, CODE_TOOL_PREFIX, validate_python
from .code_server import PROTOCOL_VERSION, describe_tool
from .errors import GraphError, ToolError
from .tools import Tool

START_TIMEOUT = 5.0
CALL_TIMEOUT = 30.0
MAX_FRAME_BYTES = 256 * 1024
MAX_RESULT_CHARS = 24_000
_ENV = ("PATH", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")


class CodeTool(Tool):
    grant_name = CODE_TOOL

    def __init__(self, server: LocalCodeServer, tool: dict, instructions: str):
        self.server = server
        self.tool = tool
        self.name = CODE_TOOL_PREFIX + tool["name"]
        description = [piece for piece in (instructions, tool["description"]) if piece]
        if "outputSchema" in tool:
            description.append("Returns JSON with this schema: " + json.dumps(tool["outputSchema"]))
        self.description = "\n".join(description)

    def input_schema(self) -> dict:
        return self.tool["inputSchema"]

    def requires_approval(self, input: dict) -> bool:
        return True

    def call(self, input: dict) -> str:
        reply = self.server.request("tools/call", {"name": self.tool["name"], "arguments": input})
        content = reply.get("content")
        if not isinstance(content, list):
            raise ToolError("the code server returned invalid tool content")
        text = "\n".join(
            item["text"] for item in content
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
        text = text[:MAX_RESULT_CHARS] + ("\n[Result truncated]" if len(text) > MAX_RESULT_CHARS else "")
        if reply.get("isError"):
            raise ToolError(text or "the code tool reported an error")
        return text


class LocalCodeServer:
    """Own the subprocess and its stdio connection for a runtime session."""

    def __init__(self):
        self._process = None
        self._next_id = 1
        self._buffer = bytearray()

    def start(self, folder: Path, workspace: str) -> list[CodeTool]:
        started = False
        label = str(folder)
        try:
            manifest = folder / ".tools.json"
            registration = json.loads(manifest.read_bytes())
            label = registration["entrypoint"]
            entrypoint = (folder / label).resolve()
            if not entrypoint.is_relative_to(folder.resolve()) or not entrypoint.is_file():
                raise ValueError("the entrypoint is missing from the mounted code bundle")
            tools = registration["tools"]
            for path in sorted(folder.rglob("*.py")):
                if path.is_file():
                    validate_python(path.relative_to(folder).as_posix(), path.read_bytes())
            self._process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-u", "-X", "utf8", str(Path(__file__).with_name("code_server.py")),
                 str(folder), str(entrypoint), str(manifest)],
                cwd=workspace, env={key: os.environ[key] for key in _ENV if key in os.environ},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            os.set_blocking(self._process.stdin.fileno(), False)
            os.set_blocking(self._process.stdout.fileno(), False)
            reply = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "semagentic", "version": "0.1"},
            }, timeout=START_TIMEOUT)
            if reply.get("protocolVersion") != PROTOCOL_VERSION or "tools" not in reply.get("capabilities", {}):
                raise ToolError("the local code server did not initialize as an MCP tool server")
            instructions = reply.get("instructions", "")
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"}, time.monotonic() + START_TIMEOUT)
            registration = self.request("tools/list", {}, timeout=START_TIMEOUT)
            expected = [describe_tool(tool) for tool in tools]
            if registration.get("tools") != expected:
                raise ToolError("the local code server did not register the declared tools")
            registered = [CodeTool(self, tool, instructions) for tool in registration["tools"]]
            started = True
            return registered
        except (OSError, KeyError, TypeError, ValueError, ToolError) as error:
            raise GraphError(f"could not start the code server for {label}: {error}",
                             code="runtime.code_tool.start_failed") from error
        finally:
            if not started:
                self.close()

    def request(self, method: str, params: dict, *, timeout: float | None = None) -> dict:
        if timeout is None:
            timeout = CALL_TIMEOUT
        if self._process is None:
            raise ToolError("the local code server has stopped. Start a new task session to run it again")
        request_id = self._next_id
        self._next_id += 1
        deadline = time.monotonic() + timeout
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        try:
            data = self._frame(message)
        except (TypeError, ValueError) as error:
            raise ToolError(f"could not encode code tool arguments: {error}") from error
        try:
            self._write(data, deadline)
            reply = self._read(deadline)
            if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id:
                raise ValueError("unexpected JSON-RPC reply")
            if "error" in reply:
                error = reply["error"]
                if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                    raise ValueError("invalid JSON-RPC error")
                raise ToolError(f"code server: {error['message']}")
            if not isinstance(reply.get("result"), dict):
                raise ValueError("missing result object")
            return reply["result"]
        except (OSError, ValueError, RecursionError) as error:
            self.close()
            raise ToolError(f"{method}: local code server {error}") from error

    @staticmethod
    def _frame(message: dict) -> bytes:
        data = (json.dumps(message, allow_nan=False) + "\n").encode("utf-8")
        if len(data) > MAX_FRAME_BYTES:
            raise ValueError("the code tool request is too large")
        return data

    def _send(self, message: dict, deadline: float) -> None:
        self._write(self._frame(message), deadline)

    @staticmethod
    def _wait(read, write, deadline: float) -> None:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError("timed out")
        readable, writable, _ = select.select(read, write, [], timeout)
        if not (readable or writable):
            raise TimeoutError("timed out")

    def _write(self, data: bytes, deadline: float) -> None:
        fd = self._process.stdin.fileno()
        pending = memoryview(data)
        while pending:
            self._wait([], [fd], deadline)
            pending = pending[os.write(fd, pending):]

    def _read(self, deadline: float) -> dict:
        fd = self._process.stdout.fileno()
        while b"\n" not in self._buffer:
            if len(self._buffer) >= MAX_FRAME_BYTES:
                raise ValueError("reply exceeded the size limit")
            self._wait([fd], [], deadline)
            chunk = os.read(fd, min(8192, MAX_FRAME_BYTES - len(self._buffer)))
            if not chunk:
                raise OSError("closed its output")
            self._buffer.extend(chunk)
        line, _, self._buffer = self._buffer.partition(b"\n")
        return json.loads(line)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        finally:
            # A tool can launch children of its own. The subprocess has its
            # own process group so shutting it down is local.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.stdout.close()
