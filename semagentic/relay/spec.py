"""Channel configuration shared by relay and supervisor."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..runtime.errors import EigenError


DEFAULT_PROVIDER_HOSTS = {
    "telegram": ("api.telegram.org",),
}


@dataclass(frozen=True)
class ChannelSpec:
    """One configured chat service."""

    channel: str
    secret_key: str = ""
    allow_from: Tuple[str, ...] = ()
    enabled: bool = True
    provider_hosts: Tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return self.channel

    @classmethod
    def from_dict(cls, data: dict) -> "ChannelSpec":
        if not isinstance(data, dict):
            raise EigenError("a channel spec must be an object")
        channel = str(data.get("channel") or "").strip().lower()
        if not channel:
            raise EigenError("a channel spec needs a channel")
        secret_key = str(data.get("secret_key") or "").strip()
        if not secret_key:
            raise EigenError(f"channel {channel} needs a secret_key")
        allow_from = data.get("allow_from") or ()
        if isinstance(allow_from, str) or not isinstance(allow_from, (list, tuple)):
            raise EigenError(f"channel {channel}: allow_from must be a list")
        hosts = data.get("provider_hosts") or DEFAULT_PROVIDER_HOSTS.get(channel, ())
        if isinstance(hosts, str) or not isinstance(hosts, (list, tuple)):
            raise EigenError(f"channel {channel}: provider_hosts must be a list")
        return cls(
            channel=channel,
            secret_key=secret_key,
            allow_from=tuple(str(v) for v in allow_from),
            enabled=bool(data.get("enabled", True)),
            provider_hosts=tuple(str(v).strip().lower() for v in hosts if str(v).strip()),
        )

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "secret_key": self.secret_key,
            "allow_from": list(self.allow_from),
            "enabled": self.enabled,
            "provider_hosts": list(self.provider_hosts),
        }


def channel_key(channel: str) -> str:
    return channel
