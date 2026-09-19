"""Two kinds of error, and only two.

Known errors are declared in ``runtime/errors.py`` and carry a ``recoverable``
flag. Unknown errors are everything else and are always unrecoverable. Both
unrecoverable paths end identically: ``fatal: True`` in the log, children torn
down, the creating process told, and a distinct exit code.

The tests here pin the parts that are easy to regress by accident -- a broad
``except Exception`` reintroduced somewhere hot, or a ``fatal`` field that goes
back to carrying a category string.
"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from support import log_into  # noqa: E402

import semagentic.logger as logger_mod  # noqa: E402
from semagentic.runtime import errors as errors_mod  # noqa: E402
from semagentic.runtime.errors import (  # noqa: E402
    EXIT_ERROR,
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    FatalError,
    GatewayClientError,
    ProviderError,
    SecretStoreError,
    ToolError,
)

# Modules where a bare `except Exception` is legitimate: shutdown and teardown
# paths, which must not throw, and the logging path, which must never turn a
# failure into a second failure. Everything else must classify what it catches.
#
# The drain belongs here for a reason particular to it: it is a thread reading a
# dead child's pipe, so the failures it meets are the child's, already reported
# by whoever is tearing it down. Raising would end the supervisor over an error
# that has an owner elsewhere.
NO_THROW_PATHS = {
    "semagentic/logger.py",
    "semagentic/supervisor/gateway_process.py",
    "semagentic/supervisor/launcher.py",
    "semagentic/supervisor/log_drain.py",
    "semagentic/supervisor/transport.py",
}

# The fatal boundaries. These are *supposed* to catch everything, because
# catching an unknown error is precisely their job. There is one per process:
# each is where that process reports what it could not classify and ends.
# The supervisor has three files here rather than one, and they differ.
# ``dispatcher.py`` holds the boundary proper — the dispatch, where an error
# nobody classified ends the session — and the dropping of a connection a newer
# one displaced, where how it goes is not worth an error. ``session.py`` keeps
# the teardown paths, which must not mask the failure they are unwinding from.
# ``server.py`` keeps the process's own: an attachment thread whose exception
# would otherwise be lost with it.
FATAL_BOUNDARIES = {
    "semagentic/relay/__main__.py",
    "semagentic/supervisor/worker.py",
    "semagentic/supervisor/server.py",
    "semagentic/supervisor/dispatcher.py",
    "semagentic/supervisor/session.py",
    "semagentic/gateway/worker.py",
    "semagentic/runtime/__main__.py",
}

# Adapter boundaries: the try body is a single call into third-party code that
# raises whatever its platform layer produces, with no enumerable list. Breadth
# is safe here only because nothing of ours runs inside the try, so it cannot
# swallow one of our own bugs. Adding to this set means checking that property.
#
# ``runtime/nodes.py`` is here for a function node: importing that node's module
# and calling its entrypoint runs code this project did not write, and the two
# handlers there wrap exactly those two calls and nothing else. A failure in
# either is that node failing, which the graph reports, rather than the runtime
# reaching a state nobody reasoned about.
FOREIGN_CALL_BOUNDARIES = {
    "semagentic/secrets.py",
    "semagentic/runtime/nodes.py",
}


def test_every_known_error_declares_its_recoverability():
    for name, obj in vars(errors_mod).items():
        if not isinstance(obj, type) or not issubclass(obj, EigenError):
            continue
        assert isinstance(obj.recoverable, bool), f"{name}.recoverable must be a bool"


def test_unrecoverable_is_the_default_for_a_new_error():
    class NewlyAddedError(EigenError):
        """Someone adds this and forgets to classify it."""

    # Failing safe means an orderly teardown, not silently carrying on.
    assert NewlyAddedError.recoverable is False


def test_the_recoverable_split_is_what_the_handlers_rely_on():
    assert ToolError.recoverable is True
    assert ProviderError.recoverable is True
    assert GatewayClientError.recoverable is True

    assert SecretStoreError.recoverable is False
    assert FatalError.recoverable is False
    assert errors_mod.GatewayCatalogError.recoverable is False
    assert errors_mod.ConfigError.recoverable is False


def test_exit_codes_separate_a_bad_turn_from_a_dead_session():
    assert EXIT_OK == 0
    assert EXIT_ERROR != EXIT_OK
    assert EXIT_FATAL not in (EXIT_OK, EXIT_ERROR)


# -- the fatal log entry ----------------------------------------------------

def test_log_fatal_writes_a_boolean_fatal_and_the_error_text(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "log.jsonl"
        log_into(monkeypatch, str(Path(d)))

        logger_mod.log_fatal("super", "keychain access failed: unavailable")

        entry = json.loads(path.read_text(encoding="utf-8").strip())

    assert entry["message"]["fatal"] is True
    assert entry["message"]["error"] == "keychain access failed: unavailable"
    assert entry["from"] == "super"


def test_log_fatal_cannot_raise(monkeypatch):
    # It runs on the way out of a dying process; a throw here would replace the
    # real cause with a logging error.
    def explode(*_a, **_kw):
        raise OSError("disk gone")

    # Patch the logger's own seam, not `os.open` — `logger_mod.os` is the global
    # os module, so patching through it also breaks unrelated file work such as
    # tempdir cleanup.
    monkeypatch.setenv("LOG_OUTPUT_TYPE", "file")
    monkeypatch.setattr(logger_mod, "process_log_path", explode)

    logger_mod.log_fatal("gate", "anything")


# -- no broad handlers outside the places that earn them --------------------

def _broad_handlers(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        t = node.type
        if t is None:  # bare `except:`
            lines.append(node.lineno)
        elif isinstance(t, ast.Name) and t.id in {"Exception", "BaseException"}:
            lines.append(node.lineno)
    return lines


def test_broad_handlers_only_exist_where_they_are_justified():
    allowed = NO_THROW_PATHS | FATAL_BOUNDARIES | FOREIGN_CALL_BOUNDARIES
    offenders = []
    for path in sorted((REPO_ROOT / "semagentic").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in allowed:
            continue
        for lineno in _broad_handlers(path):
            offenders.append(f"{rel}:{lineno}")

    assert offenders == [], (
        "a broad handler turns an unknown error into a known one and lets the "
        "process continue in a state nobody reasoned about: " + ", ".join(offenders)
    )


def test_the_agent_loop_does_not_swallow_unknown_tool_failures():
    # This one was the worst offender: it fed "tool X crashed: <internals>"
    # back to the model and kept looping.
    agent = REPO_ROOT / "semagentic" / "runtime" / "agent.py"
    assert _broad_handlers(agent) == []


def test_no_wire_message_carries_a_stringified_fatal():
    # `fatal` is a boolean everywhere. A category string tells the user nothing
    # that `error` does not already say.
    offenders = []
    for path in sorted((REPO_ROOT / "semagentic").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if '"fatal": "' in text or "'fatal': '" in text:
            offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == []


if __name__ == "__main__":
    test_every_known_error_declares_its_recoverability()
    test_unrecoverable_is_the_default_for_a_new_error()
    test_the_recoverable_split_is_what_the_handlers_rely_on()
    test_exit_codes_separate_a_bad_turn_from_a_dead_session()
    test_broad_handlers_only_exist_where_they_are_justified()
    test_the_agent_loop_does_not_swallow_unknown_tool_failures()
    test_no_wire_message_carries_a_stringified_fatal()
    print("all tests passed")
