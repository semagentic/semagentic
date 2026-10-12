"""HTTP calls made by channel plugins through their scoped proxy identity."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Mapping, Optional

from ..runtime.errors import ProviderError, ProviderStatusError


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: str


class ChannelHttp:
    """Small provider HTTP client for one channel."""

    def __init__(self, proxy_url: str = ""):
        self.proxy_url = proxy_url

    def request(
        self,
        *,
        method: str,
        url: str,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[dict] = None,
        timeout: float = 60.0,
    ) -> HttpResponse:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        opener = self._opener()
        try:
            with opener.open(request, timeout=timeout) as response:
                raw = response.read()
                return HttpResponse(
                    status=int(response.status),
                    headers=dict(response.headers.items()),
                    body=raw.decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise ProviderStatusError(
                f"HTTP {e.code} from channel provider: {detail[:2000]}",
                status=int(e.code),
                retry_after=_retry_after(e.headers.get("Retry-After") if e.headers else None),
            ) from e
        except urllib.error.URLError as e:
            raise ProviderError(f"cannot reach channel provider: {e.reason}") from e
        except (OSError, http.client.HTTPException) as e:
            # ``urllib`` wraps a failure to send the request in ``URLError``,
            # but not one that happens while waiting for or reading the reply:
            # a connection the proxy or the provider closed, a timeout, a body
            # cut short. A plugin's poll loop retries on ``ProviderError`` and
            # nothing else, so one of these left as it is ends the loop's thread.
            raise ProviderError(f"connection to the channel provider failed: {e}") from e

    def _opener(self):
        if not self.proxy_url:
            return urllib.request.build_opener()
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
        )


def _retry_after(value: Optional[str]) -> Optional[float]:
    """A ``Retry-After`` header as seconds. ``None`` for no header, or for the date form."""
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and seconds >= 0 else None
