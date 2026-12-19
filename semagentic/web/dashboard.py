"""The page the supervisor serves, so a browser can be a client of it.

``semagentic/websocket.py`` is how a browser *talks* to the supervisor; this is
where the page that does the talking comes from. Serving it here rather than from any
other web server is what makes the two checks at the handshake work: the page
is opened from the URL the listener printed, so it has the token, and it is
served by the listener, so its origin is the one the listener recognises.

The files are static and are served from a table rather than by joining a
request path onto a directory. That is the whole of the path-traversal
defence — a request names a route or it names nothing, and there is no path
arithmetic for ``..`` to take part in.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

_ASSETS = Path(__file__).resolve().parent

# The routes this server has, and what each is. Anything not named here is not
# served — including this module, which sits in the same folder as the files it
# hands out and is reachable by no path.
_ICON = "favicon-v3_1.ico"

_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    # Loaded from the page's head, before anything is painted: it decides which
    # theme the stylesheet below it draws in.
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/code-editor.js": ("code-editor.js", "text/javascript; charset=utf-8"),
    "/workflow.js": ("workflow.js", "text/javascript; charset=utf-8"),
    "/icons.js": ("icons.js", "text/javascript; charset=utf-8"),
    "/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/mcp-apps.js": ("mcp-apps.js", "text/javascript; charset=utf-8"),
    "/messages.js": ("messages.js", "text/javascript; charset=utf-8"),
    "/voice.js": ("voice.js", "text/javascript; charset=utf-8"),
    "/voice-audio.js": ("voice-audio.js", "text/javascript; charset=utf-8"),
    "/voice-worklet.js": ("voice-worklet.js", "text/javascript; charset=utf-8"),
    # The two faces the page is designed in. Served from here rather than
    # linked from a font CDN: a page served from loopback must not need
    # somebody else's host to finish drawing itself, and a request to one
    # would tell that host every time this tool is opened.
    "/inter.woff2": ("inter.woff2", "font/woff2"),
    "/jetbrains-mono.woff2": ("jetbrains-mono.woff2", "font/woff2"),
    f"/{_ICON}": (_ICON, "image/x-icon"),
    # Browsers ask for this one whether or not the page names an icon, so it
    # is answered rather than left as a 404 in everybody's console.
    "/favicon.ico": (_ICON, "image/x-icon"),
}


def asset_for(path: str) -> Optional[Tuple[bytes, str]]:
    """The bytes and content type of the asset at ``path``, or ``None``.

    Bytes rather than text, because not every file here is text: an icon is a
    file of bytes, and reading one as UTF-8 does not produce a worse version
    of it — it raises, and the raise is on the thread answering the door.

    Read on each request rather than at import: this is a handful of files
    fetched once per page load, and reading them fresh means a change to the
    page is visible on a reload rather than on a restart of the supervisor.
    """
    route = _ROUTES.get(path)
    if route is None:
        return None
    name, content_type = route
    try:
        if name in ("mcp-apps.js", "voice-audio.js", "voice-worklet.js"):
            from chat_serv.app import STATIC_DIR
            return (STATIC_DIR / name).read_bytes(), content_type
        return (_ASSETS / name).read_bytes(), content_type
    except OSError:
        # An install missing one of its own files, or holding one it cannot
        # read. Reported as no asset rather than raised, because this runs on
        # the thread that answers every request.
        #
        # ``OSError`` covers it because the read is bytes: decoding is what
        # used to raise something else here, and reading an icon as text is
        # the bug that taught this file the difference.
        return None
