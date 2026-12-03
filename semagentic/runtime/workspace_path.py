"""Filesystem path guard — scopes file tools to what the supervisor mounted.

File tools (ReadFiles/WriteFiles/Edit/ListFiles/Glob/Grep) route paths through
``WorkspacePath.check`` so a tool can't read or write outside what this node was
given.

The task's workspace is read-write. Each published folder it reads at
``/published/<task>`` is read-only. A task that publishes has one more root at
``/publish``, which holds what it has published. File tools only read it: the
``PublishFiles`` tool is what puts a file there.

One directory inside the workspace is reserved: ``spec/``, which holds what the
node *is* — the spec and prompt the supervisor wrote there for it to read. It is
readable like anything else and rejected for writes, so a node does not rewrite
its own objective while carrying it out. Everything else in the workspace,
including its ``scratch/`` and its mailboxes, is ordinary.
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

    # The read-only published folders this node reads, by the task that
    # publishes each. Empty for a node that reads none.
    published: Dict[str, Path] = {}

    # The folder this node publishes in, or ``None`` for a node that does not
    # publish. Read-only to file tools; ``PublishFiles`` writes it.
    publish: Optional[Path] = None

    @classmethod
    def set_root(cls, root: str | os.PathLike) -> None:
        cls.root = Path(root).resolve()

    @classmethod
    def set_published(cls, published: Optional[Dict[str, str]]) -> None:
        """Set this session's read-only published folders."""
        cls.published = {task: Path(path).resolve() for task, path in (published or {}).items()}

    @classmethod
    def set_publish(cls, publish: Optional[str | os.PathLike]) -> None:
        """Set this session's optional publishing folder."""
        cls.publish = Path(publish).resolve() if publish else None

    @classmethod
    def check(cls, raw_path: str, *, for_write: bool = False) -> Path:
        """Resolve ``raw_path`` and confirm it stays inside a root this node has.

        Relative paths resolve against the workspace root, which is where the
        node works. Returns the resolved absolute path; raises ``SandboxError``
        when the path is outside those roots or a write targets a read-only root.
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
                if for_write:
                    raise SandboxError(
                        f"{cls.publish} holds what this node has published and is read-only "
                        f"to file tools: {raw_path}"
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
            roots = [root, *([cls.publish] if cls.publish is not None else []),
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
