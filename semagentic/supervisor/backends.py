"""The names for where an agent runtime runs.

Kept in one place because two ends read them. The client accepts a name on its
command line and passes it through; the supervisor builds a backend from it. A
name one end knows and the other does not becomes a startup failure the user
reads as a typo they did not make.

* ``container`` — its own container, the isolation the architecture targets.
* ``subprocess`` — its own process on this machine. No isolation; what it buys
  is the boundary being real and a runtime driven exactly as a container's is.
* ``local`` — in the supervisor's own process. Debugging and parity tests.
"""

from __future__ import annotations

CONTAINER = "container"
SUBPROCESS = "subprocess"
LOCAL = "local"

# Ordered as they are reached for: the one the design targets first.
BACKEND_NAMES = (CONTAINER, SUBPROCESS, LOCAL)

DEFAULT_BACKEND = CONTAINER
