"""The tool gateway as a child process of the supervisor.

This is the concrete :class:`~semagentic.runtime.gateway_link.GatewayLink` for
local deployment, and it lives on the supervisor's side of the boundary on
purpose: it knows how to *start* a gateway, and the runtime must not. The
runtime is handed the same object through the narrow ABC, which exposes only
``describe``, ``invoke`` and ``http_request`` — no lifecycle at all.

The split runs right down this class. Everything the ABC declares is a call the
agent runtime makes; everything else here — start, register, end, close — is
the supervisor's, and is what will move to a Docker API call and a socket
address when the runtime is containerized.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

from ..logger import log_message
from ..runtime.errors import FatalError, GatewayClientError, RequesterError
from ..runtime.gateway_link import GatewayLink
from ..runtime.types import ToolResultContent
from .log_drain import LogDrain

# Which caller a frame belongs to. The three ABC methods are the runtime
# talking; everything else is the supervisor. Every frame carries this in
# ``src`` — the sender knows, so it says so, rather than leaving the far end to
# infer it from the method and re-infer it every time a method is added.
#
# These are the same labels ``logger`` uses for the other hops, so one log
# reads end to end: cli -> super -> gate, with agent -> gate alongside.
_AGENT = "agent"
_SUPERVISOR = "super"
_GATEWAY = "gate"


class SubprocessGatewayLink(GatewayLink):
    """A gateway worker running as a separate OS process.

    Started once by the supervisor and shared by every session, so the keychain
    is opened once rather than per turn, and a failure to start is a startup
    failure rather than a mysterious tool error later.
    """

    def __init__(self, command: Optional[List[str]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.gateway.worker"]
        self._proc: Optional[subprocess.Popen] = None
        self._session_id: Optional[str] = None
        self._token: Optional[str] = None
        self._log_drain: Optional[LogDrain] = None

    # -- lifecycle: the supervisor's half ---------------------------------

    def start(self) -> None:
        """Start the gateway. Idempotent.

        Explicit rather than lazy: the architecture makes the gateway
        install-lifetime (§3.4), so the supervisor brings it up before any
        session exists and finds out immediately if it cannot.
        """
        if self.is_running():
            return
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Captured rather than inherited: this is the gateway's log
                # channel, and letting it reach the terminal directly would put
                # a second writer in front of the same output.
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as e:
            raise GatewayClientError(f"failed to start gateway worker: {e}")

        self._log_drain = LogDrain(self._proc.stderr, name=_GATEWAY)
        self._log_drain.start()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    def ping(self) -> bool:
        resp = self._call(_SUPERVISOR, {"method": "ping"})
        return bool(resp.get("ok") and resp.get("result") == "pong")

    def register_session(self, session_id: str, token: str, rid: int) -> None:
        """Tell the gateway a session exists, and what will prove it.

        Called before the runtime can make its first call. Today the pipe's
        only writer is the supervisor, so the token proves little; the moment
        the gateway is reachable over a socket by a container, it is the whole
        of the gateway's answer to "who is asking".
        """
        resp = self._call(
            _SUPERVISOR,
            {"rid": rid, "method": "register_session", "session_id": session_id, "token": token},
        )
        self._raise_for_status(resp, "gateway refused the session registration")
        self._session_id = session_id
        self._token = token

    def end_session(self, rid: int) -> None:
        """Revoke the current session's grant.

        Cleared on this side first, so a failure to reach the gateway cannot
        leave this end still presenting a token it believes is good.
        """
        session_id, self._session_id, self._token = self._session_id, None, None
        if session_id is None:
            return
        resp = self._call(_SUPERVISOR, {"rid": rid, "method": "end_session", "session_id": session_id})
        self._raise_for_status(resp, "gateway refused to end the session")

    def close(self, rid: int) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None

        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    frame = {"rid": rid, "method": "shutdown", "src": _SUPERVISOR}
                    log_message(_SUPERVISOR, _GATEWAY, frame, "send")
                    proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
                    proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        # After the process is gone, so the entries it wrote on the way out —
        # the ones explaining why — are read rather than left in the pipe.
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()

    # -- GatewayLink: the runtime's half ----------------------------------

    def describe(self, rid: int) -> List[dict]:
        resp = self._call(_AGENT, {"rid": rid, "method": "describe"})
        self._raise_for_status(resp, "gateway describe failed")
        tools = resp.get("tools")
        if not isinstance(tools, list):
            raise GatewayClientError("gateway describe returned no tool list")
        return tools

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        resp = self._call(
            _AGENT, {"rid": rid, "method": "invoke", "tool": tool_name, "input": input_dict}
        )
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
        # GatewayClientError: the caller translates it into a ProviderError so
        # the turn fails the way any network failure does.
        try:
            resp = self._call(_AGENT, payload)
        except GatewayClientError as e:
            raise RequesterError(str(e)) from e
        if not resp.get("ok", False):
            if resp.get("fatal") is True:
                raise FatalError(str(resp.get("error", "gateway reported a fatal error")))
            raise RequesterError(str(resp.get("error", "gateway provider proxy failed")))
        return resp.get("headers", {}), resp.get("body", "")

    # -- wire -------------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: dict, default: str) -> None:
        if resp.get("ok"):
            return
        if resp.get("fatal") is True:
            raise FatalError(str(resp.get("error", "gateway reported a fatal error")))
        raise GatewayClientError(str(resp.get("error", default)))

    def _call(self, caller: str, payload: dict) -> dict:
        """Send one frame and read its reply.

        ``caller`` goes on the wire as ``src``. The supervisor's lifecycle
        traffic and the runtime's tool traffic share this pipe today and will
        not once the runtime moves into a container, so the log has to tell
        them apart — and the sender is the one end that knows without having to
        work it out. It is a label for the log and nothing else: the far end
        authorizes on the session token, never on this.

        Runtime frames carry that token. Lifecycle frames do not — they are the
        supervisor's, and the supervisor issues tokens rather than presenting
        them.
        """
        if not self.is_running():
            raise GatewayClientError("the tool gateway is not running")
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        frame = {**payload, "src": caller}
        if caller == _AGENT:
            frame["session_id"] = self._session_id
            frame["token"] = self._token

        try:
            log_message(caller, _GATEWAY, frame, "send")
            self._proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()
        except OSError as e:
            raise GatewayClientError(f"failed to write gateway request: {e}")

        line = self._proc.stdout.readline()
        if not line:
            code = self._proc.poll()
            raise GatewayClientError(f"gateway worker stopped unexpectedly (exit={code})")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            raise GatewayClientError("gateway worker returned invalid JSON")

        log_message(_GATEWAY, caller, resp, "receive")

        if resp.get("rid") != frame.get("rid"):
            raise GatewayClientError("gateway response id mismatch")
        return resp
