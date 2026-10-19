"""How a conversation shows maps, charts and other visuals to its user.

Some tools can return the same visual two ways: an interactive HTML view, or a
static image. Which one a conversation can show depends on where its user reads
it, so it is chosen per channel. A chat service such as Telegram or Discord
has the setting, and starts at static images, since it displays images and
not HTML. The browser client's own chat has no setting and is static images:
the page shows a stored image, and has no host for an interactive view.

The supervisor reads the mode when it starts a node, and the runtime turns it
into a section of that node's system prompt. Both sides import this, so it
lives here.
"""

from __future__ import annotations

RENDER_HTML = "html"
RENDER_STATIC = "static"
RENDERINGS = (RENDER_HTML, RENDER_STATIC)
