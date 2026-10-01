"""Web fetch tool.

Fetches content from a specific HTTP/HTTPS URL and returns text, with a
byte-budget cap to keep responses context-friendly. An HTML page is reduced to
its readable text first (:mod:`.html_text`).
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

from ..runtime.errors import ToolError
from ..runtime.tools import Tool, opt_int, req_str
from .egress_opener import urlopen as egress_urlopen
from .html_text import html_to_text, looks_like_html

DEFAULT_MAX_BYTES = 100 * 1024
MAX_BYTES_CAP = 2 * 1024 * 1024
_UA = "semagentic/0.1"


class WebFetchTool(Tool):
    name = "WebFetch"
    description = (
        "Fetch a specific URL and return text content. Supports http/https. "
        "An HTML page is returned as its readable text, without markup or links. "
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

        # Checked here rather than left to urllib, which puts the request line on
        # the socket as ASCII and raises UnicodeEncodeError from inside
        # http.client — neither of the two errors it documents, so not one the
        # except clauses below would catch. A model that abbreviates a long URL
        # with an ellipsis lands here, and it needs to be told that rather than
        # having its turn fail.
        if not url.isascii():
            bad = next(ch for ch in url if not ch.isascii())
            raise ToolError(
                f"url must be ASCII, and this one contains {bad!r}: percent-encode any "
                "character outside it, and use the encoded form of an international "
                "hostname. If this URL was abbreviated, pass the whole one."
            )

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
        except (OSError, UnicodeError) as e:
            # The two above are what urllib documents, not all it can raise: the
            # socket and http layers under it surface their own. A fetch that
            # failed is a fetch that failed, and the model is the one who can do
            # something about it, so it is reported as a tool error rather than
            # left to the gateway's unknown-exception boundary.
            raise ToolError(f"fetch {url}: {type(e).__name__}: {e}")

        text = raw.decode("utf-8", "replace")
        # Converted before truncation, so the byte budget is spent on the page's
        # text rather than on markup that would be thrown away.
        if looks_like_html(ctype, text):
            text = html_to_text(text)
            ctype = f"{ctype or 'text/html'} (converted to text)"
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