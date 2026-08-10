"""How a runtime process gets started.

The backend above this decides *what* to say to a runtime; a launcher decides
*where* that runtime runs. Both forms hand back a process with stdin, stdout
and stderr, so the protocol above is identical whether the runtime is a child
python process on this machine or a container — which is the whole point of the
seam, and why containerizing is meant to be a change of launcher rather than a
change of backend.
"""

from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod
from typing import List, Optional

from ..config import AppConfig
from ..runtime.errors import EigenError
from ..runtime.socket_gateway_link import GatewayEndpoint


class SandboxLauncher(ABC):
    """Starts and stops the process a runtime runs in."""

    @abstractmethod
    def spawn(self, cfg: AppConfig, endpoint: GatewayEndpoint) -> subprocess.Popen:
        """Start a runtime and return the process serving it over stdio."""
        raise NotImplementedError

    def stop(self, proc: subprocess.Popen) -> None:
        """Stop a runtime that did not exit on its own.

        A launcher whose processes need more than a signal — a container needs
        its runtime told, not just its pipe closed — overrides this.
        """
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class LocalProcessLauncher(SandboxLauncher):
    """A runtime as a child python process on this machine.

    No isolation: the workspace is the one the user chose and the process runs
    with their privileges. What it buys is the process boundary — the runtime
    holds no secret and reaches the gateway only over a socket it must present
    a token to — and a runtime driven exactly as a containerized one will be.
    """

    def __init__(self, command: Optional[List[str]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.runtime", "--stdio"]

    def spawn(self, cfg: AppConfig, endpoint: GatewayEndpoint) -> subprocess.Popen:
        # The working directory is not this process's cwd. The runtime is told
        # its workspace in the config and roots ``WorkspacePath`` there, so cwd
        # is free to stay where the package can be imported from — which in a
        # source tree is the only place it can.
        try:
            return subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Captured, not inherited: this is the runtime's log channel,
                # and its parent is the only process that writes the log.
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as e:
            raise EigenError(f"failed to start the agent runtime: {e}")
