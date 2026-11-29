"""ListFiles tool.

Lists a directory's entries (directories suffixed with ``/``). Read-only and
parallelizable. Paths are sandbox-checked."""

from __future__ import annotations

from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool


class LsTool(Tool):
    name = "ListFiles"
    description = "List the entries of a directory. Directories are suffixed with '/'."

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (defaults to '.')"},
            },
        }

    def call(self, input: dict) -> str:
        raw = input.get("path") or "."
        path = WorkspacePath.check(raw)
        if not path.exists():
            raise ToolError(f"ls {path}: no such directory")
        if not path.is_dir():
            raise ToolError(f"ls {path}: not a directory")
        entries = []
        for p in sorted(path.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            entries.append(p.name + ("/" if p.is_dir() else ""))
        if not entries:
            return "(empty directory)"
        return "\n".join(entries)
