"""WriteFiles tool.

Creates or overwrites a file with the given content. Mutating, so it
requires approval under ``ask`` mode. Parent directories are created as
needed. Paths are sandbox-checked for write (rejects the reserved control
directory)."""

from __future__ import annotations

from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool, req_str


class WriteTool(Tool):
    name = "WriteFiles"
    description = (
        "Write content to a file, creating it or overwriting it entirely. "
        "Parent directories are created automatically. Use Edit for in-place "
        "changes to an existing file."
    )

    def requires_approval(self, input: dict) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to write"},
                "content": {"type": "string", "description": "Full file content"},
            },
            "required": ["path", "content"],
        }

    def call(self, input: dict) -> str:
        path = WorkspacePath.check(req_str(input, "path"), for_write=True)
        content = input.get("content")
        if not isinstance(content, str):
            raise ToolError("missing or non-string required parameter: 'content'")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError as e:
            raise ToolError(f"write {path}: {e}")
        nbytes = len(content.encode("utf-8"))
        return f"Wrote {nbytes} bytes to {WorkspacePath.display(path)}"
