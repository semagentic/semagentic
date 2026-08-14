"""Which network address the tool gateway listens on.

The agent runtime connects to the gateway over a socket to call credentialed
tools, so the address the gateway binds decides who can reach it. ``127.0.0.1``
is reachable only from this machine. That is correct for a runtime running here
as a process, and wrong for one in a container, because a container's
``127.0.0.1`` is the container itself rather than this host.

The supervisor picks the address: it is the only process that knows which
backend is about to run, and it starts the gateway before any session exists.
It passes the choice in an environment variable so that a caller who supplied
its own gateway command still gets it.

This is a separate module so the supervisor and the gateway worker can agree on
the variable name without importing each other.

The variable is ``DEBUG_``-prefixed because it is not a setting. The supervisor
overwrites it on every gateway it starts, so a value put in the environment by
hand reaches only a worker started the same way — while debugging one.
"""

from __future__ import annotations

import os

GATEWAY_BIND_ENV = "DEBUG_GATEWAY_BIND_HOST"

# Only processes on this machine can connect to a socket bound to 127.0.0.1,
# which is what the local and subprocess backends need. The container backend
# overrides it, because a container's own 127.0.0.1 is the container, not this
# host.
DEFAULT_BIND_HOST = "127.0.0.1"


def resolve_bind_host() -> str:
    return os.environ.get(GATEWAY_BIND_ENV, "").strip() or DEFAULT_BIND_HOST
