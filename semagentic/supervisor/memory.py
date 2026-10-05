"""The supervisor's seam onto the install's settings.

The settings themselves live in :mod:`semagentic.system_settings`, which is
outside this package on purpose: the logger reads the log's path from it and
runs in every process, including the sandboxed runtime, so a settings module
here would pull the supervisor into the sandbox image behind it.

Two operations are added here, both of them the supervisor's: loading the file
at the entry point, and applying what a client saved without a restart.

There is nothing here to *remember*. Which node runs is the user's graph to say,
per run, so the file holds settings and only settings.
"""

from __future__ import annotations

from ..home import project_root, semagentic_home, set_project  # noqa: F401  (re-exported)
from ..system_settings import (  # noqa: F401  (re-exported)
    SystemSettings,
    config_path,
    known_field_names,
    load,
    save,
    set_system_settings,
    system_dir,
    system_settings,
)


def load_system_settings() -> SystemSettings:
    """Read the install's settings into this process.

    Called once at an entry point, before anything resolves a path or an
    interval against them, so every reader in this process gets one answer.
    """
    settings = load()
    set_system_settings(settings)
    return settings


def apply_system_settings(settings: SystemSettings) -> SystemSettings:
    """Write settings to the file and make this process run with them.

    Written first, so a client is told a setting took only once it is on disk.
    Applied second, so this process does not keep answering with the old value
    until it restarts.
    """
    save(settings)
    set_system_settings(settings)
    return settings
