"""What a client asks of root about MCP servers: configure, review, approve.

Root keeps the configuration and decides whether a server is approved. The
gateway does everything that touches a server or a secret. Root never holds a
secret's value: it sends the gateway the *name* of the secret a server uses.

**Approving is two requests, and the second names what the first showed.**
``review_mcp_server`` has the gateway fetch the server's live tools and answers
them with their fingerprint. ``approve_mcp_server`` carries that fingerprint
back, and root stores the tools it showed for it. A server that changes its
tools between the two is not approved by accident: the stored tools are the
ones the user was shown, and the gateway compares the live ones with them
before a session's first call.
"""

from __future__ import annotations

import ipaddress
import secrets
import threading
from typing import Dict, Optional, Tuple

from ..egress import effective_allowlist, host_allowed
from ..runtime.errors import EigenError
from ..supervisor.runner import mint_session_token
from ..supervisor.workspace import read_graph, withdraw_tools
from .spec import McpServerSpec, split_tool_name, tool_name
from .apps import MAPBOX_ENDPOINT, app_context
from .mapbox import API_HOST
from .store import (
    approve_server,
    approved_tools,
    read_server,
    read_servers,
    remove_server,
    write_server,
)

METHODS = frozenset({
    "list_mcp_servers",
    "save_mcp_server",
    "remove_mcp_server",
    "review_mcp_server",
    "approve_mcp_server",
})


def _proxy_session_id(server: str) -> str:
    return f"mcp/{server}"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# The last review of each server: what it was reviewed as, and what the
# gateway answered. Kept between the two requests of an approval, and gone when
# this process stops. Module-level because root builds a new ``Root`` when its
# channels change, and an approval must not fail for having straddled that.
_reviewed: Dict[str, Tuple[McpServerSpec, dict]] = {}
_lock = threading.Lock()


def approved_tool_names() -> set[str]:
    """Tools covered by a local approval and no outstanding change in the last review."""
    names = set()
    for spec in read_servers():
        approved = approved_tools(spec)
        if approved is None:
            continue
        with _lock:
            reviewed = _reviewed.get(spec.name)
        if reviewed and reviewed[0] == spec and reviewed[1]["hash"] != approved["hash"]:
            continue
        names.update(tool_name(spec.name, tool["name"]) for tool in approved["tools"])
    return names


class McpAdmin:
    """Serves the MCP requests of a client attached to this root."""

    def __init__(self, gateway, proxy=None):
        self.gateway = gateway
        self.proxy = proxy

    def handle(self, method: str, params, rid) -> dict:
        if not isinstance(params, dict):
            raise EigenError("MCP server settings must be an object", code="mcp.admin.mcp_server_settings_must")
        if method == "list_mcp_servers":
            return {"servers": [self._entry(spec, rid) for spec in read_servers()]}
        if method == "save_mcp_server":
            return self._save(params, rid)
        name = params.get("name")
        spec = read_server(name) if isinstance(name, str) else None
        if spec is None:
            raise EigenError(f"there is no MCP server called {name!r}", code="mcp.admin.no_mcp_server_called")
        if method == "remove_mcp_server":
            # Taken out of every task first. A task that still named the
            # server's tools would be given them again by a server added later
            # under the same name, without anyone ticking them.
            nodes = withdraw_tools(lambda tool: (split_tool_name(tool) or ("",))[0] == spec.name)
            remove_server(spec.name)
            with _lock:
                _reviewed.pop(spec.name, None)
            return {"removed": spec.name, "nodes": nodes}
        if method == "review_mcp_server":
            return self._review(spec, rid)
        if method == "approve_mcp_server":
            return self._approve(spec, params.get("hash"), rid)
        raise EigenError(f"unknown MCP request: {method}", code="mcp.admin.unknown_mcp_request")

    def _entry(self, spec: McpServerSpec, rid) -> dict:
        """One server as a client lists it, with its approved tools as a review shows them.

        Tool names are the ones a task is granted.
        """
        approved = approved_tools(spec)
        present = None
        if spec.secret:
            try:
                present = self.gateway.secret_present(rid, spec.secret)
            except EigenError:
                # A name no custom secret can have. The review says so in full.
                present = False
        return {
            **spec.to_dict(),
            "host": spec.host,
            "approved": approved is not None,
            "secret_present": present,
            "tools": [
                {
                    "name": tool_name(spec.name, tool["name"]),
                    "description": tool["description"],
                    "input_schema": tool["input_schema"],
                    **({"_meta": tool["_meta"]} if "_meta" in tool else {}),
                }
                for tool in (approved["tools"] if approved else [])
            ],
        }

    def _save(self, params: dict, rid) -> dict:
        fields = {key: params.get(key) for key in ("name", "url", "secret", "header", "query") if params.get(key) is not None}
        if isinstance(fields.get("name"), str):
            # A name is a folder name, and on a filesystem that ignores case
            # two names differing only in case are one folder. So a name is
            # stored in lowercase, whatever case it was typed in.
            fields["name"] = fields["name"].lower()
        spec = McpServerSpec.from_dict(fields)
        if spec.secret:
            # Asked for the refusal, not the answer: the gateway is what knows
            # which names a custom secret may have, and a built-in one is not
            # among them.
            self.gateway.secret_present(rid, spec.secret)
        write_server(spec)
        return self._entry(spec, rid)

    def _review(self, spec: McpServerSpec, rid) -> dict:
        self._check_egress(spec)
        session_id = _proxy_session_id(spec.name)
        proxy_url = ""
        if self.proxy is not None:
            token = mint_session_token()
            # This fetch belongs to no node, so it has a proxy identity of its
            # own, allowed the one host being reviewed.
            self.proxy.register_session(session_id, token, allowlist=[spec.host])
            proxy_url = self.proxy.gateway_proxy_url(session_id, token)
        try:
            result = self.gateway.review_mcp_server(spec, rid, proxy=proxy_url)
        finally:
            if self.proxy is not None:
                self.proxy.end_session(session_id)
        tools, fingerprint = result.get("tools"), result.get("hash")
        if not isinstance(tools, list) or not isinstance(fingerprint, str):
            raise EigenError(f"the review of MCP server {spec.name} came back malformed", code="mcp.admin.review_mcp_server_came")
        with _lock:
            _reviewed[spec.name] = (spec, result)
        approved = approved_tools(spec)
        return {
            "name": spec.name,
            "hash": fingerprint,
            "tools": [
                {
                    "name": tool_name(spec.name, tool["name"]),
                    "description": tool["description"],
                    "input_schema": tool["input_schema"],
                    **({"_meta": tool["_meta"]} if "_meta" in tool else {}),
                }
                for tool in tools
            ],
            "skipped": result.get("skipped") or [],
            # Whether what the server offers now is what was approved.
            "approved": approved is not None and approved["hash"] == fingerprint,
        }

    def _app_server(self, app: dict, visitor: bool) -> McpServerSpec:
        tool, fingerprint = app.get("tool"), app.get("hash")
        parts = split_tool_name(tool)
        spec = read_server(parts[0]) if parts is not None else None
        if spec is None or not isinstance(fingerprint, str):
            raise EigenError("the interactive map's server is unavailable", code="mcp.admin.interactive_map_server_unavailable")
        if visitor and (spec.url != MAPBOX_ENDPOINT or parts[1] != "render_map_tool"):
            raise EigenError("Only the hosted Mapbox viewer is supported.", code="mcp.admin.visitor_map_source")
        approved = approved_tools(spec)
        if (
            approved is None or approved["hash"] != fingerprint
            or app.get("context") != app_context(spec.to_dict(), fingerprint)
        ):
            raise EigenError("the interactive map's approval changed; regenerate the map", code="mcp.admin.interactive_map_approval_changed")
        self._check_egress(spec)
        return spec

    def read_app(self, app: dict, rid, *, visitor: bool = False, tile: str = "") -> dict:
        """Fetch a conversation's app without granting arbitrary resource access."""
        spec = self._app_server(app, visitor)
        options = {}
        hosts = [spec.host]
        if visitor:
            # Only the installed map viewer uses the provider API. A tile read
            # needs no access to MCP or to the contents of the saved route.
            hosts = [API_HOST] if tile else [spec.host, API_HOST]
            options = {"visitor": True, "map_request": {"tile": tile} if tile else {
                "result": app.get("result"), "resources": app.get("resources", {}),
            }}
        session_id = f"mcp-app/{secrets.token_hex(8)}"
        proxy_url = ""
        if self.proxy is not None:
            token = mint_session_token()
            self.proxy.register_session(session_id, token, allowlist=hosts)
            proxy_url = self.proxy.gateway_proxy_url(session_id, token)
        try:
            document = self.gateway.read_mcp_app(spec, app["tool"], app["hash"], rid, proxy=proxy_url, **options)
            if visitor:
                # An operator may withdraw approval during the resource fetch.
                self._app_server(app, visitor)
            return document
        finally:
            if self.proxy is not None:
                self.proxy.end_session(session_id)

    def _approve(self, spec: McpServerSpec, fingerprint, rid) -> dict:
        with _lock:
            reviewed = _reviewed.get(spec.name)
        if reviewed is None or reviewed[0] != spec or reviewed[1].get("hash") != fingerprint:
            raise EigenError(
                f"MCP server {spec.name} has changed since it was reviewed. Review it again before approving", code="mcp.admin.mcp_server_changed_since"
            )
        approve_server(spec, reviewed[1]["tools"])
        return self._entry(spec, rid)

    def _check_egress(self, spec: McpServerSpec) -> None:
        """Refuse a review of a host the workflow's nodes could not reach either.

        The managed proxy allows semagentic's own hosts and the ones the
        workflow lists. An MCP server's host is not added for the user. A
        server on this machine is reached without the proxy.
        """
        if self.proxy is None or not getattr(self.proxy, "managed", False) or _is_loopback(spec.host):
            return
        if not host_allowed(spec.host, effective_allowlist(read_graph().settings.egress_allowlist)):
            raise EigenError(
                f"{spec.host} is not in the workflow's host allowed list, so no task could reach MCP server "
                f"{spec.name}. Add {spec.host} under Workflow → Settings, then review the server", code="mcp.admin.not_workflow_host_allowed"
            )
