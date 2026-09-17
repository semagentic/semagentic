"""A turn id on every message, and the two reasons one may be absent.

``rid`` ties a message to the turn that caused it. A null one is normally an id
dropped at a boundary: the message detaches from the work that produced it and
files itself under the log's no-rid group, where nothing explains why it exists.

Two reasons make a null genuinely correct, and only two:

* **Belongs to no turn.** The work is real, but no turn caused it — a process
  recording its own death, or a teardown that runs before any request arrived.
* **Unknowable.** A frame arrived that could not be parsed, so the id it carried
  cannot be recovered. Inventing one would be a lie, and dropping the reply
  would leave the sender waiting for an answer that never comes.

Anything else is a bug, so the list is pinned here rather than left to review. A
null reaches the wire two ways — written as a literal, or admitted by a
signature that types ``rid`` as optional — and both are checked, because fixing
only the literals would leave the other door open.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from support import log_into  # noqa: E402

import semagentic.logger as logger_mod  # noqa: E402

# The work is real; no turn caused it.
BELONGS_TO_NO_TURN = {
    # A process recording its own unrecoverable failure. It is not a hop and
    # not part of a turn, which is also why `from` and `to` are the same.
    ("semagentic/logger.py", "log_fatal"),
    # Teardown that runs before any request arrived, because the client died
    # during startup. There is no turn to attribute it to.
    ("semagentic/supervisor/backends.py", "stop_session"),
    # The same teardown, one level up, and the same reason. It is handed the
    # last rid the client seam took, and a supervisor torn down before any
    # client asked it anything has none — which is the truthful answer rather
    # than a missing one. The annotation says so; the call below it is the one
    # already excused above.
    ("semagentic/supervisor/session.py", "teardown"),
    # A child supervisor binds its root-service calls to the pass it is
    # running. Before its first pass it is running none: the calls the
    # ``configure`` step makes to stand the session up belong to no turn, and
    # the None is what says so rather than a first pass's id claiming them.
    ("semagentic/supervisor/root_link.py", "set_rid"),
}

# The id existed, and cannot be recovered.
UNKNOWABLE = {
    # Each of these answers a frame that would not parse. The id was inside it.
    ("semagentic/gateway/worker.py", "_serve_frame"),
    ("semagentic/gateway/worker.py", "main"),
    ("semagentic/runtime/__main__.py", "main"),
    ("semagentic/supervisor/dispatcher.py", "_read_from"),
}

ALLOWED = BELONGS_TO_NO_TURN | UNKNOWABLE


def _enclosing(node: ast.AST, name: str | None = None):
    """Walk the tree, carrying the name of the function each node sits in."""
    for child in ast.iter_child_nodes(node):
        current = (
            child.name
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            else name
        )
        yield child, current
        yield from _enclosing(child, current)


def _admits_none(annotation: ast.AST | None) -> bool:
    if annotation is None:
        return False
    rendered = ast.unparse(annotation)
    return rendered.startswith("Optional") or "None" in rendered


def _sites() -> set[tuple[str, str]]:
    """Every place a null ``rid`` can reach the wire, as (file, function)."""
    found: set[tuple[str, str]] = set()
    for path in sorted((REPO_ROOT / "semagentic").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

        for node, function in _enclosing(tree):
            # Written as a literal: {"rid": None, ...}
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value == "rid"
                        and isinstance(value, ast.Constant)
                        and value.value is None
                    ):
                        found.add((rel, function or "<module>"))

            # Admitted by a signature: def f(..., rid: Optional[int])
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in node.args.args + node.args.kwonlyargs:
                    if arg.arg == "rid" and _admits_none(arg.annotation):
                        found.add((rel, node.name))

    return found


def test_no_other_site_admits_a_null_turn_id():
    unexplained = sorted(_sites() - ALLOWED)
    assert unexplained == [], (
        "a null rid detaches a message from the turn that caused it; these "
        "sites allow one without a reason above: "
        + ", ".join(f"{path}::{function}" for path, function in unexplained)
    )


def test_every_permitted_site_still_exists():
    """An allowlist outlives what it excused unless something checks.

    A stale entry is worse than none: it goes on granting permission to a place
    that no longer needs it, and quietly covers the next thing to take that name.
    """
    stale = sorted(ALLOWED - _sites())
    assert stale == [], (
        "these no longer produce a null rid and should leave the list: "
        + ", ".join(f"{path}::{function}" for path, function in stale)
    )


def test_the_fatal_entry_writes_its_null_rather_than_omitting_it(monkeypatch, tmp_path):
    """Absent because it belongs to no turn, not absent because nobody set it.

    A missing key leaves a reader to guess which of those it is looking at, and
    the two mean opposite things about whether something went wrong.
    """
    logger = importlib.reload(logger_mod)
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_fatal("gate", "keychain access failed: MAC check failed")

    message = json.loads(log_path.read_text(encoding="utf-8").strip())["message"]
    assert "rid" in message, "the fatal entry omitted its rid instead of nulling it"
    assert message["rid"] is None
