"""Bash tool.

Runs a shell command in the working directory. Mutating and potentially
destructive, so it requires approval under ``ask`` mode; a heuristic flags
obviously-destructive commands (``rm -rf``, ``git push --force``, ``dd``,
etc.) so the REPL can warn before running. Output is captured (stdout +
stderr) and truncated to a context-friendly cap, matching the original
tool's ``TOOL_RESULT_CONTEXT_LIMIT`` behaviour."""

from __future__ import annotations

import subprocess

from ..errors import ToolError
from ..sandbox import Sandbox
from . import Tool, opt_int, req_str

OUTPUT_LIMIT = 50_000  # bytes, ~ TOOL_RESULT_CONTEXT_LIMIT
DEFAULT_TIMEOUT = 120

_DESTRUCTIVE = [
    "rm -rf",
    "rm -fr",
    "git push --force",
    "git push -f",
    "mkfs",
    "dd if=",
    ":(){",  # fork bomb
    "> /dev/sda",
    "chmod -R 000",
    "drop table",
    "drop database",
]


def is_destructive(cmd: str) -> bool:
    low = cmd.lower()
    return any(sig in low for sig in _DESTRUCTIVE)


class BashTool(Tool):
    name = "Bash"
    description = (
        "Run a shell command in the working directory and return its combined "
        "stdout/stderr. Prefer dedicated tools (Read/Grep/Glob/Edit/Write) when "
        "one fits. Long output is truncated."
    )

    def requires_approval(self, input: dict) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run"},
                "timeout": {"type": "integer", "description": f"Seconds (default {DEFAULT_TIMEOUT})"},
            },
            "required": ["command"],
        }

    def call(self, input: dict) -> str:
        command = req_str(input, "command")
        timeout = opt_int(input, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(Sandbox.root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise ToolError(f"command timed out after {timeout}s")
        except OSError as e:
            raise ToolError(f"failed to run command: {e}")

        out = proc.stdout or ""
        err = proc.stderr or ""
        combined = out
        if err:
            combined += ("\n" if combined else "") + err
        if len(combined) > OUTPUT_LIMIT:
            combined = combined[:OUTPUT_LIMIT] + f"\n... [truncated at {OUTPUT_LIMIT} bytes]"
        if proc.returncode != 0:
            combined = f"[exit {proc.returncode}]\n{combined}"
        return combined if combined.strip() else "(no output)"
