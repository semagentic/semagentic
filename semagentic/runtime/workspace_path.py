"""Filesystem path guard — scopes file tools to what the supervisor mounted.

File tools (Read/Write/Edit/Ls/Glob/Grep) route paths through
``WorkspacePath.check`` so a tool can't read or write outside what this node was
given.

There can be several roots. The workspace is the node's own and is
read-write. The source folder — ``/src``, when the supervisor assigned one — is
read-only here because it is read-only underneath: it is bind-mounted ``ro``, so
a write the guard let through would fail at the kernel anyway. The guard refuses
it first to say why, and a node with no sources has no such root at all. Each
published folder a node reads, ``/published/<task>``, is read-only the same way.
A node that publishes has one more read-write root, ``/publish``.

One directory inside the workspace is reserved: ``spec/``, which holds what the
node *is* — the spec and prompt the supervisor wrote there for it to read. It is
readable like anything else and rejected for writes, so a node does not rewrite
its own objective while carrying it out. Everything else in the workspace,
including its ``state/`` and its mailboxes, is ordinary.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional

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

    # The read-only sources the supervisor assigned, or ``None`` for a node
    # given none. Set once beside ``root``, from the same frame.
    source: Optional[Path] = None

    # The read-only published folders this node reads, by the task that
    # publishes each. Empty for a node that reads none.
    published: Dict[str, Path] = {}

    # The read-write folder this node publishes in, or ``None`` for a node that
    # does not publish.
    publish: Optional[Path] = None

    @classmethod
    def set_root(cls, root: str | os.PathLike) -> None:
        cls.root = Path(root).resolve()

    @classmethod
    def set_source(cls, source: Optional[str | os.PathLike]) -> None:
        """Name the read-only source folder, or clear it.

        Cleared rather than left standing when there is none: this is class
        state, and a root carried over from an earlier session would be a
        directory this node was not given.
        """
        cls.source = Path(source).resolve() if source else None

    @classmethod
    def set_published(cls, published: Optional[Dict[str, str]]) -> None:
        """Name the published folders this node reads, or clear them, as :meth:`set_source` does."""
        cls.published = {task: Path(path).resolve() for task, path in (published or {}).items()}

    @classmethod
    def set_publish(cls, publish: Optional[str | os.PathLike]) -> None:
        """Name the folder this node publishes in, or clear it, as :meth:`set_source` does."""
        cls.publish = Path(publish).resolve() if publish else None

    @classmethod
    def check(cls, raw_path: str, *, for_write: bool = False) -> Path:
        """Resolve ``raw_path`` and confirm it stays inside a root this node has.

        Relative paths resolve against the workspace root, which is where the
        node works. Returns the resolved absolute path; raises ``SandboxError``
        when the path is in neither root, or is a write to the read-only one.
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
        if not _within(resolved, root):
            if cls.publish is not None and _within(resolved, cls.publish):
                return resolved
            source = cls.source
            if source is not None and _within(resolved, source):
                if for_write:
                    raise SandboxError(
                        f"{source} holds this task's sources and is mounted read-only: "
                        f"{raw_path}"
                    )
                return resolved
            for task, folder in sorted(cls.published.items()):
                if _within(resolved, folder):
                    if for_write:
                        raise SandboxError(
                            f"{folder} holds the files task '{task}' published and is mounted "
                            f"read-only: {raw_path}"
                        )
                    return resolved
            roots = [root, *([source] if source is not None else []),
                     *([cls.publish] if cls.publish is not None else []),
                     *(folder for _, folder in sorted(cls.published.items()))]
            where = f"root is {root}" if len(roots) == 1 else "roots are " + ", ".join(str(r) for r in roots)
            raise SandboxError(
                f"path escapes the working directory sandbox: {raw_path} "
                f"(resolved to {resolved}, {where})"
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


def _within(path: Path, root: Path) -> bool:
    """Whether ``path`` is ``root`` or below it, both already resolved."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
