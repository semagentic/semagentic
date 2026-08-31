"""Gateway-side request shaping: which provider key goes with a request.

Destination policy belongs to the configured egress proxy. When Semagentic runs
its bundled squid proxy, that proxy enforces the install allowlist. When an org
proxy is supplied, its policy is external to Semagentic. The gateway only injects
credentials into requests it owns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlparse

from ..egress import host_matches


@dataclass(frozen=True)
class PreparedRequest:
    valid: bool
    host: str
    reason: str
    headers: dict[str, str] = field(default_factory=dict)


class GatewayRequest:
    """Provider header injection for outbound HTTP(S) requests."""

    def __init__(self, *, provider_headers: Mapping[str, Mapping[str, str]] | None = None):
        self.provider_headers = {
            host: dict(headers) for host, headers in (provider_headers or {}).items()
        }

    def prepare(self, url: str, *, headers: Mapping[str, str] | None = None) -> PreparedRequest:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host:
            return PreparedRequest(False, "", "missing hostname", {})

        out_headers = dict(headers or {})
        for injected_host, injected_headers in self.provider_headers.items():
            if host_matches(host, injected_host):
                out_headers.update(injected_headers)

        return PreparedRequest(True, host, "prepared", out_headers)