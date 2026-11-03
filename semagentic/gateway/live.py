"""Voice model sessions, opened for the runtime of a voice task.

The runtime holds the session and decides what is said on it. This process holds
the API keys, so it is the one that dials. Once the socket is open, each line from
the runtime is one WebSocket message to the voice model and each message from it is
one line to the runtime, and neither is logged: most of them are audio.

Three things keep this from being a way for a sandbox to spend a key. The session
must have been granted that provider over the pipe, which only the supervisor writes
(``grant_voice``). The destination is the provider's row in :data:`_ENDPOINTS`, not
something the caller names. And ending the session closes the socket, because the
proxy checks a tunnel once, when it is opened (:mod:`semagentic.relay.channel_ws`).

A key may be in the URL, where that is the one way a provider documents for it, or in
a header. Either is written to the socket and nowhere else: no error raised or frame
logged here carries it.
"""

from __future__ import annotations

import json
import socket
import threading
from dataclasses import dataclass
from typing import IO, Callable, Dict
from urllib.parse import quote

from ..egress import LIVE_HOSTS
from ..relay.channel_ws import ChannelWebSocket
from ..runtime.errors import EigenError, ProviderError, error_code

LIVE_OPEN = "live_open"


@dataclass(frozen=True)
class _Endpoint:
    """Where one provider's voice sessions are, and which secret opens them."""

    host: str
    path: str
    key_name: str
    # The query parameter the key goes in. Empty for one that takes it as a bearer token.
    key_param: str = ""
    # Whether it sends its JSON in binary WebSocket frames.
    binary_as_text: bool = False
    scheme: str = "wss"

    def url(self, key: str) -> str:
        query = f"?{self.key_param}={quote(key, safe='')}" if self.key_param else ""
        return f"{self.scheme}://{self.host}{self.path}{query}"

    def headers(self, key: str) -> Dict[str, str]:
        return {} if self.key_param else {"Authorization": f"Bearer {key}"}


_ENDPOINTS: Dict[str, _Endpoint] = {
    "gemini": _Endpoint(
        host=LIVE_HOSTS["gemini"],
        path="/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
        key_name="GEMINI_API_KEY",
        key_param="key",
        binary_as_text=True,
    ),
    "openai": _Endpoint(
        host=LIVE_HOSTS["openai"],
        path="/v1/live/sessions",
        key_name="OPENAI_API_KEY",
    ),
}


def serve_live(
    req: dict,
    sessions,
    reader: IO[str],
    writer: IO[str],
    conn: socket.socket,
    reply: Callable[[dict], None],
    read_key: Callable[[str], str],
) -> None:
    """Open one session for the runtime on ``conn``, and carry it until either end leaves."""
    rid = req.get("rid")
    session_id = req.get("session_id")
    provider = req.get("provider")
    try:
        sessions.authorize(req)
        endpoint = _ENDPOINTS.get(provider) if isinstance(provider, str) else None
        if endpoint is None or not sessions.may_use_voice(session_id, provider):
            raise ProviderError("this task does not take voice calls on that provider", code="gateway.live.not_granted")
        key = read_key(endpoint.key_name)
        if not key:
            raise ProviderError(f"voice calls on this model need {endpoint.key_name}. Add it in Manage secrets", code="gateway.live.no_key")
        try:
            upstream = ChannelWebSocket(sessions.proxy_for(session_id)).connect(
                endpoint.url(key), headers=endpoint.headers(key), binary_as_text=endpoint.binary_as_text
            )
        except ProviderError as e:
            raise ProviderError(f"could not open a voice session: {e}", code=error_code(e)) from e
    except EigenError as e:
        reply({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)})
        return

    if not sessions.keep_live(session_id, upstream.close):
        upstream.close()
        reply({"rid": rid, "ok": False, "error": "the session this call was for has ended", "code": "gateway.live.session_ended"})
        return

    try:
        reply({"rid": rid, "ok": True})
        pump = threading.Thread(target=_from_provider, args=(upstream, writer, conn), name="gateway-live", daemon=True)
        pump.start()
        _to_provider(reader, upstream)
    finally:
        sessions.drop_live(session_id, upstream.close)
        upstream.close()


def _to_provider(reader: IO[str], upstream) -> None:
    try:
        for line in reader:
            upstream.send_text(line.rstrip("\n"))
    except (OSError, ValueError, ProviderError):
        return


def _from_provider(upstream, writer: IO[str], conn: socket.socket) -> None:
    """Carry what the voice model sends, then say how it ended and release the other direction."""
    ended: dict = {}
    try:
        while True:
            text = upstream.receive_text()
            if text is None:
                break
            # A newline in JSON is only ever whitespace between tokens: inside a
            # string it is escaped. So this keeps one message on one line.
            writer.write(text.replace("\r", " ").replace("\n", " ") + "\n")
            writer.flush()
    except ProviderError as e:
        ended = {"error": str(e), "code": error_code(e)}
    except (OSError, ValueError):
        return  # the runtime has gone, so there is nobody to tell
    try:
        closed = {"status": upstream.close_code, "reason": upstream.close_reason, **ended}
        writer.write(json.dumps({"liveClosed": closed}) + "\n")
        writer.flush()
        conn.shutdown(socket.SHUT_RDWR)
    except (OSError, ValueError):
        pass
