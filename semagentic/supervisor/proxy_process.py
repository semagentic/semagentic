"""The egress proxy as a container the supervisor manages.

A handle on squid, mirroring :class:`~semagentic.supervisor.gateway_process.GatewayProcess`
in shape and lifetime: started once per install, shared by every session,
granting and revoking one session at a time. The two are the pair the
architecture calls for (§1.3) — the gateway decides *may I use this capability?*
and this decides *may this leave?* — and neither can answer the other's
question.

**Why a container and not a Compose project.** The install-lifetime group is
started imperatively (§3.4), because bringing the gateway into a manifest
would take the OS keychain away from the
one process that is supposed to read it, and a manifest holding only the proxy
would be a second thing to install for no boundary it does not already hold.

**Why the sandbox has no other route.** The runtime's network is ``--internal``
and squid is the one address on it, so this process is not merely on the path to
the internet — it is on the path to the tool gateway as well, reached by
``CONNECT`` through the same ACL. That is what makes the access log a complete
record of what a sandbox did rather than a record of what it did over HTTP.

**When the install points at an org proxy.** ``EGRESS_PROXY_URL`` names a proxy
this install did not start and cannot configure. Nothing here runs in that case:
no proxy container, no session networks, no install allowlist, because the ACLs
belong to somebody else.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, urlsplit

from ..constants import EGRESS_PROXY_IMAGE, PUBLISHED_IMAGES
from ..egress import effective_allowlist
from ..home import instance_id, semagentic_home
from ..runtime.errors import EigenError
from ..system_settings import system_settings
from .launcher import (
    HOST_ALIAS,
    INSTANCE_LABEL,
    SESSION_LABEL,
    container_cli,
    gateway_bind_address,
    gateway_host_in_container,
    no_docker,
)

DEFAULT_IMAGE = EGRESS_PROXY_IMAGE

# The alias a sandbox reaches it by. The same on every session network, so the
# address in HTTPS_PROXY does not change from one node to the next. Each session
# network is the sandbox's own, so the alias never names another project's proxy.
PROXY_ALIAS = "semagentic-proxy"

# The port squid listens on inside its container. The host side of it is chosen
# per project (:attr:`EgressProxy.host_port`), because several projects on one
# machine each run a proxy of their own.
PROXY_PORT = 3128

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def proxy_dir() -> Path:
    """Where the rendered config and the session file live."""
    return semagentic_home() / "proxy"


def state_dir() -> Path:
    """The directory holding ``sessions.json``.

    Mounted into the container as a directory, never as a file. The supervisor
    replaces the session file atomically, which swaps the inode, and a bind
    mount of a single file follows the inode it was made with — so a file mount
    would leave squid reading the copy that existed when it started and
    revocation would silently not happen.
    """
    return proxy_dir() / "state"


def sessions_path() -> Path:
    return state_dir() / "sessions.json"


def config_path() -> Path:
    return proxy_dir() / "squid.conf"


def log_dir() -> Path:
    """The access log's home, outside the container so it outlives it (§7.6)."""
    return semagentic_home() / "logs" / "proxy"


def apply_workflow_allowlist(proxy: Optional["EgressProxy"], settings) -> None:
    """Set the managed proxy's policy to what the workflow about to run declares.

    One proxy serves the whole install, so this is install-wide policy set per
    run. Two workflows running at once leave the later one's allowlist standing
    for both.

    Under an org proxy this does nothing: that proxy decides what a node may
    reach, and a workflow's list is not enforced anywhere.
    """
    if proxy is None or not proxy.managed:
        return
    proxy.set_allowlist(effective_allowlist(settings.egress_allowlist if settings else ()))


def provider_host(url: str) -> str:
    """The host a configured model endpoint needs through the proxy."""
    host = (urlsplit(url).hostname or "").lower()
    if not host or host == "localhost":
        return ""
    try:
        if ipaddress.ip_address(host).is_loopback:
            return ""
    except ValueError:
        pass
    return host


def session_network(session_id: str) -> str:
    return "semagentic-s-" + (_UNSAFE.sub("-", session_id)[:48] or "session")


class EgressProxy:
    """Squid, running for as long as this install is up."""

    def __init__(
        self,
        docker: Optional[str] = None,
        image: Optional[str] = None,
        url: Optional[str] = None,
    ):
        self.docker = docker or container_cli()
        self.image = image or DEFAULT_IMAGE
        # An address this install did not start. Its presence is the whole of
        # the decision: everything below is skipped.
        self.url = (
            url if url is not None else system_settings().resolved_egress_proxy_url()
        ).strip()
        # The proxy's own names, scoped by the project's instance id. One proxy
        # serves every session of a project, and a name the next server for
        # the same project can find is what lets it replace the one a crash
        # left behind — while another project's proxy, with another id, is
        # never touched.
        self.instance = instance_id() if self.managed else ""
        self.container_name = f"semagentic-proxy-{self.instance}"
        self.uplink_network = f"semagentic-uplink-{self.instance}"
        self._host_port: Optional[int] = None
        # What the running squid was configured against. A gateway that has
        # restarted is listening on another port, and a proxy still holding an
        # ACL for the old one refuses every tunnel — which presents as every
        # tool call failing at once, with nothing about a port in the message.
        self._endpoint: Optional[tuple] = None
        self._networks: Dict[str, str] = {}
        # Held across each read and rewrite of the state file. Sessions are
        # registered and ended from several threads, and two rewrites
        # interleaved would drop one of their changes.
        self._state_lock = threading.Lock()

    @property
    def managed(self) -> bool:
        """Whether this install runs the proxy it points sandboxes at."""
        return not self.url

    @property
    def host_port(self) -> int:
        """The loopback port this project's proxy is published on, for host processes.

        Chosen free the first time it is needed and kept for the life of this
        object, so a proxy restarted mid-run comes back where the sessions
        already registered at the gateway expect it.
        """
        if self._host_port is None:
            with socket.create_server(("127.0.0.1", 0)) as probe:
                self._host_port = probe.getsockname()[1]
        return self._host_port

    # -- lifecycle ---------------------------------------------------------

    def start(self, gateway_host: str, gateway_port: int, allowlist=None) -> None:
        """Bring the proxy up. Idempotent.

        Takes the gateway's address because the ACL that lets a sandbox reach it
        names that address and port, and the port is chosen by the OS when the
        gateway binds. So the order is fixed: the gateway starts, then this is
        rendered against it, then squid starts. A proxy configured against a
        gateway that has since been restarted on another port would refuse the
        tunnel, which presents as every tool call failing at once.
        """
        if not self.managed:
            return
        gateway_host = gateway_host_in_container(gateway_host)
        self.set_allowlist(allowlist)
        if (
            self._endpoint == (gateway_host, gateway_port)
            and self._alive()
            and self._state_file_visible()
        ):
            return
        if self._endpoint is None:
            # Only on the first start: a reconcile mid-run would remove the
            # networks the sandboxes running right now are sitting on.
            self.reconcile()
        self._network(self.uplink_network, internal=False)
        self._render(gateway_host, gateway_port)
        self._run_container()
        self._await_ready()
        self._endpoint = (gateway_host, gateway_port)

    def close(self) -> None:
        """Stop the proxy and drop every network it was left holding.

        The uplink network goes too. It is this project's own, and Docker gives
        each network a subnet from a finite pool, so one left behind by every
        project ever served would eventually leave no subnet for the next.
        """
        if not self.managed:
            return
        for session_id in list(self._networks):
            self.release_network(session_id)
        self._docker(["rm", "-f", self.container_name], check=False)
        self._docker(["network", "rm", self.uplink_network], check=False)
        self._endpoint = None

    def _alive(self) -> bool:
        found = self._docker(
            ["ps", "--filter", f"name=^{self.container_name}$", "--format", "{{.Names}}"],
            check=False,
        )
        return self.container_name in (found.stdout or "").split()

    def _state_file_visible(self) -> bool:
        """Whether the live proxy can see the session file it authenticates."""
        probe = self._docker(
            ["exec", self.container_name, "test", "-r", "/etc/squid/state/sessions.json"],
            check=False,
        )
        return probe.returncode == 0

    # -- policy and one session's grant -----------------------------------

    def set_allowlist(self, allowlist) -> None:
        """Install the managed proxy's destination policy."""
        if not self.managed:
            return
        entries = [str(a) for a in (allowlist or [])]
        self._rewrite(lambda state: state.__setitem__("allow", entries))

    def allow_provider_url(self, url: str) -> None:
        """Allow one configured non-loopback model endpoint for this install."""
        if not self.managed:
            return
        host = provider_host(url)
        if not host:
            return

        def add(state):
            if host not in state["allow"]:
                state["allow"].append(host)

        self._rewrite(add)

    def register_session(
        self,
        session_id: str,
        token: str,
        node: str = "",
        channel: str = "",
        allowlist=None,
    ) -> None:
        """Let one session use the managed proxy under its policy.

        Written before the sandbox starts, for the same reason the gateway's
        grant is: a runtime whose first request reaches a proxy that has never
        heard of it gets a refusal that reads like a network fault.
        """
        if not self.managed:
            return
        entry = {"token": token}
        if node:
            entry["node"] = node
        if channel:
            entry["channel"] = channel
        if allowlist is not None:
            entry["allow"] = [str(a) for a in allowlist]
        self._rewrite(lambda state: state["sessions"].__setitem__(session_id, entry))

    def end_session(self, session_id: str) -> None:
        """Revoke it. The next request on that credential is refused."""
        if not self.managed:
            return
        self._rewrite(lambda state: state["sessions"].pop(session_id, None))

    def proxy_url(self, session_id: str, token: str) -> str:
        """What the sandbox puts in ``HTTPS_PROXY``.

        The runtime reaches the proxy by a DNS name on the session network.

        The org-proxy form carries no credential: that proxy has never heard of
        this session, and anything it wants would have been configured by
        whoever runs it.
        """
        if not self.managed:
            return self.url
        host = f"{PROXY_ALIAS}:{PROXY_PORT}"
        return f"http://{quote(session_id, safe='')}:{quote(token, safe='')}@{host}"

    def gateway_proxy_url(self, session_id: str, token: str) -> str:
        """What the host-side gateway uses for this session's egress."""
        if not self.managed:
            return self.url
        return f"http://{quote(session_id, safe='')}:{quote(token, safe='')}@127.0.0.1:{self.host_port}"

    # -- one session's network --------------------------------------------

    def network_for(self, session_id: str) -> Optional[str]:
        """This session's own network, with the proxy joined to it.

        Its own, because two sandboxes on one network can reach each other and
        the grant boundary is the agent (§1.5). Internal, because a sandbox with
        a route to the internet has no reason to use the proxy at all.
        """
        if not self.managed:
            return None
        name = session_network(session_id)
        self._network(name, internal=True, labels=[f"{SESSION_LABEL}={session_id}"])
        self._docker(
            ["network", "connect", "--alias", PROXY_ALIAS, name, self.container_name],
            check=False,  # already attached is not a failure
        )
        self._networks[session_id] = name
        return name

    def release_network(self, session_id: str) -> None:
        name = self._networks.pop(session_id, None)
        if name is None:
            return
        self._docker(["network", "disconnect", "-f", name, self.container_name], check=False)
        self._docker(["network", "rm", name], check=False)

    def gateway_address(self) -> str:
        """The address the tool gateway should bind for the proxy to reach it.

        The uplink network's gateway, which is this machine as seen from the
        container squid runs in, where this machine holds that address. Otherwise
        loopback, which the container reaches by Docker's name for this machine
        (:func:`~semagentic.supervisor.launcher.gateway_bind_address`). One address
        for the project, because only squid ever connects to it — the sandboxes
        reach it through squid.
        """
        self._network(self.uplink_network, internal=False)
        out = self._docker(
            ["network", "inspect", self.uplink_network,
             "--format", "{{range .IPAM.Config}}{{.Gateway}}{{end}}"],
        )
        address = (out.stdout or "").strip()
        if not address:
            raise EigenError(
                f"{self.docker} reported no gateway address for the {self.uplink_network} "
                "network, so the egress proxy has no address it could reach the tool "
                "gateway on.", code="supervisor.proxy_process.reported_no_gateway_address"
            )
        return gateway_bind_address(address)

    # -- housekeeping ------------------------------------------------------

    def reconcile(self) -> None:
        """Remove what a supervisor that did not shut down cleanly left behind.

        Session networks matter more here than containers do. Docker allocates
        each one a subnet from a finite pool, so leaked networks do not merely
        accumulate — past a few dozen they exhaust the pool and every later run
        fails to create one, a long way from the crash that caused it.

        This project's networks only, found by its instance label. Another
        project on this machine may be running, and its sandboxes are sitting
        on networks that look the same apart from that label.
        """
        if not self.managed:
            return
        found = self._docker(
            ["network", "ls", "--filter", f"label={INSTANCE_LABEL}={self.instance}",
             "--format", "{{.Name}}"],
            check=False,
        )
        for name in (found.stdout or "").split():
            if name == self.uplink_network:
                continue
            self._docker(["network", "disconnect", "-f", name, self.container_name], check=False)
            self._docker(["network", "rm", name], check=False)

    # -- the container itself ---------------------------------------------

    def _render(self, gateway_host: str, gateway_port: int) -> None:
        template = Path(__file__).resolve().parent.parent / "proxy" / "squid.conf.in"
        try:
            text = template.read_text(encoding="utf-8")
        except OSError as e:
            raise EigenError(f"the egress proxy configuration template is missing: {e}", code="supervisor.proxy_process.egress_proxy_configuration_template")

        rendered = (
            text.replace("@PORT@", str(PROXY_PORT))
            .replace("@SESSIONS@", "/etc/squid/state/sessions.json")
            .replace("@GATEWAY_HOST@", gateway_host)
            .replace("@GATEWAY_PORT@", str(gateway_port))
        )

        state_dir().mkdir(parents=True, exist_ok=True)
        log_dir().mkdir(parents=True, exist_ok=True)
        # The session file holds one credential per live run. Readable by this
        # user and by squid, which runs as this user, and by nobody else.
        try:
            os.chmod(proxy_dir(), 0o700)
            os.chmod(state_dir(), 0o700)
        except OSError:
            pass  # a filesystem without modes; the mount is still this user's
        if not sessions_path().exists():
            self._write_state({"allow": [], "sessions": {}})
        _write_text(config_path(), rendered)

    def _run_container(self) -> None:
        self._require_image()
        self._docker(["rm", "-f", self.container_name], check=False)
        argv = [
            self.docker, "run", "-d", "--rm",
            "--name", self.container_name,
            "--label", f"{INSTANCE_LABEL}={self.instance}",
            "--network", self.uplink_network,
            "--network-alias", PROXY_ALIAS,
            # How squid reaches a gateway listening on this machine's loopback.
            # The rules in squid.conf.in refuse this name to everything else.
            "--add-host", f"{HOST_ALIAS}:host-gateway",
            # Loopback only, for the host processes that egress through it: the
            # gateway and the relay. Sandboxes in containers never use this;
            # they have the alias above on their own network.
            "-p", f"127.0.0.1:{self.host_port}:{PROXY_PORT}",
            "--read-only",
            "--tmpfs", "/var/spool/squid",
            "--tmpfs", "/tmp",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-v", f"{config_path()}:/etc/squid/squid.conf:ro",
            # A directory, not the file inside it. See state_dir().
            "-v", f"{state_dir()}:/etc/squid/state:ro",
            "-v", f"{log_dir()}:/var/log/squid",
        ]
        user = _invoking_user()
        if user is not None:
            argv += ["--user", user]
        argv.append(self.image)
        run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            raise EigenError(
                "the egress proxy did not start: "
                + (run.stderr or run.stdout or "").strip()[:400], code="supervisor.proxy_process.egress_proxy_did_not_2"
            )

    def _await_ready(self, timeout: float = 20.0) -> None:
        """Wait until squid answers on its port, from the network it serves.

        A proxy that is still binding when the first sandbox starts refuses that
        sandbox's first call, and the node fails for a reason that has nothing
        to do with the node.
        """
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            probe = self._docker(
                ["exec", self.container_name, "python3", "-c",
                 "import socket;socket.create_connection(('127.0.0.1',%d),2).close()" % PROXY_PORT],
                check=False,
            )
            if probe.returncode == 0:
                return
            last = (probe.stderr or "").strip()
            if not self._alive():
                break
            time.sleep(0.5)
        raise EigenError(
            "the egress proxy did not become ready. Its log is "
            f"{log_dir() / 'cache.log'}. {last[:200]}", code="supervisor.proxy_process.egress_proxy_did_not"
        )

    def require_gateway_reachable(self) -> None:
        """Check that squid can open a connection to the tool gateway.

        A server asks this once as it starts, because the alternative is every
        tool call failing later with a proxy error that does not name the cause.
        """
        if not self.managed or self._endpoint is None:
            return
        host, port = self._endpoint
        probe = self._docker(
            ["exec", self.container_name, "python3", "-c",
             "import socket;socket.create_connection((%r,%d),5).close()" % (host, port)],
            check=False,
        )
        if probe.returncode != 0:
            raise EigenError(
                f"the egress proxy cannot reach the tool gateway at {host}:{port}. "
                "Check that a firewall allows containers to connect to this machine.",
                code="supervisor.proxy_process.gateway_unreachable",
            )

    def _require_image(self) -> None:
        found = self._docker(["image", "inspect", self.image], check=False)
        if found.returncode != 0:
            if self.image in PUBLISHED_IMAGES.values():
                raise EigenError(
                    f"the egress proxy image '{self.image}' is not on this machine. "
                    "Start semagentic serve again to download it.", code="supervisor.proxy_process.published_image_missing"
                )
            raise EigenError(
                f"the egress proxy image '{self.image}' is not built. "
                f"Build it with: {self.docker} build -f Dockerfile.proxy -t {self.image} .", code="supervisor.proxy_process.egress_proxy_image_not"
            )

    def _network(self, name: str, *, internal: bool, labels=()) -> None:
        """Create a network unless it is already there."""
        found = self._docker(
            ["network", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"],
            check=False,
        )
        if name in (found.stdout or "").split():
            return
        argv = ["network", "create", name]
        if internal:
            argv.insert(2, "--internal")
        for label in [f"{INSTANCE_LABEL}={self.instance}", *labels]:
            argv[2:2] = ["--label", label]
        self._docker(argv, check=False)

    # -- the session file --------------------------------------------------

    def _read_state(self) -> dict:
        try:
            with open(sessions_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        allow = data.get("allow") if isinstance(data, dict) else None
        sessions = data.get("sessions") if isinstance(data, dict) else None
        return {
            "allow": [str(a) for a in allow] if isinstance(allow, list) else [],
            "sessions": sessions if isinstance(sessions, dict) else {},
        }

    def _write_state(self, state: dict) -> None:
        """Replace the file atomically, so squid never reads a half-written one."""
        state_dir().mkdir(parents=True, exist_ok=True)
        target = sessions_path()
        tmp = target.with_suffix(".json.tmp")
        _write_text(tmp, json.dumps(state, indent=2) + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, target)

    def _rewrite(self, change) -> None:
        with self._state_lock:
            state = self._read_state()
            change(state)
            self._write_state(state)

    # -- talking to docker -------------------------------------------------

    def _docker(self, args: List[str], check: bool = True) -> subprocess.CompletedProcess:
        try:
            run = subprocess.run(
                [self.docker] + args, capture_output=True, text=True, timeout=60
            )
        except FileNotFoundError:
            raise no_docker(self.docker)
        except (OSError, subprocess.SubprocessError) as e:
            raise EigenError(f"could not ask {self.docker} to {' '.join(args[:2])}: {e}", code="supervisor.proxy_process.could_not_ask")
        if check and run.returncode != 0:
            raise EigenError(
                f"{self.docker} {' '.join(args[:2])} failed: "
                + (run.stderr or run.stdout or "").strip()[:300], code="supervisor.proxy_process.docker_failed"
            )
        return run


def egress_proxy_for() -> Optional[EgressProxy]:
    """The proxy this backend should run behind, or ``None`` for no proxy.

    The runtime is always containerized, so a managed proxy can enforce by
    controlling the session network. An org proxy is an address, starts
    nothing, and pointing a runtime at it costs nothing.
    """
    return EgressProxy()


def _invoking_user() -> Optional[str]:
    if not hasattr(os, "getuid"):
        return None
    return f"{os.getuid()}:{os.getgid()}"


def _write_text(path: Path, text: str) -> None:
    """Write LF-terminated text, whatever platform this is running on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
