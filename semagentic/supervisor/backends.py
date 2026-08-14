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

# The variable both ends read when no flag was given, named here for the same
# reason the names above are: two processes refer to it.
#
# ``DEBUG_`` marks it as outside the configuration surface. Where the runtime
# runs is not a preference — ``container`` is the isolation the design is for,
# and the other two exist to be debugged against, so a variable that moves a
# session off the container tier should read as one.
BACKEND_ENV = "DEBUG_AGENT_RUNTIME_BACKEND"
