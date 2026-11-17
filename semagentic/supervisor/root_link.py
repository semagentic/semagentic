"""A child supervisor's narrow RPC view of root-owned services."""

from __future__ import annotations

import threading
from typing import Callable, Optional, Sequence

from ..runtime.errors import EigenError, GatewayClientError, reply_code
from ..runtime.socket_gateway_link import GatewayEndpoint


class RootLink:
    """Gateway and proxy lifecycle calls carried to root over the child wire."""

    def __init__(self, request: Callable[[str, dict], dict], emit: Optional[Callable[[dict], None]] = None):
        self._request = request
        self._emit = emit

    def get_endpoint(self, rid: int):
        result = self._request("gateway_endpoint", {"rid": rid})
        return str(result["host"]), int(result["port"])

    def register_session(
        self,
        session_id: str,
        token: str,
        rid: int,
        proxy: str = "",
        allowed_tools: Optional[list] = None,
        disallowed_tools: Optional[list] = None,
        node: str = "",
        indexes: Sequence[str] = (),
    ) -> None:
        self._request("register_gateway_session", {
            "session_id": session_id, "token": token, "rid": rid, "proxy": proxy,
            "allowed_tools": allowed_tools, "disallowed_tools": disallowed_tools,
            "node": node, "indexes": list(indexes),
        })

    def end_session(self, session_id: str, rid: int) -> None:
        self._request("end_gateway_session", {"session_id": session_id, "rid": rid})

    def call_audio(self, frame: dict) -> None:
        """Pass one frame of what a voice call plays to root. Nothing answers it."""
        if self._emit is not None:
            self._emit({**frame, "type": "call_audio"})

    def grant_voice(self, session_id: str, provider: str, rid: int) -> None:
        self._request("grant_voice_session", {"session_id": session_id, "provider": provider, "rid": rid})

    def take_mcp_app(self, session_id: str, app_id: str, rid: int) -> dict:
        return self._request("take_mcp_app", {"session_id": session_id, "app_id": app_id, "rid": rid})

    def allow_provider_url(self, url: str) -> None:
        self._request("allow_provider_url", {"url": url})

    def set_allowlist(self, allowlist) -> None:
        self._request("set_workflow_allowlist", {"allowlist": list(allowlist or ())})

    def register_session_proxy(self, session_id: str, token: str, node: str = "") -> None:
        self._request("register_proxy_session", {"session_id": session_id, "token": token, "node": node})

    def end_session_proxy(self, session_id: str) -> None:
        self._request("end_proxy_session", {"session_id": session_id})

    def network_for(self, session_id: str):
        return self._request("proxy_network", {"session_id": session_id}).get("network")

    def release_network(self, session_id: str) -> None:
        self._request("release_proxy_network", {"session_id": session_id})

    def gateway_proxy_url(self, session_id: str, token: str) -> str:
        return str(self._request("gateway_proxy_url", {"session_id": session_id, "token": token}).get("url") or "")

    def proxy_url(self, session_id: str, token: str) -> str:
        return str(self._request("proxy_url", {"session_id": session_id, "token": token}).get("url") or "")


class RootRequests:
    """Thread-safe request/reply pairing for one child supervisor pipe."""

    def __init__(self, emit: Callable[[dict], None]):
        self._emit = emit
        self._next_id = 1
        # The pass these calls belong to, once one is running. ``None`` until
        # then: setup work this process does before its first pass belongs to
        # no pass, and a placeholder id would claim otherwise.
        self._rid: Optional[int] = None
        self._responses: dict[int, dict] = {}
        self._ready = threading.Condition()

    def request(self, method: str, params: dict) -> dict:
        with self._ready:
            request_id = self._next_id
            self._next_id += 1
        self._emit({"type": "root_request", "rid": self._rid, "id": request_id, "method": method, "params": params})
        with self._ready:
            while request_id not in self._responses:
                self._ready.wait()
            response = self._responses.pop(request_id)
        if not response.get("ok"):
            raise GatewayClientError(str(response.get("error") or "root service failed"), code=reply_code(response))
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def deliver(self, response: dict) -> None:
        request_id = response.get("id")
        if not isinstance(request_id, int):
            raise EigenError("root response has no request id", code="supervisor.root_link.root_response_no_request")
        with self._ready:
            self._responses[request_id] = response
            self._ready.notify_all()

    def set_rid(self, rid: Optional[int]) -> None:
        """Stamp the root-service calls that follow with the rid of the request they serve."""
        with self._ready:
            self._rid = rid