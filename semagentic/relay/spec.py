"""Channel configuration shared by relay and supervisor."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..runtime.errors import EigenError


DEFAULT_PROVIDER_HOSTS = {
    "telegram": ("api.telegram.org",),
    # The REST API, the gateway, and the regional gateway hosts Discord names
    # for resuming a session.
    "discord": ("discord.com", "gateway.discord.gg", "*.discord.gg"),
}

# The keychain entry each built-in channel's credential is stored under, by
# the name a user sets it with. Its keys are the channels an install can
# configure.
DEFAULT_SECRET_KEYS = {
    "telegram": "TELEGRAM_BOT_TOKEN",
    "discord": "DISCORD_BOT_TOKEN",
}


@dataclass(frozen=True)
class ChannelSpec:
    """One configured chat service."""

    channel: str
    secret_key: str = ""
    allow_from: Tuple[str, ...] = ()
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
            provider_hosts=tuple(str(v).strip().lower() for v in hosts if str(v).strip()),
        )

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "secret_key": self.secret_key,
            "allow_from": list(self.allow_from),
            "provider_hosts": list(self.provider_hosts),
        }


def channel_key(channel: str) -> str:
    return channel


def default_channel_spec(channel: str) -> ChannelSpec:
    """The spec a built-in channel starts with: its own secret and hosts, and nobody allowed."""
    name = str(channel or "").strip().lower()
    if name not in DEFAULT_SECRET_KEYS:
        raise EigenError(f"unknown channel: {channel}")
    return ChannelSpec(
        channel=name,
        secret_key=DEFAULT_SECRET_KEYS[name],
        provider_hosts=DEFAULT_PROVIDER_HOSTS.get(name, ()),
    )
