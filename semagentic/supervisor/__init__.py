"""Supervisor package: the client seam, session lifecycle, the gateway, transport.

What one conversation's execution needs, used by root's own served connection
and by the per-conversation child process alike. Root-owned orchestration --
``serve_clients``, channel admission, the conversation registry -- lives in
:mod:`semagentic.root`, not here.
"""

from .gateway_process import GatewayProcess
from .backends import (
    ContainerSandboxBackend,
    SandboxBackend,
    build_backend,
)
from .dispatcher import Dispatcher
from .runner import mint_session_id, mint_session_token
from .session import Session
from .transport import (
    DEFAULT_SUPERVISOR_PORT,
    ClientSideRemoteTransport,
    ServerSideRemoteTransport,
    ServerSideWebSocketTransport,
    SupervisorListener,
    Transport,
)

__all__ = [
    "DEFAULT_SUPERVISOR_PORT",
    "ClientSideRemoteTransport",
    "ContainerSandboxBackend",
    "SandboxBackend",
    "ServerSideRemoteTransport",
    "ServerSideWebSocketTransport",
    "SupervisorListener",
    "GatewayProcess",
    "Dispatcher",
    "Session",
    "Transport",
    "mint_session_id",
    "mint_session_token",
]
