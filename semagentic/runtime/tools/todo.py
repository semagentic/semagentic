"""TodoWrite tool.

The agent's private scratchpad. It writes a markdown checklist to
``scratch/todos.md`` in the node's workspace. ``scratch/`` is kept from one run to
the next within a conversation, so the checklist is still there on the next run.
Items carry a status: ``pending`` / ``in_progress`` / ``completed``.

It writes a path of its own rather than one the model chose, so there is nothing
for ``WorkspacePath.check`` to guard against: the destination is fixed and
inside the workspace by construction."""

from __future__ import annotations

from ...graph.layout import scratch_dir
from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool

_MARK = {"pending": "[ ]", "in_progress": "[-]", "completed": "[x]"}


class TodoWriteTool(Tool):
    name = "TodoWrite"
    description = (
        "Write or update the agent's todo checklist for multi-step work. "
        "Pass the full list each call. Each item is {content, status} where "
        "status is 'pending', 'in_progress', or 'completed'. Keep exactly one "
        "item 'in_progress' at a time."
    )

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                            },
                        },
                        "required": ["content", "status"],
                    },
                }
            },
            "required": ["todos"],
        }

    def call(self, input: dict) -> str:
        todos = input.get("todos")
        if not isinstance(todos, list):
            raise ToolError("missing or non-array required parameter: 'todos'")
        lines = ["# Todos", ""]
        for item in todos:
            status = item.get("status", "pending")
            mark = _MARK.get(status, "[ ]")
            lines.append(f"- {mark} {item.get('content', '')}")
        text = "\n".join(lines) + "\n"

        directory = scratch_dir(WorkspacePath.root)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "todos.md").write_text(text, encoding="utf-8")
        except OSError as e:
            raise ToolError(f"write todos: {e}")

        done = sum(1 for t in todos if t.get("status") == "completed")
        return f"Updated {len(todos)} todos ({done} completed)."
