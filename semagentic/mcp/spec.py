"""MCP server configuration, shared by root, the supervisor and the gateway.

An MCP server is a third party's tool server, reached over HTTP. Root keeps
each server's configuration and the copy of its tools the user approved; the
gateway holds the client that talks to it. Both need the same answers to three
questions, so the answers live here: what a server's configuration may say,
what a tool is called once it is offered to a model, and what fingerprint
identifies a server's tool list.

Standard library only, apart from the error types. Root and the supervisors
import this, and they may not import the secret store, so nothing here reads a
secret. A server's configuration names the secret to send; only the gateway
resolves that name.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

from ..runtime.errors import EigenError
from .apps import app_metadata

# What every MCP tool's name starts with once it is offered to a model, so a
# server cannot define a tool called ``Emit`` or ``Bash``.
TOOL_PREFIX = "mcp__"
_SEPARATOR = "__"

# The longest tool name the model providers accept, and the characters they
# accept in one.
TOOL_NAME_MAX_CHARS = 64
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]+$")

# No underscore, so the first ``__`` after the prefix always ends the server's
# name.
_SERVER_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")

_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_QUERY_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# Headers the client sets itself, or that would change where a request goes.
_RESERVED_HEADERS = frozenset({
    "accept", "connection", "content-length", "content-type", "host",
    "mcp-protocol-version", "mcp-session-id", "proxy-authorization",
    "transfer-encoding", "user-agent",
})

URL_MAX_CHARS = 2048
MAX_TOOLS = 256
DESCRIPTION_MAX_CHARS = 4096
SCHEMA_MAX_CHARS = 16 * 1024


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_server_name(name: Any) -> str:
    """``name`` if a server may be called that. It is also a folder name and part of every tool's name."""
    if not isinstance(name, str) or not _SERVER_NAME.match(name):
        raise EigenError(
            f"{name!r} is not an MCP server name: use lowercase letters, digits and '-', "
            "starting with a letter or digit, at most 24 characters", code="mcp.spec.not_mcp_server_name"
        )
    return name


@dataclass(frozen=True)
class McpServerSpec:
    """One configured MCP server."""

    name: str
    url: str
    # The custom secret sent to the server on every request. Blank sends none.
    secret: str = ""
    # The header the secret is sent in, as its whole value. Blank sends it as
    # ``Authorization: Bearer <secret>``.
    header: str = ""
    # The URL query parameter the secret is sent in, for a server that takes
    # its key in the address rather than in a header. Added to the URL by the
    # gateway as each request is made, so the stored URL never holds the key.
    query: str = ""

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()

    @classmethod
    def from_dict(cls, data: Any) -> "McpServerSpec":
        if not isinstance(data, dict):
            raise EigenError("an MCP server must be an object", code="mcp.spec.mcp_server_must_object")
        unknown = sorted(str(key) for key in data if key not in ("name", "url", "secret", "header", "query"))
        if unknown:
            raise EigenError(f"an MCP server does not take {', '.join(unknown)}", code="mcp.spec.mcp_server_does_not")
        name = check_server_name(data.get("name"))
        secret = data.get("secret") or ""
        header = data.get("header") or ""
        query = data.get("query") or ""
        if not all(isinstance(value, str) for value in (secret, header, query)):
            raise EigenError(f"MCP server {name}: 'secret', 'header' and 'query' must be text", code="mcp.spec.mcp_server_secret_header")
        secret, header, query = secret.strip(), header.strip(), query.strip()
        if header and not secret:
            raise EigenError(f"MCP server {name}: a header needs a secret to send in it", code="mcp.spec.mcp_server_header_needs")
        if header and (not _HEADER_NAME.match(header) or header.lower() in _RESERVED_HEADERS):
            raise EigenError(f"MCP server {name}: {header!r} cannot be used as the secret's header", code="mcp.spec.mcp_server_cannot_used")
        if query and not secret:
            raise EigenError(f"MCP server {name}: a query parameter needs a secret to send in it", code="mcp.spec.mcp_server_query_parameter")
        if query and header:
            raise EigenError(f"MCP server {name}: send the secret in a header or a query parameter, not both", code="mcp.spec.mcp_server_send_secret")
        if query and not _QUERY_NAME.match(query):
            raise EigenError(f"MCP server {name}: {query!r} cannot be used as the secret's query parameter", code="mcp.spec.mcp_server_cannot_used_2")
        url = _checked_url(name, data.get("url"), bool(secret))
        if query and query in {key for key, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)}:
            raise EigenError(
                f"MCP server {name}: take {query} out of the url. It is added from the secret on each request", code="mcp.spec.mcp_server_take_out"
            )
        return cls(name=name, url=url, secret=secret, header=header, query=query)

    def to_dict(self) -> dict:
        data = {"name": self.name, "url": self.url, "secret": self.secret, "header": self.header}
        # Left out when blank. An approval records this dictionary, so a server
        # that does not use a query parameter is described by the same four
        # keys it was approved under.
        if self.query:
            data["query"] = self.query
        return data


def _checked_url(name: str, url: Any, sends_secret: bool) -> str:
    if not isinstance(url, str) or not url.strip():
        raise EigenError(f"MCP server {name} needs a url", code="mcp.spec.mcp_server_needs_url")
    url = url.strip()
    if len(url) > URL_MAX_CHARS or not url.isascii():
        raise EigenError(f"MCP server {name}: the url must be ASCII and at most {URL_MAX_CHARS} characters", code="mcp.spec.mcp_server_url_must")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        raise EigenError(f"MCP server {name}: the url must be an http or https address", code="mcp.spec.mcp_server_url_must_2")
    if parts.username or parts.password:
        raise EigenError(f"MCP server {name}: the url may not carry a user name or password", code="mcp.spec.mcp_server_url_may")
    if parts.fragment:
        raise EigenError(f"MCP server {name}: the url may not carry a fragment", code="mcp.spec.mcp_server_url_may_2")
    # A secret in a header is readable by anything on the path of a plain http
    # request. A server on this machine has no path to be read on.
    if parts.scheme == "http" and not _is_loopback(host):
        what = "a secret is sent to it" if sends_secret else "it is not on this machine"
        raise EigenError(f"MCP server {name}: the url must be https, because {what}", code="mcp.spec.mcp_server_url_must_3")
    return url


def tool_name(server: str, tool: str) -> str:
    """What a model calls ``tool`` of ``server``."""
    return f"{TOOL_PREFIX}{server}{_SEPARATOR}{tool}"


def split_tool_name(name: Any) -> Optional[Tuple[str, str]]:
    """The server and the server's own tool name in ``name``, or ``None`` if it is not an MCP tool's."""
    if not isinstance(name, str) or not name.startswith(TOOL_PREFIX):
        return None
    server, separator, tool = name[len(TOOL_PREFIX):].partition(_SEPARATOR)
    if not separator or not server or not tool:
        return None
    return server, tool


def normalize_tools(server: str, listed: Any) -> Tuple[List[dict], List[dict]]:
    """A server's tool list as it is reviewed, stored and offered, and what was left out.

    Each kept tool is ``name``, ``description``, ``input_schema`` and any
    ``_meta.ui`` declaration, sorted by name. A tool is left out, with a reason,
    when no model could be offered it.
    Everything a server sends is checked for its type, because the server chose
    every byte of it.
    """
    if not isinstance(listed, list):
        raise EigenError(f"MCP server {server}: the tool list is not a list", code="mcp.spec.mcp_server_tool_list")
    if len(listed) > MAX_TOOLS:
        raise EigenError(f"MCP server {server}: more than {MAX_TOOLS} tools", code="mcp.spec.mcp_server_more_tools")
    kept, skipped, seen = [], [], set()
    for item in listed:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise EigenError(f"MCP server {server}: a tool has no name", code="mcp.spec.mcp_server_tool_no")
        name = item["name"]
        if name in seen:
            raise EigenError(f"MCP server {server}: tool {name!r} is listed twice", code="mcp.spec.mcp_server_tool_listed")
        seen.add(name)
        description = item.get("description")
        description = description if isinstance(description, str) else ""
        schema = item.get("inputSchema")
        schema = schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        offered = tool_name(server, name)
        if not _TOOL_NAME.match(name) or len(offered) > TOOL_NAME_MAX_CHARS:
            skipped.append({"name": name[:200], "reason": (
                f"its name cannot be offered to a model: {offered[:200]!r} must be letters, digits, "
                f"'_' and '-', at most {TOOL_NAME_MAX_CHARS} characters"
            )})
        elif len(description) > DESCRIPTION_MAX_CHARS:
            skipped.append({"name": name, "reason": f"its description is over {DESCRIPTION_MAX_CHARS} characters"})
        elif len(json.dumps(schema)) > SCHEMA_MAX_CHARS:
            skipped.append({"name": name, "reason": f"its argument schema is over {SCHEMA_MAX_CHARS} characters"})
        else:
            metadata = app_metadata(item.get("_meta"))
            kept.append({
                "name": name, "description": description, "input_schema": schema,
                **({"_meta": metadata} if metadata else {}),
            })
    return sorted(kept, key=lambda tool: tool["name"]), skipped


def tools_hash(tools: List[dict]) -> str:
    """The fingerprint of a normalized tool list: every name, description and schema in it."""
    canonical = json.dumps(
        sorted(tools, key=lambda tool: tool["name"]), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()
