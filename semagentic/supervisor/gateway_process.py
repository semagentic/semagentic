"""The tool gateway as a child process of the supervisor.

This is a handle on a process, not a way to call it. It can start the gateway,
register a session with it, end that session and stop it — and it has no method
that spends a credential, because the supervisor has no business spending one.
A runtime reaches the gateway on its own connection, through
:class:`~semagentic.runtime.socket_gateway_link.SocketGatewayLink`.

The two routes are what make registration safe. This process created the pipe
below and is its only writer, so a frame arriving on it came from the
supervisor by construction. That is why the gateway will honour
``register_session`` there and nowhere else: registration is how tokens come to
exist, so anything able to ask for one could issue itself a grant.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import List, Optional, Tuple

from ..logger import log_message
from ..runtime.errors import FatalError, GatewayClientError
from .log_drain import LogDrain

# The labels ``logger`` uses for these hops, so one log reads end to end:
# cli -> super -> gate, with agent -> gate alongside on the other route.
_SUPERVISOR = "super"
_GATEWAY = "gate"


class GatewayProcess:
    """A gateway worker running as a separate OS process.

    Started once by the supervisor and shared by every session, so the keychain
    is opened once rather than per turn, and a failure to start is a startup
    failure rather than a mysterious tool error later.
    """

    def __init__(self, command: Optional[List[str]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.gateway.worker"]
        self._proc: Optional[subprocess.Popen] = None
        self._session_id: Optional[str] = None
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
        resp = self._call({"method": "ping"})
        return bool(resp.get("ok") and resp.get("result") == "pong")

    def get_endpoint(self, rid: int) -> Tuple[str, int]:
        """Where a runtime should call this gateway.

        The gateway binds port 0 and the OS chooses, so this is the only way to
        learn the address; the supervisor asks once and hands the answer to
        each sandbox it starts.
        """
        resp = self._call({"rid": rid, "method": "endpoint"})
        self._raise_for_status(resp, "gateway would not report its endpoint")
        result = resp.get("result") or {}
        host, port = result.get("host"), result.get("port")
        if not isinstance(host, str) or not isinstance(port, int):
            raise GatewayClientError("gateway reported no usable endpoint")
        return host, port

    def register_session(self, session_id: str, token: str, rid: int) -> None:
        """Tell the gateway a session exists, and what will prove it.

        Called before the runtime can make its first call. The token is the
        gateway's whole answer to "who is asking" once a sandbox is calling it
        over a socket, so this must reach the gateway first or that sandbox's
        first tool call is correctly refused.

        The token is not kept here. This end issues one and hands it to the
        runtime that will present it; holding a copy afterwards would be a
        second place to leak it from and no use to anybody.
        """
        resp = self._call(
            {"rid": rid, "method": "register_session", "session_id": session_id, "token": token},
        )
        self._raise_for_status(resp, "gateway refused the session registration")
        self._session_id = session_id

    def end_session(self, rid: int) -> None:
        """Revoke the current session's grant.

        Cleared on this side first, so a failure to reach the gateway cannot
        leave this end believing a session is still live.
        """
        session_id, self._session_id = self._session_id, None
        if session_id is None:
            return
        resp = self._call({"rid": rid, "method": "end_session", "session_id": session_id})
        self._raise_for_status(resp, "gateway refused to end the session")

    def close(self, rid: int) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None

        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    frame = {"rid": rid, "method": "shutdown"}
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

    # -- wire -------------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: dict, default: str) -> None:
        if resp.get("ok"):
            return
        if resp.get("fatal") is True:
            raise FatalError(str(resp.get("error", "gateway reported a fatal error")))
        raise GatewayClientError(str(resp.get("error", default)))

    def _call(self, payload: dict) -> dict:
        """Send one lifecycle frame and read its reply.

        No frame here names its sender or carries a token. The gateway knows
        both from the channel: this pipe has one writer, and this end issues
        tokens rather than presenting them.
        """
        if not self.is_running():
            raise GatewayClientError("the tool gateway is not running")
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        frame = dict(payload)

        try:
            log_message(_SUPERVISOR, _GATEWAY, frame, "send")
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

        log_message(_GATEWAY, _SUPERVISOR, resp, "receive")

        if resp.get("rid") != frame.get("rid"):
            raise GatewayClientError("gateway response id mismatch")
        return resp
