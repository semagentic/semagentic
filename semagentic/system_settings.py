"""The settings this install runs with, and the file they live in.

One file, ``~/.semagentic/system/settings.yaml``. It survives every session
and every node, because what it records is the install rather than a run of it:
where the log goes, how often an editor saves, the global prompt every node is
given, the egress proxy this install did not start.

Three levels of configuration, and this is the middle one. A node's own config
(:class:`~semagentic.config.AgentConfig`) is per-session and goes to the
runtime. A workflow's settings (:class:`~semagentic.graph.workflow_settings`)
travel with the authored document to whatever install opens it. What is here
belongs to the machine and travels nowhere.

A reader calls :func:`system_settings` and takes the field it wants. Nothing is
copied into the environment on the way, so a value a shell set cannot be
mistaken for one this file declares.

Standard library only, apart from :mod:`semagentic.home`,
:mod:`semagentic.constants` and :mod:`semagentic.config`, none of which import
anything else in the package. The logger reads ``log_path`` from here and runs
in every process, so an import reaching into the supervisor would pull the
supervisor into the sandbox image behind it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from math import isfinite
from pathlib import Path
from typing import Optional

import yaml

from .config import CONTEXT_COMPACTION, CONTEXT_DEFAULT, context_mode
from .home import semagentic_home

_SYSTEM_DIR = "system"
_CONFIG_FILE = "settings.yaml"

DEFAULT_AUTO_SAVE_INTERVAL_SECONDS = 5.0
DEFAULT_RUN_HISTORY_LIMIT = 20
DEFAULT_CHANNEL_MESSAGE_MAX_CHARS = 8000
DEFAULT_LOG_PATH = "logs"


def system_dir() -> Path:
    return semagentic_home() / _SYSTEM_DIR


def config_path() -> Path:
    return system_dir() / _CONFIG_FILE


@dataclass
class SystemSettings:
    """What this install runs with. Every field is user-facing and editable."""

    # Instructions prepended to every agent node's prompt, on every workflow
    # this install runs. It belongs to the install rather than to a workflow
    # because it is where an operator says what holds on their machine, and a
    # workflow authored elsewhere must not be able to overrule that or carry a
    # copy of it away.
    global_system_prompt: str = ""

    # The directory for root-owned per-conversation audit logs. A relative path
    # is resolved from the install root; an absolute path is used directly.
    log_path: str = DEFAULT_LOG_PATH

    # How often an open editor checks for changed graph content and saves it.
    # An install setting because every editor connected to this supervisor
    # writes the same authored graph.
    auto_save_interval_seconds: float = DEFAULT_AUTO_SAVE_INTERVAL_SECONDS

    # How many recent runs a client keeps in its local history cache.
    workflow_run_history_limit: int = DEFAULT_RUN_HISTORY_LIMIT

    # The largest channel message the supervisor will admit to a workflow.
    # One install-wide bound because every channel enters the same workflow
    # queue and the supervisor is the process protecting that boundary.
    channel_message_max_chars: int = DEFAULT_CHANNEL_MESSAGE_MAX_CHARS

    # Whether root keeps an ended conversation's ephemeral execution directory.
    # Disabled by default: browser transcript/history is retained separately,
    # and audit logs live outside the execution root.
    retain_conversation: bool = False

    # What is done with a conversation that outgrows the model's context
    # window. It is the same choice as ``AgentConfig.context_management``, and
    # that field is where it takes effect: the editor writes this value into
    # every node's config as it saves. One answer per install, because a
    # workflow whose nodes disagreed about it would compact some conversations
    # and drop others with nothing to say which was intended.
    history_policy: str = CONTEXT_COMPACTION

    # An organisation's egress proxy, which this install did **not** start.
    # Setting it stops semagentic starting or configuring one of its own: no
    # proxy container, no session networks, and no allowlist enforced here. What
    # a node may reach is then whatever that proxy allows, so a workflow's own
    # allowlist has no effect while this is set.
    egress_proxy_url: str = ""

    # Whether the gateway's OS keychain holds any non-blank secret, as of the
    # last time the "Manage secrets" dialog wrote to it. Computed by the
    # gateway, the one process that reads the store, and kept here so a client
    # can be told whether unlocking it at startup is worth asking for without
    # this process touching the store itself. Not settable through
    # ``save_system_settings`` — see ``known_field_names``.
    secrets_stored: bool = False

    # -- reading -----------------------------------------------------------

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "SystemSettings":
        """Build from a file's contents. An unknown key is ignored, not fatal."""
        settings = cls()
        known = {f.name for f in fields(cls)}
        for key, value in (data or {}).items():
            if key in known and value is not None:
                setattr(settings, key, value)
        return settings

    def to_dict(self) -> dict:
        return asdict(self)

    # -- the fields that need answering for -------------------------------

    def resolved_log_dir(self, root: Optional[Path] = None) -> Path:
        """The configured log directory relative to ``root`` when not absolute.

        Not the directory the process was started in: the supervisor writes the
        log and can be started from anywhere — under a service manager, from a
        shell in any folder — and a log that lands wherever that happened to be
        is a log nobody can find twice.
        """
        directory = Path(str(self.log_path or DEFAULT_LOG_PATH).strip() or DEFAULT_LOG_PATH).expanduser()
        if directory.is_absolute():
            return directory
        return (root or semagentic_home()) / directory

    def resolved_auto_save_interval(self) -> float:
        """The autosave delay, or the built-in default if the value is unusable."""
        try:
            seconds = float(self.auto_save_interval_seconds)
        except (TypeError, ValueError):
            return DEFAULT_AUTO_SAVE_INTERVAL_SECONDS
        if not isfinite(seconds) or seconds <= 0:
            return DEFAULT_AUTO_SAVE_INTERVAL_SECONDS
        return seconds

    def resolved_run_history_limit(self) -> int:
        """The history cap, or the built-in default if the value is unusable."""
        try:
            limit = int(self.workflow_run_history_limit)
        except (TypeError, ValueError):
            return DEFAULT_RUN_HISTORY_LIMIT
        return limit if limit > 0 else DEFAULT_RUN_HISTORY_LIMIT

    def resolved_channel_message_max_chars(self) -> int:
        """The channel message limit, or the default if it is unusable."""
        try:
            limit = int(self.channel_message_max_chars)
        except (TypeError, ValueError):
            return DEFAULT_CHANNEL_MESSAGE_MAX_CHARS
        return limit if limit > 0 else DEFAULT_CHANNEL_MESSAGE_MAX_CHARS

    def resolved_retain_conversation(self) -> bool:
        """Whether ended conversation execution roots are retained."""
        return self.retain_conversation is True

    def resolved_egress_proxy_url(self) -> str:
        return str(self.egress_proxy_url or "").strip()

    def resolved_history_policy(self) -> str:
        """One of the two context modes, whichever spelling was written down.

        Anything else falls back to compaction rather than passing through. This
        value is written into every node's config, and a node that silently ran
        without compaction would present as a conversation ending at the
        provider's refusal rather than as a setting that did not take.
        """
        mode = context_mode(self.history_policy)
        return mode if mode in (CONTEXT_COMPACTION, CONTEXT_DEFAULT) else CONTEXT_COMPACTION


def load() -> SystemSettings:
    """Read the file, or start on the defaults.

    An unreadable or malformed file is treated as absent rather than fatal.
    Refusing to start over a stray character would make every run depend on a
    file the user may never have opened.
    """
    try:
        data = yaml.safe_load(config_path().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return SystemSettings()
    return SystemSettings.from_dict(data if isinstance(data, dict) else None)


def save(settings: SystemSettings) -> None:
    """Write the file, creating the directory it lives in."""
    from .runtime.errors import EigenError

    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(settings.to_dict(), sort_keys=True, allow_unicode=False, width=100),
            encoding="utf-8",
        )
    except (OSError, yaml.YAMLError) as e:
        raise EigenError(f"could not write the system settings at {path}: {e}")


# The loaded file, read once per process. Held rather than re-read on each
# access so that every reader in one process gets the same answer.
_settings: Optional[SystemSettings] = None


def system_settings() -> SystemSettings:
    """This process's settings, loading them on first use."""
    global _settings
    if _settings is None:
        _settings = load()
    return _settings


def set_system_settings(settings: Optional[SystemSettings]) -> None:
    """Replace what this process is running with. ``None`` reloads from the file.

    This is what lets a save take effect without a restart, and what lets a test
    declare settings without writing a file.
    """
    global _settings
    _settings = settings


# Dataclass fields that are not a client's to set through
# ``save_system_settings``: what they hold is a fact the supervisor or gateway
# computed, not a preference a user typed in.
_SERVER_COMPUTED_FIELDS = frozenset({"secrets_stored"})


def known_field_names() -> frozenset:
    """The settings a client may send.

    Derived from the dataclass rather than listed, so adding a field above is
    the only edit needed to make it settable — unless it is named in
    ``_SERVER_COMPUTED_FIELDS``, which keeps a computed fact off this list
    while still letting it round-trip through ``to_dict``/``from_dict`` and
    reach a client that only reads.
    """
    return frozenset(f.name for f in fields(SystemSettings)) - _SERVER_COMPUTED_FIELDS
