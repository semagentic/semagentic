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

import json
from pathlib import Path

# -- where the install lives -------------------------------------------------

# The folder inside a project that holds what running it produces: each node's
# workspace, the logs, channel state, the proxy's session file and the
# project's settings. The authored ``workflow.yaml`` and ``docs/`` sit beside
# it, in the project folder itself (:mod:`semagentic.home`).
HOME_DIR_NAME = ".semagentic"

# The subfolder of the install that per-node mount points are created under. Each
# node gets ``<root>/<name>``, which the container backend mounts at
# ``/workspace``.
WORKSPACE_DIR = "mount"

# Where the supervisor parks messages that have been produced but not yet
# picked up. Outside every mount point on purpose: a node takes more than one
# turn in a pass, and preparing it for its next turn empties its mailboxes, so a
# queue kept inside one would be erased by the node it is waiting for.
QUEUE_DIR = "queue"

# -- containers --------------------------------------------------------------



def _published_images(path: Path = Path(__file__).with_name("images.json")) -> dict:
    """The images a release runs, keyed ``runtime`` and ``proxy``.

    ``sh/build/build.sh`` writes this file into the wheel. A release names each
    image by version and digest, so a wheel runs exactly the images built with
    it. A test bundle names the images it carries by their local tags. A
    source checkout has no such file. An unreadable file raises: falling back
    would run images this release did not ship.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return json.loads(text)


PUBLISHED_IMAGES = _published_images()

# The image the container backend runs. ``semagentic serve`` downloads a
# published one before it starts anything. A source checkout builds its own and
# never downloads one, so it cannot run a published image in place of its own
# code. Either way the supervisor inspects the image before ``docker run``,
# because ``docker`` would otherwise write pull progress into the stream the
# runtime protocol uses.
AGENT_RUNTIME_IMAGE = PUBLISHED_IMAGES.get("runtime", "semagentic/runtime:dev")

# The image the managed egress proxy runs, under the same rule.
EGRESS_PROXY_IMAGE = PUBLISHED_IMAGES.get("proxy", "semagentic/proxy:dev")

# The command used for ``run``, ``stop``, ``image inspect`` and
# ``network inspect``. Any Docker-compatible CLI works in its place.
CONTAINER_CLI = "docker"

# -- the tool gateway --------------------------------------------------------

# Only processes on this machine can connect to a socket bound here. A container
# cannot name it, because a container's own ``127.0.0.1`` is the container, so
# the supervisor passes the address of Docker's network on the gateway's command
# line where this machine holds it. Where Docker runs in a VM this machine does
# not hold that address, and the gateway binds here and containers reach it by
# Docker's name for this machine.
DEFAULT_GATEWAY_BIND_HOST = "127.0.0.1"

# -- providers ---------------------------------------------------------------

# Where each provider's requests go for a node that names no ``base_url`` of its
# own. A node needing another address carries it in its own config, because that
# is the level that can differ: one graph may hold two nodes on two engines on
# two ports, and a single install-wide value cannot be both.
OPENAI_BASE_URL = "https://api.openai.com/v1"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1"
FIREWORKS_BASE_URL = "https://api.fireworks.ai/inference/v1"
MISTRAL_BASE_URL = "https://api.mistral.ai/v1"
OLLAMA_BASE_URL = "http://localhost:11434"
VLLM_BASE_URL = "http://localhost:8000/v1"

# -- logging -----------------------------------------------------------------

# Whether the supervisor writes the log file at all. A process on ``none`` with
# no sink makes no entries, and tells the children it starts to make none.
# :func:`semagentic.logger.set_output_type` changes it for one process.
LOG_OUTPUT_FILE = "file"
LOG_OUTPUT_NONE = "none"
DEFAULT_LOG_OUTPUT_TYPE = LOG_OUTPUT_FILE
