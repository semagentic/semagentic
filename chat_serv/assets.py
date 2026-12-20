"""Installed visitor assets shared by the local preview and public listener."""

from .app import STATIC_DIR

FILES = {"/": "chat.html", "/semagentic-chat.js": "semagentic-chat.js",
         "/visitor.js": "visitor.js", "/viewer.js": "viewer.js", "/maps.js": "maps.js", "/settings.js": "settings.js",
         "/map-host.html": "map-host.html", "/voice-audio.js": "voice-audio.js",
         "/voice-worklet.js": "voice-worklet.js", "/call.js": "call.js"}

PAGE_POLICY = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'"
HOST_POLICY = (
    "default-src 'none'; sandbox allow-scripts; frame-ancestors 'self'; connect-src 'none'; "
    "base-uri 'none'; form-action 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
)


def asset(route: str):
    name = FILES[route]
    body = (STATIC_DIR / name).read_bytes()
    policy = PAGE_POLICY
    if name == "map-host.html":
        # Only installed code runs in this network-isolated frame.
        for filename in ("vendor/leaflet.LICENSE.txt", "vendor/leaflet.css", "vendor/leaflet.js",
                         "vendor/mapbox-logo.css", "map-viewer.js"):
            body = body.replace(f"/* {filename} */".encode(), (STATIC_DIR / filename).read_bytes())
        policy = HOST_POLICY
    mime = "text/html" if name.endswith(".html") else "text/javascript"
    return body, mime + "; charset=utf-8", (("Content-Security-Policy", policy),
                                          ("X-Content-Type-Options", "nosniff"))
