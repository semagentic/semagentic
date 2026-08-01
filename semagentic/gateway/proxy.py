"""Lightweight gateway-side egress proxy policy.

This module provides a simple in-process proxy policy that can be used by the
gateway process to enforce outbound destinations and inject provider auth
headers for approved hosts. It intentionally stays dependency-free so it can
run inside the gateway process without additional infrastructure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Mapping
from urllib.parse import urlparse


@dataclass(frozen=True)
class ProxyDecision:
    allowed: bool
    host: str
    reason: str
    headers: dict[str, str] = field(default_factory=dict)


class GatewayProxy:
    """Simple allowlist proxy policy for outbound HTTP(S) requests."""

    def __init__(self, *, allowlist: set[str] | None = None, provider_headers: Mapping[str, Mapping[str, str]] | None = None):
        self.allowlist = set(allowlist or set())
        self.provider_headers = {
            host: dict(headers) for host, headers in (provider_headers or {}).items()
        }

    def enforce(self, url: str, *, headers: Mapping[str, str] | None = None) -> ProxyDecision:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host:
            return ProxyDecision(False, "", "missing hostname", {})

        if not self._host_allowed(host):
            return ProxyDecision(False, host, f"host {host} is not allowlisted", {})

        out_headers = dict(headers or {})
        for injected_host, injected_headers in self.provider_headers.items():
            if self._host_matches(host, injected_host):
                out_headers.update(injected_headers)

        return ProxyDecision(True, host, "allowed", out_headers)

    def _host_allowed(self, host: str) -> bool:
        if not self.allowlist:
            return True
        return any(self._host_matches(host, entry) for entry in self.allowlist)

    @staticmethod
    def _host_matches(host: str, pattern: str) -> bool:
        pattern = pattern.strip().lower()
        if not pattern:
            return False
        return host == pattern or fnmatch(host, pattern)
