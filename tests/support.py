"""Shared test scaffolding."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.socket_gateway_link import SocketGatewayLink  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402
from semagentic.supervisor.memory import config_path  # noqa: E402

def declare_settings(**values) -> None:
    """Put install settings where a process this suite starts will read them.

    Setting the variable is not enough for those: a supervisor composes its
    settings from the files and clears every recognized variable the files do
    not declare, which is the behaviour under test everywhere else. The
    ``SEMAGENTIC_HOME`` fixture points this at a temporary file.
    """
    import json

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.update(values)
    path.write_text(json.dumps(data), encoding="utf-8")


SESSION_ID = "session-under-test"
TOKEN = "token-under-test"


class RunningGateway:
    """A gateway process and a runtime's connection to it.

    Both halves, because they are two different objects reaching the same
    process by two different routes — the supervisor's pipe for lifecycle, the
    runtime's socket for anything that spends a credential. A test that wants
    to call a tool needs ``link``; one that wants to register or stop needs
    ``process``. Nothing offers both, which is the property under test.
    """

    def __init__(
        self,
        session_id: str = SESSION_ID,
        token: str = TOKEN,
        *,
        register: bool = True,
        bind_host: str = "127.0.0.1",
    ):
        self.session_id = session_id
        self.token = token
        self.process = GatewayProcess()
        # Loopback suits a test whose runtime is on this machine. One in a
        # container needs an address it can reach, which only its backend knows.
        self.process.start(bind_host=bind_host)
        if register:
            self.process.register_session(session_id, token, rid=1)
        host, port = self.process.get_endpoint(rid=1)
        self.link = SocketGatewayLink(host, port, session_id, token)

    def link_with(self, session_id: str, token: str) -> SocketGatewayLink:
        """A second link presenting different credentials."""
        return SocketGatewayLink(self.link.host, self.link.port, session_id, token)

    def close(self, rid: int) -> None:
        self.link.close()
        self.process.close(rid)
