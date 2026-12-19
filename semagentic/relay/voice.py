"""The relay end of a built-in visitor's voice socket."""

from __future__ import annotations

import base64
import json
import re
import socket
import threading
import time

from ..runtime.errors import ProviderError
from ..websocket import WebSocketConnection
from .channel_http import connect_chat_socket
from .channel_ws import ChannelSocket
from .message import InboundMessage
from .spec import CHAT_SERVER


_FRAMES_PER_SECOND = 25  # 40 ms of mono PCM16 from voice-worklet.js


class VisitorCalls:
    """Only a live socket can start a call. A replayed queue row has none."""

    def __init__(self, path, emit):
        self.path = path
        self.emit = emit
        self.active = {}

    def open(self, message: InboundMessage):
        chat, marker = message.conversation, message.message_id
        if message.channel != CHAT_SERVER or not re.fullmatch(r"~c_[0-9a-f]{16}", chat):
            return
        if not re.fullmatch(r"[0-9]{1,20}", marker):
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(5)
            connect_chat_socket(sock, self.path)
            sock.sendall(f"GET /relay/call/{chat[1:]}/{marker} HTTP/1.1\r\nUpgrade: websocket\r\n\r\n".encode())
            reader = sock.makefile("rb")
            ready = re.fullmatch(rb"OK ([1-9][0-9]{3,4})\n", reader.readline(12))
            if not ready:
                reader.close()
                sock.close()
                return
            sock.settimeout(30)
        except OSError:
            sock.close()
            return
        frame_bytes = round(int(ready[1]) / _FRAMES_PER_SECOND) * 2
        encoded_size = 4 * ((frame_bytes + 2) // 3)
        wire = WebSocketConnection(reader, sock.makefile("wb"), max_message_bytes=encoded_size)
        call = ChannelSocket(sock, wire)
        self.active[chat, marker] = call
        self.emit(message.to_wire())
        threading.Thread(target=self._read, args=(chat, marker, call, frame_bytes), name="visitor-call", daemon=True).start()

    def _read(self, chat, marker, call, frame_bytes):
        address = {"conversation": chat, "message_id": marker, "unlogged": True}
        # Allow a one-second burst after jitter.
        available = _FRAMES_PER_SECOND
        last = time.monotonic()
        try:
            while (data := call.receive_text()) is not None:
                now = time.monotonic()
                available = min(_FRAMES_PER_SECOND, available + (now - last) * _FRAMES_PER_SECOND) - 1
                last = now
                if available < 0 or len(base64.b64decode(data, validate=True)) != frame_bytes:
                    return
                self.emit({"type": "visitor_audio", "data": data, **address})
        except (ProviderError, ValueError):
            pass
        finally:
            self.active.pop((chat, marker), None)
            call.close()
            self.emit({"type": "visitor_hangup", **address})

    def send(self, event):
        call = self.active.get((event["conversation"], event["message_id"]))
        if call is None:
            return
        frame = event["frame"]
        try:
            call.send_text(json.dumps(frame))
        except ProviderError:
            call.close()
        if frame.get("ended"):
            call.close()

    def close(self):
        for call in list(self.active.values()):
            call.close()
