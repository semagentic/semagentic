"""What one session may call at the gateway, and the MCP tools among it.

The supervisor registers each session with the tool names its node was granted
and, for each MCP server the node may use, the copy of that server's tools the
user approved. The gateway holds that as a :class:`SessionGrant` and answers
every tool frame from it. A sandbox presents a session's token and can change
nothing in the grant: it arrives over the control pipe, which only the
supervisor writes.

**The model is offered the approved copy of a tool, never the live one.** A
tool's description and argument schema are text a third party wrote and a model
reads as instructions, so the text offered is the text a person reviewed. Before
a session's first call to a server, the server's live tool list is fetched and
its fingerprint compared with the approved one. A server whose tools have
changed is refused for the rest of the session, and the user reviews it again.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit

from ..graph.spec import COMPACTION_TOOLS
from ..memory.grant import MemoryGrant
from ..runtime.errors import EigenError, GatewaySessionError, ToolError
from ..runtime.types import ToolResultContent
from . import mapbox
from .apps import MAPBOX_APP_URI, MAPBOX_ENDPOINT, app_context, app_document, app_metadata, snapshot, visitor_data
from .client import McpClient, result_content
from .spec import McpServerSpec, normalize_tools, split_tool_name, tool_name, tools_hash

MCP_RESULT_MAX_BYTES = 100 * 1024

# Reads the value of the custom secret with this name, or "" when none is stored.
SecretReader = Callable[[str], str]

# A gateway serves one project. Recreating a sandbox must not reset its budget.
_visitor_calls = deque()
_visitor_lock = threading.Lock()


def _charge_visitor(chat: str, name: str) -> None:
    render = name in ("render_map_tool", "static_map_image_tool")
    with _visitor_lock:
        now = time.monotonic()
        while _visitor_calls and _visitor_calls[0][0] <= now - 60:
            _visitor_calls.popleft()
        calls = [image for _, owner, image in _visitor_calls if owner == chat]
        if len(_visitor_calls) >= 240 or len(calls) >= 40 or (render and sum(calls) >= 8):
            raise ToolError("Visitor tool limit reached. Wait a minute before requesting another map")
        _visitor_calls.append((now, chat, render))


@dataclass(frozen=True)
class McpTool:
    """One approved tool of one server, under the name a model calls it by."""

    server: McpServerSpec
    remote_name: str
    name: str
    description: str
    input_schema: dict
    metadata: Optional[dict] = None


def server_endpoint(server: McpServerSpec, read_secret: SecretReader) -> Tuple[str, Dict[str, str]]:
    """The URL and headers each request to ``server`` is sent with, its secret in one of them.

    Built for each client and held only by it: the URL with a secret in it is
    never stored, logged or put in a message.
    """
    if not server.secret:
        return server.url, {}
    value = read_secret(server.secret)
    if not value:
        raise ToolError(
            f"the secret {server.secret} for MCP server {server.name} is not stored. "
            "Add it under Custom in Manage secrets"
        )
    if server.query:
        # Encoded, so the value cannot end the parameter or start another.
        parts = urlsplit(server.url)
        query = "&".join(part for part in (parts.query, urlencode({server.query: value})) if part)
        return urlunsplit(parts._replace(query=query)), {}
    # A line break would end the header and start another of the value's choosing.
    if "\r" in value or "\n" in value:
        raise ToolError(f"the secret {server.secret} contains a line break and cannot be sent as a header")
    if server.header:
        return server.url, {server.header: value}
    return server.url, {"Authorization": f"Bearer {value}"}


def list_server_tools(server: McpServerSpec, read_secret: SecretReader) -> dict:
    """A server's live tools, normalized, with their fingerprint: what a review shows."""
    url, headers = server_endpoint(server, read_secret)
    client = McpClient(url, headers, name=server.name)
    try:
        kept, skipped = normalize_tools(server.name, client.list_tools())
    except ToolError:
        raise
    except EigenError as e:
        raise ToolError(str(e))
    return {"tools": kept, "skipped": skipped, "hash": tools_hash(kept)}


class SessionGrant:
    """The tools one session may call."""

    def __init__(
        self,
        allowed: Optional[FrozenSet[str]] = None,
        disallowed: Optional[FrozenSet[str]] = None,
        tools: Optional[Dict[str, McpTool]] = None,
        hashes: Optional[Dict[str, str]] = None,
        review: Optional[McpServerSpec] = None,
        indexes: Optional[Dict[str, str]] = None,
        embedding: str = "",
        memory: Optional[MemoryGrant] = None,
    ):
        # ``None`` is no list at all, which is every tool. An empty set is none.
        self.allowed = allowed
        self.disallowed = disallowed
        self.tools: Dict[str, McpTool] = dict(tools or {})
        # Each server's approved fingerprint, over its whole tool list.
        self._hashes: Dict[str, str] = dict(hashes or {})
        # The one server this session exists to review, when it is that kind.
        self.review = review
        # The index file of each source folder this session's task may search, by
        # the folder's name. Root names the files, so a session searches only
        # its own task's indexes.
        self.indexes: Dict[str, str] = dict(indexes or {})
        # The embedding model this session exists to ask for a build, when it is that kind.
        self.embedding = embedding
        # The one user's memory this session reads and writes, when root bound
        # it to that user. Only root's registration over the control pipe sets it.
        self.memory = memory
        self.visitor = ""
        self.visitor_viewer = False
        # The profile this session last saw in its prompt or through an update.
        self.profile_revision = ""
        # The compaction task pages through these ids even when its own edits change the sort order.
        self.memory_fact_ids: Optional[List[str]] = None
        self._clients: Dict[str, McpClient] = {}
        self._map_credentials: Dict[str, str] = {}
        self._refused: Dict[str, str] = {}
        # One call at a time for the whole grant: a client matches a reply to
        # the request it last sent.
        self._lock = threading.Lock()

    @classmethod
    def from_wire(cls, data: Any) -> "SessionGrant":
        """The grant a ``register_session`` frame carries. No ``tools`` key is every built-in tool."""
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise GatewaySessionError("register_session: 'tools' must be an object", code="mcp.tools.register_session_tools_must")
        grant = cls(allowed=_names(data.get("allowed")), disallowed=_names(data.get("disallowed")))
        grant.visitor = data.get("visitor", "")
        grant.visitor_viewer = data.get("visitor_viewer") is True
        servers = data.get("mcp_servers")
        servers = [] if servers is None else servers
        if not isinstance(servers, list):
            raise GatewaySessionError("register_session: 'mcp_servers' must be a list", code="mcp.tools.register_session_mcp_servers")
        try:
            for entry in servers:
                grant._add_server(entry)
            if data.get("review") is not None:
                grant.review = McpServerSpec.from_dict(data["review"])
        except EigenError as e:
            raise GatewaySessionError(f"register_session: {e}", code="mcp.tools.register_session")
        indexes = data.get("indexes")
        indexes = [] if indexes is None else indexes
        if not isinstance(indexes, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("name"), str) and isinstance(entry.get("path"), str)
            for entry in indexes
        ):
            raise GatewaySessionError("register_session: 'indexes' must be a list of names and paths", code="mcp.tools.register_session_indexes")
        grant.indexes = {entry["name"]: entry["path"] for entry in indexes}
        embedding = data.get("embedding", "")
        if not isinstance(embedding, str):
            raise GatewaySessionError("register_session: 'embedding' must be a model name", code="mcp.tools.register_session_embedding")
        grant.embedding = embedding
        if data.get("memory") is not None:
            grant.memory = MemoryGrant.from_wire(data["memory"])
        return grant

    def _add_server(self, entry: Any) -> None:
        if not isinstance(entry, dict) or not isinstance(entry.get("hash"), str):
            raise GatewaySessionError("an MCP server grant needs a server, a hash and its tools", code="mcp.tools.mcp_server_grant_needs")
        server = McpServerSpec.from_dict(entry.get("server"))
        self._hashes[server.name] = entry["hash"]
        for item in entry.get("tools") or []:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not isinstance(item.get("description"), str)
                or not isinstance(item.get("input_schema"), dict)
            ):
                raise GatewaySessionError(f"MCP server {server.name}: a granted tool is malformed", code="mcp.tools.mcp_server_granted_tool")
            name = tool_name(server.name, item["name"])
            if self.permits(name):
                self.tools[name] = McpTool(
                    server, item["name"], name, item["description"], item["input_schema"],
                    app_metadata(item.get("_meta")),
                )

    def permits(self, name: str) -> bool:
        """Whether the node's tool list lets it call ``name``.

        A memory tool is not in any tool list: the memory grant alone decides it.
        """
        if name in COMPACTION_TOOLS:
            return self.memory is not None and name in self.memory.tools()
        if self.allowed is not None and name not in self.allowed:
            return False
        return self.disallowed is None or name not in self.disallowed

    def describe(self) -> List[dict]:
        """The MCP tools this session is offered, as catalog rows."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema,
                # Nothing says whether a third party's tool changes something,
                # so each one is treated as if it does.
                "requires_approval": True,
                # The operator approved this tool on its server's page before
                # any session could be offered it, so ``ask`` mode does not ask
                # again for each call.
                "preapproved": True,
                "parallelizable": False,
            }
            for tool in self.tools.values()
        ]

    @contextmanager
    def _client(self, server: McpServerSpec, read_secret: SecretReader):
        """Check Mapbox replies and errors against the key used by this MCP session."""
        if server.url != MAPBOX_ENDPOINT or not (self.visitor or self.visitor_viewer):
            yield self._verified_client(server, read_secret), lambda data: data
            return
        credential = read_secret(server.secret) if server.secret else ""
        if self._map_credentials.get(server.name) != credential:
            self._clients.pop(server.name, None)
            self._map_credentials[server.name] = credential
        clean = partial(visitor_data, credential=credential)
        try:
            yield self._verified_client(server, lambda name: credential), clean
        except ToolError as error:
            visitor_data({"error": str(error)}, credential)
            raise

    def call(self, name: str, arguments: dict, read_secret: SecretReader) -> ToolResultContent:
        """Call the MCP tool ``name`` and return its text, and any images it returned."""
        if self.visitor_viewer:
            raise ToolError("A visitor viewer grant cannot call tools")
        tool = self.tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool: {name}")
        if self.visitor:
            _charge_visitor(self.visitor, tool.remote_name)
        with self._lock, self._client(tool.server, read_secret) as (client, clean):
            result = clean(client.call_tool(tool.remote_name, arguments))
            content = result_content(tool.server.name, result, MCP_RESULT_MAX_BYTES)
            if (tool.metadata or {}).get("ui", {}).get("resourceUri") == MAPBOX_APP_URI:
                try:
                    if self.visitor and (tool.server.url != MAPBOX_ENDPOINT or tool.remote_name != "render_map_tool"):
                        raise ToolError("Only the hosted Mapbox viewer is available to visitors")
                    saved = clean(snapshot(client, result))
                    content.app = {
                        "tool": name, "hash": self._hashes[tool.server.name],
                        "context": app_context(tool.server.to_dict(), self._hashes[tool.server.name]),
                        "uri": MAPBOX_APP_URI, **saved,
                    }
                except ToolError as error:
                    # The tool succeeded, but its interactive result did not.
                    content.app = clean({"error": str(error)})
            return content

    def read_app(self, name: str, fingerprint: str, read_secret: SecretReader, *, map_request=None) -> dict:
        """Only a dedicated viewer grant can resolve visitor map data."""
        tool = self.tools.get(name)
        if self.visitor or self.visitor_viewer != isinstance(map_request, dict) or (self.visitor_viewer and (
            not tool or tool.server.url != MAPBOX_ENDPOINT or tool.remote_name != "render_map_tool"
        )):
            raise ToolError("Visitor maps require a hosted Mapbox viewer grant")
        if (
            tool is None or self._hashes.get(tool.server.name) != fingerprint
            or (tool.metadata or {}).get("ui", {}).get("resourceUri") != MAPBOX_APP_URI
        ):
            raise ToolError("this interactive map's tool is no longer approved; review it and regenerate the map")
        if self.visitor_viewer:
            credential = read_secret(tool.server.secret) if tool.server.secret else ""
            if "tile" in map_request:
                return mapbox.render(map_request, credential)
            # The MCP handshake verifies live tool metadata before each open.
            with self._lock, self._client(tool.server, lambda _: credential):
                return mapbox.render(map_request, credential)
        with self._lock:
            client = self._verified_client(tool.server, read_secret)
            return app_document(client.read_resource(MAPBOX_APP_URI))

    def _verified_client(self, server: McpServerSpec, read_secret: SecretReader) -> McpClient:
        """A client for ``server``, once its live tools match the approved fingerprint."""
        refused = self._refused.get(server.name)
        if refused:
            raise ToolError(refused)
        client = self._clients.get(server.name)
        if client is not None:
            return client
        url, headers = server_endpoint(server, read_secret)
        client = McpClient(url, headers, name=server.name)
        try:
            live, _ = normalize_tools(server.name, client.list_tools())
        except ToolError:
            raise
        except EigenError as e:
            raise ToolError(str(e))
        if tools_hash(live) != self._hashes.get(server.name):
            # Kept for the session, so a server that changed is asked once and
            # every later call is refused without reaching it.
            self._refused[server.name] = (
                f"MCP server {server.name} no longer offers the tools that were approved, so none of "
                "them can be called. Review the server again under System → MCP servers"
            )
            raise ToolError(self._refused[server.name])
        self._clients[server.name] = client
        return client

    def review_tools(self, read_secret: SecretReader) -> dict:
        """The live tools of the server this session was registered to review."""
        if self.review is None:
            raise ToolError("this session was not registered to review an MCP server")
        return list_server_tools(self.review, read_secret)


def _names(value: Any) -> Optional[FrozenSet[str]]:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise GatewaySessionError("register_session: a tool list must be a list of names", code="mcp.tools.register_session_tool_list")
    return frozenset(value)


def is_mcp_tool(name: Any) -> bool:
    return split_tool_name(name) is not None
