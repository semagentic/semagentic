"""Bash tool.

Runs a shell command in the working directory. Mutating and potentially
destructive, so it requires approval under ``ask`` mode; a heuristic flags
obviously-destructive commands (``rm -rf``, ``git push --force``, ``dd``,
etc.) so the REPL can warn before running. Output is captured (stdout +
stderr) and truncated to a context-friendly cap, matching the original
tool's ``TOOL_RESULT_CONTEXT_LIMIT`` behaviour."""

from __future__ import annotations

import os
import shutil
import subprocess

from ..errors import ToolError
from ..workspace_path import WorkspacePath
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
    "del /f /s /q",
    "rmdir /s /q",
    "remove-item -recurse -force",
    "format c:",
]


def is_destructive(cmd: str) -> bool:
    low = cmd.lower()
    return any(sig in low for sig in _DESTRUCTIVE)


class BashTool(Tool):
    name = "Bash"
    description = (
        "Run a shell command in the working directory and return its combined "
        "stdout/stderr. Shell defaults are OS-aware (PowerShell on Windows, "
        "Bash/Sh on Unix). Prefer dedicated tools (ReadFiles/Grep/Glob/Edit/WriteFiles) "
        "when one fits. Long output is truncated."
    )

    def requires_approval(self, input: dict) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run"},
                "timeout": {"type": "integer", "description": f"Seconds (default {DEFAULT_TIMEOUT})"},
                "shell": {
                    "type": "string",
                    "description": "Shell to use: auto|bash|sh|powershell|cmd (default auto)",
                    "enum": ["auto", "bash", "sh", "powershell", "cmd"],
                },
            },
            "required": ["command"],
        }

    def call(self, input: dict) -> str:
        command = req_str(input, "command")
        timeout = opt_int(input, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT
        shell_mode = input.get("shell", "auto")
        if not isinstance(shell_mode, str):
            raise ToolError("'shell' must be a string when provided")
        shell_mode = shell_mode.strip().lower() or "auto"

        argv = self._build_command(shell_mode, command)
        try:
            proc = subprocess.run(
                argv,
                shell=False,
                cwd=str(WorkspacePath.root),
                # This process's stdin carries the frames it is sent, and a command must not read them.
                stdin=subprocess.DEVNULL,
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

    def _build_command(self, shell_mode: str, command: str) -> list[str]:
        if shell_mode == "auto":
            shell_mode = "powershell" if os.name == "nt" else "bash"

        if shell_mode == "bash":
            exe = shutil.which("bash")
            if exe:
                return [exe, "-lc", command]
            if os.name == "nt":
                raise ToolError("bash is not available on this machine")
            # On Unix-like systems, fall back to POSIX sh.
            sh_exe = shutil.which("sh")
            if not sh_exe:
                raise ToolError("neither bash nor sh is available on this machine")
            return [sh_exe, "-lc", command]

        if shell_mode == "sh":
            exe = shutil.which("sh")
            if not exe:
                raise ToolError("sh is not available on this machine")
            return [exe, "-lc", command]

        if shell_mode == "powershell":
            exe = shutil.which("powershell") or shutil.which("pwsh")
            if not exe:
                if os.name != "nt":
                    raise ToolError("PowerShell is not available on this machine")
                return ["cmd.exe", "/d", "/s", "/c", command]
            return [exe, "-NoProfile", "-NonInteractive", "-Command", command]

        if shell_mode == "cmd":
            if os.name != "nt":
                raise ToolError("cmd shell is only available on Windows")
            return ["cmd.exe", "/d", "/s", "/c", command]

        raise ToolError("unsupported shell; use one of: auto, bash, sh, powershell, cmd")
