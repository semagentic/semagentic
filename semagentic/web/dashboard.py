"""The page the supervisor serves, so a browser can be a client of it.

``supervisor/websocket.py`` is how a browser *talks* to the supervisor; this is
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
_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
}


def asset_for(path: str) -> Optional[Tuple[str, str]]:
    """The text and content type of the asset at ``path``, or ``None``.

    Read on each request rather than at import: this is a handful of files
    fetched once per page load, and reading them fresh means a change to the
    page is visible on a reload rather than on a restart of the supervisor.
    """
    route = _ROUTES.get(path)
    if route is None:
        return None
    name, content_type = route
    try:
        return (_ASSETS / name).read_text(encoding="utf-8"), content_type
    except OSError:
        # An install missing its own page. Reported as no page rather than
        # raised, because this runs on the accept loop and one bad request
        # must not be the end of a server.
        return None
