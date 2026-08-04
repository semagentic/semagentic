"""Provider-side HTTP requester that forwards outbound calls to the gateway worker."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Iterator, Optional

from ..errors import ProviderError
from ...gateway import shared
from ...logger import log_message


class RequesterError(Exception):
    pass


@dataclass
class HttpRequester:
    command: Optional[list[str]] = None
    _proc: Optional[subprocess.Popen] = field(default=None, init=False, repr=False)

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if shared.GATEWAY_WORKER_PROC is not None and shared.GATEWAY_WORKER_PROC.poll() is None:
            self._proc = shared.GATEWAY_WORKER_PROC
            return

        cmd = self.command or [sys.executable, "-m", "semagentic.gateway.worker"]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            bufsize=1,
            env={**os.environ, "SEMAGENTIC_PROVIDER_PROXY": "1"},
        )
        shared.GATEWAY_WORKER_PROC = self._proc

    def request(self, *, method: str, url: str, headers: dict, body: dict | None = None, timeout: float = 60.0, rid: int) -> tuple[dict, str]:
        self._ensure_started()
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        payload = {
            "rid": rid,
            "method": "proxy_http",
            "payload": {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body,
                "timeout": timeout,
            }
        }
        log_message("agent", "gate", payload, "send")
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
        self._proc.stdin.flush()

        line = self._proc.stdout.readline()
        if not line:
            raise RequesterError("gateway provider proxy exited unexpectedly")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RequesterError("invalid gateway provider proxy response") from exc
        log_message("gate", "agent", resp, "receive")
        if not resp.get("ok", False):
            raise RequesterError(str(resp.get("error", "gateway provider proxy failed")))
        return resp.get("headers", {}), resp.get("body", "")

    def post_stream(self, url: str, headers: dict, body: dict, *, timeout: float = 600.0, rid: int) -> Iterator[str]:
        try:
            _, body_text = self.request(method="POST", url=url, headers=headers, body=body, timeout=timeout, rid=rid)
        except RequesterError as e:
            raise ProviderError(str(e)) from e

        for line in body_text.splitlines():
            if line:
                yield line

    def post_json(self, url: str, headers: dict, body: dict | None = None, *, method: str = "POST", timeout: float = 60.0, rid: int) -> dict:
        try:
            _, body_text = self.request(method=method, url=url, headers=headers, body=body, timeout=timeout, rid=rid)
        except RequesterError as e:
            raise ProviderError(str(e)) from e
        return json.loads(body_text)

    def close(self) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
