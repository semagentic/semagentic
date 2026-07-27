"""Glob tool.

Filename pattern matching (e.g. ``**/*.py``). Returns matching paths sorted
by modification time (newest first). Read-only
and parallelizable."""

from __future__ import annotations

import os

from ..workspace_path import WorkspacePath
from . import Tool, req_str

MAX_RESULTS = 1000


class GlobTool(Tool):
    name = "Glob"
    description = (
        "Find files by glob pattern (e.g. '**/*.py', 'src/*.rs'). Returns "
        "matching paths sorted by modification time, newest first."
    )

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern to match"},
                "path": {"type": "string", "description": "Base directory (defaults to root)"},
            },
            "required": ["pattern"],
        }

    def call(self, input: dict) -> str:
        pattern = req_str(input, "pattern")
        base = WorkspacePath.check(input["path"]) if input.get("path") else WorkspacePath.root
        matches = []
        for p in base.glob(pattern):
            if p.is_file():
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    mtime = 0
                matches.append((mtime, p))
        matches.sort(key=lambda t: t[0], reverse=True)
        if not matches:
            return "(no matches)"
        out = [str(WorkspacePath.display(p)) for _, p in matches[:MAX_RESULTS]]
        if len(matches) > MAX_RESULTS:
            out.append(f"... ({len(matches) - MAX_RESULTS} more)")
        return "\n".join(out)
