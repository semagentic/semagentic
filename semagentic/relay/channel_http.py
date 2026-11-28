"""HTTP calls made by channel plugins through their scoped proxy identity."""

from __future__ import annotations

import http.client
import json
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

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
        files: Optional[List[Tuple[str, str, str, bytes]]] = None,
        fields: Optional[Mapping[str, str]] = None,
        max_bytes: Optional[int] = None,
    ) -> HttpResponse:
        """Send one request: ``body`` as JSON, or ``fields`` and ``files`` as a form upload.

        Each file is ``(field, filename, content_type, bytes)``. ``max_bytes``,
        when given, is the most a response body may be: a longer one is read no
        further and refused. A plugin whose far end is code nobody has reviewed
        passes it.
        """
        if files is not None:
            data, content_type = _multipart(fields or {}, files)
        else:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            content_type = "application/json"
        request = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        opener = self._opener()
        try:
            with opener.open(request, timeout=timeout) as response:
                raw = response.read() if max_bytes is None else response.read(max_bytes + 1)
                if max_bytes is not None and len(raw) > max_bytes:
                    raise ProviderError(f"the channel provider's answer is over {max_bytes} bytes",
                                        code="relay.channel_http.answer_too_large")
                return HttpResponse(
                    status=int(response.status),
                    headers=dict(response.headers.items()),
                    body=raw.decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as e:
            detail = ""
            if hasattr(e, "read"):
                detail = (e.read() if max_bytes is None else e.read(max_bytes)).decode("utf-8", "replace")
            raise ProviderStatusError(
                f"HTTP {e.code} from channel provider: {detail[:2000]}",
                status=int(e.code),
                retry_after=_retry_after(e.headers.get("Retry-After") if e.headers else None), code="relay.channel_http.http_channel_provider",
            ) from e
        except urllib.error.URLError as e:
            raise ProviderError(f"cannot reach channel provider: {e.reason}", code="relay.channel_http.cannot_reach_channel_provider") from e
        except (OSError, http.client.HTTPException) as e:
            # ``urllib`` wraps a failure to send the request in ``URLError``,
            # but not one that happens while waiting for or reading the reply:
            # a connection the proxy or the provider closed, a timeout, a body
            # cut short. A plugin's poll loop retries on ``ProviderError`` and
            # nothing else, so one of these left as it is ends the loop's thread.
            raise ProviderError(f"connection to the channel provider failed: {e}", code="relay.channel_http.connection_channel_provider_failed") from e

    def _opener(self):
        if not self.proxy_url:
            return urllib.request.build_opener()
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
        )


def _multipart(fields: Mapping[str, str], files: List[Tuple[str, str, str, bytes]]) -> Tuple[bytes, str]:
    """A ``multipart/form-data`` body, and the content type that names its boundary."""
    boundary = "semagentic-" + secrets.token_hex(16)
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{_quoted(name)}"\r\n\r\n'.encode("utf-8")
            + str(value).encode("utf-8") + b"\r\n"
        )
    for name, filename, content_type, data in files:
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{_quoted(name)}"; '
                f'filename="{_quoted(filename)}"\r\nContent-Type: {content_type}\r\n\r\n'
            ).encode("utf-8")
            + data + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _quoted(value: str) -> str:
    """``value`` safe inside a quoted header parameter: no quote, backslash or line break."""
    return "".join(ch for ch in value if ch not in '"\\\r\n')


def _retry_after(value: Optional[str]) -> Optional[float]:
    """A ``Retry-After`` header as seconds. ``None`` for no header, or for the date form."""
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and seconds >= 0 else None
