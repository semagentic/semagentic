"""Pair a visitor WebSocket with the relay connection for its call request.

The relay reads the call marker through the ordinary message cursor. Only
the private socket can claim that marker, once, while its caller is present.
The relay handles the WebSocket frames. The chat container copies bytes.
"""

import base64
import hashlib
import re
import select
import threading
import time


class _Call:
    def __init__(self, message_id):
        self.message_id = message_id
        self.peer = None
        self.connected = threading.Event()
        self.done = threading.Event()


class Calls:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.active = {}

    def attach(self, request):
        """Claim a live call from the private relay socket."""
        match = re.fullmatch(r"/relay/call/(c_[0-9a-f]{16})/([0-9]{1,20})", request.path)
        if not match:
            return
        chat, message_id = match.groups()
        with self.lock:
            call = self.active.get(chat)
            if not call or str(call.message_id) != message_id or call.peer:
                return
            call.peer = request.connection
            call.connected.set()
        call.done.wait()

    def visit(self, request, *, public):
        if request.path != self.app.prefix + "/api/visitor/call":
            return
        env = request.get_environ()
        origin = self.app.public if public else ""
        if public:
            if not origin or origin != env.get("HTTP_ORIGIN") or origin != "https://" + env.get("HTTP_HOST", ""):
                return
            tokens = request.headers.get("Connection", "").lower().split(",")
            if request.headers.get("Sec-WebSocket-Version") != "13" or "upgrade" not in map(str.strip, tokens):
                return
        key = request.headers.get("Sec-WebSocket-Key", "")
        if not re.fullmatch(r"[a-zA-Z0-9+/]{22}==", key):
            return
        identity = self.app._identity(env)
        chat, _ = self.app._visitor_chat(env, identity)
        if not chat:
            return
        with self.lock:
            if chat in self.active:
                return
            self.app._allow_message(chat)
            marker = self.app.store.add_message(chat, "Voice call", kind="call")
            if marker is None:
                return
            call = _Call(marker)
            self.active[chat] = call

        def active():
            return ((not origin or self.app.public == origin) and self.app._identity(env) == identity
                    and not self.app.store.ended_since(chat, call.message_id))

        try:
            if not call.connected.wait(12) or not active():
                return
            if public:
                digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                request.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                    b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + base64.b64encode(digest) + b"\r\n\r\n")
            else:
                # The preview writes its own handshake. No HTTP headers
                # supplied by the container reach the browser.
                request.wfile.write(b"OK\n")
            call.peer.sendall(f"OK {self.app.voice['input_rate']}\n".encode("ascii"))
            self._forward(request.connection, call.peer, active)
        finally:
            with self.lock:
                del self.active[chat]
                call.done.set()

    @staticmethod
    def _forward(visitor, peer, active):
        visitor.settimeout(5)
        peer.settimeout(5)
        last_input = time.monotonic()
        while True:
            ready = select.select([visitor, peer], [], [], 1)[0]
            if time.monotonic() - last_input > 30 or not active():
                return
            for source in ready:
                data = source.recv(65536)
                if not data:
                    return
                if source is visitor:
                    last_input = time.monotonic()
                (peer if source is visitor else visitor).sendall(data)
