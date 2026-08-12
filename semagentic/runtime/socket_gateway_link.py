"""The runtime's link to a gateway it reaches over a socket.

This is the :class:`~semagentic.runtime.gateway_link.GatewayLink` a sandbox
uses. It lives in the runtime package, and that is the point: it knows how to
*connect* to a gateway and nothing about starting one. Starting, registering
and stopping belong to the supervisor, whose handle is a different object on
the other side of the boundary.

It is built from an address and a session token, both of which the supervisor
provides — as constructor arguments when the runtime is in its own process, and
in the ``start_session`` frame when it is elsewhere. §4.3 puts them in the
container's environment instead; sending them in the protocol is stronger,
since the token then stays out of ``docker inspect`` and out of anything
``Bash`` could read from ``env``. Nothing else is needed, which is what lets the
same class serve both.

The token is the whole of the runtime's claim to be a session. The gateway
cannot see which process opened the connection and would be no safer if it
could, so a link that has no token has no access.
"""

from __future__ import annotations

import json
import socket
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..logger import log_message
from .errors import FatalError, GatewayClientError, RequesterError
from .gateway_link import GatewayLink
from .types import ToolResultContent

_AGENT = "agent"
_GATEWAY = "gate"


@dataclass(frozen=True)
class GatewayEndpoint:
    """Everything a runtime needs to reach its gateway, and nothing more.

    Passed to a backend rather than a live link, because a runtime in a
    container cannot be handed an object — it gets these four values over its
    stdin and builds its own link from them.
    """

    host: str
    port: int
    session_id: str
    token: str

    def link(self) -> "SocketGatewayLink":
        return SocketGatewayLink(self.host, self.port, self.session_id, self.token)

    def to_wire(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "session_id": self.session_id,
            "token": self.token,
        }

    @classmethod
    def from_wire(cls, data: dict) -> "GatewayEndpoint":
        return cls(
            host=str(data.get("host", "")),
            port=int(data.get("port", 0)),
            session_id=str(data.get("session_id", "")),
            token=str(data.get("token", "")),
        )


class SocketGatewayLink(GatewayLink):
    """One connection to the tool gateway, opened on first use."""

    def __init__(self, host: str, port: int, session_id: str, token: str, timeout: float = 300.0):
        self.host = host
        self.port = port
        self._session_id = session_id
        self._token = token
        self._timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._reader = None
        self._writer = None
        # One connection carries every call this runtime makes, and a reply is
        # matched to its request by being the next line. Two callers
        # interleaving would each read the other's answer.
        self._lock = threading.Lock()

    # -- connection --------------------------------------------------------

    def _connect(self) -> None:
        if self._sock is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self._timeout)
        except OSError as e:
            raise GatewayClientError(f"cannot reach the tool gateway at {self.host}:{self.port}: {e}")
        self._sock = sock
        self._reader = sock.makefile("r", encoding="utf-8")
        self._writer = sock.makefile("w", encoding="utf-8")

    def close(self) -> None:
        """Drop this runtime's connection.

        Not part of :class:`GatewayLink`, and deliberately: it closes a socket
        this process opened, never the gateway behind it. A session ending must
        not cost the next one its tools.
        """
        sock, self._sock = self._sock, None
        reader, self._reader = self._reader, None
        writer, self._writer = self._writer, None
        for closeable in (reader, writer, sock):
            if closeable is None:
                continue
            try:
                closeable.close()
            except OSError:
                pass

    # -- GatewayLink -------------------------------------------------------

    def describe(self, rid: int) -> List[dict]:
        resp = self._call({"rid": rid, "method": "describe"})
        self._raise_for_status(resp, "gateway describe failed")
        tools = resp.get("tools")
        if not isinstance(tools, list):
            raise GatewayClientError("gateway describe returned no tool list")
        return tools

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        resp = self._call({"rid": rid, "method": "invoke", "tool": tool_name, "input": input_dict})
        self._raise_for_status(resp, "gateway invocation failed")
        return ToolResultContent.from_wire(resp.get("content", ""))

    def http_request(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[dict] = None,
        timeout: float = 60.0,
        rid: int,
    ) -> Tuple[Dict[str, str], str]:
        payload = {
            "rid": rid,
            "method": "proxy_http",
            "payload": {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body,
                "timeout": timeout,
            },
        }
        # A provider's outbound call is a RequesterError when it fails, not a
        # GatewayClientError: the caller turns it into a ProviderError so the
        # turn fails the way any network failure does.
        try:
            resp = self._call(payload)
        except GatewayClientError as e:
            raise RequesterError(str(e)) from e
        if not resp.get("ok", False):
            if resp.get("fatal") is True:
                raise FatalError(str(resp.get("error", "gateway reported a fatal error")))
            raise RequesterError(str(resp.get("error", "gateway provider proxy failed")))
        return resp.get("headers", {}), resp.get("body", "")

    # -- wire --------------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: dict, default: str) -> None:
        if resp.get("ok"):
            return
        if resp.get("fatal") is True:
            raise FatalError(str(resp.get("error", "gateway reported a fatal error")))
        raise GatewayClientError(str(resp.get("error", default)))

    def _call(self, payload: dict) -> dict:
        frame = {**payload, "session_id": self._session_id, "token": self._token}

        with self._lock:
            self._connect()
            assert self._writer is not None and self._reader is not None
            try:
                log_message(_AGENT, _GATEWAY, frame, "send")
                self._writer.write(json.dumps(frame, ensure_ascii=True) + "\n")
                self._writer.flush()
            except OSError as e:
                self.close()
                raise GatewayClientError(f"failed to write gateway request: {e}")

            try:
                line = self._reader.readline()
            except OSError as e:
                self.close()
                raise GatewayClientError(f"failed to read gateway response: {e}")

        if not line:
            self.close()
            raise GatewayClientError("the tool gateway closed the connection")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            raise GatewayClientError("gateway returned invalid JSON")

        log_message(_GATEWAY, _AGENT, resp, "receive")

        if resp.get("rid") != frame.get("rid"):
            raise GatewayClientError("gateway response id mismatch")
        return resp
