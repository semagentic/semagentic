"""Which keychain store a gateway or relay process opens.

Each project has a store of its own, named by its instance id
(:func:`semagentic.home.instance_id`). Root knows the id; the gateway and the
relay are the processes that open the store. Root passes the id on their
command line rather than in the environment, so nothing outside this project
can choose which store its keys are read from.

This is a separate module so root and the two workers can agree on the flag
without root importing :mod:`semagentic.secrets`, which only the processes that
read secrets may import.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

KEYCHAIN_FLAG = "--keychain"


def keychain_argv(instance: Optional[str]) -> List[str]:
    """The arguments that tell a worker which project's store to open."""
    value = (instance or "").strip()
    return [KEYCHAIN_FLAG, value] if value else []


def keychain_from_argv(argv: Optional[Sequence[str]] = None) -> Optional[str]:
    """The instance named on the command line, or ``None`` when there is none."""
    if argv is None:
        import sys

        argv = sys.argv[1:]
    for index, arg in enumerate(argv):
        if arg == KEYCHAIN_FLAG and index + 1 < len(argv):
            return argv[index + 1].strip() or None
        if arg.startswith(KEYCHAIN_FLAG + "="):
            return arg.split("=", 1)[1].strip() or None
    return None
