"""Grep tool.

Content search over files. Where the original tool shells out to ripgrep,
this port uses Python's ``re`` and walks the tree itself to stay
dependency-free, honouring an optional ``glob`` filter and ``-i``
case-insensitivity. Three output modes mirror the original:
``files_with_matches`` (default), ``content`` (matching lines with line
numbers), and ``count``."""

from __future__ import annotations

import re

from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool, req_str

MAX_LINES = 500
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".semagentic", "target", ".venv"}


class GrepTool(Tool):
    name = "Grep"
    description = (
        "Search file contents with a regular expression. `glob` filters files "
        "(e.g. '*.py'); `-i` is case-insensitive. `output_mode` is one of "
        "'files_with_matches' (default), 'content', or 'count'."
    )

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex to search for"},
                "path": {"type": "string", "description": "File or directory (defaults to root)"},
                "glob": {"type": "string", "description": "Filter matched files, e.g. '*.py'"},
                "-i": {"type": "boolean", "description": "Case-insensitive"},
                "output_mode": {
                    "type": "string",
                    "enum": ["files_with_matches", "content", "count"],
                },
            },
            "required": ["pattern"],
        }

    def call(self, input: dict) -> str:
        pattern = req_str(input, "pattern")
        flags = re.IGNORECASE if input.get("-i") else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as e:
            raise ToolError(f"invalid regex: {e}")
        base = WorkspacePath.check(input["path"]) if input.get("path") else WorkspacePath.root
        globpat = input.get("glob")
        mode = input.get("output_mode", "files_with_matches")

        files = []
        if base.is_file():
            files = [base]
        else:
            it = base.rglob(globpat) if globpat else base.rglob("*")
            for p in it:
                if p.is_file() and not any(part in _SKIP_DIRS for part in p.parts):
                    files.append(p)

        content_lines, file_hits, counts = [], [], {}
        for f in files:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hit = 0
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hit += 1
                    if mode == "content" and len(content_lines) < MAX_LINES:
                        content_lines.append(f"{WorkspacePath.display(f)}:{i}:{line}")
            if hit:
                file_hits.append(str(WorkspacePath.display(f)))
                counts[str(WorkspacePath.display(f))] = hit

        if mode == "content":
            return "\n".join(content_lines) if content_lines else "(no matches)"
        if mode == "count":
            if not counts:
                return "(no matches)"
            return "\n".join(f"{n}:{p}" for p, n in counts.items())
        return "\n".join(file_hits) if file_hits else "(no matches)"
