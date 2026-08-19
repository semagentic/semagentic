"""Filesystem path guard — scopes file tools to the agent's workspace.

File tools (Read/Write/Edit/Ls/Glob/Grep) route paths through
``WorkspacePath.check`` so a tool can't read or write outside the workspace the
supervisor gave this node.

One directory inside the workspace is reserved: ``spec/``, which holds what the
node *is* — the spec and prompt the supervisor wrote there for it to read. It is
readable like anything else and rejected for writes, so a node does not rewrite
its own objective while carrying it out. Everything else in the workspace,
including its ``state/`` and its mailboxes, is ordinary.
"""

from __future__ import annotations

import os
from pathlib import Path

from .errors import SandboxError

# The one directory in a workspace a file tool may read and not write. Its
# layout is :mod:`semagentic.graph.layout`, which imports this name rather than
# repeating it, so the guard and the layout cannot disagree about which
# directory is meant.
RESERVED_DIR = "spec"


class WorkspacePath:
    # Process-wide workspace root, set once when the session starts, from the
    # folder the supervisor assigned this agent.
    root: Path = Path.cwd()

    @classmethod
    def set_root(cls, root: str | os.PathLike) -> None:
        cls.root = Path(root).resolve()

    @classmethod
    def check(cls, raw_path: str, *, for_write: bool = False) -> Path:
        """Resolve ``raw_path`` and confirm it stays inside the sandbox root.

        Relative paths resolve against the sandbox root. Returns the
        resolved absolute path; raises ``SandboxError`` on escape.
        """
        p = Path(raw_path)
        if not p.is_absolute():
            p = cls.root / p
        # Resolve symlinks/.. without requiring the file to exist.
        resolved = Path(os.path.normpath(p))
        try:
            resolved = resolved.resolve()
        except (OSError, RuntimeError):
            resolved = Path(os.path.normpath(p))

        root = cls.root.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            raise SandboxError(
                f"path escapes the working directory sandbox: {raw_path} "
                f"(resolved to {resolved}, root is {root})"
            )

        if for_write:
            try:
                rel = resolved.relative_to(root)
                if rel.parts and rel.parts[0] == RESERVED_DIR:
                    raise SandboxError(
                        f"{RESERVED_DIR}/ is reserved and rejected for writes"
                    )
            except ValueError:
                pass
        return resolved

    @classmethod
    def display(cls, path: Path) -> str:
        """Render a path relative to root when possible (nicer output)."""
        try:
            return str(path.resolve().relative_to(cls.root.resolve()))
        except ValueError:
            return str(path)
