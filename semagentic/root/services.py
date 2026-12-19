"""Root-owned gateway and proxy operations exposed to child supervisors."""

from __future__ import annotations

from ..conversation_log import write_conversation_entry
from ..runtime.errors import EigenError


def _tool_list(value):
    """A node's tool list as a child supervisor sent it. ``None`` is no list, which is every tool."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise EigenError("a tool list must be a list of names", code="root.services.tool_list_must_list")
    return value


class RootServices:
    """The only process with live gateway and proxy lifecycle handles."""

    def __init__(self, gateway, proxy):
        self.gateway = gateway
        self.proxy = proxy

    def route_gateway_log(self) -> None:
        """File the shared gateway's entries under the conversation each is for.

        Guarded rather than assumed, because a test may hand this a gateway
        double that logs nothing and has no writer to set.
        """
        set_log_writer = getattr(self.gateway, "set_log_writer", None)
        if set_log_writer is not None:
            set_log_writer(write_conversation_entry)

    def __call__(self, method: str, params: dict, memory=None, visitor="") -> dict:
        """Serve one request from a child supervisor.

        ``memory`` is the :class:`~semagentic.root.memory.MemoryBinding` root
        made for that child, if any. The child does not send it and cannot:
        root passes it beside the child's request. It gives a memory grant to
        the session of the one task it names.
        """
        if method == "gateway_endpoint":
            host, port = self.gateway.get_endpoint(params.get("rid"))
            return {"host": host, "port": port}
        if method == "register_gateway_session":
            self.gateway.register_session(
                str(params.get("session_id") or ""), str(params.get("token") or ""),
                params.get("rid"), proxy=str(params.get("proxy") or ""),
                allowed_tools=_tool_list(params.get("allowed_tools")),
                disallowed_tools=_tool_list(params.get("disallowed_tools")),
                node=str(params.get("node") or ""),
                indexes=_tool_list(params.get("indexes")) or [],
                memory=memory.grant if memory is not None and params.get("node") == memory.node else None,
                **({"visitor": visitor} if visitor else {}),
            )
            return {}
        if method == "end_gateway_session":
            self.gateway.end_session(str(params.get("session_id") or ""), params.get("rid"))
            return {}
        if method == "grant_voice_session":
            self.gateway.grant_voice(str(params.get("session_id") or ""), str(params.get("provider") or ""), params.get("rid"))
            return {}
        if method == "take_mcp_app":
            return self.gateway.take_mcp_app(
                str(params.get("session_id") or ""), str(params.get("app_id") or ""), params.get("rid"),
            )
        if method == "allow_provider_url":
            if self.proxy is not None:
                self.proxy.allow_provider_url(str(params.get("url") or ""))
            return {}
        if method == "set_workflow_allowlist":
            if self.proxy is not None:
                self.proxy.set_allowlist(params.get("allowlist") or [])
            return {}
        if method == "register_proxy_session":
            if self.proxy is not None:
                self.proxy.register_session(
                    str(params.get("session_id") or ""), str(params.get("token") or ""),
                    node=str(params.get("node") or ""),
                )
            return {}
        if method == "end_proxy_session":
            if self.proxy is not None:
                self.proxy.end_session(str(params.get("session_id") or ""))
            return {}
        if method == "proxy_network":
            network = self.proxy.network_for(str(params.get("session_id") or "")) if self.proxy is not None else None
            return {"network": network}
        if method == "release_proxy_network":
            if self.proxy is not None:
                self.proxy.release_network(str(params.get("session_id") or ""))
            return {}
        if method == "gateway_proxy_url":
            url = self.proxy.gateway_proxy_url(str(params.get("session_id") or ""), str(params.get("token") or "")) if self.proxy is not None else ""
            return {"url": url}
        if method == "proxy_url":
            url = self.proxy.proxy_url(str(params.get("session_id") or ""), str(params.get("token") or "")) if self.proxy is not None else ""
            return {"url": url}
        raise EigenError(f"unknown root service: {method}", code="root.services.unknown_root_service")
