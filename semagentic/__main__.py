"""Entrypoint so ``python -m semagentic`` starts the supervisor.

The supervisor is what a user runs: it serves the browser dashboard on its
client port, and every session and graph run happens behind it. There is no
terminal client to launch instead.
"""

from .supervisor.server import main

if __name__ == "__main__":
    # The status is the process's answer, and something reads it: a service
    # manager running one with ``--listen`` decides on it whether to restart.
    raise SystemExit(main())
