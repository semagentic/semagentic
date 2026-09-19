"""Supervisor package: the client seam, session lifecycle, the gateway, transport."""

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
    "Supervisor",
    "Transport",
    "main",
    "mint_session_id",
    "mint_session_token",
    "serve_clients",
]


def __getattr__(name):
    """Load root-serving code only when a caller explicitly asks for it.

    Utility modules such as ``workspace`` are also imported by root-owned
    orchestration. Importing the server eagerly here would make that direction
    circular.
    """
    if name in {"Supervisor", "main", "serve_clients"}:
        from .server import Supervisor, main, serve_clients

        return {"Supervisor": Supervisor, "main": main, "serve_clients": serve_clients}[name]
    raise AttributeError(name)
