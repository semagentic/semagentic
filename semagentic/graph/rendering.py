"""How a conversation shows maps, charts and other visuals to its visitor.

Some tools can return the same visual two ways: an interactive HTML view, or a
static image. Which one a conversation can show depends on where its visitor reads
it, so it is chosen per channel. A chat service such as Telegram or Discord
has the setting, and starts at static images, since it displays images and
not HTML. The browser client's own chat has no setting and defaults to HTML:
the page hosts read-only interactive Mapbox apps.

The supervisor reads the mode when it starts a node, and the runtime turns it
into a section of that node's system prompt. Both sides import this, so it
lives here.
"""

from __future__ import annotations

RENDER_HTML = "html"
RENDER_STATIC = "static"
RENDERINGS = (RENDER_HTML, RENDER_STATIC)
