"""Serve one client on a socket, in a process of its own.

The logging tests that use this need a real supervisor in a real *other*
process. ``logger.set_sink`` is process-global, so a client and a supervisor
sharing one would have the client's sink collect the supervisor's own entries
and the hop under test would never cross anything.

``--stdio`` used to be how a test started one, and a server started with
``--listen`` is the wrong shape to replace it: that one outlives the client
that said goodbye, so :meth:`Supervisor.serve`'s drain of that client's last
entries — which is what one of these tests is about — never runs.

So this starts the one-client path directly, over a socket rather than pipes.
It prints the port it bound to, serves exactly one connection, and exits with
the session's code. It lives here rather than in the package because nothing a
user runs starts a supervisor this way.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.supervisor import Supervisor  # noqa: E402
from semagentic.supervisor.backends import build_backend  # noqa: E402
from semagentic.supervisor.memory import apply_settings_to_environment  # noqa: E402
from semagentic.supervisor.transport import ServerSideRemoteTransport  # noqa: E402


def main() -> int:
    # As a supervisor does before anything else, so this child composes its
    # settings from the install's files the way the real one would.
    apply_settings_to_environment()
    name = sys.argv[1] if len(sys.argv) > 1 else "subprocess"

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    # The port, for the parent waiting to connect. Before the accept below,
    # which is where this process stops until it does.
    print(listener.getsockname()[1], flush=True)
    conn, _ = listener.accept()
    listener.close()

    return Supervisor(
        build_backend(name),
        transport=ServerSideRemoteTransport(conn),
        backend_factory=lambda: build_backend(name),
    ).serve()


if __name__ == "__main__":
    raise SystemExit(main())
