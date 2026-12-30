"""Installed visitor assets shared by the local preview and public listener."""

from pathlib import Path

from ..core.app import chat_script

VIEWER_DIR = Path(__file__).resolve().parent

FILES = {
    "/": VIEWER_DIR / "chat.html",
    "/chat.svg": VIEWER_DIR / "chat.svg",
    "/semagentic-chat.js": VIEWER_DIR.parent / "shared" / "semagentic-chat.js",
    "/visitor.js": VIEWER_DIR / "visitor.js",
    "/viewer.js": VIEWER_DIR / "viewer.js",
    "/settings.js": VIEWER_DIR / "settings.js",
    "/maps.js": VIEWER_DIR / "maps/maps.js",
    "/map-host.html": VIEWER_DIR / "maps/map-host.html",
    "/voice-audio.js": VIEWER_DIR / "voice/voice-audio.js",
    "/voice-worklet.js": VIEWER_DIR / "voice/voice-worklet.js",
    "/call.js": VIEWER_DIR / "voice/call.js",
}

PAGE_POLICY = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'"
HOST_POLICY = (
    "default-src 'none'; sandbox allow-scripts; frame-ancestors 'self'; connect-src 'none'; "
    "base-uri 'none'; form-action 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
)


def asset(route: str):
    file = FILES[route]
    body = chat_script() if route == "/semagentic-chat.js" else file.read_bytes()
    policy = PAGE_POLICY
    if file.name == "map-host.html":
        # Only installed code runs in this network-isolated frame.
        for filename in ("vendor/leaflet.LICENSE.txt", "vendor/leaflet.css", "vendor/leaflet.js",
                         "vendor/mapbox-logo.css", "map-viewer.js"):
            folder = file.parent if filename == "map-viewer.js" else VIEWER_DIR
            body = body.replace(f"/* {filename} */".encode(), (folder / filename).read_bytes())
        policy = HOST_POLICY
    mime = {".html": "text/html", ".js": "text/javascript", ".svg": "image/svg+xml"}[file.suffix]
    return body, mime + "; charset=utf-8", (("Content-Security-Policy", policy),
                                          ("X-Content-Type-Options", "nosniff"))
