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

from fnmatch import fnmatch
from typing import Iterable, List

KNOWN_EGRESS_HOSTS = (
    "api.anthropic.com",
    "api.openai.com",
    "api.parallel.ai",
    "api.tavily.com",
    "api.search.brave.com",
)

# Where each voice model's API is, by the name its adapter goes by. Only a workflow
# with a task on one of that provider's models needs one, so these are not among the
# hosts above, which every install allows: the supervisor allows them for that workflow.
LIVE_HOSTS = {"gemini": "generativelanguage.googleapis.com", "openai": "api.openai.com"}


def host_matches(host: str, pattern: str) -> bool:
    """Whether one allowlist entry covers ``host``.

    A plain domain also covers its ``www.`` host: ``example.com`` covers
    ``www.example.com``, because a site is usually served from there and an
    author naming the site means both. It covers no other subdomain, and an
    entry that already starts with ``www.`` gains nothing.

    ``*.example.com`` covers ``foo.example.com`` but not bare ``example.com``,
    which is fnmatch's behaviour and worth knowing when writing an entry: a
    domain and its other subdomains are two patterns.
    """
    pattern = pattern.strip().lower()
    if not pattern:
        return False
    host = host.strip().lower()
    if host == pattern or fnmatch(host, pattern):
        return True
    plain = not any(ch in pattern for ch in "*?[") and not pattern.startswith("www.")
    return plain and host == "www." + pattern


def host_allowed(host: str, allowlist: Iterable[str] | None) -> bool:
    """Whether ``host`` is reachable under ``allowlist``.

    An empty allowlist allows everything. A workflow's policy is never empty:
    :func:`effective_allowlist` always includes semagentic's own hosts, so a
    workflow that lists nothing reaches only those. A session registered with
    an empty list of its own, such as a channel that names no hosts, may reach
    any host.
    """
    entries = [entry for entry in (allowlist or ()) if entry and entry.strip()]
    if not entries:
        return True
    return any(host_matches(host, entry) for entry in entries)


def effective_allowlist(entries: Iterable[str] | None = None) -> List[str]:
    """The managed proxy's policy: semagentic's own hosts plus ``entries``.

    Under an org proxy this is not used for enforcement. That proxy's own policy
    decides what a node may reach.
    """
    return list(dict.fromkeys([*KNOWN_EGRESS_HOSTS, *(entries or ())]))
