"""A client for one MCP server, over the protocol's Streamable HTTP transport.

Tools and app resources: ``initialize``, ``tools/list``, ``tools/call`` and
``resources/read``. Every message is
one HTTP POST to the server's one URL, and the reply is either a JSON document
or a stream of server-sent events that carries one.

**What this client does not do, by not containing the code for it.** It
declares only the UI extension, so a server has no sampling, elicitation or
roots request to make of it, and it answers none: a request a server sends on a
reply stream is skipped. It never opens the stream a server uses to start a
conversation of its own. It does not follow a redirect, because the request
carries the user's credential for this server and a redirect names a host the
server chose.

**Everything a server sends is somebody else's bytes.** Each reply is bounded
in size and in time, and each field is checked for its type before it is used.
A reply that is not what the protocol says is an error for that one call.

Standard library only. This runs in the process that holds the keychain, so it
brings no dependency into it.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from typing import Any, Callable, List, Mapping, Optional

from ..gateway.egress_opener import urlopen as egress_urlopen
from ..gateway.web import truncate_for_bytes
from ..graph.media import MAX_IMAGE_BYTES, sniff_image
from ..runtime.errors import ToolError
from ..runtime.types import ImageBlock, ImageSource, TextBlock, ToolResultContent
from .spec import MAX_TOOLS
from .apps import APP_MIME_TYPE

# The protocol versions this client speaks, newest first. The newest is the one
# it asks for.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26")
_CLIENT_INFO = {"name": "semagentic", "version": "0.1"}
_USER_AGENT = "semagentic/0.1"

# The longest the socket may stay silent, and the longest one request may take
# in all. The second exists because a server that streams can keep the first
# from ever running out.
READ_TIMEOUT_SECONDS = 30.0
REQUEST_DEADLINE_SECONDS = 120.0
# The most of one reply that is read. A reply is parsed whole, so this bounds
# the gateway's memory, not what a model reads: a result is cut to
# ``MCP_RESULT_MAX_BYTES`` after it is parsed. A search that returns every match
# it finds, with no way to ask for fewer, can pass 4 MiB.
MAX_REPLY_BYTES = 16 * 1024 * 1024
MAX_LIST_PAGES = 20
_SESSION_ID_MAX_CHARS = 512

# What a request returns in place of a reply when the server no longer knows
# the session id it gave this client.
_SESSION_GONE = object()


class McpClient:
    """One conversation with one MCP server.

    Not safe to share between threads: a reply is matched to its request by the
    id this object last sent.
    """

    def __init__(
        self,
        url: str,
        headers: Optional[Mapping[str, str]] = None,
        *,
        name: str = "",
        opener: Optional[Callable[..., Any]] = None,
    ):
        self.url = url
        # The host and not the URL, which can carry a secret in its query.
        self.name = name or urlsplit(url).hostname or "server"
        self._headers = dict(headers or {})
        self._open = opener or (lambda req, timeout: egress_urlopen(req, timeout=timeout, follow_redirects=False))
        self._session_id: Optional[str] = None
        self._version: Optional[str] = None
        self._next_id = 1

    # -- the three calls ----------------------------------------------------

    def initialize(self) -> None:
        """Open a session with the server and agree on a protocol version."""
        self._session_id = None
        self._version = None
        result, headers = self._exchange("initialize", {
            "protocolVersion": PROTOCOL_VERSIONS[0],
            "capabilities": {
                "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [APP_MIME_TYPE]}},
            },
            "clientInfo": dict(_CLIENT_INFO),
        })
        version = result.get("protocolVersion")
        if version not in PROTOCOL_VERSIONS:
            raise ToolError(
                f"MCP server {self.name} speaks protocol version {str(version)[:40]!r}, "
                f"and this version supports {', '.join(PROTOCOL_VERSIONS)}"
            )
        session_id = headers.get("Mcp-Session-Id") if headers is not None else None
        if session_id is not None:
            if not session_id.isascii() or not session_id.isprintable() or len(session_id) > _SESSION_ID_MAX_CHARS:
                raise ToolError(f"MCP server {self.name} sent a session id that is not usable")
            self._session_id = session_id
        self._version = version
        reply, _ = self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, deadline=self._deadline())
        if reply is _SESSION_GONE:
            raise ToolError(f"MCP server {self.name} ended the session it had just opened")

    def list_tools(self) -> List[dict]:
        """Every tool the server lists, as the server sent each one."""
        tools: List[dict] = []
        cursor = None
        for _ in range(MAX_LIST_PAGES):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            page = result.get("tools")
            if not isinstance(page, list):
                raise ToolError(f"MCP server {self.name}: tools/list did not return a list of tools")
            tools.extend(page)
            if len(tools) > MAX_TOOLS:
                raise ToolError(f"MCP server {self.name} lists more than {MAX_TOOLS} tools")
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return tools
        raise ToolError(f"MCP server {self.name}: the tool list has more than {MAX_LIST_PAGES} pages")

    def call_tool(self, tool: str, arguments: dict) -> dict:
        """Call one tool and return the server's result object."""
        return self._request("tools/call", {"name": tool, "arguments": arguments})

    def read_resource(self, uri: str) -> dict:
        """Read one resource through this server's authenticated MCP session."""
        result = self._request("resources/read", {"uri": uri})
        contents = result.get("contents")
        if not isinstance(contents, list) or not contents or any(
            not isinstance(item, dict) or not isinstance(item.get("uri"), str)
            or not isinstance(item.get("mimeType"), str)
            or not (
                isinstance(item.get("text"), str)
                or (item["mimeType"] in ("image/png", "image/jpeg", "image/webp", "image/gif")
                    and isinstance(item.get("blob"), str))
            )
            for item in contents
        ):
            raise ToolError(f"MCP server {self.name}: invalid text resource")
        if any(item["mimeType"] == "application/vnd.mapbox.resource-error+json" for item in contents):
            raise ToolError(f"MCP server {self.name}: map resource is unavailable; regenerate the map")
        return result

    # -- one request and its reply ------------------------------------------

    def _request(self, method: str, params: dict) -> dict:
        if self._version is None:
            self.initialize()
        result, _ = self._exchange(method, params)
        if result is _SESSION_GONE:
            # The server ended the session, which the protocol answers with a
            # new one. Once: a server that ends every session is not working.
            self.initialize()
            result, _ = self._exchange(method, params)
            if result is _SESSION_GONE:
                raise ToolError(f"MCP server {self.name} ended the session it had just opened")
        return result

    def _exchange(self, method: str, params: dict):
        request_id = self._next_id
        self._next_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        reply, headers = self._post(message, deadline=self._deadline(), request_id=request_id)
        if reply is _SESSION_GONE:
            return _SESSION_GONE, headers
        if reply is None:
            raise ToolError(f"MCP server {self.name} did not answer {method}")
        error = reply.get("error")
        if error is not None:
            detail = error.get("message") if isinstance(error, dict) else None
            detail = detail if isinstance(detail, str) else "no message"
            raise ToolError(f"MCP server {self.name} refused {method}: {detail[:500]}")
        result = reply.get("result")
        if not isinstance(result, dict):
            raise ToolError(f"MCP server {self.name}: the reply to {method} has no result object")
        return result, headers

    @staticmethod
    def _deadline() -> float:
        return time.monotonic() + REQUEST_DEADLINE_SECONDS

    def _post(self, message: dict, *, deadline: float, request_id: Optional[int] = None):
        """Send one message. Returns the reply to ``request_id`` and the reply's HTTP headers.

        A notification has no reply, so it returns ``(None, headers)``. A
        server that no longer knows this client's session returns
        ``(_SESSION_GONE, None)``.
        """
        request = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), method="POST")
        for key, value in self._headers.items():
            request.add_header(key, value)
        # After the caller's headers, so none of them replaces one of these.
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept", "application/json, text/event-stream")
        request.add_header("User-Agent", _USER_AGENT)
        if self._version is not None:
            request.add_header("MCP-Protocol-Version", self._version)
        if self._session_id is not None:
            request.add_header("Mcp-Session-Id", self._session_id)

        try:
            with self._open(request, READ_TIMEOUT_SECONDS) as response:
                headers = response.headers
                if request_id is None:
                    return None, headers
                content_type = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if content_type == "text/event-stream":
                    return self._reply_from_stream(response, request_id, deadline), headers
                if content_type == "application/json":
                    return self._reply_from_document(response, request_id), headers
                raise ToolError(
                    f"MCP server {self.name} answered with {content_type[:60] or 'no content type'}, "
                    "which is neither JSON nor an event stream"
                )
        except urllib.error.HTTPError as e:
            if e.code == 404 and self._session_id is not None:
                return _SESSION_GONE, None
            raise ToolError(self._http_problem(e))
        except urllib.error.URLError as e:
            raise ToolError(self._unreachable(e.reason))
        except TimeoutError:
            raise ToolError(f"MCP server {self.name} sent nothing for {READ_TIMEOUT_SECONDS:g} s")
        except (OSError, UnicodeError) as e:
            # The socket and http layers under urllib raise their own errors.
            # A request that failed is reported as one failed tool call.
            raise ToolError(self._unreachable(e))

    def _http_problem(self, error: urllib.error.HTTPError) -> str:
        if 300 <= error.code < 400:
            return (
                f"MCP server {self.name} answered with a redirect (HTTP {error.code}). "
                "A redirect is not followed. Configure the address the server is served from"
            )
        if error.code in (401, 403):
            return (
                f"MCP server {self.name} refused the request (HTTP {error.code}). "
                "Check the secret configured for it"
            )
        try:
            detail = error.read(2000).decode("utf-8", "replace")
        except OSError:
            detail = ""
        return f"MCP server {self.name}: HTTP {error.code} {detail[:300]}".rstrip()

    def _unreachable(self, reason: Any) -> str:
        text = str(reason)
        # What the proxy answers a CONNECT with when the host is not allowed.
        if "403" in text and "unnel" in text:
            return (
                f"cannot reach MCP server {self.name}: the proxy refused its host. "
                "Add the host to the workflow's host allowed list."
            )
        return f"cannot reach MCP server {self.name}: {text[:300]}"

    def _too_large(self) -> ToolError:
        """The failure of a reply over ``MAX_REPLY_BYTES``, saying how to get one under it."""
        mib = 1024 * 1024
        size = f"{MAX_REPLY_BYTES // mib} MiB" if MAX_REPLY_BYTES % mib == 0 else f"{MAX_REPLY_BYTES} bytes"
        return ToolError(
            f"MCP server {self.name} sent a reply over {size}, which is more than can be read. "
            "Asking it for fewer results, for example with narrower filters, keeps a reply under that."
        )

    def _reply_from_document(self, response, request_id: int) -> Optional[dict]:
        raw = response.read(MAX_REPLY_BYTES + 1)
        if len(raw) > MAX_REPLY_BYTES:
            raise self._too_large()
        return self._matching(self._parse(raw), request_id)

    def _reply_from_stream(self, response, request_id: int, deadline: float) -> Optional[dict]:
        """Read server-sent events until one carries the reply to ``request_id``."""
        received = 0
        data: List[bytes] = []
        for line in response:
            received += len(line)
            if received > MAX_REPLY_BYTES:
                raise self._too_large()
            if time.monotonic() > deadline:
                raise ToolError(f"MCP server {self.name} took over {REQUEST_DEADLINE_SECONDS:g} s to answer")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip(b" "))
                continue
            if line or not data:
                # A field other than ``data``, a comment, or a blank line with
                # no event before it.
                continue
            event, data = b"\n".join(data), []
            reply = self._matching(self._parse(event), request_id)
            if reply is not None:
                return reply
        return None

    def _parse(self, raw: bytes) -> Any:
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ToolError(f"MCP server {self.name} sent a reply that is not JSON")

    @staticmethod
    def _matching(message: Any, request_id: int) -> Optional[dict]:
        """The reply to ``request_id`` in ``message``, which may be one message or a batch."""
        for item in message if isinstance(message, list) else [message]:
            if (
                isinstance(item, dict)
                and item.get("id") == request_id
                and "method" not in item
                and ("result" in item or "error" in item)
            ):
                return item
        return None


def result_content(server: str, result: dict, max_text_bytes: int) -> ToolResultContent:
    """The content of a ``tools/call`` result, or a :class:`ToolError` if the tool reported a failure.

    Text blocks are kept, each cut to ``max_text_bytes``. An image block is kept
    when its bytes are a PNG, JPEG, WebP or GIF by their first bytes, whatever
    type the server declared, and no larger than ``MAX_IMAGE_BYTES``. A block of
    any other kind is named and left out: audio, a resource, or a pointer to
    something this client does not fetch.

    A result with no image is a plain string, as every other tool's is.
    """
    blocks: List[Any] = []
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            blocks.append(TextBlock(truncate_for_bytes(block["text"], max_text_bytes)))
        elif kind == "image":
            image = _image_block(block)
            blocks.append(image if image is not None else TextBlock("[image content left out: not a PNG, JPEG, "
                                                                     "WebP or GIF of at most 10 MB]"))
        elif isinstance(kind, str):
            blocks.append(TextBlock(f"[{kind[:40]} content left out]"))
    if not blocks and isinstance(result.get("structuredContent"), dict):
        blocks.append(TextBlock(truncate_for_bytes(json.dumps(result["structuredContent"]), max_text_bytes)))
    if result.get("isError") is True:
        text = "\n".join(b.text for b in blocks if isinstance(b, TextBlock))
        raise ToolError(text or f"MCP server {server} reported a failure with no message")
    if not any(isinstance(b, ImageBlock) for b in blocks):
        return ToolResultContent.text("\n".join(b.text for b in blocks) or "(no output)")
    return ToolResultContent.blocks(blocks)


def _image_block(block: dict) -> Optional[ImageBlock]:
    """The image an MCP ``image`` block carries, or ``None`` when it is not one this accepts."""
    data = block.get("data")
    if not isinstance(data, str) or len(data) > (MAX_IMAGE_BYTES * 4) // 3 + 4:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    content_type = sniff_image(raw)
    if content_type is None or len(raw) > MAX_IMAGE_BYTES:
        return None
    return ImageBlock(ImageSource(media_type=content_type, data=base64.b64encode(raw).decode("ascii")))
