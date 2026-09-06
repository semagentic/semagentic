"""Reading a local ``KEY=value`` file.

Parsing only, and nothing here puts a value in the environment. The one file
this reads is ``.secrets.local``, whose names
``tools/import_secrets_to_os_keychain.py`` copies into the OS keychain — which
is where a secret lives, and the reason it is read once by a tool rather than
at every startup. Settings are not read this way at all: they are in
:mod:`semagentic.system_settings`.

Standard library only, so it can run before the rest of the application imports
anything that may depend on secrets.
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
