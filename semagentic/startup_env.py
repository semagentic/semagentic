"""Helpers for loading local startup environment files.

This module intentionally uses only the standard library so it can run before
the rest of the application imports anything that may depend on secrets.
"""

from __future__ import annotations

import os
from pathlib import Path


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        values[key] = value
    return values


def load_env_file(path: Path, *, override: bool = False) -> bool:
    """Load key/value pairs from ``path`` into ``os.environ``.

    Returns ``True`` when the file exists and was parsed, otherwise ``False``.
    Existing environment values win unless ``override`` is set.
    """
    if not path.is_file():
        return False

    for key, value in parse_env_file(path).items():
        if override or key not in os.environ:
            os.environ[key] = value
    return True


def load_local_env_file(
    filename: str = ".env.local",
    *,
    cwd: str | Path | None = None,
    override: bool = False,
) -> bool:
    base = Path(cwd) if cwd is not None else Path.cwd()
    return load_env_file(base / filename, override=override)