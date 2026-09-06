"""Which network address the tool gateway listens on.

The agent runtime connects to the gateway over a socket to call credentialed
tools, so the address the gateway binds decides who can reach it. ``127.0.0.1``
is reachable only from this machine. That is correct for a runtime running here
as a process, and wrong for one in a container, because a container's
``127.0.0.1`` is the container itself rather than this host.

The supervisor picks the address: it is the only process that knows which
backend is about to run, and it starts the gateway before any session exists.
It passes the choice on the worker's command line rather than in the
environment, so that nothing outside this install can decide who reaches the
gateway.

This is a separate module so the supervisor and the gateway worker can agree on
the flag without importing each other.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from ..constants import DEFAULT_GATEWAY_BIND_HOST

BIND_HOST_FLAG = "--bind-host"

DEFAULT_BIND_HOST = DEFAULT_GATEWAY_BIND_HOST


def bind_host_argv(bind_host: str) -> List[str]:
    """The arguments that tell a worker to bind ``bind_host``."""
    host = (bind_host or "").strip()
    return [BIND_HOST_FLAG, host] if host else []


def resolve_bind_host(argv: Optional[Sequence[str]] = None) -> str:
    """The address named on the command line, or the local-only default."""
    if argv is None:
        import sys

        argv = sys.argv[1:]
    for index, arg in enumerate(argv):
        if arg == BIND_HOST_FLAG and index + 1 < len(argv):
            return argv[index + 1].strip() or DEFAULT_BIND_HOST
        if arg.startswith(BIND_HOST_FLAG + "="):
            return arg.split("=", 1)[1].strip() or DEFAULT_BIND_HOST
    return DEFAULT_BIND_HOST
