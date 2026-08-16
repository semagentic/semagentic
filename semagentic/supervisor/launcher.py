"""How a runtime process gets started.

The backend above this decides *what* to say to a runtime; a launcher decides
*where* that runtime runs. Both forms hand back a process with stdin, stdout
and stderr, so the protocol above is identical whether the runtime is a child
python process on this machine or a container — which is the whole point of the
seam, and why containerizing is meant to be a change of launcher rather than a
change of backend.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import replace
from typing import List, Optional, Tuple

from ..config import AgentConfig
from ..runtime.errors import EigenError
from ..runtime.socket_gateway_link import GatewayEndpoint

# Two paths inside the container. The runtime source is copied into the image
# at _APP and run from there. The agent's own workspace folder is bind-mounted
# at _WORKSPACE, and it is the only host path mounted, which is what limits how
# much of the user's disk the agent can reach (architecture §1.1).
_APP = "/app"
_WORKSPACE = "/workspace"

# The hostname the container uses to reach this machine. The --add-host flag in
# _argv points it at the Docker bridge address, which is where the tool gateway
# is listening. §3.4 wants a Compose DNS name here once the gateway is itself a
# container; until then this is the local equivalent.
_HOST_ALIAS = "host.docker.internal"

_DEFAULT_IMAGE = "semagentic/runtime:dev"

# The dev override: bind a working tree over the source baked into the image so
# a runtime edit is testable without a rebuild. Named here so the settings
# layer can recognize it and clear it when no file asks for it.
RUNTIME_SOURCE_ENV = "DEBUG_AGENT_RUNTIME_SOURCE"
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


class Launcher(ABC):
    """Starts and stops the process a runtime runs in."""

    @abstractmethod
    def spawn(self, cfg: AgentConfig, endpoint: GatewayEndpoint) -> subprocess.Popen:
        """Start a runtime and return the process serving it over stdio."""
        raise NotImplementedError

    def as_seen_by_runtime(
        self, cfg: AgentConfig, endpoint: GatewayEndpoint
    ) -> Tuple[AgentConfig, GatewayEndpoint]:
        """Adjust the workspace path and gateway address for where the runtime runs.

        A runtime on this machine can use both as they are. One in a container
        sees a different workspace path and needs a different gateway address,
        so the container launcher overrides this.
        """
        return cfg, endpoint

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


class LocalProcessLauncher(Launcher):
    """A runtime as a child python process on this machine.

    No isolation: the process runs with the user's own privileges, held to the
    agent's workspace by the path guard inside it and nothing more. What it
    buys is the process boundary — the runtime holds no secret and reaches the
    gateway only over a socket it must present a token to — and a runtime
    driven exactly as a containerized one will be.
    """

    def __init__(self, command: Optional[List[str]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.runtime", "--stdio"]

    def spawn(self, cfg: AgentConfig, endpoint: GatewayEndpoint) -> subprocess.Popen:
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
                # setsid, so a terminal's Ctrl-C reaches the supervisor and not
                # this process. When it stops is the supervisor's to sequence.
                start_new_session=True,
            )
        except OSError as e:
            raise EigenError(f"failed to start the agent runtime: {e}")


def _container_name(session_id: str) -> str:
    """A name the launcher can later hand to ``docker stop``."""
    return "semagentic-" + (_UNSAFE_NAME.sub("-", session_id)[:48] or "session")


def _no_docker(docker: str) -> EigenError:
    """The error for a machine that has no container runtime installed.

    Names the way forward, because the architecture treats the container as an
    upgrade tier rather than a requirement (§1.4): the subprocess backend still
    gives the process boundary and needs nothing installed.
    """
    return EigenError(
        f"'{docker}' is not installed, so the container backend cannot start. "
        "Use --backend subprocess to run without one."
    )


class ContainerLauncher(Launcher):
    """A runtime in its own container, the isolation the architecture targets.

    The container gets one bind mount, the agent's own workspace folder, at
    ``/workspace``. No other host path is reachable from inside it. No secret is
    passed to it either: the session token arrives in the ``start_session``
    frame over stdin, so it never appears in ``docker inspect`` or in the
    output of ``env``.

    ``docker run -i`` gives stdin, stdout and stderr as ordinary pipes, the
    same three streams every other launcher returns, so the backend driving the
    runtime works unchanged. Do not add ``-t``: a TTY rewrites the byte stream
    and corrupts the JSONL framing.

    The container runs as the uid that invoked it, not a fixed one. The
    workspace mount is owned by the user, so a container running as any other
    uid can read it but cannot write to it. What matters is that it is not
    root; the specific number does not.
    """

    def __init__(
        self,
        image: Optional[str] = None,
        docker: Optional[str] = None,
        source: Optional[str] = None,
    ):
        self.image = image or os.environ.get("AGENT_RUNTIME_IMAGE", _DEFAULT_IMAGE)
        self.docker = docker or os.environ.get("CONTAINER_CLI", "docker")
        self.source = source if source is not None else os.environ.get(RUNTIME_SOURCE_ENV)
        self._name: Optional[str] = None

    # -- what the runtime is told ------------------------------------------

    def as_seen_by_runtime(
        self, cfg: AgentConfig, endpoint: GatewayEndpoint
    ) -> Tuple[AgentConfig, GatewayEndpoint]:
        return (
            replace(cfg, working_dir=_WORKSPACE),
            replace(endpoint, host=_HOST_ALIAS),
        )

    # -- lifecycle ---------------------------------------------------------

    def spawn(self, cfg: AgentConfig, endpoint: GatewayEndpoint) -> subprocess.Popen:
        self._require_image()
        # stop() needs the container's name, so keep it here. _argv computes
        # the same name from the session id rather than reading this attribute,
        # which leaves it a plain function a test can call on its own.
        self._name = _container_name(endpoint.session_id)
        try:
            return subprocess.Popen(
                self._argv(cfg, endpoint),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                # setsid, which here also keeps a terminal's Ctrl-C off
                # ``docker run`` — it proxies signals to the container. The
                # container is stopped by ``stop()`` below instead, so the
                # supervisor decides when it goes.
                start_new_session=True,
            )
        except OSError as e:
            raise EigenError(f"failed to start the agent runtime container: {e}")

    def stop(self, proc: subprocess.Popen) -> None:
        """Stop the container, then close the pipe to the ``docker run`` client.

        ``docker run`` is only a client process. Terminating it does not stop
        the container it started, which would go on running with nothing
        reading its output, so the container has to be stopped by name first.
        """
        name, self._name = self._name, None
        if name is not None:
            try:
                subprocess.run(
                    [self.docker, "stop", "--time", "5", name],
                    capture_output=True,
                    timeout=30,
                )
            except (OSError, subprocess.SubprocessError):
                pass  # super().stop() below still terminates the client
        super().stop(proc)

    # -- assembly ----------------------------------------------------------

    def _argv(self, cfg: AgentConfig, endpoint: GatewayEndpoint) -> List[str]:
        argv = [
            self.docker, "run",
            "-i",                       # never -t: TTY framing corrupts JSONL
            "--rm",
            "--name", _container_name(endpoint.session_id),
            # The label lets a supervisor that crashed find the containers it
            # orphaned and remove them the next time it starts (§3.6).
            "--label", f"semagentic.session={endpoint.session_id}",
            "--add-host", f"{_HOST_ALIAS}:host-gateway",
            "--read-only",
            "--tmpfs", "/tmp",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-e", "PYTHONUNBUFFERED=1",
            "-e", "PYTHONDONTWRITEBYTECODE=1",   # the root filesystem is read-only
            "-v", f"{os.path.abspath(cfg.working_dir)}:{_WORKSPACE}",
            "-w", _APP,
        ]

        user = _invoking_user()
        if user is not None:
            argv += ["--user", user]
        if self.source:
            argv += ["-v", f"{os.path.abspath(self.source)}:{_APP}/semagentic:ro"]

        argv.append(self.image)
        argv += ["python", "-m", "semagentic.runtime", "--stdio"]
        return argv

    def _require_image(self) -> None:
        """Check the image exists before ``docker run`` is started.

        If the image is missing, ``docker run`` writes pull progress or an
        error to the same stdout and stderr the runtime is about to send its
        JSONL protocol over. Checking first keeps that noise out of the
        protocol and reports the problem as a plain startup failure.
        """
        try:
            found = subprocess.run(
                [self.docker, "image", "inspect", self.image],
                capture_output=True,
                timeout=30,
            )
        except FileNotFoundError:
            raise _no_docker(self.docker)
        except (OSError, subprocess.SubprocessError) as e:
            raise EigenError(f"could not ask {self.docker} about the runtime image: {e}")

        if found.returncode != 0:
            raise EigenError(
                f"the agent runtime image '{self.image}' is not built. "
                f"Build it with: {self.docker} build -t {self.image} ."
            )


def _invoking_user() -> Optional[str]:
    """This process's ``uid:gid``, so files the agent writes stay owned by the user."""
    if not hasattr(os, "getuid"):
        return None  # Windows has no uid; Docker Desktop maps ownership itself
    return f"{os.getuid()}:{os.getgid()}"


def docker_host_address(docker: str = "docker") -> str:
    """This machine's address on the Docker bridge network.

    The gateway binds this address so containers can connect to it. Binding one
    address rather than 0.0.0.0 keeps the gateway off every other network
    interface, so nothing outside this machine can reach it.

    The daemon is asked rather than assumed. The default bridge is conventionally
    172.17.0.0/16, but a daemon configured with a different ``bip`` or address
    pool uses another range, and binding an address this machine does not have
    fails inside the gateway process with "Cannot assign requested address",
    a long way from the cause.
    """
    try:
        out = subprocess.run(
            [docker, "network", "inspect", "bridge",
             "--format", "{{range .IPAM.Config}}{{.Gateway}}{{end}}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        raise _no_docker(docker)
    except (OSError, subprocess.SubprocessError) as e:
        raise EigenError(f"could not ask {docker} for the bridge network address: {e}")

    address = out.stdout.strip()
    if out.returncode != 0 or not address:
        raise EigenError(
            f"{docker} did not report an address for the bridge network, so the "
            "gateway has no address a container could reach. Is the daemon running? "
            "Use --backend subprocess to run without one."
        )
    return address
