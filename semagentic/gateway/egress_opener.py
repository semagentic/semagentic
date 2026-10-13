"""The opener the gateway makes its outbound requests with.

Everything this process sends on a runtime's behalf goes through the egress
proxy, and through it *as that runtime* — with the calling session's proxy
credential rather than one belonging to the gateway. That is what makes the
proxy's access log name the agent rather than naming this process for everything
(§7.6).

It is a thread-local because the caller is a property of the frame being served,
not of this module: one connection is served on one thread (``ToolChannel._serve``),
so the session that frame carries is the session for the whole of its handling.
The alternative is threading an opener through every tool's call signature, which
would put an egress concern in the shape of every tool.

With no proxy configured this hands back a plain opener, and everything behaves
as it did before there was one.
"""

from __future__ import annotations

import ipaddress
import threading
import urllib.request
from contextlib import contextmanager
from typing import Optional
from urllib.parse import urlsplit

_local = threading.local()


@contextmanager
def egress_as(proxy: str):
    """Serve this block's outbound requests as the session that owns ``proxy``."""
    previous = getattr(_local, "proxy", None)
    _local.proxy = proxy or None
    try:
        yield
    finally:
        _local.proxy = previous


def current_proxy() -> Optional[str]:
    return getattr(_local, "proxy", None)


def _is_loopback_url(url: str) -> bool:
    host = urlsplit(url).hostname
    if host is None:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Answer a redirect as the HTTP error it arrived as, instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def opener(url: str = "", follow_redirects: bool = True) -> urllib.request.OpenerDirector:
    """An opener bound to the caller this thread is serving.

    ``follow_redirects=False`` is for a request that carries a credential to a
    host the user named. urllib resends a request's headers to wherever a
    redirect points, so following one would hand that credential to a host the
    server chose.
    """
    proxy = current_proxy()
    handlers = [] if follow_redirects else [_NoRedirect()]
    if not proxy or _is_loopback_url(url):
        # Explicitly no proxy, rather than urllib's default of reading the
        # environment. A gateway that fell back to a variable in its own
        # environment would egress as itself, which is the thing this module
        # exists to stop.
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}), *handlers
    )


def urlopen(req, timeout: float = 60.0, follow_redirects: bool = True):
    """``urllib.request.urlopen``, as the caller this thread is serving."""
    return opener(req.full_url, follow_redirects).open(req, timeout=timeout)
