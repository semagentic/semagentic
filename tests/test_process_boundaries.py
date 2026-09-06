"""The process boundaries this stage exists to create.

The architecture puts each piece on one side of a line: *anything the model can
influence goes inside the sandbox; anything that decides goes outside* (§1).
Right now every process still runs on one machine and the runtime still shares
an address space with the supervisor — but the boundaries themselves are drawn,
and these tests are what stop them being redrawn by accident before the
container arrives to enforce them.

Four claims, each tested rather than commented:

1. **The runtime cannot reach the gateway's implementation.** It is the package
   that will ship inside the sandbox image, so an import edge would put the
   keychain reads in there with it.
2. **The runtime cannot manage a gateway.** It may call one. Starting, stopping
   or re-pointing one belongs to the supervisor.
3. **The supervisor owns the gateway's lifetime**, across every session and
   through every exit path.
4. **A session is registered before it can call**, and revoked when it ends.

A boundary without a test is a comment (architecture §8.1).
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.errors import (  # noqa: E402
    EXIT_FATAL,
    EXIT_OK,
    ProviderError,
    SecretStoreError,
)
from semagentic.runtime.gateway_link import GatewayLink  # noqa: E402
from semagentic.runtime.server import RuntimeServer, SessionStatus  # noqa: E402
from semagentic.supervisor import SandboxBackend, Supervisor  # noqa: E402
from semagentic.supervisor.backends import ContainerSandboxBackend  # noqa: E402
from semagentic.supervisor.transport import Transport  # noqa: E402
from support import declare_one_node  # noqa: E402

RUNTIME_PACKAGE = REPO_ROOT / "semagentic" / "runtime"

START_SESSION = '{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n'
IMAGE = os.environ.get("AGENT_RUNTIME_IMAGE", "semagentic/runtime:dev")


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

# What must not exist inside the sandbox image. The gateway holds the user's
# secrets and the supervisor holds the power to create sandboxes. The runtime
# is the half the model steers, so neither may be reachable from it.
FORBIDDEN_IN_THE_SANDBOX = ("semagentic.gateway", "semagentic.secrets", "semagentic.supervisor")


# -- 1. the runtime cannot reach the other side ----------------------------

def _runtime_sources() -> list[Path]:
    return sorted(RUNTIME_PACKAGE.rglob("*.py"))


def _import_targets(path: Path) -> list[str]:
    """Absolute module names a source file imports, relative imports resolved."""
    parts = list(path.relative_to(REPO_ROOT).with_suffix("").parts)
    parts.pop()  # a module's package, or a package's own name for __init__.py
    package = parts

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    targets: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    targets.append(node.module)
                continue
            base = package[: len(package) - (node.level - 1)]
            suffix = node.module.split(".") if node.module else []
            targets.append(".".join([*base, *suffix]))
    return targets


def test_the_runtime_package_imports_nothing_from_outside_the_sandbox():
    offenders = []
    for path in _runtime_sources():
        for target in _import_targets(path):
            if target.startswith(FORBIDDEN_IN_THE_SANDBOX):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()} -> {target}")

    assert offenders == [], (
        "the agent runtime is what ships inside the sandbox image; these "
        "imports would ship with it: " + "; ".join(offenders)
    )


def _executable_strings(tree: ast.AST) -> list[tuple[int, str]]:
    """String literals that are code rather than prose.

    Docstrings are excluded deliberately: the runtime's modules *should* be
    able to explain the boundary they sit behind. What must not exist is a
    string the process could act on.
    """
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    docstrings.add(id(body[0].value))

    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_the_runtime_package_never_names_the_gateway_implementation_in_code():
    # Stronger than the import check: a module name can also travel as a plain
    # string in a subprocess command, which is exactly how the runtime used to
    # start a gateway of its own. Catch the name however it is spelled.
    offenders = []
    for path in _runtime_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for line_no, text in _executable_strings(tree):
            if any(name in text for name in FORBIDDEN_IN_THE_SANDBOX):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{line_no}")

    assert offenders == [], (
        "the runtime must have no way to name what lives outside the sandbox, "
        "by import or by command string: " + ", ".join(offenders)
    )


def test_a_runtime_process_loads_none_of_the_outside_modules():
    # The static checks miss a transitive pull-in that no single file reveals.
    # This is the import graph a real runtime process would actually build.
    source = (
        "import sys\n"
        "import semagentic.runtime.server\n"
        "leaked = sorted(m for m in sys.modules if m.startswith(%r))\n"
        "assert not leaked, 'the runtime process loaded: ' + ', '.join(leaked)\n"
    ) % (FORBIDDEN_IN_THE_SANDBOX,)
    proc = subprocess.run(
        [sys.executable, "-c", source], cwd=str(REPO_ROOT), capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


# -- 2. the runtime may call a gateway, not manage one ---------------------

def test_the_runtime_view_of_the_gateway_carries_no_lifecycle():
    # The narrow ABC is the enforcement. The runtime is handed a link that can
    # call a gateway and cannot manage one; the object that starts and stops
    # the gateway is the supervisor's and implements none of this.
    declared = {
        name
        for name, value in vars(GatewayLink).items()
        if not name.startswith("_") and callable(value)
    }
    # ``http_stream`` is the same outbound request as ``http_request`` in the
    # shape a streaming provider needs. Both are calls; neither is lifecycle,
    # which is the property this test exists to hold.
    assert declared == {"describe", "invoke", "http_request", "http_stream"}

    for verb in ("close", "start", "stop", "register_session", "end_session"):
        assert not hasattr(GatewayLink, verb), (
            f"GatewayLink.{verb} would let the agent runtime manage the process "
            "that holds the user's credentials"
        )


def test_the_agent_loop_cannot_construct_a_gateway_of_its_own():
    from semagentic.runtime.agent import Agent
    from semagentic.runtime.errors import GatewayLinkError
    from semagentic.runtime.gateway_catalog import GatewayToolDescriptor, GatewayToolCatalog
    from semagentic.runtime.providers import Provider, ProviderKind
    from semagentic.runtime.tools import ToolRegistry

    class NullProvider(Provider):
        kind = ProviderKind.OLLAMA

        def stream(self, req, rid: int):
            yield from ()

    catalog = GatewayToolCatalog(
        [GatewayToolDescriptor(name="WebSearch", description="d", input_schema={"type": "object"})]
    )

    # Advertising a tool it cannot call is refused at construction rather than
    # papered over with a lazily created link, which is how the runtime used to
    # end up owning a gateway.
    with pytest.raises(GatewayLinkError):
        Agent(
            provider=NullProvider(),
            registry=ToolRegistry.default(),
            gateway_catalog=catalog,
            gateway_link=None,
            system="test",
            model="fake",
        )


# -- 3. the supervisor owns the gateway's lifetime -------------------------

class RecordingGateway:
    def __init__(self):
        self.events = []

    def start(self, bind_host: str = "127.0.0.1") -> None:
        self.events.append("start")
        self.bind_host = bind_host

    def get_endpoint(self, rid: int):
        return ("127.0.0.1", 0)

    def register_session(self, session_id: str, token: str, rid: int, proxy: str = "") -> None:
        self.events.append("register")

    def end_session(self, session_id, rid: int) -> None:
        self.events.append("end")

    def close(self, rid: int) -> None:
        self.events.append("close")


class RecordingBackend(SandboxBackend):
    def __init__(self, start_error=None):
        self.events = []
        self.start_error = start_error

    def start_session(self, cfg, approver, gateway, rid: int, network=None):
        self.events.append("start_session")
        if self.start_error is not None:
            raise self.start_error

    def run_turn(self, rid: int, prompt: str):
        yield {"type": "notice", "text": "turn"}

    def stop_session(self, rid) -> None:
        self.events.append("stop_session")

    def clear_history(self, rid: int) -> None:
        return None

    def update_config(self, cfg, rid: int) -> None:
        return None

    def status(self, rid: int) -> SessionStatus:
        self.events.append("status")
        return SessionStatus(
            model="fake",
            permissions="ask",
            provider_kind="openai",
            history_messages=0,
            tool_names=[],
        )

    def list_models(self, rid: int) -> list[str]:
        return ["fake"]


class ScriptedTransport(Transport):
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def open(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def send(self, payload: dict) -> None:
        self.sent.append(payload)

    def receive(self):
        return self.responses.pop(0) if self.responses else None

    def close(self) -> None:
        return None


def _serve(backend, gateway, requests):
    # A session is one node's, so a scripted one names a node that exists.
    declare_one_node()
    return Supervisor(backend, transport=ScriptedTransport(requests), gateway=gateway).serve()


def test_the_gateway_starts_before_serving_and_stops_on_the_way_out():
    gateway = RecordingGateway()
    _serve(RecordingBackend(), gateway, [{"rid": 1, "method": "shutdown"}])

    assert gateway.events[0] == "start"
    assert gateway.events[-1] == "close"


def test_the_gateway_outlives_the_session_it_served():
    # Install-lifetime, not session-lifetime (architecture §3.4): ending a
    # session must not take down the process every later session needs.
    gateway = RecordingGateway()
    _serve(
        RecordingBackend(),
        gateway,
        [{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}, {"rid": 2, "method": "shutdown"}],
    )

    assert gateway.events.index("end") < gateway.events.index("close")
    assert gateway.events.count("close") == 1


def test_the_gateway_is_closed_even_when_the_session_dies_fatally():
    gateway = RecordingGateway()
    code = _serve(
        RecordingBackend(start_error=SecretStoreError("keychain access failed")),
        gateway,
        [{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}],
    )

    assert code == EXIT_FATAL
    assert gateway.events[-1] == "close"


def _supervisor_log(path: Path) -> list[tuple]:
    """Every hop in a session's log as ``(from, to, what)``.

    ``what`` is the frame's method on the way out and its result on the way
    back, which is what makes a handshake legible as a pair.
    """
    hops = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        body = entry.get("message")
        if not isinstance(body, dict):
            continue
        hops.append((entry.get("from"), entry.get("to"), body.get("method") or body.get("result")))
    return hops


@pytest.mark.skipif(os.name != "posix", reason="process groups are a POSIX thing")
@needs_image
def test_a_terminal_interrupt_leaves_the_children_to_the_supervisor(tmp_path):
    """Ctrl-C must reach the supervisor, and its children must hear it from it.

    A terminal delivers SIGINT to its whole foreground process group. The
    gateway and the runtime are the supervisor's children, and while they were
    in that group they died of their own SIGINT first — the supervisor's
    shutdown then wrote into pipes nobody was reading, and the record of how
    the session ended was two ``KeyboardInterrupt`` tracebacks instead of the
    handshake below.

    Fakes cannot hold this down: it is about which processes a signal reaches,
    so it is the real three, one real group signal, and the log as evidence.
    """
    from semagentic.home import semagentic_home

    home = semagentic_home()
    log = tmp_path / "interrupt.jsonl"
    (home / "system").mkdir(parents=True, exist_ok=True)
    (home / "system" / "settings.yaml").write_text(
        yaml.safe_dump({"log_path": str(tmp_path), "log_file": log.name}, sort_keys=True),
        encoding="utf-8",
    )
    # The real supervisor below reads the real files, so the node this session
    # is for has to be declared the way a user would declare it.
    declare_one_node()

    supervisor = subprocess.Popen(
        # Told which install to run against on the command line, because that
        # is the only way in: the home locates the settings file, so nothing
        # this process's environment holds can point the child at it.
        [
            sys.executable, "-m", "semagentic.supervisor",
            "--home", str(home),
            "--listen", "127.0.0.1:0",
        ],
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(REPO_ROOT),
        # A group of its own, so signalling it does not signal the test runner.
        # It is what a shell gives a foreground job.
        start_new_session=True,
    )
    try:
        announced = supervisor.stderr.readline()
        port = int(announced.rsplit(":", 1)[1])

        sock = socket.create_connection(("127.0.0.1", port), timeout=30)
        with sock, sock.makefile("rw", encoding="utf-8") as stream:
            stream.write('{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}\n')
            stream.flush()
            assert '"ok": true' in stream.readline()

            os.killpg(os.getpgid(supervisor.pid), signal.SIGINT)
            assert supervisor.wait(timeout=30) == EXIT_OK
    finally:
        if supervisor.poll() is None:  # pragma: no cover - only if the wait above failed
            supervisor.kill()
        remains = supervisor.stderr.read()
        supervisor.stderr.close()

    # Nothing died of the signal itself. A child that took the terminal's SIGINT
    # would leave its traceback here, on the log channel its parent drains.
    assert "KeyboardInterrupt" not in remains

    hops = _supervisor_log(log)
    # Each verb, and the answer that says it was heard by something still there.
    assert ("super", "agent", "shutdown") in hops
    assert ("agent", "super", {"bye": True}) in hops
    assert ("super", "gate", "end_session") in hops
    assert ("gate", "super", "ended") in hops
    assert ("super", "gate", "shutdown") in hops
    assert ("gate", "super", "bye") in hops
    # And in that order: the runtime stops before the grant it was using is
    # revoked, and the gateway is stopped only after both.
    assert hops.index(("agent", "super", {"bye": True})) < hops.index(("super", "gate", "end_session"))
    assert hops.index(("gate", "super", "ended")) < hops.index(("super", "gate", "shutdown"))


class _DrainTransport(ScriptedTransport):
    """Counts reads, so a drain that carried on can be told from one that stopped.

    Signalled by counting rather than by raising: the drain catches everything,
    on the grounds that a broken pipe on the way out has nothing left to say —
    so a double that raised would be indistinguishable from one that ended.
    """

    def __init__(self, responses):
        super().__init__(responses)
        self.reads = 0

    def receive(self):
        self.reads += 1
        return self.responses.pop(0) if self.responses else None


def test_teardown_stops_reading_at_the_first_thing_it_cannot_answer():
    """A fatal session must not leave the supervisor reading its own client.

    On the way out the supervisor reads what is left of its stdin, so the
    client's last log entries reach the writer before it goes. After a *fatal*
    it reaches that read having already left the request loop, while the client
    is still working through its own shutdown — so the next frame it sees is a
    request, and the client is blocked waiting for the answer.

    Reading on would hold this pipe open while the client held its own, and
    neither would move. Both processes then sit in a pipe read until something
    outside kills them, which is the opposite of the orderly teardown an
    unrecoverable error is supposed to produce.
    """
    import semagentic.supervisor.server as server_mod

    written = []
    original, server_mod.write_entry = server_mod.write_entry, written.append
    entry = {"from": "super", "to": "cli", "status": "receive", "message": {"rid": 1}}
    transport = _DrainTransport(
        [
            {"method": "log", "params": {"entry": entry}},
            {"rid": 9, "method": "shutdown", "params": {}},
        ]
    )
    try:
        Supervisor(
            RecordingBackend(), transport=transport, gateway=RecordingGateway()
        )._drain_client_logs()
    finally:
        server_mod.write_entry = original

    assert written == [entry], "the client's last entry did not reach the writer"
    assert transport.reads == 2, (
        "the drain should read the entry, then the request that ends it, and stop; "
        f"it read {transport.reads} times"
    )


# -- 4. a session is registered before it can call -------------------------

def test_the_session_is_registered_before_the_runtime_starts():
    """The ordering constraint from architecture §3.5, step 3.

    Reversed, the runtime's first tool call reaches a gateway that has never
    heard of its session and is correctly refused — a race that presents as a
    permissions bug rather than a startup bug.
    """
    gateway = RecordingGateway()
    backend = RecordingBackend()
    order = []
    gateway.events = order
    backend.events = order

    _serve(backend, gateway, [{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}])

    assert order.index("register") < order.index("start_session")


def test_a_session_that_fails_to_start_leaves_no_live_grant():
    # The grant is minted before the runtime starts, so the failure path has to
    # revoke it. Otherwise a session that never existed keeps a usable token.
    gateway = RecordingGateway()
    _serve(
        RecordingBackend(start_error=SecretStoreError("keychain access failed")),
        gateway,
        [{"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}}],
    )

    assert "register" in gateway.events
    assert "end" in gateway.events


def test_a_recoverably_failed_start_revokes_before_serving_anything_else():
    """The one exit path that nothing else covers.

    A start that fails unrecoverably is revoked by the fatal handler, and one
    that unwinds out of ``serve`` is revoked by its ``finally``. A *recoverable*
    failure gets neither: the supervisor reports it and keeps serving. Revoking
    only on the way out would leave the gateway holding a credential for a
    session that does not exist, for as long as the user keeps typing.

    So the assertion is about ordering against later work, not about the grant
    being gone by the end — which would pass either way.
    """
    gateway = RecordingGateway()
    backend = RecordingBackend(start_error=ProviderError("provider unreachable"))
    order = []
    gateway.events = order
    backend.events = order

    code = _serve(
        backend,
        gateway,
        [
            {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
            {"rid": 2, "method": "status"},
            {"rid": 3, "method": "shutdown"},
        ],
    )

    assert code == EXIT_OK, "a recoverable failure must not end the session"
    assert "end" in order, "the failed start left a live grant behind"
    assert order.index("end") < order.index("status"), (
        "the grant outlived the failed start and was still live while the "
        "supervisor served the next request"
    )


def test_every_session_gets_its_own_identity():
    from semagentic.supervisor import mint_session_id, mint_session_token

    assert mint_session_id() != mint_session_id()
    assert mint_session_token() != mint_session_token()
    # Long enough that guessing is not an attack the gateway has to survive.
    assert len(mint_session_token()) >= 32


# -- the seam itself --------------------------------------------------------

def test_the_backend_and_the_runtime_agree_on_one_verb_set():
    """The supervisor/runtime seam has one method set.

    The backend and the runtime behind it speak the same method set. When that
    stops being true the container backend is no longer a transport boundary —
    it is a second implementation of session logic, and the golden transcript
    stops proving anything about it.

    The verbs are the abstract methods specifically. A backend may also carry
    concrete hooks describing where it puts its runtime — where the gateway has
    to listen, say — and those are configuration the supervisor reads, not
    something the runtime is ever asked.
    """
    verbs = set(SandboxBackend.__abstractmethods__)
    assert verbs == {
        "start_session",
        "run_turn",
        "stop_session",
        "clear_history",
        "update_config",
        "status",
        "list_models",
    }

    for owner in (ContainerSandboxBackend, RuntimeServer):
        missing = [v for v in verbs if not callable(getattr(owner, v, None))]
        assert missing == [], f"{owner.__name__} is missing {missing}"

    # Same shape, not just the same names: the concrete backend has to satisfy
    # the abstract contract the supervisor calls.
    for verb in verbs:
        assert (
            inspect.signature(getattr(SandboxBackend, verb)).parameters.keys()
            == inspect.signature(getattr(ContainerSandboxBackend, verb)).parameters.keys()
        ), f"backend contract and implementation disagree on the signature of {verb}"
