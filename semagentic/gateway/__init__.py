"""Tool gateway tools.

Credentialed tools live here so the agent runtime can keep them separate from
workspace-local tools.
"""

from __future__ import annotations

from ..runtime.tools import ToolRegistry

from .proxy import GatewayProxy, ProxyDecision

__all__ = ["GatewayProxy", "ProxyDecision", "default"]


def default() -> ToolRegistry:
    from .search import WebSearchTool
    from .web import WebFetchTool

    r = ToolRegistry()
    r.register(WebSearchTool())
    r.register(WebFetchTool())
    return r