"""How the containerized runtime process gets started."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import replace
from typing import Iterable, List, Optional, Tuple

from ..config import AgentConfig
from ..constants import (
    AGENT_RUNTIME_IMAGE,
    CONTAINER_CLI,
    DEFAULT_GATEWAY_BIND_HOST,
    PUBLISHED_IMAGES,
)
from ..home import current_instance_id
from ..logger import NO_LOG_FLAG, discarding
from ..runtime.errors import EigenError
from ..runtime.socket_gateway_link import GatewayEndpoint

# The paths inside the container. The runtime source is copied into the image
# at _APP and run from there. The agent's own workspace folder is bind-mounted
# read-write at _WORKSPACE. A node given sources to run gets them at _SOURCE,
# read-only; a node with none has no such path at all. A node that reads
# another task's published files gets each read-only under _PUBLISHED, named
# by that task, and a node that publishes gets its own read-write at _PUBLISH.
# Those are the only host paths mounted, which is what limits how much of the
# user's disk the agent can reach (architecture §1.1).
_APP = "/app"
_WORKSPACE = "/workspace"
_SOURCE = "/src"
_PUBLISHED = "/published"
_PUBLISH = "/publish"

# The hostname a container uses to reach this machine. --add-host points it at
# the address Docker reserves for the host: the bridge address where Docker runs
# on this machine, and an address that forwards to this machine's loopback where
# Docker runs in a VM.
HOST_ALIAS = "host.docker.internal"

_DEFAULT_IMAGE = AGENT_RUNTIME_IMAGE

# What marks a container or a network as this session's, so a supervisor that
# crashed can find what it orphaned and remove it on the next start (§3.6).
# Shared with the egress proxy, which labels a session's network with it.
SESSION_LABEL = "semagentic.session"

# What marks a container or a network as this project's. Several projects can
# run on one machine, and one Docker daemon can serve several users, so cleanup
# after a crash selects on this label and never on the session label alone.
INSTANCE_LABEL = "semagentic.instance"

_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


class Launcher(ABC):
    """Starts and stops the process a runtime runs in."""

    @abstractmethod
    def spawn(
        self,
        cfg: AgentConfig,
        endpoint: GatewayEndpoint,
        network: Optional[str] = None,
    ) -> subprocess.Popen:
        """Start a runtime and return the process serving it over stdio.

        ``network`` is the session's own network when the egress proxy is one
        this install runs, and ``None`` when the install points at an org's
        proxy. It decides how the runtime reaches the gateway.
        """
        raise NotImplementedError

    def as_seen_by_runtime(
        self,
        cfg: AgentConfig,
        endpoint: GatewayEndpoint,
        network: Optional[str] = None,
    ) -> Tuple[AgentConfig, GatewayEndpoint]:
        """Adjust the workspace path and gateway address for where the runtime runs.

        The container sees a different workspace path and sometimes needs a
        different gateway address, so the container launcher overrides this.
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

    def kill(self, proc: subprocess.Popen) -> None:
        """Stop a runtime at once, giving it no time to finish what it is doing.

        For a turn that is being cancelled, whose work is thrown away.
        """
        if proc.poll() is not None:
            return
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def _container_name(session_id: str) -> str:
    """A name the launcher can later hand to ``docker stop``."""
    return "semagentic-" + (_UNSAFE_NAME.sub("-", session_id)[:48] or "session")


def container_cli() -> str:
    """The container command this install drives."""
    return CONTAINER_CLI


def no_docker(docker: str) -> EigenError:
    """The error for a machine that has no container runtime installed."""
    return EigenError(
        f"'{docker}' is not installed. Install Docker or another container runtime to run the agent."
    )


class ContainerLauncher(Launcher):
    """A runtime in its own container, the isolation the architecture targets.

    The container gets the agent's own workspace folder at ``/workspace``, and,
    when the supervisor assigned it one, its sources read-only at ``/src``. No
    other host path is reachable from inside it. No secret is passed to it
    either: the session token arrives in the ``start_session`` frame over stdin,
    so it never appears in ``docker inspect`` or in the output of ``env``.

    ``/src`` is mounted ``ro`` because one folder serves every run of the node
    and two conversations may be running it at once: writable, they would be
    writing over each other's inputs in a folder no run root cleans up. Each
    ``/published/<task>`` is ``ro`` for the same reason, and because only root
    replaces what is published.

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
        self.image = image or _DEFAULT_IMAGE
        self.docker = docker or container_cli()
        # A working tree bound over the source baked into the image, so a
        # runtime edit is testable without a rebuild. Passed by a caller doing
        # that; there is no install setting for it.
        self.source = source
        self._name: Optional[str] = None

    # -- what the runtime is told ------------------------------------------

    def as_seen_by_runtime(
        self,
        cfg: AgentConfig,
        endpoint: GatewayEndpoint,
        network: Optional[str] = None,
    ) -> Tuple[AgentConfig, GatewayEndpoint]:
        cfg = replace(
            cfg,
            working_dir=_WORKSPACE,
            source_dir=_SOURCE if cfg.source_dir else "",
            published_dirs={task: f"{_PUBLISHED}/{task}" for task in cfg.published_dirs},
            publish_dir=_PUBLISH if cfg.publish_dir else "",
        )
        if network is not None:
            # On a session network the runtime never resolves or routes to the
            # gateway: it hands this address to the proxy in a CONNECT, and the
            # proxy is what reaches it. So the address is the one the proxy can
            # use.
            return cfg, replace(endpoint, host=gateway_host_in_container(endpoint.host))
        return cfg, replace(endpoint, host=HOST_ALIAS)

    # -- lifecycle ---------------------------------------------------------

    def spawn(
        self,
        cfg: AgentConfig,
        endpoint: GatewayEndpoint,
        network: Optional[str] = None,
    ) -> subprocess.Popen:
        self._require_image()
        # stop() needs the container's name, so keep it here. _argv computes
        # the same name from the session id rather than reading this attribute,
        # which leaves it a plain function a test can call on its own.
        self._name = _container_name(endpoint.session_id)
        try:
            return subprocess.Popen(
                self._argv(cfg, endpoint, network),
                # The proxy address reaches the container through docker's own
                # environment, not through argv, so the credential in it stays
                # out of `ps` and out of `docker inspect`'s command.
                env=_with_proxy(os.environ, endpoint.proxy),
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
            raise EigenError(f"failed to start the agent runtime container: {e}", code="supervisor.launcher.failed_start_agent_runtime")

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

    def kill(self, proc: subprocess.Popen) -> None:
        """Kill the container, then close the pipe to the ``docker run`` client.

        ``docker stop`` would take five seconds here. The runtime is the
        container's first process, which ignores SIGTERM, so the stop always
        ends in the SIGKILL this sends at once.
        """
        name, self._name = self._name, None
        if name is not None:
            try:
                subprocess.run([self.docker, "kill", name], capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass  # super().stop() below still terminates the client
        super().stop(proc)

    # -- assembly ----------------------------------------------------------

    def _argv(
        self,
        cfg: AgentConfig,
        endpoint: GatewayEndpoint,
        network: Optional[str] = None,
    ) -> List[str]:
        argv = [
            self.docker, "run",
            "-i",                       # never -t: TTY framing corrupts JSONL
            "--rm",
            "--name", _container_name(endpoint.session_id),
            # The label lets a supervisor that crashed find the containers it
            # orphaned and remove them the next time it starts (§3.6).
            "--label", f"{SESSION_LABEL}={endpoint.session_id}",
            "--label", f"{INSTANCE_LABEL}={current_instance_id() or ''}",
            "--read-only",
            "--tmpfs", "/tmp",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-e", "PYTHONUNBUFFERED=1",
            "-e", "PYTHONDONTWRITEBYTECODE=1",   # the root filesystem is read-only
            "-v", f"{os.path.abspath(cfg.working_dir)}:{_WORKSPACE}",
            "-w", _APP,
        ]

        # Only when the supervisor named one. An empty source folder is not
        # assigned, so there is no mount and no ``/src`` inside: the node is
        # never shown a directory with nothing to run.
        if cfg.source_dir:
            argv += ["-v", f"{os.path.abspath(cfg.source_dir)}:{_SOURCE}:ro"]

        # Each folder named by the task that publishes it. The folder is
        # mounted rather than one version in it, so a sandbox that is already
        # running sees each new version as root publishes it.
        for task, path in sorted(cfg.published_dirs.items()):
            argv += ["-v", f"{os.path.abspath(path)}:{_PUBLISHED}/{task}:ro"]
        if cfg.publish_dir:
            argv += ["-v", f"{os.path.abspath(cfg.publish_dir)}:{_PUBLISH}"]

        if network is not None:
            # This session's own network, and nothing else on it but the proxy.
            # Internal, so there is no route off it: the sandbox reaches the
            # internet and the tool gateway alike by asking the proxy, which is
            # what puts both in one place to be allowed, refused and logged.
            argv += ["--network", network]
        else:
            # No session network, so the runtime reaches the gateway directly
            # and needs a name for this machine to reach it by.
            argv += ["--add-host", f"{HOST_ALIAS}:host-gateway"]

        # Named without values, so docker copies them from this process's own
        # environment. The credential in the proxy address is a per-run secret;
        # written as `-e NAME=value` it would sit in `ps` output and in
        # `docker inspect`'s command for as long as the node ran.
        if endpoint.proxy:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                argv += ["-e", name]

        user = _invoking_user()
        if user is not None:
            argv += ["--user", user]
        if self.source:
            argv += ["-v", f"{os.path.abspath(self.source)}:{_APP}/semagentic:ro"]

        argv.append(self.image)
        argv += ["python", "-m", "semagentic.runtime", "--stdio"]
        if discarding():
            argv.append(NO_LOG_FLAG)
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
            raise no_docker(self.docker)
        except (OSError, subprocess.SubprocessError) as e:
            raise EigenError(f"could not ask {self.docker} about the runtime image: {e}", code="supervisor.launcher.could_not_ask_about")

        if found.returncode != 0:
            if self.image in PUBLISHED_IMAGES.values():
                raise EigenError(
                    f"the agent runtime image '{self.image}' is not on this machine. "
                    "Start semagentic serve again to download it.", code="supervisor.launcher.published_image_missing"
                )
            raise EigenError(
                f"the agent runtime image '{self.image}' is not built. "
                f"Build it with: {self.docker} build -t {self.image} .", code="supervisor.launcher.agent_runtime_image_not"
            )


def _with_proxy(env, proxy: str) -> dict:
    """``env`` with the proxy variables set, or cleared when there is no proxy.

    Cleared rather than left alone: a variable still standing is one this
    process inherited from a shell, and a runtime that egressed through
    somewhere the supervisor did not choose would be outside the only record of
    what it reached.
    """
    out = dict(env)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        if proxy:
            out[name] = proxy
        else:
            out.pop(name, None)
    return out


def _invoking_user() -> Optional[str]:
    """This process's ``uid:gid``, so files the agent writes stay owned by the user."""
    if not hasattr(os, "getuid"):
        return None  # Windows has no uid; Docker Desktop maps ownership itself
    return f"{os.getuid()}:{os.getgid()}"


def pull_published_images(images: Iterable[str], docker: Optional[str] = None) -> None:
    """Download each of ``images`` that is published and not yet on this machine.

    Its progress goes to this process's stderr, where the user who started the
    server sees it. An image a source checkout builds for itself is left alone,
    so a missing one is reported with the command that builds it.
    """
    docker = docker or container_cli()
    for image in images:
        if image not in PUBLISHED_IMAGES.values():
            continue
        try:
            found = subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=30)
            if found.returncode == 0:
                continue
            print(f"downloading {image}", file=sys.stderr, flush=True)
            # No timeout: how long this takes depends on the user's connection,
            # and they can see the progress and press Ctrl-C.
            pulled = subprocess.run([docker, "pull", image], stdout=sys.stderr)
        except FileNotFoundError:
            raise no_docker(docker)
        except (OSError, subprocess.SubprocessError) as e:
            raise EigenError(f"could not ask {docker} for {image}: {e}", code="supervisor.launcher.could_not_ask_image")
        if pulled.returncode != 0:
            raise EigenError(
                f"{docker} could not download {image}. Check that Docker is running "
                "and that this machine can reach the registry, then start semagentic "
                "serve again.", code="supervisor.launcher.image_download_failed"
            )


def gateway_bind_address(address: str) -> str:
    """Where the gateway listens, given the address Docker reports for this machine.

    ``address`` where this machine holds it, which is true where Docker runs
    directly on this machine. Where Docker runs in a VM the address exists only
    inside the VM, so binding it would fail, and the gateway binds loopback
    instead: the VM forwards :data:`HOST_ALIAS` to it.

    Decided by trying the bind rather than by platform, because holding the
    address is the condition that matters.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((address, 0))
    except OSError:
        return DEFAULT_GATEWAY_BIND_HOST
    return address


def gateway_host_in_container(host: str) -> str:
    """The name a container uses for the gateway listening on ``host``.

    Loopback means something else inside a container, so it becomes
    :data:`HOST_ALIAS`. Any other address is on Docker's network and works as
    it is.
    """
    return HOST_ALIAS if host == DEFAULT_GATEWAY_BIND_HOST else host


def docker_host_address(docker: str = "docker") -> str:
    """The address of the Docker bridge network, as the daemon reports it.

    The gateway binds this address so containers can connect to it, where this
    machine holds it (:func:`gateway_bind_address`). Binding one address rather
    than 0.0.0.0 keeps the gateway off every other network interface, so nothing
    outside this machine can reach it.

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
        raise no_docker(docker)
    except (OSError, subprocess.SubprocessError) as e:
        raise EigenError(f"could not ask {docker} for the bridge network address: {e}", code="supervisor.launcher.could_not_ask_bridge")

    address = out.stdout.strip()
    if out.returncode != 0 or not address:
        raise EigenError(
            f"{docker} did not report an address for the bridge network, so the "
            "gateway has no address a container could reach. Is the daemon running? "
            "Install Docker or another container runtime to run the agent.", code="supervisor.launcher.did_not_report_address"
        )
    return address
