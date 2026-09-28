"""Boundary tests: only credential-owning processes may read the OS keychain.

Architecture §4.1 -- "a secret's blast radius is exactly the set of processes
that can read it" -- and the §4.2 table, which says the search and SaaS keys are
"Loaded by: gateway process" and "Never seen by: agent runtime, client".

That is a claim about processes, so it is tested three ways, because no single
one of them is sufficient:

* statically, so a new reader anywhere in the package is caught at review time;
* by import graph in a live process, so a *transitive* pull-in is caught even
  when no file names ``semagentic.secrets`` directly;
* behaviourally, by driving a real credentialed tool call and proving the
  keychain was untouched in this process while the work still happened.

A positive control asserts the gateway worker really does load the store, so
these tests cannot all pass by the capability having quietly disappeared.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.runtime.agent import Agent, ToolResultEvent  # noqa: E402
from semagentic.runtime.gateway_catalog import GatewayToolCatalog  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    ContentBlockStop,
    MessageStart,
    MessageStop,
    Provider,
    ProviderKind,
    ToolUseDelta,
    ToolUseStart,
    Usage,
)
from semagentic.runtime.tools import ToolRegistry  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from support import RunningGateway  # noqa: E402

SECRET_STORE = "semagentic.secrets"

# The only modules allowed to reach the keychain. Gateway readers hold model
# and tool-provider keys; the relay reader holds channel-provider keys. Adding
# to this list is a security decision, not a refactor -- it widens a secret's
# blast radius by one process.
ALLOWED_SECRET_READERS = {
    "semagentic/gateway/search.py",
    "semagentic/gateway/worker.py",
    "semagentic/relay/relay.py",
}


# -- 1. static: who names the secret store ---------------------------------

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


def test_only_credential_owning_processes_may_import_the_secret_store():
    readers = set()
    for path in sorted((REPO_ROOT / "semagentic").rglob("*.py")):
        if SECRET_STORE in _import_targets(path):
            readers.add(path.relative_to(REPO_ROOT).as_posix())

    assert readers == ALLOWED_SECRET_READERS, (
        "the set of modules that can read the keychain changed; every entry "
        "must run only in a credential-owning process"
    )


def test_runtime_package_has_no_import_path_to_the_secret_store():
    # Stronger than the check above for the runtime specifically: it may not
    # even reach the gateway-side modules that do the reading, because those
    # would ship inside the sandbox image once the runtime is containerized.
    forbidden = {
        SECRET_STORE,
        "semagentic.gateway.search",
        "semagentic.gateway.web",
        "semagentic.gateway.worker",
    }
    offenders = []
    for path in sorted((REPO_ROOT / "semagentic" / "runtime").rglob("*.py")):
        for target in _import_targets(path):
            if target in forbidden:
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()} -> {target}")

    assert offenders == [], (
        "the agent runtime must not be able to reach the keychain: " + "; ".join(offenders)
    )


# -- 2. import graph: what each process actually loads ----------------------

def _probe(source: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", source],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )


def test_supervisor_process_never_loads_the_secret_store():
    # Catches a transitive pull-in that no single file's imports reveal.
    proc = _probe(
        "import sys\n"
        "import semagentic.root.server\n"
        "import semagentic.runtime.server\n"
        "import semagentic.supervisor.gateway_process\n"
        "assert 'semagentic.secrets' not in sys.modules, "
        "'the supervisor process loaded the secret store'\n"
    )
    assert proc.returncode == 0, proc.stderr


def test_client_process_never_loads_the_secret_store():
    """The protocol half of the seam pulls in nothing that reads a secret.

    The client this project serves is the browser dashboard, which could not
    load a Python secret store if it tried. What is checked here is the Python
    end of the same seam — ``tests/supervisor_client.py``, which the suite
    drives a real supervisor with — because a keychain import reaching it would
    reach whatever grows from it.
    """
    proc = _probe(
        "import sys\n"
        "sys.path.insert(0, 'tests')\n"
        "import supervisor_client\n"
        "assert 'semagentic.secrets' not in sys.modules, "
        "'the client process loaded the secret store'\n"
    )
    assert proc.returncode == 0, proc.stderr


def test_gateway_worker_process_does_load_the_secret_store():
    # Positive control. Without it, the tests above would keep passing if the
    # keychain read were removed from the product entirely.
    proc = _probe(
        "import sys\n"
        "import semagentic.gateway.worker\n"
        "assert 'semagentic.secrets' in sys.modules, "
        "'the gateway worker no longer owns the secret store'\n"
    )
    assert proc.returncode == 0, proc.stderr


# -- 3. behavioural: a live credentialed tool call --------------------------

class TripwireSecret(secrets_mod.Secret):
    """A secret backend that must never be touched in this process.

    Records every access *and* raises, so the test fails whether or not the
    caller swallows the exception -- the agent loop deliberately catches broad
    exceptions from tools, which would otherwise hide the violation.
    """

    def __init__(self):
        self.accesses: list[tuple[str, str]] = []

    def _trip(self, op: str, secret_name: str):
        self.accesses.append((op, secret_name))
        raise AssertionError(
            f"the runtime process tried to {op} secret {secret_name!r}; only "
            f"the gateway process may touch the keychain"
        )

    def get(self, secret_name: str):
        self._trip("read", secret_name)

    def set(self, secret_name: str, value: str) -> None:
        self._trip("write", secret_name)

    def delete(self, secret_name: str) -> None:
        self._trip("delete", secret_name)


class ScriptedProvider(Provider):
    kind = ProviderKind.OLLAMA

    def __init__(self, turns):
        self._turns = list(turns)
        self._i = 0

    def stream(self, req, rid: int):
        turn = self._turns[self._i]
        self._i += 1
        for ev in turn:
            yield ev


def test_credentialed_tool_call_reads_no_secret_in_the_runtime_process():
    """The whole point, end to end.

    The runtime dispatches a WebSearch call and the tripwire stays clean, so
    nothing on the runtime's side of the call reached for a secret. The query is
    empty so the worker rejects it before reading a key: the worker's store is
    the real keychain, which a test cannot unlock.
    """
    tripwire = TripwireSecret()
    original = secrets_mod.active_secret_backend()
    secrets_mod.configure_secret_backend(tripwire)

    turns = [
        [
            MessageStart(model="fake"),
            ToolUseStart(id="t1", name="WebSearch"),
            ToolUseDelta(partial_json='{"query":"","max_results":1}'),
            ContentBlockStop(),
            MessageStop(stop_reason="tool_use", usage=Usage()),
        ],
        [
            MessageStart(model="fake"),
            MessageStop(stop_reason="end_turn", usage=Usage()),
        ],
    ]

    try:
        with tempfile.TemporaryDirectory() as d:
            WorkspacePath.set_root(d)
            gw = RunningGateway()
            catalog = GatewayToolCatalog.fetch(gw.link, rid=1)

            agent = Agent(
                provider=ScriptedProvider(turns),
                registry=ToolRegistry.default(),
                gateway_catalog=catalog,
                gateway_link=gw.link,
                system="test",
                model="fake",
                permissions="auto",
                approver=lambda _rid, _n, _i: True,
            )
            try:
                events = list(agent.run(1, "search web"))
            finally:
                gw.close(rid=0)

        results = [e for e in events if isinstance(e, ToolResultEvent)]
        assert results and results[0].name == "WebSearch"
        assert tripwire.accesses == []
    finally:
        secrets_mod.configure_secret_backend(original)


def test_agent_holds_no_object_that_could_read_a_secret():
    """Structural companion to the test above.

    Credentialed tools reach the runtime as descriptors, which have no ``call``.
    There is no object in the agent's possession to invoke, so the boundary does
    not depend on ``_dispatch`` choosing the right branch.
    """
    gw = RunningGateway()
    try:
        catalog = GatewayToolCatalog.fetch(gw.link, rid=1)
        for name in catalog.names():
            descriptor = catalog.get(name)
            assert not hasattr(descriptor, "call")
            assert not hasattr(descriptor, "call_multimodal")
        # And the workspace registry never carries a credentialed tool.
        workspace = ToolRegistry.default()
        for name in catalog.names():
            assert workspace.get(name) is None
    finally:
        gw.close(rid=0)


if __name__ == "__main__":
    test_only_the_gateway_may_import_the_secret_store()
    test_runtime_package_has_no_import_path_to_the_secret_store()
    test_supervisor_process_never_loads_the_secret_store()
    test_client_process_never_loads_the_secret_store()
    test_gateway_worker_process_does_load_the_secret_store()
    test_credentialed_tool_call_reads_no_secret_in_the_runtime_process()
    test_agent_holds_no_object_that_could_read_a_secret()
    print("all tests passed")
