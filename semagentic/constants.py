"""The values this build is fixed at.

There are two kinds of value in this system and no third. What a user
configures lives in :mod:`semagentic.system_settings`, which is a file they can
edit. What a user does not configure is here, the same for every run of this
version. Neither is read from the environment, so no value in this system can
arrive from a shell.

Nothing here is imported from elsewhere in the package. The logger and the
sandboxed runtime both read these, and an import reaching into the supervisor
would pull the supervisor into the sandbox image behind it.
"""

from __future__ import annotations

# -- where the install lives -------------------------------------------------

# The folder under the user's home that holds everything this install keeps:
# the workflow document, each node's workspace, the log, the settings file.
# :func:`semagentic.home.set_home` is the only way to point a process elsewhere,
# and the supervisor's ``--home`` flag is the only thing that calls it.
HOME_DIR_NAME = ".semagentic"

# The subfolder of the install that per-node mount points are created under. Each
# node gets ``<root>/<name>``, which the container backend mounts at
# ``/workspace``.
WORKSPACE_DIR = "mount"

# Where the supervisor parks messages that have been produced but not yet
# picked up. Outside every mount point on purpose: a node fires more than once
# in a pass, and preparing it for its next firing empties its mailboxes, so a
# queue kept inside one would be erased by the node it is waiting for.
QUEUE_DIR = "queue"

# -- containers --------------------------------------------------------------

# The image the container backend runs. It must already exist locally: the
# supervisor inspects it first and reports the ``build`` command, rather than
# letting ``docker`` write pull progress into the stream the runtime protocol
# uses.
AGENT_RUNTIME_IMAGE = "semagentic/runtime:dev"

# The image the managed egress proxy runs, under the same rule.
EGRESS_PROXY_IMAGE = "semagentic/proxy:dev"

# The command used for ``run``, ``stop``, ``image inspect`` and
# ``network inspect``. Any Docker-compatible CLI works in its place.
CONTAINER_CLI = "docker"

# -- the tool gateway --------------------------------------------------------

# Only processes on this machine can connect to a socket bound here, which is
# what the local and subprocess backends need. The container backend passes a
# different address on the gateway's command line, because a container's own
# ``127.0.0.1`` is the container rather than this host.
DEFAULT_GATEWAY_BIND_HOST = "127.0.0.1"

# -- providers ---------------------------------------------------------------

# Where each provider's requests go for a node that names no ``base_url`` of its
# own. A node needing another address carries it in its own config, because that
# is the level that can differ: one graph may hold two nodes on two engines on
# two ports, and a single install-wide value cannot be both.
OPENAI_BASE_URL = "https://api.openai.com/v1"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
OLLAMA_BASE_URL = "http://localhost:11434"

# -- logging -----------------------------------------------------------------

# Whether the supervisor writes the log file at all. ``none`` does not stop
# entries being made or carried; children still stream theirs to the supervisor.
# It only stops anything being written down.
# :func:`semagentic.logger.set_output_type` changes it for one process.
LOG_OUTPUT_FILE = "file"
LOG_OUTPUT_NONE = "none"
DEFAULT_LOG_OUTPUT_TYPE = LOG_OUTPUT_FILE
