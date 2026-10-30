"""Provider-side HTTP, shaped for the gateway's egress path.

Providers do not open sockets. Every outbound call is handed to the tool
gateway, which injects the provider API key and sends the request through the
configured egress proxy (architecture §1.3, §4.4) — which is how this process
streams tokens from a model without ever holding the key that pays for them.

Two shapes, because a turn and a document are not read the same way.
:meth:`HttpRequester.post_json` wants the whole answer and waits for it.
:meth:`HttpRequester.post_stream` wants each line as it lands, and is a
generator over frames the gateway writes as it reads them — so what reaches the
agent loop arrives while the model is still producing the rest.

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
from ..errors import ProviderError, RequesterError, error_code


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

    def post_stream(
        self,
        url: str,
        headers: dict,
        body: dict,
        *,
        timeout: float = 600.0,
        chunk_timeout: float | None = None,
        rid: int,
    ) -> Iterator[str]:
        """The provider's stream, yielded as the gateway reads it.

        Blank lines are dropped here rather than on the far side: they are the
        record separators of server-sent events, and a provider parsing this
        wants the data lines. Which is also why this is a generator all the way
        down — a token yielded now is a token the page can draw now.
        """
        try:
            for chunk in gateway_link.current().http_stream(
                method="POST",
                url=url,
                headers=headers,
                body=body,
                timeout=timeout,
                chunk_timeout=chunk_timeout,
                rid=rid,
            ):
                line = chunk.rstrip("\r\n")
                if line:
                    yield line
        except RequesterError as e:
            raise ProviderError(str(e), code=error_code(e)) from e

    def post_json(self, url: str, headers: dict, body: dict | None = None, *, method: str = "POST", timeout: float = 60.0, rid: int) -> dict:
        try:
            _, body_text = self.request(method=method, url=url, headers=headers, body=body, timeout=timeout, rid=rid)
        except RequesterError as e:
            raise ProviderError(str(e), code=error_code(e)) from e
        return json.loads(body_text)
