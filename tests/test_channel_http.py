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
from semagentic.runtime.errors import ProviderError, ProviderStatusError  # noqa: E402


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

    with pytest.raises(ProviderError) as raised:
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)
    assert raised.value.code == "relay.channel_http.connection_channel_provider_failed"


def test_a_reply_that_never_comes_is_a_provider_error():
    released = threading.Event()
    url = _server(lambda connection: released.wait(5.0))
    try:
        with pytest.raises(ProviderError) as raised:
            ChannelHttp().request(method="POST", url=url, body={}, timeout=0.2)
        assert raised.value.code == "relay.channel_http.connection_channel_provider_failed"
    finally:
        released.set()


def test_a_reply_cut_short_is_a_provider_error():
    url = _server(lambda connection: connection.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial"
    ))

    with pytest.raises(ProviderError) as raised:
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)
    assert raised.value.code == "relay.channel_http.connection_channel_provider_failed"


def test_an_error_status_keeps_its_status_and_how_long_to_wait():
    url = _server(lambda connection: connection.sendall(
        b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 1.5\r\nContent-Length: 4\r\n"
        b"Connection: close\r\n\r\nslow"
    ))

    with pytest.raises(ProviderStatusError, match="slow") as raised:
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)
    assert raised.value.code == "relay.channel_http.http_channel_provider"

    assert raised.value.status == 429
    assert raised.value.retry_after == 1.5


def test_an_error_status_with_no_retry_after_names_no_wait():
    url = _server(lambda connection: connection.sendall(
        b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    ))

    with pytest.raises(ProviderStatusError) as raised:
        ChannelHttp().request(method="POST", url=url, body={}, timeout=5.0)

    assert raised.value.status == 403
    assert raised.value.retry_after is None
