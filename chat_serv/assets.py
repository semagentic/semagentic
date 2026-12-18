"""Installed visitor assets shared by the local preview and public listener."""

from .app import STATIC_DIR

FILES = {"/": "chat.html", "/semagentic-chat.js": "semagentic-chat.js",
         "/visitor.js": "visitor.js", "/maps.js": "maps.js", "/settings.js": "settings.js",
         "/map-host.html": "map-host.html"}

PAGE_POLICY = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'"
HOST_POLICY = (
    "default-src 'none'; sandbox allow-scripts; frame-ancestors 'self'; frame-src 'self' about:; "
    "base-uri 'none'; form-action 'none'; worker-src blob:; "
    "script-src 'unsafe-inline' https://api.mapbox.com; style-src 'unsafe-inline' https://api.mapbox.com; "
    "connect-src https://api.mapbox.com https://events.mapbox.com; "
    "img-src data: blob: https://api.mapbox.com; font-src https://api.mapbox.com"
)


def asset(route: str):
    name = FILES[route]
    body = (STATIC_DIR / name).read_bytes()
    policy = PAGE_POLICY
    if name == "map-host.html":
        # The opaque host can execute its installed bridge without any script access to the chat origin.
        body = body.replace(b"/* BRIDGE */", (STATIC_DIR / "mcp-apps.js").read_bytes())
        policy = HOST_POLICY
    mime = "text/html" if name.endswith(".html") else "text/javascript"
    return body, mime + "; charset=utf-8", (("Content-Security-Policy", policy),
                                          ("X-Content-Type-Options", "nosniff"))
