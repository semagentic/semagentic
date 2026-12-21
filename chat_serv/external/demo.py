"""The optional test page for a website's chat bubble."""

import html
from pathlib import Path


def demo_page(server_address: str) -> bytes:
    if server_address:
        line = ("<p>Chat server address for Semagentic: <code>" + html.escape(server_address) +
                "</code></p>")
    else:
        line = ("<p>No chat server address yet. Start the chat server with <code>--public-url</code> "
                "and the HTTPS address it is reached at, or with <code>--demo</code> alone for a "
                "quick tunnel.</p>")
    template = Path(__file__).with_name("demo.html").read_bytes()
    return template.replace(b"<!-- chat server address -->", line.encode("utf-8"))
