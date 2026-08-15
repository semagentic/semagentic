"""Entrypoint so ``python -m semagentic.supervisor`` starts the server."""

from .server import main

if __name__ == "__main__":
    # The status is the process's answer, and something reads it: a client
    # reports the exit code of a supervisor it started, and a service manager
    # running one with ``--listen`` decides on it whether to restart.
    raise SystemExit(main())
