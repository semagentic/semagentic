"""Client for the out-of-process tool gateway worker."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Optional

from ..logger import log_message
from ..runtime.errors import SecretStoreError
from ..runtime.types import ToolResultContent

from . import shared


class GatewayClientError(Exception):
    pass


@dataclass
class GatewayClient:
    command: Optional[list[str]] = None
    _proc: Optional[subprocess.Popen] = field(default=None, init=False, repr=False)

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if shared.GATEWAY_WORKER_PROC is not None and shared.GATEWAY_WORKER_PROC.poll() is None:
            self._proc = shared.GATEWAY_WORKER_PROC
            return

        cmd = self.command or [sys.executable, "-m", "semagentic.gateway.worker"]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                bufsize=1,
            )
            shared.GATEWAY_WORKER_PROC = self._proc
        except OSError as e:
            raise GatewayClientError(f"failed to start gateway worker: {e}")

    def _request(self, payload: dict) -> dict:
        self._ensure_started()
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        payload = dict(payload)

        try:
            log_message("agent", "gate", payload, "send")
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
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

        log_message("gate", "agent", resp, "receive")

        if resp.get("rid") != payload.get("rid"):
            raise GatewayClientError("gateway response id mismatch")
        return resp

    def ping(self) -> bool:
        resp = self._request({"method": "ping"})
        return bool(resp.get("ok") and resp.get("result") == "pong")

    def describe(self, rid: int = 0) -> list[dict]:
        """Fetch the gateway's credentialed-tool catalog as wire rows.

        The caller turns these into descriptors; see
        :meth:`semagentic.runtime.gateway_catalog.GatewayToolCatalog.fetch`.
        """
        resp = self._request({"rid": rid, "method": "describe"})
        if not resp.get("ok"):
            if resp.get("fatal") == "secret_store":
                raise SecretStoreError(str(resp.get("error", "secret store failure")))
            raise GatewayClientError(str(resp.get("error", "gateway describe failed")))
        tools = resp.get("tools")
        if not isinstance(tools, list):
            raise GatewayClientError("gateway describe returned no tool list")
        return tools

    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        resp = self._request({"rid": rid, "method": "invoke", "tool": tool_name, "input": input_dict})
        if not resp.get("ok"):
            if resp.get("fatal") == "secret_store":
                raise SecretStoreError(str(resp.get("error", "secret store failure")))
            raise GatewayClientError(str(resp.get("error", "gateway invocation failed")))
        return ToolResultContent.from_wire(resp.get("content", ""))

    def close(self) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None

        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(json.dumps({"id": 0, "method": "shutdown"}) + "\n")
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