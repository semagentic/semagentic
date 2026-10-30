"""Every error the package raises names where it was raised, and keeps that name across processes."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from semagentic.runtime import errors
from semagentic.runtime.errors import EigenError, ReportedError, error_code, reply_code
from semagentic.supervisor.backends import ContainerSandboxBackend

PACKAGE = Path(__file__).resolve().parents[1] / "semagentic"

# A tool's error goes back to the model as a tool result, not to a person.
_UNCODED = {"ToolError", "SandboxError"}

# The calls a raise may take its code from instead of a literal: the error it
# wraps, or the reply it was rebuilt from.
_PASSED_ON = {"error_code", "reply_code"}

_CODE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)+$")


def _error_classes() -> set:
    return {
        name for name, value in vars(errors).items()
        if isinstance(value, type) and issubclass(value, EigenError)
    } | _subclasses_elsewhere()


def _subclasses_elsewhere() -> set:
    found = {"EigenError"}
    trees = [ast.parse(path.read_text(encoding="utf-8")) for path in PACKAGE.rglob("*.py")]
    grew = True
    while grew:
        grew = False
        for tree in trees:
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name not in found:
                    bases = {getattr(b, "id", getattr(b, "attr", None)) for b in node.bases}
                    if bases & found:
                        found.add(node.name)
                        grew = True
    return found


def _raises():
    classes = _error_classes() - _UNCODED - {"WorkflowRefused"}
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                func = node.exc.func
                name = getattr(func, "id", getattr(func, "attr", None))
                if name in classes:
                    yield f"{path.relative_to(PACKAGE.parent)}:{node.lineno}", node.exc


def test_every_error_raised_names_where_it_was_raised():
    missing, malformed = [], []
    for where, call in _raises():
        code = next((k.value for k in call.keywords if k.arg == "code"), None)
        if code is None:
            missing.append(where)
        elif isinstance(code, ast.Constant):
            if not isinstance(code.value, str) or not _CODE.match(code.value):
                malformed.append(f"{where}: {code.value!r}")
        elif not (isinstance(code, ast.Call) and getattr(code.func, "id", None) in _PASSED_ON):
            malformed.append(f"{where}: code is neither a literal nor passed on")

    assert missing == []
    assert malformed == []


# What sends an error reply, each taking the code it carries as a keyword.
_REPLIERS = {"send_error", "_fatal", "_emit_fatal"}


def _trees():
    for path in sorted(PACKAGE.rglob("*.py")):
        yield path.relative_to(PACKAGE.parent), ast.parse(path.read_text(encoding="utf-8"))


def test_every_error_reply_written_out_carries_a_code():
    missing = []
    for where, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
                if {"ok", "error"} <= keys and "code" not in keys:
                    missing.append(f"{where}:{node.lineno}")

    assert missing == []


def test_every_error_reply_sent_names_its_code():
    missing = []
    for where, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", None))
                if name in _REPLIERS and not any(k.arg == "code" for k in node.keywords):
                    missing.append(f"{where}:{node.lineno}")

    assert missing == []


def test_an_error_rebuilt_from_a_reply_keeps_the_code_it_arrived_with():
    backend = ContainerSandboxBackend.__new__(ContainerSandboxBackend)
    backend._runtime_ended = False

    try:
        backend._raise_for_status({"ok": False, "error": "no such model", "code": "providers.openai.no_model"})
    except ReportedError as error:
        assert error_code(error) == "providers.openai.no_model"
    else:
        raise AssertionError("a failed reply was not raised")


def test_a_reply_without_a_code_and_an_error_from_elsewhere_have_none():
    assert reply_code({"ok": False, "error": "x"}) == ""
    assert reply_code({"ok": False, "error": "x", "code": 7}) == ""
    assert error_code(ValueError("x")) == ""
    assert error_code(EigenError("x")) == ""
