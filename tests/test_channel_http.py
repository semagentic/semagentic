"""What a channel plugin is told when its provider cannot be reached.

A plugin's poll loop catches :class:`ProviderError` and tries again, so every
way a request can fail has to arrive as one. ``urllib`` wraps a failure to send
the request, but not one that happens while waiting for the reply.
"""

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.channel_http import ChannelHttp  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402


def _server(answer) -> str:
    """Serve one connection with ``answer`` and return the URL to reach it."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        with listener:
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                answer(connection)

    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{listener.getsockname()[1]}/"


def test_a_connection_closed_before_the_reply_is_a_provider_error():
    """What a long poll sees when the egress proxy it runs through is stopped."""
    url = _server(lambda connection: None)

    with pytest.raises(ProviderError, match="connection to the channel provider failed"):
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)


def test_a_reply_that_never_comes_is_a_provider_error():
    released = threading.Event()
    url = _server(lambda connection: released.wait(5.0))
    try:
        with pytest.raises(ProviderError, match="connection to the channel provider failed"):
            ChannelHttp().request(method="POST", url=url, body={}, timeout=0.2)
    finally:
        released.set()


def test_a_reply_cut_short_is_a_provider_error():
    url = _server(lambda connection: connection.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial"
    ))

    with pytest.raises(ProviderError, match="connection to the channel provider failed"):
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)
