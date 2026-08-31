"""Web fetch tool.

Fetches content from a specific HTTP/HTTPS URL and returns text, with a
byte-budget cap to keep responses context-friendly.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

from ..runtime.errors import ToolError
from ..runtime.tools import Tool, opt_int, req_str
from .egress_opener import urlopen as egress_urlopen

DEFAULT_MAX_BYTES = 100 * 1024
MAX_BYTES_CAP = 2 * 1024 * 1024
_UA = "semagentic/0.1"


class WebFetchTool(Tool):
    name = "WebFetch"
    description = (
        "Fetch a specific URL and return text content. Supports http/https. "
        "Use for reading a known page directly (as opposed to search). "
        f"Response is truncated by `max_bytes` (default {DEFAULT_MAX_BYTES})."
    )

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to fetch (http/https)"},
                "max_bytes": {
                    "type": "integer",
                    "description": f"Max bytes to return (default {DEFAULT_MAX_BYTES}, cap {MAX_BYTES_CAP})",
                },
            },
            "required": ["url"],
        }

    def call(self, input: dict) -> str:
        url = req_str(input, "url").strip()
        if not url:
            raise ToolError("url must not be empty")

        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ToolError("url scheme must be http or https")

        max_bytes = opt_int(input, "max_bytes", DEFAULT_MAX_BYTES) or DEFAULT_MAX_BYTES
        max_bytes = max(1, min(max_bytes, MAX_BYTES_CAP))

        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", _UA)
        req.add_header("Accept", "text/*,application/json,application/xml;q=0.9,*/*;q=0.5")

        try:
            with egress_urlopen(req, timeout=30) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise ToolError(f"fetch {url}: HTTP {e.code} {body[:300]}")
        except urllib.error.URLError as e:
            raise ToolError(f"fetch {url}: {e.reason}")

        text = raw.decode("utf-8", "replace")
        text = truncate_for_bytes(text, max_bytes)
        header = f"URL: {url}\nStatus: {status}\nContent-Type: {ctype}\n"
        return f"{header}\n{text}" if text.strip() else f"{header}\n(no output)"


def truncate_for_bytes(text: str, max_bytes: int) -> str:
    """Byte-bounded truncation that respects UTF-8 boundaries."""
    if len(text.encode("utf-8", "replace")) <= max_bytes:
        return text

    # Walk chars to avoid slicing through multi-byte boundaries.
    out = []
    used = 0
    for ch in text:
        b = ch.encode("utf-8", "replace")
        if used + len(b) > max_bytes:
            break
        out.append(ch)
        used += len(b)
    return "".join(out) + f"\n... [truncated at {max_bytes} bytes]"