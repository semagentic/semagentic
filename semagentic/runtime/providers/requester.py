"""Provider-side HTTP, shaped for the gateway's egress path.

Providers do not open sockets. Every outbound call is handed to the tool
gateway, which enforces the egress allowlist and injects the provider API key
on the way out (architecture §1.3, §4.4) — which is how this process streams
tokens from a model without ever holding the key that pays for them.

This class is protocol shaping and nothing else: no connection, no process
handle, no subprocess. It asks
:func:`semagentic.runtime.gateway_link.current` for the link each call, so the
gateway's lifetime belongs entirely to whoever started this runtime. Providers
instantiate it at module scope, which is exactly why the link is looked up at
call time rather than captured at import time — the binding happens later, when
a session starts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterator

from .. import gateway_link
from ..errors import ProviderError, RequesterError


@dataclass
class HttpRequester:
    def request(
        self,
        *,
        method: str,
        url: str,
        headers: dict,
        body: dict | None = None,
        timeout: float = 60.0,
        rid: int,
    ) -> tuple[dict, str]:
        return gateway_link.current().http_request(
            method=method,
            url=url,
            headers=headers,
            body=body,
            timeout=timeout,
            rid=rid,
        )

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
