"""Operator preview of built-in chat through the editor's forwarded port."""

from __future__ import annotations

import hmac
import http.client
import re
import secrets
import select
import socket
from http import HTTPStatus
from typing import IO

from chat_serv.core.app import IMAGE_TYPES, MAX_BODY_BYTES, MAX_REPLY_BODY_BYTES, _cookie_value
from chat_serv.viewer.assets import FILES, asset

from ...relay.channel_http import ChatSocket, connect_chat_socket
from ...supervisor.httprequest import HttpRequest, handshake_response, http_response


_HEADERS = (
    ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"),
    ("X-Content-Type-Options", "nosniff"),
)
_COOKIES = ("semagentic_session", "semagentic_chat")


class ChatPreview:
    """One workflow start, with its own launch capability and visitor socket."""

    def __init__(self, prefix: str, socket_path: str, *, anonymous: bool = False):
        # Separate cookie paths keep local chat independent of signed-in tabs.
        self.server_prefix = prefix
        self.prefix = prefix + "-local" if anonymous else prefix
        self.cookies = ("semagentic_chat",) if anonymous else _COOKIES
        self.socket_path = socket_path
        self.access = secrets.token_urlsafe(32)
        self.url = f"{self.prefix}/open/{self.access}"

    def response(self, request: HttpRequest, reader: IO[bytes], connection=None):
        if not request.path.startswith(self.prefix + "/"):
            return http_response("404 Not Found", "Unknown chat.")
        if request.method == "GET" and hmac.compare_digest(request.path.encode(), self.url.encode()):
            cookie = f"semagentic_access={self.access}; Path={self.prefix}/; Secure; HttpOnly; SameSite=Lax"
            return http_response("303 See Other", "", headers=(
                ("Set-Cookie", cookie), ("Location", self.prefix + "/"),
            ))
        cookies = request.header("cookie")
        access = _cookie_value(cookies, "semagentic_access")
        if not hmac.compare_digest(access.encode(), self.access.encode()):
            return http_response("403 Forbidden", "Open chat from the Semagentic editor to continue.")
        route = request.path[len(self.prefix):]
        if request.method == "GET" and route in FILES:
            body, mime, headers = asset(route)
            return http_response("200 OK", body, mime, headers=headers)
        if not route.startswith("/api/visitor/") or request.method not in ("GET", "POST"):
            return http_response("404 Not Found", "Unknown chat request.")

        # Rebuild the request. Neither the launch capability nor unrelated
        # cookies, editor credentials or proxy headers belong on this socket.
        headers = {"Content-Type": "application/json",
                   "Semagentic-Chat-Server": request.header("semagentic-chat-server")}
        pairs = []
        for name in self.cookies:
            value = _cookie_value(cookies, name)
            if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
                pairs.append(f"{name}={value}")
        headers["Cookie"] = "; ".join(pairs)
        if request.wants_upgrade():
            key = request.header("sec-websocket-key")
            if (route != "/api/visitor/call" or request.header("sec-websocket-version") != "13"
                    or not re.fullmatch(r"[a-zA-Z0-9+/]{22}==", key)):
                return http_response("403 Forbidden", "Invalid visitor call.")
            self._call(connection, key, headers["Cookie"])
            return None
        body = None
        if request.method == "POST":
            length = request.header("content-length") or "0"
            if request.header("transfer-encoding") or not re.fullmatch(r"[0-9]{1,9}", length):
                return http_response("400 Bad Request", "Invalid chat request length.")
            if int(length) > MAX_BODY_BYTES:
                return http_response("413 Payload Too Large", "Chat request too large.")
            body = reader.read(int(length))
            if len(body) != int(length):
                return http_response("400 Bad Request", "Incomplete chat request.")

        connection = ChatSocket(self.socket_path, timeout=35)
        try:
            target = self.server_prefix + request.target[len(self.prefix):]
            connection.request(request.method, target, body, headers)
            return self._answer(connection.getresponse())
        except (OSError, ValueError, http.client.HTTPException):
            return http_response("502 Bad Gateway", "Cannot reach the built-in chat server.")
        finally:
            connection.close()

    def _call(self, visitor, key, cookie):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(15)
            connect_chat_socket(peer, self.socket_path)
            peer.sendall((f"GET {self.server_prefix}/api/visitor/call HTTP/1.1\r\n"
                          f"Upgrade: websocket\r\nSec-WebSocket-Key: {key}\r\nCookie: {cookie}\r\n\r\n").encode("ascii"))
            with peer.makefile("rb", buffering=0) as reader:
                if reader.readline(3) != b"OK\n":
                    return
            visitor.sendall(handshake_response(key))
            while ready := select.select([visitor, peer], [], [], 40)[0]:
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (peer if source is visitor else visitor).sendall(data)

    def _answer(self, response: http.client.HTTPResponse) -> bytes:
        # The container controls neither scripts nor arbitrary HTTP headers
        # on the preview origin. Only visitor data and scoped cookies cross.
        mime = response.headers.get_content_type()
        if mime not in ("application/json", *IMAGE_TYPES):
            return http_response("502 Bad Gateway", "Unexpected chat response.")
        body = response.read(MAX_REPLY_BODY_BYTES + 1)
        if len(body) > MAX_REPLY_BODY_BYTES:
            return http_response("502 Bad Gateway", "Chat response too large.")
        headers = list(_HEADERS)
        for cookie in response.headers.get_all("Set-Cookie", []):
            name, _, value = cookie.split(";", 1)[0].partition("=")
            age = re.search(r"; Max-Age=([0-9]{1,9})(?:;|$)", cookie)
            if name in self.cookies and re.fullmatch(r"[A-Za-z0-9_-]{0,128}", value) and age:
                same_site = "Strict" if name == "semagentic_session" else "Lax"
                headers.append(("Set-Cookie", f"{name}={value}; Path={self.prefix}/; Max-Age={age[1]}; "
                               f"HttpOnly; Secure; SameSite={same_site}"))
        status = HTTPStatus(response.status)
        return http_response(f"{status.value} {status.phrase}", body, mime, headers=tuple(headers))
