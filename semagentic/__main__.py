"""Entrypoint so ``python -m semagentic`` is the ``semagentic`` command.

``semagentic init`` makes a project folder; ``semagentic serve`` starts root on
it. Root is what a user runs: it serves the browser dashboard on its client port,
and every session, channel and workflow job happens behind it. There is no
terminal client to launch instead.
"""

from .root.server import main

if __name__ == "__main__":
    # The status is the process's answer, and something reads it: a service
    # manager running ``semagentic serve`` decides on it whether to restart.
    raise SystemExit(main())
