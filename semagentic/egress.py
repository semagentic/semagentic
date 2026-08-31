"""Host allowlist matching for the managed egress proxy.

Squid checks the destination of every socket the sandbox opens, through the ACL
helper in ``semagentic/proxy/``. The install allowlist is written once by the
supervisor and read by that helper, so the matching rule lives here rather than
inside squid configuration.

The rule is fnmatch globbing on the hostname, case-insensitive, not squid's
``dstdomain`` leading-dot convention. Squid never does this matching itself: the
helper is handed a login and a destination and answers in Python, which is what
lets one syntax serve both sides.

This module is copied into the proxy image on its own. It imports nothing from
the package around it, so that copy is a file rather than a dependency.
"""

from __future__ import annotations

import os
from fnmatch import fnmatch
from typing import Iterable, List

KNOWN_EGRESS_HOSTS = (
    "api.anthropic.com",
    "api.openai.com",
    "api.tavily.com",
    "api.search.brave.com",
    "serpapi.com",
    "html.duckduckgo.com",
    "lite.duckduckgo.com",
)


def host_matches(host: str, pattern: str) -> bool:
    """Whether one allowlist entry covers ``host``.

    ``*.example.com`` covers ``foo.example.com`` but not bare ``example.com``,
    which is fnmatch's behaviour and worth knowing when writing an entry: a
    domain and its subdomains are two patterns.
    """
    pattern = pattern.strip().lower()
    if not pattern:
        return False
    host = host.strip().lower()
    return host == pattern or fnmatch(host, pattern)


def host_allowed(host: str, allowlist: Iterable[str] | None) -> bool:
    """Whether ``host`` is reachable under ``allowlist``.

    An empty allowlist allows everything. That is the install's default and the
    reason an install with no proxy policy is not thereby confined: an allowlist
    is how a user narrows egress, and naming nothing narrows nothing.
    """
    entries = [entry for entry in (allowlist or ()) if entry and entry.strip()]
    if not entries:
        return True
    return any(host_matches(host, entry) for entry in entries)


# The install-wide allowlist enforced by the managed egress proxy. If an org
# proxy is configured instead, its own policy is authoritative and this value is
# not installed anywhere.
ALLOWLIST_ENV = "EGRESS_PROXY_ALLOWLIST"


def install_allowlist() -> List[str]:
    """The user-configured additions to the managed proxy allowlist.

    Under an org proxy this value is not used for enforcement; the supplied
    proxy's policy owns the allowlist.
    """
    raw = os.environ.get(ALLOWLIST_ENV, "")
    return [entry.strip().lower() for entry in raw.split(",") if entry.strip()]


def effective_allowlist(entries: Iterable[str] | None = None) -> List[str]:
    """The managed proxy policy: Semagentic's hosts plus user additions."""
    return list(dict.fromkeys([*KNOWN_EGRESS_HOSTS, *(entries or ())]))
