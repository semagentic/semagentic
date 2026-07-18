"""Tiny dependency-free HTTP helpers for streaming provider responses.

Uses only the standard library (``urllib``) so the port runs with a bare
Python install — no ``requests``/``httpx`` needed. Provides line-oriented
streaming suitable for both SSE (``data: {json}``) and NDJSON (one JSON
object per line, as Ollama's ``/api/chat`` emits).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Iterator

from ..errors import ProviderError


def post_stream(url: str, headers: dict, body: dict, *, timeout: float = 600.0) -> Iterator[str]:
    """POST ``body`` as JSON and yield decoded response lines as they arrive."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise ProviderError(f"HTTP {e.code} from {url}: {detail[:2000]}") from e
    except urllib.error.URLError as e:
        raise ProviderError(f"cannot reach {url}: {e.reason}") from e

    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\n").rstrip("\r")
            if line:
                yield line


def post_json(url: str, headers: dict, body: dict | None = None, *, method: str = "POST", timeout: float = 60.0) -> dict:
    """POST/GET and parse a single JSON response."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise ProviderError(f"HTTP {e.code} from {url}: {detail[:2000]}") from e
    except urllib.error.URLError as e:
        raise ProviderError(f"cannot reach {url}: {e.reason}") from e
