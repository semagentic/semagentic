"""Root-managed MCP server configuration and the approved copy of each server's tools.

Each server has a folder of its own under the project's state folder::

    <project>/.semagentic/mcp/<server>/
        config.json     the server as configured: name, url, secret name, and the
                        header or query parameter the secret is sent in
        tools.json      the tools the user approved, and what they approved them for

**An approval covers three things together**: the server's address, the secret
sent to it, and the text of every tool it listed. ``tools.json`` records all
three. A server counts as approved only while its ``config.json`` still names
the address and secret that were approved, so editing either one withdraws the
approval without a second file to keep in step. The gateway covers the third:
it compares the server's live tools with the approved fingerprint before a
session's first call.

An approval is this install's. ``semagentic export`` writes a server's
configuration and never its ``tools.json``, so a project made from a file starts
with every server unapproved.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import List, Optional

from ..home import semagentic_home
from ..runtime.errors import EigenError
from .spec import McpServerSpec, check_server_name, tool_name, tools_hash

MCP_DIR = "mcp"
CONFIG_FILE = "config.json"
TOOLS_FILE = "tools.json"


def _mcp_dir(home: Optional[Path] = None) -> Path:
    return (Path(home) if home is not None else semagentic_home()) / MCP_DIR


def _server_dir(name: str, home: Optional[Path] = None) -> Path:
    # Checked here too, so a name can never be a path.
    return _mcp_dir(home) / check_server_name(name)


def read_servers(home: Optional[Path] = None) -> List[McpServerSpec]:
    """Every configured server, by name. ``home`` is another project's state folder."""
    root = _mcp_dir(home)
    if not root.is_dir():
        return []
    specs = []
    for entry in sorted(root.iterdir()):
        path = entry / CONFIG_FILE
        if entry.is_dir() and path.is_file():
            specs.append(McpServerSpec.from_dict(_read_json(path)))
    return specs


def read_server(name: str) -> Optional[McpServerSpec]:
    path = _server_dir(name) / CONFIG_FILE
    return McpServerSpec.from_dict(_read_json(path)) if path.is_file() else None


def write_server(spec: McpServerSpec, home: Optional[Path] = None) -> Path:
    """Store ``spec`` in this project, or in the project whose state folder is ``home``.

    ``home`` is for ``semagentic init``, which writes a project this process
    was never pointed at.
    """
    path = _server_dir(spec.name, home) / CONFIG_FILE
    _write_json(path, spec.to_dict())
    return path


def remove_server(name: str) -> None:
    """Forget a server: its configuration and its approved tools."""
    folder = _server_dir(name)
    if folder.is_dir():
        try:
            shutil.rmtree(folder)
        except OSError as e:
            raise EigenError(f"could not remove MCP server {name}: {e}", code="mcp.store.could_not_remove_mcp")


def approve_server(spec: McpServerSpec, tools: List[dict]) -> str:
    """Record ``tools`` as the approved tools of ``spec``, and return their fingerprint."""
    fingerprint = tools_hash(tools)
    _write_json(_server_dir(spec.name) / TOOLS_FILE, {
        "approved_for": spec.to_dict(),
        "hash": fingerprint,
        "tools": tools,
    })
    return fingerprint


def approved_tools(spec: McpServerSpec) -> Optional[dict]:
    """``spec``'s approved tools and their fingerprint, or ``None`` when it is not approved.

    Not approved covers a server that was never reviewed and one whose address
    or secret has changed since it was.
    """
    path = _server_dir(spec.name) / TOOLS_FILE
    if not path.is_file():
        return None
    data = _read_json(path)
    tools = data.get("tools")
    if data.get("approved_for") != spec.to_dict() or not isinstance(tools, list):
        return None
    # Recomputed from the stored tools, so a hash edited by hand cannot vouch
    # for tools it was never computed over.
    return {"tools": tools, "hash": tools_hash(tools)}


def session_grant(allowed: Optional[List[str]], disallowed: Optional[List[str]]) -> dict:
    """What the gateway is told a node may call: its tool lists, and the approved MCP tools among them.

    A server is included only when the node may call at least one of its
    tools, and only those tools are sent. The fingerprint is over the server's
    whole approved list, because that is what its live list is compared with.
    """
    servers = []
    for spec in read_servers():
        approved = approved_tools(spec)
        if approved is None:
            continue
        granted = [
            tool for tool in approved["tools"]
            if _permits(allowed, disallowed, tool_name(spec.name, tool["name"]))
        ]
        if granted:
            servers.append({"server": spec.to_dict(), "hash": approved["hash"], "tools": granted})
    return {
        "allowed": None if allowed is None else list(allowed),
        "disallowed": None if disallowed is None else list(disallowed),
        "mcp_servers": servers,
    }


def _permits(allowed, disallowed, name: str) -> bool:
    if allowed is not None and name not in allowed:
        return False
    return disallowed is None or name not in disallowed


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise EigenError(f"could not read {path}: {e}", code="mcp.store.could_not_read")
    except json.JSONDecodeError as e:
        raise EigenError(f"{path} is not valid JSON: {e}", code="mcp.store.not_valid_json")
    if not isinstance(data, dict):
        raise EigenError(f"{path} must hold a JSON object", code="mcp.store.must_hold_json_object")
    return data


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name("." + path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as e:
        raise EigenError(f"could not write {path}: {e}", code="mcp.store.could_not_write")
