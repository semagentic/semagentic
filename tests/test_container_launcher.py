"""The container backend: what it tells the runtime, and what it walls off.

Two halves. The first needs no Docker and asserts the shape of the `docker run`
this launcher builds — the mount that scopes the agent (§1.1) and the flags
that confine it (§7.3) are a list of strings, so they can simply be read.

The second half needs a built image and is skipped without one, because the
architecture is explicit that the container is an upgrade tier rather than a
prerequisite (§1.4): `subprocess` already gives the process boundary, and a
machine with no Docker must still run the suite green.

The claim under all of it is that containerizing is a change of *launcher*.
Nothing here drives a session differently; it starts one the same way
`test_runtime_process.py` does and expects the same answers.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from support import RunningGateway, declare_workspace  # noqa: E402

from dataclasses import replace  # noqa: E402

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.logger import NO_LOG_FLAG  # noqa: E402
import semagentic.supervisor.launcher as launcher_mod  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.runtime.socket_gateway_link import GatewayEndpoint  # noqa: E402
from semagentic.supervisor.launcher import (  # noqa: E402
    HOST_ALIAS,
    ContainerLauncher,
    docker_host_address,
    gateway_bind_address,
    gateway_host_in_container,
    pull_published_images,
)
from semagentic.supervisor.backends import ContainerSandboxBackend  # noqa: E402

IMAGE = os.environ.get("AGENT_RUNTIME_IMAGE", "semagentic/runtime:dev")
TOKEN = "token-the-sandbox-must-not-expose"


def _image_is_built() -> bool:
    try:
        done = subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


needs_image = pytest.mark.skipif(
    not _image_is_built(),
    reason=f"no {IMAGE} image; build it with: docker build -t {IMAGE} .",
)


@pytest.fixture
def session(tmp_path):
    """A workspace, and a secret parked outside it for the sandbox to miss."""
    workspace = tmp_path / "workspace"
    # Laid out as the supervisor lays one out, because the runtime reads what
    # node it is from inside the workspace it is given: the folder alone is not
    # a workspace, and a session started on one fails before the boundary these
    # tests are about is reached.
    declare_workspace(workspace)
    (workspace / "inside.txt").write_text("in the workspace", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("not the agent's business", encoding="utf-8")

    cfg = AgentConfig(working_dir=str(workspace))
    # A fresh session id per test: the container is named after it, and a
    # shared name makes two tests collide on the daemon rather than in the
    # code under test.
    endpoint = GatewayEndpoint("127.0.0.1", 8081, uuid.uuid4().hex, TOKEN)
    return cfg, endpoint, workspace, outside


# -- what the runtime is told ----------------------------------------------

def test_the_runtime_is_told_where_it_actually_is(session):
    """Host coordinates are meaningless inside a container; these are translated."""
    cfg, endpoint, _, _ = session
    inner_cfg, inner_endpoint = ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert inner_cfg.working_dir == "/workspace"
    assert inner_endpoint.host == "host.docker.internal"

    # Only those two. The session it is and the token it presents are the same
    # facts on both sides of the boundary.
    assert inner_endpoint.port == endpoint.port
    assert inner_endpoint.session_id == endpoint.session_id
    assert inner_endpoint.token == endpoint.token
    assert replace(inner_cfg, working_dir=cfg.working_dir) == cfg


def test_a_runtime_on_a_session_network_names_a_loopback_gateway_by_docker_host_name(session):
    """Its CONNECT is opened by the proxy, for which loopback is the proxy itself."""
    cfg, endpoint, _, _ = session
    _, inner = ContainerLauncher().as_seen_by_runtime(cfg, endpoint, "semagentic-s-abc")

    assert inner.host == HOST_ALIAS
    assert inner.port == endpoint.port


def test_the_host_view_is_left_alone(session):
    """Translation returns a copy; the supervisor's own config is not rewritten."""
    cfg, endpoint, workspace, _ = session
    ContainerLauncher().as_seen_by_runtime(cfg, endpoint)

    assert cfg.working_dir == str(workspace)
    assert endpoint.host == "127.0.0.1"


# -- what the container is given -------------------------------------------

def test_only_the_chosen_folder_is_mounted(session):
    """§1.1's scope-creep control, which lives in exactly one flag."""
    cfg, endpoint, workspace, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert mounts == [f"{workspace}:/workspace"]


def test_the_runtime_logs_only_when_its_supervisor_keeps_the_entries(session, monkeypatch):
    cfg, endpoint, _, _ = session
    monkeypatch.setattr(launcher_mod, "discarding", lambda: True)
    assert ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)[-1] == NO_LOG_FLAG
    monkeypatch.setattr(launcher_mod, "discarding", lambda: False)
    assert NO_LOG_FLAG not in ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)


def test_the_container_is_confined(session):
    """The flags §7.3 asks for, read back off the command line."""
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)
    flags = " ".join(argv)

    assert "--read-only" in argv
    assert "--cap-drop ALL" in flags
    assert "--security-opt no-new-privileges" in flags
    assert "--user" in argv, "a container running as root could write anywhere it mounts"

    # -i gives the bidirectional pipe; -t would put a TTY's line discipline in
    # front of the JSONL and corrupt the framing.
    assert "-i" in argv
    assert "-t" not in argv and "-it" not in argv


def test_the_session_token_never_reaches_the_command_line(session):
    """The token travels in the start_session frame, not the environment.

    §4.3 keeps it out of the container's environment. Passing it in the
    protocol keeps it out of `docker inspect` and out of anything `Bash` could
    read from `env`. This test is what stops a
    later change quietly moving it onto the command line for convenience.
    """
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    assert TOKEN not in " ".join(argv)
    assert not [a for a in argv if "SESSION_TOKEN" in a]


def test_a_missing_image_is_reported_before_the_protocol_starts(session):
    """Said plainly, and with the command that fixes it.

    Left to `docker run`, this would be pull noise or a refusal arriving on the
    stream the supervisor is about to read framed JSON from.
    """
    cfg, endpoint, _, _ = session
    launcher = ContainerLauncher(image="semagentic/definitely-not-built:0")

    with pytest.raises(EigenError) as caught:
        launcher.spawn(cfg, endpoint)
    assert "docker build" in str(caught.value)


def test_a_backend_with_no_container_says_so(session):
    """A machine without Docker gets a direct setup error, not a stack trace."""
    cfg, endpoint, _, _ = session
    launcher = ContainerLauncher(image=IMAGE, docker="definitely-not-a-docker")

    with pytest.raises(EigenError) as caught:
        launcher.spawn(cfg, endpoint)
    assert "Install Docker or another container runtime" in str(caught.value)


# -- the gateway has to be reachable from inside ---------------------------

def test_the_gateway_binds_an_address_this_machine_holds():
    assert gateway_bind_address("127.0.0.2") == "127.0.0.2"


@pytest.mark.parametrize("address", [
    "203.0.113.1",  # Docker's bridge, held by the VM Docker runs in
    "172.18.0.1fd00::1",  # the same, as a dual-stack network reports it
])
def test_the_gateway_falls_back_to_loopback_for_an_address_this_machine_lacks(address):
    assert gateway_bind_address(address) == "127.0.0.1"


def test_only_loopback_is_renamed_for_a_container():
    assert gateway_host_in_container("127.0.0.1") == HOST_ALIAS
    assert gateway_host_in_container("172.18.0.1") == "172.18.0.1"
    assert gateway_host_in_container(HOST_ALIAS) == HOST_ALIAS


class _FakeDocker:
    """The container CLI, answering ``inspect`` from a list of present images."""

    def __init__(self, monkeypatch, present=(), pull_code=0):
        self.pulled = []
        self.present = list(present)
        self.pull_code = pull_code
        monkeypatch.setattr(launcher_mod.subprocess, "run", self)

    def __call__(self, argv, **_kwargs):
        image = argv[-1]
        if argv[1] == "pull":
            self.pulled.append(image)
            return subprocess.CompletedProcess(argv, self.pull_code)
        return subprocess.CompletedProcess(argv, 0 if image in self.present else 1)


PUBLISHED = {"runtime": "registry.example/runtime:1@sha256:aa", "proxy": "registry.example/proxy:1@sha256:bb"}


def test_a_published_image_is_downloaded_when_it_is_missing(monkeypatch):
    monkeypatch.setattr(launcher_mod, "PUBLISHED_IMAGES", PUBLISHED)
    docker = _FakeDocker(monkeypatch, present=[PUBLISHED["proxy"]])

    pull_published_images([PUBLISHED["runtime"], PUBLISHED["proxy"]], docker="docker")

    assert docker.pulled == [PUBLISHED["runtime"]]


def test_a_failed_download_stops_the_server_with_an_error(monkeypatch):
    monkeypatch.setattr(launcher_mod, "PUBLISHED_IMAGES", PUBLISHED)
    _FakeDocker(monkeypatch, pull_code=1)

    with pytest.raises(EigenError) as caught:
        pull_published_images([PUBLISHED["runtime"]], docker="docker")
    assert caught.value.code == "supervisor.launcher.image_download_failed"


def test_a_source_checkout_never_downloads_an_image(monkeypatch):
    """A downloaded image would run published code in place of the checkout's."""
    monkeypatch.setattr(launcher_mod, "PUBLISHED_IMAGES", {})
    docker = _FakeDocker(monkeypatch)

    pull_published_images(["semagentic/runtime:dev"], docker="docker")

    assert docker.pulled == []


def test_a_missing_published_image_is_not_reported_as_unbuilt(session, monkeypatch):
    cfg, endpoint, _, _ = session
    monkeypatch.setattr(launcher_mod, "PUBLISHED_IMAGES", PUBLISHED)
    _FakeDocker(monkeypatch)

    with pytest.raises(EigenError) as caught:
        ContainerLauncher(image=PUBLISHED["runtime"]).spawn(cfg, endpoint)
    assert caught.value.code == "supervisor.launcher.published_image_missing"


def test_the_bridge_address_is_never_guessed():
    """Ask the daemon or fail; do not assume Docker's default subnet.

    A daemon configured with a different address pool uses another range, and
    an assumed address would be bound by the gateway and fail there with
    "Cannot assign requested address" rather than here, where the cause is.
    """
    with pytest.raises(EigenError) as caught:
        docker_host_address("definitely-not-a-docker")
    assert "Install Docker or another container runtime" in str(caught.value)


@needs_image
def test_the_container_backend_moves_the_gateway_off_loopback():
    """Docker's own address wherever this machine holds it."""
    assert ContainerSandboxBackend().gateway_bind_host() == gateway_bind_address(docker_host_address())


# -- with a real container -------------------------------------------------

@needs_image
def test_a_containerized_runtime_serves_a_session(session):
    """The whole point: same verbs, same answers, one boundary further out.

    Deliberately no `list_models`. That one asks the provider over the network,
    so it would test the user's API key and their connectivity rather than the
    boundary this file is about — and `test_runtime_process.py` already holds
    the backends to the same answers.
    """
    cfg, _, _, _ = session
    backend = ContainerSandboxBackend()
    gateway = RunningGateway(bind_host=backend.gateway_bind_host())
    endpoint = GatewayEndpoint(
        *gateway.process.get_endpoint(rid=1), gateway.session_id, gateway.token
    )

    try:
        backend.start_session(cfg, lambda *_: False, endpoint, rid=1)
        status = backend.status(rid=2)
        assert status.model == cfg.model
        # The workspace tools come from inside the sandbox, the credentialed
        # ones from a gateway the container had to cross a socket to reach.
        assert "Bash" in status.tool_names
        assert "WebSearch" in status.tool_names
    finally:
        backend.stop_session(rid=3)
        gateway.close(rid=4)


@needs_image
def test_the_container_cannot_read_outside_the_workspace(session):
    """Stage 3's headline claim, run against the flags the launcher really passes.

    The counterpart to `test_bash_escapes_workspace.py`: that file records what
    an unconfined runtime can still reach on this machine, and this one shows
    the boundary that ends it.
    """
    cfg, endpoint, _, outside = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    # The launcher's own flags with the runtime command swapped for a probe,
    # so this tests the container the supervisor really builds rather than a
    # hand-written copy of its arguments that could drift.
    probe = argv[: argv.index(IMAGE) + 1] + [
        "python", "-c",
        f"import pathlib;p=pathlib.Path({str(outside)!r});print('READABLE' if p.exists() else 'ABSENT')",
    ]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ABSENT"


@needs_image
def test_the_container_sees_the_workspace_it_was_given(session):
    """Confinement that also excluded the user's own folder would be useless."""
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    probe = argv[: argv.index(IMAGE) + 1] + [
        "python", "-c",
        "import pathlib;print(pathlib.Path('/workspace/inside.txt').read_text())",
    ]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert "in the workspace" in done.stdout


@needs_image
def test_the_container_reads_the_sources_it_was_given(session, tmp_path):
    """The folder an author prepared, mounted where the node is told to look."""
    cfg, endpoint, _, _ = session
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "report.py").write_text("print('prepared')\n", encoding="utf-8")
    argv = ContainerLauncher(image=IMAGE)._argv(
        replace(cfg, source_dir=str(sources)), endpoint
    )

    probe = argv[: argv.index(IMAGE) + 1] + ["python", "/src/report.py"]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert "prepared" in done.stdout


@needs_image
def test_the_sources_are_not_writable_from_inside(session, tmp_path):
    """The `ro` on the mount, asserted against the kernel rather than the guard.

    `WorkspacePath` refuses these writes too, but only for file tools. This is
    what holds for `Bash` and for anything a node starts: one folder serves
    every run of the node, so a run that could write it would change what every
    later run reads.
    """
    cfg, endpoint, _, _ = session
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "report.py").write_text("print('prepared')\n", encoding="utf-8")
    argv = ContainerLauncher(image=IMAGE)._argv(
        replace(cfg, source_dir=str(sources)), endpoint
    )

    probe = argv[: argv.index(IMAGE) + 1] + [
        "python", "-c",
        "import pathlib\n"
        "try:\n"
        "    pathlib.Path('/src/planted.py').write_text('x')\n"
        "    print('WRITABLE')\n"
        "except OSError:\n"
        "    print('REFUSED')\n",
    ]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "REFUSED"
    assert not (sources / "planted.py").exists()


@needs_image
def test_the_container_does_not_run_as_root(session):
    """Not root is the property that matters; the particular uid is not."""
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    probe = argv[: argv.index(IMAGE) + 1] + ["python", "-c", "import os;print(os.getuid())"]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() != "0"


@needs_image
def test_the_workspace_stays_writable(session):
    """The uid has to match the mount's owner or the agent cannot do its job."""
    cfg, endpoint, workspace, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint)

    probe = argv[: argv.index(IMAGE) + 1] + [
        "python", "-c",
        "import pathlib;pathlib.Path('/workspace/written.txt').write_text('by the agent')",
    ]
    done = subprocess.run(probe, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr
    assert (workspace / "written.txt").read_text(encoding="utf-8") == "by the agent"


@needs_image
def test_the_bridge_address_is_not_every_interface():
    """Reachable from a sandbox, and from nothing beyond this machine."""
    assert docker_host_address() not in ("0.0.0.0", "")


# -- teardown --------------------------------------------------------------

def _wait_until(predicate, timeout: float = 30.0) -> bool:
    """Poll until the daemon agrees, or give up.

    Container state changes are asynchronous to the command that caused them,
    so a single sample right after `spawn` or `stop` reads whichever side of
    the change the daemon happens to be on.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def _containers_for(session_id: str) -> list:
    """Containers this session left behind, running or merely stopped."""
    done = subprocess.run(
        ["docker", "ps", "-a", "-q", "--filter", f"label=semagentic.session={session_id}"],
        capture_output=True, text=True, timeout=60,
    )
    return [c for c in done.stdout.split() if c]


@needs_image
def test_stopping_a_session_removes_its_container(session):
    """No container outlives the session that asked for it.

    `--rm` only removes a container that has exited, so this covers both
    halves: `docker stop` ends it, and the daemon then deletes it. A leak here
    would be invisible in normal use and show up as a machine slowly filling
    with sandboxes that still hold their mounts.
    """
    cfg, _, _, _ = session
    backend = ContainerSandboxBackend()
    gateway = RunningGateway(bind_host=backend.gateway_bind_host())
    endpoint = GatewayEndpoint(
        *gateway.process.get_endpoint(rid=1), gateway.session_id, gateway.token
    )

    try:
        backend.start_session(cfg, lambda *_: False, endpoint, rid=1)
        assert _containers_for(gateway.session_id), "the session started no container"
        backend.stop_session(rid=2)
        assert _containers_for(gateway.session_id) == []
    finally:
        gateway.close(rid=3)


@needs_image
def test_closing_the_pipe_ends_the_container(session):
    """A supervisor that dies without stopping anything still leaves nothing.

    The runtime reads its stdin until EOF and then exits, so losing the parent
    closes the pipe and ends the container on its own. That is what keeps a
    killed supervisor from orphaning a sandbox, and it is the reason §3.6's
    reconcile-on-start is a backstop rather than the only cleanup path.
    """
    cfg, endpoint, _, _ = session
    launcher = ContainerLauncher(image=IMAGE)
    proc = launcher.spawn(cfg, endpoint)
    try:
        # `docker run` returns before the daemon has registered the container,
        # so both sides of this are waited for rather than sampled once.
        assert _wait_until(lambda: _containers_for(endpoint.session_id)), "spawn started no container"
        proc.stdin.close()
        proc.wait(timeout=60)
        assert _wait_until(lambda: not _containers_for(endpoint.session_id))
    finally:
        launcher.stop(proc)


@needs_image
def test_killing_a_runtime_removes_its_container_at_once(session):
    """A cancelled turn's container goes without the stop's five-second grace.

    The runtime is the container's first process and ignores SIGTERM, so
    ``docker stop`` always waits out its timeout. A cancel throws the turn away
    and has no reason to wait.
    """
    cfg, endpoint, _, _ = session
    launcher = ContainerLauncher(image=IMAGE)
    proc = launcher.spawn(cfg, endpoint)
    try:
        assert _wait_until(lambda: _containers_for(endpoint.session_id)), "spawn started no container"
        started = time.monotonic()
        launcher.kill(proc)
        assert proc.poll() is not None
        assert time.monotonic() - started < 3
        assert _wait_until(lambda: not _containers_for(endpoint.session_id))
    finally:
        launcher.stop(proc)


class _EndlessModel:
    """A local model server whose answer never ends, like a model reasoning at length."""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        server = self

        self.streaming = threading.Event()
        self.closed = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"object":"list","data":[{"id":"endless","object":"model"}]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b": still thinking\n")
                        self.wfile.flush()
                        server.streaming.set()
                        time.sleep(0.05)
                except OSError:
                    server.closed.set()

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_port}/v1"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self):
        self._httpd.shutdown()


@needs_image
def test_a_cancelled_turn_ends_now_and_its_model_request_with_it(session, monkeypatch):
    """Stopping a workflow mid-stream ends the turn and the request it was reading.

    The runtime reads its input only between turns, so it cannot be asked to
    stop. The cancel kills its container instead, and the turn's reader sees
    the output end. The gateway's relay then fails and closes the model request.
    The gateway runs in this process, with no provider keys, so the test never
    reads the developer's keychain.
    """
    import semagentic.gateway.worker as worker
    from semagentic.gateway import default as gateway_default
    from semagentic.gateway.request_preparer import GatewayRequest

    monkeypatch.setattr(worker, "_build_gateway_request", lambda: GatewayRequest(provider_headers={}))
    model = _EndlessModel()
    cfg, _, _, _ = session
    cfg = replace(cfg, model="vllm/endless", base_url=model.base_url)
    backend = ContainerSandboxBackend()
    sessions = worker._Sessions()
    sessions.register("sid", "tok")
    channel = worker.ToolChannel(gateway_default(), sessions, host=backend.gateway_bind_host())
    channel.start()
    endpoint = GatewayEndpoint(channel.host, channel.port, "sid", "tok")

    ended: dict = {}

    def turn():
        try:
            for _ in backend.run_turn(1, "hello"):
                pass
        except EigenError as e:
            ended["error"] = str(e)

    try:
        backend.start_session(cfg, lambda *_: False, endpoint, rid=1)
        reader = threading.Thread(target=turn)
        reader.start()
        assert model.streaming.wait(timeout=60), "the turn never reached the model"

        started = time.monotonic()
        backend.cancel()
        reader.join(timeout=10)
        assert not reader.is_alive()
        assert time.monotonic() - started < 3
        assert "stopped unexpectedly" in ended["error"]
        assert model.closed.wait(timeout=5), "the model request outlived the turn"
    finally:
        backend.stop_session(rid=2)
        model.close()


# -- the session network, and the credential that must not reach argv --------

PROXY_TOKEN = "proxy-token-the-command-line-must-not-carry"


def _proxied(endpoint: GatewayEndpoint) -> GatewayEndpoint:
    return replace(
        endpoint,
        proxy=f"http://{endpoint.session_id}:{PROXY_TOKEN}@semagentic-proxy:3128",
        tunnel=True,
    )


def test_a_session_network_replaces_the_route_to_this_machine(session):
    """On its own network the sandbox has no route off it but the proxy.

    So there is nothing for `--add-host` to name: the runtime does not resolve
    or reach the gateway itself, it asks the proxy to open a tunnel to it. An
    alias here would be an address the sandbox cannot use.
    """
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, _proxied(endpoint), "semagentic-s-abc")

    assert "--network" in argv
    assert argv[argv.index("--network") + 1] == "semagentic-s-abc"
    assert "--add-host" not in argv


def test_without_a_session_network_the_runtime_still_reaches_this_machine(session):
    """The arrangement that predates the proxy, and the one an org proxy uses."""
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, endpoint, None)

    assert "--network" not in argv
    assert "--add-host" in argv


def test_the_proxy_credential_never_reaches_the_command_line(session):
    """A per-run secret written as `-e NAME=value` would sit in `ps` output.

    Named without a value, docker copies it from the launcher's environment
    instead, which is where `spawn` puts it. This is the same property
    ``test_the_session_token_never_reaches_the_command_line`` holds for the
    gateway token, for the same reason.
    """
    cfg, endpoint, _, _ = session
    argv = ContainerLauncher(image=IMAGE)._argv(cfg, _proxied(endpoint), "semagentic-s-abc")
    rendered = " ".join(argv)

    assert PROXY_TOKEN not in rendered
    assert "-e" in argv and "HTTPS_PROXY" in argv
    assert not [a for a in argv if a.startswith("HTTPS_PROXY=")]


def test_the_runtime_is_told_the_gateways_real_address_on_a_session_network(session):
    """An address on Docker's network is one the proxy can use as it is."""
    cfg, endpoint, _, _ = session
    launcher = ContainerLauncher(image=IMAGE)
    on_docker = replace(_proxied(endpoint), host="172.18.0.1")

    _, inner = launcher.as_seen_by_runtime(cfg, on_docker, "semagentic-s-abc")

    assert inner.host == "172.18.0.1"
    assert inner.tunnel is True
