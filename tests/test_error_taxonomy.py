"""Every custom error lives in ``semagentic/runtime/errors.py``.

One module owns the taxonomy, so a caller can catch ``EigenError`` and know it
has covered everything the package raises on purpose. An exception defined
elsewhere is invisible to that contract: it escapes ``except EigenError`` and
reaches the CLI as an unhandled traceback.
"""

from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime import errors as errors_mod  # noqa: E402

ERRORS_MODULE = "semagentic/runtime/errors.py"

# Stand-ins for a third-party library's types, defined in an ``except
# ImportError`` fallback so ``except KeyringError`` still parses when keyring
# is absent. They are not part of our taxonomy, and moving them would force
# errors.py to import keyring on a path the runtime loads.
THIRD_PARTY_STANDINS = {
    ("semagentic/secrets.py", "KeyringError"),
    ("semagentic/secrets.py", "NoKeyringError"),
}


def _looks_like_an_exception(node: ast.ClassDef) -> bool:
    """Name-based heuristic: a base called ``*Error``, ``*Exception``, or both."""
    for base in node.bases:
        name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
        if name.endswith("Error") or name.endswith("Exception"):
            return True
    return False


def _declared_exceptions() -> set[tuple[str, str]]:
    found = set()
    for path in sorted((REPO_ROOT / "semagentic").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _looks_like_an_exception(node):
                found.add((path.relative_to(REPO_ROOT).as_posix(), node.name))
    return found


def test_all_custom_errors_are_declared_in_the_errors_module():
    strays = {
        (path, name)
        for path, name in _declared_exceptions()
        if path != ERRORS_MODULE and (path, name) not in THIRD_PARTY_STANDINS
    }
    assert strays == set(), (
        "custom errors must live in " + ERRORS_MODULE + "; found: "
        + ", ".join(f"{name} in {path}" for path, name in sorted(strays))
    )


def test_the_errors_module_actually_declares_something():
    # Positive control: the test above passes trivially if the walk finds
    # nothing, e.g. after a rename that breaks the heuristic.
    declared = {name for path, name in _declared_exceptions() if path == ERRORS_MODULE}
    assert "EigenError" in declared
    assert "GatewayClientError" in declared
    assert "RequesterError" in declared


def test_every_error_derives_from_the_base_error():
    # A stray subclass of Exception inside errors.py would still escape
    # ``except EigenError``, so location alone is not enough.
    offenders = []
    for name, obj in vars(errors_mod).items():
        if not inspect.isclass(obj) or not issubclass(obj, BaseException):
            continue
        if obj.__module__ != errors_mod.__name__ or obj is errors_mod.EigenError:
            continue
        if not issubclass(obj, errors_mod.EigenError):
            offenders.append(name)

    assert offenders == [], (
        "these must derive from EigenError so a single except clause catches "
        "them: " + ", ".join(sorted(offenders))
    )


if __name__ == "__main__":
    test_all_custom_errors_are_declared_in_the_errors_module()
    test_the_errors_module_actually_declares_something()
    test_every_error_derives_from_the_base_error()
    print("all tests passed")
