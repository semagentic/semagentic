"""The egress boundary, asserted against real containers.

Everything here is a claim that only means something if a sandbox really cannot
do it, so none of it is faked: a real squid, real session networks, and a real
container standing in for a runtime. These are the security-suite tests the
architecture asks to keep in CI forever after (§8.2).

They are slow and they need a container runtime, so they are skipped without
one. Skipping is not the same as passing: if this file does not run, the
boundary it describes is undefended.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.supervisor.launcher import (  # noqa: E402
    HOST_ALIAS,
    docker_host_address,
    gateway_bind_address,
    gateway_host_in_container,
)
from semagentic.supervisor.proxy_process import (  # noqa: E402
    DEFAULT_IMAGE,
    EgressProxy,
    PROXY_ALIAS,
    log_dir,
)

PROBE_IMAGE = "python:3.12-slim"


def _docker(*args: str) -> str | None:
    """What a docker command prints, or None when it fails or there is no docker."""
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _unrunnable() -> str | None:
    """Why these tests cannot run on this machine, or None when they can.

    Each image must be built for the platform this machine's Docker runs, such
    as linux/amd64 or linux/arm64. A tag names one platform's build at a time,
    and pulling or building the image for another platform moves the tag to
    that build. Docker then starts binaries this machine cannot execute, and
    the probe prints "exec format error" instead of its answer.
    """
    platform = _docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    if platform is None:
        return "needs a container runtime"
    fixes = {
        DEFAULT_IMAGE: f"docker build -f Dockerfile.proxy -t {DEFAULT_IMAGE} .",
        PROBE_IMAGE: f"docker pull --platform {platform} {PROBE_IMAGE}",
    }
    problems = []
    for image, fix in fixes.items():
        found = _docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
        if found != platform:
            state = "is missing" if found is None else f"is built for {found}"
            problems.append(f"{image} {state}, and this Docker runs {platform}; fix with: {fix}")
    return "; ".join(problems) or None


_UNRUNNABLE = _unrunnable()

needs_containers = pytest.mark.skipif(_UNRUNNABLE is not None, reason=_UNRUNNABLE or "")

pytestmark = needs_containers


def test_the_proxy_helpers_are_readable_by_an_unprivileged_uid():
    done = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--read-only",
            "--user", "65534:65534", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--entrypoint", "/usr/local/bin/python3",
            DEFAULT_IMAGE, "-c", "from semagentic.proxy import session_acl, session_auth",
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr


class FakeGateway:
    """A tool gateway, only as far as answering one frame on a real socket."""

    def __init__(self, host: str):
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, 0))
        self._sock.listen(8)
        self.host, self.port = self._sock.getsockname()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        with conn, conn.makefile("r") as r, conn.makefile("w") as w:
            for line in r:
                req = json.loads(line)
                w.write(json.dumps({"rid": req.get("rid"), "ok": True,
                                    "tools": [{"name": "WebSearch"}]}) + "\n")
                w.flush()

    def close(self):
        self._sock.close()


@pytest.fixture(scope="module")
def egress(tmp_path_factory):
    """A running proxy, a gateway it can reach, and two session grants.

    Module-scoped, so it runs before the per-test project exists and needs a
    project of its own. Its proxy, networks and access log are that project's
    for the whole module.
    """
    from semagentic import home as home_mod
    from semagentic.root.project import init_project

    previous = home_mod._project
    home_mod.set_project(init_project(tmp_path_factory.mktemp("egress")))
    proxy = EgressProxy()
    gateway = FakeGateway(proxy.gateway_address())
    proxy.start(gateway.host, gateway.port, allowlist=["example.com"])

    grants = {
        "alpha": "tok-alpha",
        "beta": "tok-beta",
        "anywhere": "tok-anywhere",
    }
    networks = {}
    for session_id, token in grants.items():
        allowlist = ["*"] if session_id == "anywhere" else None
        proxy.register_session(session_id, token, node=session_id, allowlist=allowlist)
        networks[session_id] = proxy.network_for(session_id)

    # Captured here rather than resolved in a test. A per-test fixture moves
    # the project, so ``log_dir()`` called later names a directory this proxy
    # never wrote to.
    access_log = log_dir() / "access.log"

    yield proxy, gateway, grants, networks, access_log

    for session_id in grants:
        proxy.end_session(session_id)
        proxy.release_network(session_id)
    proxy.close()
    gateway.close()
    home_mod._project = previous


def _in_sandbox(network: str, script: str, mounts=()) -> str:
    argv = ["docker", "run", "--rm", "--network", network]
    for src, dst in mounts:
        argv += ["-v", f"{src}:{dst}:ro"]
    argv += [PROBE_IMAGE, "python", "-c", script]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    return (done.stdout + done.stderr).strip()


_PROBE = """
import socket, ssl, sys, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
P = {proxy!r}

def through_proxy(url):
    op = urllib.request.build_opener(
        urllib.request.ProxyHandler({{"http": P, "https": P}}),
        urllib.request.HTTPSHandler(context=ctx))
    try:
        with op.open(url, timeout=20) as r:
            return "ALLOWED"
    except Exception as e:
        return "REFUSED" if "403" in str(e) or "407" in str(e) else "ERROR:" + str(e)[:60]

def direct(host, port):
    try:
        socket.create_connection((host, port), timeout=5).close()
        return "REACHABLE"
    except Exception:
        return "UNREACHABLE"

{body}
"""


def _probe(network, proxy_url, body) -> str:
    return _in_sandbox(network, _PROBE.format(proxy=proxy_url, body=body))


def _url(proxy, session_id, grants):
    return proxy.proxy_url(session_id, grants[session_id])


def test_a_node_reaches_what_the_install_allowlist_names(egress):
    proxy, _gw, grants, networks, _log = egress
    out = _probe(networks["alpha"], _url(proxy, "alpha", grants),
                 'print(through_proxy("https://example.com/"))')
    assert out == "ALLOWED", out


def test_a_node_is_refused_a_host_the_install_allowlist_does_not_name(egress):
    """`Bash: curl evil.com` from inside the sandbox, in the form a test can make."""
    proxy, _gw, grants, networks, _log = egress
    out = _probe(networks["alpha"], _url(proxy, "alpha", grants),
                 'print(through_proxy("https://www.google.com/"))')
    assert out == "REFUSED", out


def test_a_sandbox_has_no_route_to_the_internet_of_its_own(egress):
    """Otherwise the allowlist is advice: the proxy would just be one way out."""
    proxy, _gw, grants, networks, _log = egress
    out = _probe(networks["alpha"], _url(proxy, "alpha", grants),
                 'print(direct("1.1.1.1", 443))')
    assert out == "UNREACHABLE", out


def test_a_sandbox_cannot_reach_the_tool_gateway_except_through_the_proxy(egress):
    """The tunnel is the only route, which is what puts it in the access log."""
    proxy, gateway, grants, networks, _log = egress
    host = gateway_host_in_container(gateway.host)
    out = _probe(
        networks["alpha"], _url(proxy, "alpha", grants),
        f'print(direct({host!r}, {gateway.port}))',
    )
    assert out == "UNREACHABLE", out


def test_a_sandbox_reaches_the_tool_gateway_through_the_proxy(egress):
    """And having no route of its own must not mean having no route at all."""
    proxy, gateway, grants, networks, _log = egress
    body = (
        "sys.path.insert(0, '/repo')\n"
        "from semagentic.runtime.socket_gateway_link import GatewayEndpoint\n"
        f"ep = GatewayEndpoint({gateway_host_in_container(gateway.host)!r}, {gateway.port}, 'alpha', "
        f"{grants['alpha']!r}, proxy=P, tunnel=True)\n"
        "print(ep.link().describe(rid=1)[0]['name'])"
    )
    out = _in_sandbox(
        networks["alpha"],
        _PROBE.format(proxy=_url(proxy, "alpha", grants), body=body),
        mounts=[(str(REPO_ROOT), "/repo")],
    )
    assert out == "WebSearch", out


def test_a_wildcard_allowlist_does_not_reach_services_on_this_machine(egress):
    """The tunnel to the gateway is the one way from a sandbox to this machine.

    A service here may trust whatever reaches it, and on a VM-based Docker the
    host name leads to services listening only on loopback.
    """
    proxy, gateway, grants, networks, _log = egress
    service = FakeGateway(gateway.host)
    try:
        host = gateway_host_in_container(gateway.host)
        body = (
            f'print(through_proxy("http://{host}:{service.port}/"))\n'
            f'print(through_proxy("http://{HOST_ALIAS}:{service.port}/"))\n'
            f'print(through_proxy("http://{HOST_ALIAS}:{gateway.port}/"))\n'
        )
        out = _probe(networks["anywhere"], _url(proxy, "anywhere", grants), body)
    finally:
        service.close()
    assert out.split() == ["REFUSED", "REFUSED", "REFUSED"], out


def test_a_wildcard_allowlist_still_reaches_the_internet(egress):
    proxy, _gw, grants, networks, _log = egress
    out = _probe(networks["anywhere"], _url(proxy, "anywhere", grants),
                 'print(through_proxy("https://www.google.com/"))')
    assert out == "ALLOWED", out


@pytest.fixture(scope="module")
def egress_to_named_gateway(tmp_path_factory):
    """A proxy configured to reach the gateway by Docker's name for this machine.

    What a VM-based Docker needs. The name resolves on every Docker, so this runs
    against the bridge address where Docker runs directly on this machine.
    """
    from semagentic import home as home_mod
    from semagentic.root.project import init_project

    previous = home_mod._project
    home_mod.set_project(init_project(tmp_path_factory.mktemp("egress-named")))
    proxy = EgressProxy()
    gateway = FakeGateway(gateway_bind_address(docker_host_address()))
    proxy.start(HOST_ALIAS, gateway.port, allowlist=["example.com"])
    proxy.register_session("named", "tok-named", node="named", allowlist=["*"])
    network = proxy.network_for("named")

    yield proxy, gateway, network

    proxy.end_session("named")
    proxy.release_network("named")
    proxy.close()
    gateway.close()
    home_mod._project = previous


def test_a_sandbox_tunnels_to_a_gateway_named_by_dockers_host_name(egress_to_named_gateway):
    proxy, gateway, network = egress_to_named_gateway
    url = proxy.proxy_url("named", "tok-named")
    body = (
        "sys.path.insert(0, '/repo')\n"
        "from semagentic.runtime.socket_gateway_link import GatewayEndpoint\n"
        f"ep = GatewayEndpoint({HOST_ALIAS!r}, {gateway.port}, 'named', "
        "'tok-named', proxy=P, tunnel=True)\n"
        "print(ep.link().describe(rid=1)[0]['name'])"
    )
    out = _in_sandbox(network, _PROBE.format(proxy=url, body=body), mounts=[(str(REPO_ROOT), "/repo")])
    assert out == "WebSearch", out


def test_a_gateway_named_by_host_name_leaves_only_its_own_port_open(egress_to_named_gateway):
    proxy, gateway, network = egress_to_named_gateway
    service = FakeGateway(gateway.host)
    try:
        body = (
            f'print(through_proxy("http://{HOST_ALIAS}:{service.port}/"))\n'
            'print(through_proxy("http://gateway.docker.internal/"))\n'
        )
        out = _probe(network, proxy.proxy_url("named", "tok-named"), body)
    finally:
        service.close()
    assert out.split() == ["REFUSED", "REFUSED"], out


def test_one_sandbox_cannot_reach_another(egress):
    """Two agents at once are two containers that cannot see each other (§1.5).

    Easy to miss and quietly undoing per-agent scoping, which is why it is
    tested rather than asserted in a comment.
    """
    proxy, _gw, grants, networks, _log = egress
    victim = "semagentic-test-victim"
    subprocess.run(["docker", "rm", "-f", victim], capture_output=True, timeout=60)
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", victim,
         "--network", networks["beta"], PROBE_IMAGE,
         "python", "-m", "http.server", "8000", "--bind", "0.0.0.0"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    try:
        address = subprocess.run(
            ["docker", "inspect", victim, "--format",
             "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"],
            capture_output=True, text=True, timeout=60,
        ).stdout.strip()
        out = _probe(networks["alpha"], _url(proxy, "alpha", grants),
                     f'print(direct({address!r}, 8000))')
        assert out == "UNREACHABLE", out
    finally:
        subprocess.run(["docker", "rm", "-f", victim], capture_output=True, timeout=60)


def test_the_access_log_names_the_node_that_reached_out(egress):
    """§7.6 calls this the user's exfiltration audit trail.

    A trail that recorded every request as the gateway's would answer "what left
    this install" but not "which agent sent it", which is the question worth
    asking after an incident.
    """
    proxy, _gw, grants, networks, access_log = egress
    _probe(networks["alpha"], _url(proxy, "alpha", grants),
           'print(through_proxy("https://example.com/"))')

    entries = access_log.read_text(encoding="utf-8").splitlines()
    reached = [line for line in entries if "example.com" in line and " alpha " in line]
    assert reached, entries[-5:]
