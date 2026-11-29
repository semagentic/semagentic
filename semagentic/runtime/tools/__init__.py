"""Tool layer.

The ``Tool`` base class and the ``ToolRegistry`` that dispatches a model's
``tool_use`` by name. Each tool declares a name, description, and JSON-Schema
input; ``requires_approval`` gates mutating tools under the ``ask`` permission
mode, and ``parallelizable`` marks read-only tools that are safe to fan out.

Workspace tools stay in the runtime and are registered by ``ToolRegistry.default``.
Credentialed tools live in ``semagentic.gateway`` and are registered there, by
``semagentic.gateway.default``. This module deliberately offers no way to build
that registry: constructing a credentialed tool here would put the code that
reads the user's keychain in the runtime's process, which is exactly the
boundary the architecture draws (§1.2, §4.2). The runtime sees those tools only
as :class:`~semagentic.runtime.gateway_catalog.GatewayToolCatalog` descriptors.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ..errors import ToolError
from ..types import ToolDef, ToolResultContent


class Tool:
    """Base class every tool implements. Mirrors the original ``Tool`` trait."""

    name: str = ""
    description: str = ""
    grant_name: str = ""

    def input_schema(self) -> dict:
        return {"type": "object", "properties": {}}

    def call(self, input: dict) -> str:
        """Run the tool and return a text result. Raise ``ToolError`` on
        failure — the agent loop turns that into an ``is_error`` tool_result
        so the model can recover."""
        raise NotImplementedError

    def call_multimodal(self, input: dict) -> ToolResultContent:
        """Multimodal variant. Default wraps ``call`` as text; the ReadFiles tool
        overrides this to return inline image blocks."""
        return ToolResultContent.text(self.call(input))

    def requires_approval(self, input: dict) -> bool:
        """Whether this tool needs user approval under ``ask`` mode. Default
        ``False`` (read-only); mutating tools override to ``True``."""
        return False

    def parallelizable(self) -> bool:
        """Read-only, no-approval, no-shared-state → safe to run concurrently."""
        return False

    def ends_turn(self, input: dict) -> bool:
        """Whether a successful call completes the current agent turn."""
        return False

    def to_def(self) -> ToolDef:
        return ToolDef(name=self.name, description=self.description, input_schema=self.input_schema())


class ToolRegistry:
    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def names(
        self, allowed: Optional[List[str]] = None, disallowed: Optional[List[str]] = None
    ) -> List[str]:
        """The tools a caller under these grants has, in registration order.

        Derived from :meth:`defs` rather than from the registry directly, so the
        list a node is *told* it has cannot differ from the list it is *given*.
        Telling a model about a tool the API will not accept a call to is a good
        way to get it calling that tool anyway.
        """
        return [d.name for d in self.defs(allowed, disallowed)]

    def defs(self, allowed: Optional[List[str]] = None, disallowed: Optional[List[str]] = None) -> List[ToolDef]:
        out = []
        for name, tool in self._tools.items():
            grant = tool.grant_name or name
            if allowed is not None and grant not in allowed:
                continue
            if disallowed is not None and (grant in disallowed or name in disallowed):
                continue
            out.append(tool.to_def())
        return out

    def call(self, name: str, input: dict) -> str:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool: {name}")
        return tool.call(input)

    def call_multimodal(self, name: str, input: dict) -> ToolResultContent:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool: {name}")
        return tool.call_multimodal(input)

    @staticmethod
    def default() -> "ToolRegistry":
        from .read import ReadTool
        from .write import WriteTool
        from .edit import EditTool
        from .ls import LsTool
        from .glob import GlobTool
        from .grep import GrepTool
        from .bash import BashTool
        from .todo import TodoWriteTool

        r = ToolRegistry()
        r.register(LsTool())
        r.register(ReadTool())
        r.register(WriteTool())
        r.register(EditTool())
        r.register(GlobTool())
        r.register(GrepTool())
        r.register(BashTool())
        r.register(TodoWriteTool())
        return r


# -- small shared helpers, mirroring tools::{req_str, opt_*} ----------------

def req_str(input: dict, key: str) -> str:
    v = input.get(key)
    if not isinstance(v, str):
        raise ToolError(f"missing or non-string required parameter: {key!r}")
    return v


def opt_int(input: dict, key: str, default=None):
    v = input.get(key)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default
