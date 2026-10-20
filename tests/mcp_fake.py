"""A small MCP server for tests, speaking the Streamable HTTP transport on loopback."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qsl, urlsplit

WEATHER = {
    "name": "get_weather",
    "title": "Weather",
    "description": "Get current weather for a location",
    "inputSchema": {
        "type": "object",
        "properties": {"location": {"type": "string", "description": "City name"}},
        "required": ["location"],
    },
}
ECHO = {"name": "echo", "description": "Say it back", "inputSchema": {"type": "object", "properties": {}}}


class FakeMcpServer:
    """One server, with knobs for each way a real one may behave.

    ``requests`` records every POST as ``(headers, message)``, so a test can
    assert what the client sent as well as what it made of the reply.
    """

    def __init__(self, tools=None):
        self.tools = [WEATHER, ECHO] if tools is None else tools
        self.requests = []
        # Answer a request as a server-sent event stream instead of a JSON document.
        self.stream = False
        # The session id given at initialize, or ``None`` for a server that keeps none.
        self.session_id: Optional[str] = "session-1"
        # Session ids this server has ended. A request carrying one gets a 404.
        self.ended = set()
        # A header the server requires, as ``(name, value)``.
        self.requires: Optional[tuple] = None
        # A query parameter the server requires in its URL, as ``(name, value)``.
        self.requires_query: Optional[tuple] = None
        self.protocol_version = "2025-06-18"
        self.page_size = 0
        # Set to an ``(status, headers, body)`` tuple to answer every POST with it.
        self.canned: Optional[tuple] = None
        # Extra messages a streaming server sends before its reply.
        self.before_reply = []
        self.resources = {}
        self.tool_results = {}
        self._sessions = 0

        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                message = json.loads(self.rfile.read(length) or b"null")
                fake.requests.append((dict(self.headers.items()), message))
                if fake.canned is not None:
                    status, headers, body = fake.canned
                    return self._send(status, headers, body)
                if fake.requires and self.headers.get(fake.requires[0]) != fake.requires[1]:
                    return self._send(401, {}, b"no")
                query = dict(parse_qsl(urlsplit(self.path).query))
                if fake.requires_query and query.get(fake.requires_query[0]) != fake.requires_query[1]:
                    return self._send(401, {}, b"no")
                sent_session = self.headers.get("Mcp-Session-Id")
                if sent_session in fake.ended:
                    return self._send(404, {}, b"")
                if "id" not in message:
                    return self._send(202, {}, b"")
                reply, headers = fake.answer(message)
                if fake.stream:
                    events = [*fake.before_reply, reply]
                    body = "".join(f"event: message\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                    return self._send(200, {**headers, "Content-Type": "text/event-stream"}, body)
                self._send(200, {**headers, "Content-Type": "application/json"}, json.dumps(reply).encode())

            def _send(self, status, headers, body):
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/mcp"

    def methods(self) -> list:
        return [message.get("method") for _, message in self.requests]

    def answer(self, message: dict):
        method, params = message.get("method"), message.get("params") or {}
        result, headers = {}, {}
        if method == "initialize":
            result = {
                "protocolVersion": self.protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"},
            }
            if self.session_id is not None:
                self._sessions += 1
                headers["Mcp-Session-Id"] = self.session_id = f"session-{self._sessions}"
        elif method == "tools/list":
            start = int(params.get("cursor") or 0)
            if self.page_size:
                page = self.tools[start:start + self.page_size]
                result = {"tools": page}
                if start + self.page_size < len(self.tools):
                    result["nextCursor"] = str(start + self.page_size)
            else:
                result = {"tools": self.tools}
        elif method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments") or {}
            if name in self.tool_results:
                result = self.tool_results[name]
            elif name == "get_weather":
                result = {"content": [{"type": "text", "text": f"Sunny in {arguments.get('location')}"}]}
            elif name == "echo":
                result = {"content": [{"type": "text", "text": json.dumps(arguments)}]}
            elif name == "broken":
                result = {"content": [{"type": "text", "text": "rate limited"}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32602, "message": f"Unknown tool: {name}"}}, headers
        elif method == "resources/read":
            uri = params.get("uri")
            if uri not in self.resources:
                return {
                    "jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": -32002, "message": "Resource not found or expired"},
                }, headers
            result = self.resources[uri]
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}, headers

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
