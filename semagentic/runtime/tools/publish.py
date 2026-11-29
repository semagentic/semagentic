"""PublishFiles tool.

Publishes a file for the other nodes in the workflow to read, by copying it
into the folder the supervisor assigned this node to publish in. Root
publishes that folder when the work the node was part of finishes, so the
copy is the whole of what this tool does. Registered only for a node that
publishes. Mutating, so it requires approval under ``ask`` mode.
"""

from __future__ import annotations

import shutil

from ...graph.spec import PUBLISH_TOOL
from ..errors import ToolError
from ..workspace_path import WorkspacePath
from . import Tool, req_str


class PublishFilesTool(Tool):
    name = PUBLISH_TOOL
    description = (
        "Publish a file for the other nodes in this workflow to read. The file is "
        "published under its own name, and replaces a published file of that name."
    )

    def requires_approval(self, input: dict) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path of the file to publish"},
            },
            "required": ["path"],
        }

    def call(self, input: dict) -> str:
        folder = WorkspacePath.publish
        if folder is None:
            raise ToolError("this node has no folder to publish in")
        source = WorkspacePath.check(req_str(input, "path"))
        if not source.is_file():
            raise ToolError(f"not a file: {WorkspacePath.display(source)}")
        target = folder / source.name
        if target == source:
            return f"{source.name} is already published"
        try:
            shutil.copyfile(source, target)
        except OSError as e:
            raise ToolError(f"publish {WorkspacePath.display(source)}: {e}")
        return f"Published {source.name}"
