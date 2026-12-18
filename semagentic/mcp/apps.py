"""Bounded, read-only Mapbox app snapshots, separate from model-facing content."""

from __future__ import annotations

import hashlib
import json
import re

from ..runtime.errors import ToolError

MAPBOX_APP_URI = "ui://mapbox/map-app/index.html"
MAPBOX_ENDPOINT = "https://mcp.mapbox.com/mcp"
APP_MIME_TYPE = "text/html;profile=mcp-app"
MAX_APP_BYTES = 1024 * 1024
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
MAX_RESOURCES = 16
_REF = re.compile(r"mapbox://[^\s<>\"\\]+")
_PUBLIC_TOKEN = re.compile(r"pk\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_PRIVATE_TOKEN = re.compile(r"\b(?:sk|tk)\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def visitor_data(data: dict, credential: str, public: str = "") -> dict:
    """Keep the server credential out of visitor results, resources and HTML."""
    encoded = json.dumps(data)
    if public:
        if len(public) > 512 or public == credential or not _PUBLIC_TOKEN.fullmatch(public):
            raise ToolError("MAPBOX_PUBLIC_TOKEN must be a separate public Mapbox token")
        if _PUBLIC_TOKEN.search(encoded):
            encoded, count = _PUBLIC_TOKEN.subn(public, encoded, count=65)
            if count > 64 or len(encoded) > MAX_SNAPSHOT_BYTES:
                raise ToolError("Mapbox returned too many embedded tokens or too much data")
            data = json.loads(encoded)
    if (credential and json.dumps(credential)[1:-1] in encoded) or _PRIVATE_TOKEN.search(encoded):
        raise ToolError("Mapbox returned a server credential. Configure a separate MAPBOX_PUBLIC_TOKEN")
    return data


def app_context(server: dict, fingerprint: str) -> str:
    """Bind saved maps and browser caches to the configured server and approval."""
    encoded = json.dumps([server, fingerprint], sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def app_metadata(metadata: object) -> dict:
    """The UI declaration covered by tool approval, or no declaration."""
    if not isinstance(metadata, dict) or "ui" not in metadata:
        return {}
    ui = metadata["ui"]
    if not isinstance(ui, dict) or not isinstance(ui.get("resourceUri"), str):
        raise ToolError("MCP app metadata needs a UI resource URI")
    if len(json.dumps(ui).encode("utf-8")) > 16 * 1024:
        raise ToolError("MCP app metadata exceeds 16 KiB")
    return {"ui": ui}


def snapshot(client, result: dict) -> dict:
    """Resolve Mapbox data while its originating MCP session is still alive.

    Only Mapbox resource references are followed, never HTTP addresses. The
    snapshot can be replayed without retaining a session or executable HTML.
    """
    resources: dict = {}
    pending = references(result)
    size = len(json.dumps(result).encode("utf-8"))
    while pending:
        uri = pending.pop()
        if uri in resources:
            continue
        if len(resources) >= MAX_RESOURCES:
            raise ToolError("interactive map references more than 16 resources")
        resource = client.read_resource(uri)
        if any(item["mimeType"] == "text/plain" for item in resource["contents"]):
            raise ToolError("map resource is unavailable or expired; regenerate the map")
        size += len(json.dumps(resource).encode("utf-8"))
        if size > MAX_SNAPSHOT_BYTES:
            raise ToolError("interactive map data exceeds 4 MiB")
        resources[uri] = resource
        pending.update(references(resource) - resources.keys())
    if size > MAX_SNAPSHOT_BYTES:
        raise ToolError("interactive map data exceeds 4 MiB")
    return {"result": result, "resources": resources}


def references(value: object) -> set[str]:
    """Mapbox references in structured fields or sentinel-tagged text."""
    found: set[str] = set()
    if isinstance(value, dict):
        for item in value.values():
            found.update(references(item))
    elif isinstance(value, list):
        for item in value:
            found.update(references(item))
    elif isinstance(value, str):
        if value.startswith("mapbox://"):
            found.add(value)
        elif value.startswith("[[MAPBOX_RENDER_REF]] "):
            found.update(_REF.findall(value))
        elif value.startswith(("{", "[")):
            try:
                found.update(references(json.loads(value)))
            except ValueError:
                pass
    if any(len(uri) > 512 * 1024 for uri in found):
        raise ToolError("map resource reference exceeds 512 KiB")
    return found


def app_document(resource: dict) -> dict:
    contents = resource.get("contents")
    if not isinstance(contents, list) or len(contents) != 1:
        raise ToolError("Mapbox app resource must contain one HTML document")
    item = contents[0]
    if (
        not isinstance(item, dict) or item.get("uri") != MAPBOX_APP_URI
        or item.get("mimeType") != APP_MIME_TYPE or not isinstance(item.get("text"), str)
    ):
        raise ToolError("Mapbox app resource is not MCP Apps HTML")
    if len(item["text"].encode("utf-8")) > MAX_APP_BYTES:
        raise ToolError("Mapbox app HTML exceeds 1 MiB")
    return {"html": item["text"]}
