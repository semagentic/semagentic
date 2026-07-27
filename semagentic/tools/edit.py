"""Edit tool.

Exact string replacement in a file. ``old_string`` must occur exactly once
unless ``replace_all`` is set; otherwise the edit is rejected so the model
must supply more surrounding context. Mutating → requires approval under
``ask`` mode."""

from __future__ import annotations

from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool, req_str


class EditTool(Tool):
    name = "Edit"
    description = (
        "Replace an exact string in a file. `old_string` must match exactly "
        "(including whitespace) and be unique in the file unless `replace_all` "
        "is true. Fails if the string is absent or ambiguous."
    )

    def requires_approval(self, input: dict) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to edit"},
                "old_string": {"type": "string", "description": "Exact text to replace"},
                "new_string": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence"},
            },
            "required": ["path", "old_string", "new_string"],
        }

    def call(self, input: dict) -> str:
        path = WorkspacePath.check(req_str(input, "path"), for_write=True)
        old = req_str(input, "old_string")
        new = req_str(input, "new_string")
        replace_all = bool(input.get("replace_all", False))
        if old == new:
            raise ToolError("old_string and new_string are identical")
        if not path.exists():
            raise ToolError(f"edit {path}: no such file")
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as e:
            raise ToolError(f"read {path}: {e}")

        count = content.count(old)
        if count == 0:
            raise ToolError(
                f"old_string not found in {WorkspacePath.display(path)} — it must match exactly"
            )
        if count > 1 and not replace_all:
            raise ToolError(
                f"old_string is not unique in {WorkspacePath.display(path)} ({count} matches); "
                f"add surrounding context or set replace_all"
            )
        updated = content.replace(old, new) if replace_all else content.replace(old, new, 1)
        try:
            path.write_text(updated, encoding="utf-8")
        except OSError as e:
            raise ToolError(f"write {path}: {e}")
        n = count if replace_all else 1
        return f"Replaced {n} occurrence(s) in {WorkspacePath.display(path)}"
