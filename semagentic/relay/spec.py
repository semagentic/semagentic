"""Channel configuration shared by relay and supervisor."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Tuple

from ..graph.rendering import RENDER_STATIC, RENDERINGS
from ..runtime.errors import EigenError


DEFAULT_PROVIDER_HOSTS = {
    "telegram": ("api.telegram.org",),
    # The REST API, the gateway, and the regional gateway hosts Discord names
    # for resuming a session.
    "discord": ("discord.com", "gateway.discord.gg", "*.discord.gg"),
    # The Web API, and the hosts Slack names for Socket Mode connections and
    # file uploads.
    "slack": ("slack.com", "*.slack.com"),
}

# The keychain entry each built-in channel's credential is stored under, by
# the name a user sets it with. Its keys are the channels an install can
# configure.
DEFAULT_SECRET_KEYS = {
    "telegram": "TELEGRAM_BOT_TOKEN",
    "discord": "DISCORD_BOT_TOKEN",
    "slack": "SLACK_BOT_TOKEN",
}

# The keychain entries a built-in channel spends beside its credential. Slack
# opens its Socket Mode connection with an app-level token, and posts with the
# bot token that is its credential.
EXTRA_SECRET_KEYS = {
    "slack": ("SLACK_APP_TOKEN",),
}

# Who may drive a workflow through a channel: only senders on its
# ``allow_from`` list, or anyone who can message the bot.
ADMIT_INVITED = "invited"
ADMIT_ANYONE = "anyone"
ADMISSIONS = (ADMIT_INVITED, ADMIT_ANYONE)

# What each built-in channel admits until its operator chooses. Anyone who
# learns a Telegram bot's username can message it. A Discord bot is reached
# only through a server it was added to, and its owner decides in Discord who
# may add it. A Slack app is reached only from the workspace it is installed
# in, and that workspace's admins decide who is in it.
DEFAULT_ADMISSION = {
    "telegram": ADMIT_INVITED,
    "discord": ADMIT_ANYONE,
    "slack": ADMIT_ANYONE,
}


@dataclass(frozen=True)
class ChannelSpec:
    """One configured chat service."""

    channel: str
    secret_key: str = ""
    allow_from: Tuple[str, ...] = ()
    provider_hosts: Tuple[str, ...] = ()
    admission: str = ADMIT_INVITED
    # How the workflow's nodes are told to show visuals in this channel. Static
    # until the operator chooses, because a chat service displays images and
    # not HTML.
    rendering: str = RENDER_STATIC
    app_secret_key: str = ""

    @property
    def key(self) -> str:
        return self.channel

    def credential_names(self) -> dict[str, str]:
        """Map the channel's credential roles to names in the user's keychain."""
        roles = channel_secret_keys(self.channel)
        names = {roles[0]: self.secret_key}
        if self.channel == "slack":
            names["SLACK_APP_TOKEN"] = self.app_secret_key or "SLACK_APP_TOKEN"
        return names

    @classmethod
    def from_dict(cls, data: dict) -> "ChannelSpec":
        if not isinstance(data, dict):
            raise EigenError("a channel spec must be an object", code="relay.spec.channel_spec_must_object")
        channel = str(data.get("channel") or "").strip().lower()
        if not channel:
            raise EigenError("a channel spec needs a channel", code="relay.spec.channel_spec_needs_channel")
        secret_key = str(data.get("secret_key") or "").strip()
        if not secret_key:
            raise EigenError(f"channel {channel} needs a secret_key", code="relay.spec.channel_needs_secret_key")
        allow_from = data.get("allow_from") or ()
        if isinstance(allow_from, str) or not isinstance(allow_from, (list, tuple)):
            raise EigenError(f"channel {channel}: allow_from must be a list", code="relay.spec.channel_allow_must_list")
        hosts = data.get("provider_hosts") or DEFAULT_PROVIDER_HOSTS.get(channel, ())
        if isinstance(hosts, str) or not isinstance(hosts, (list, tuple)):
            raise EigenError(f"channel {channel}: provider_hosts must be a list", code="relay.spec.channel_provider_hosts_must")
        admission = data.get("admission") or DEFAULT_ADMISSION.get(channel, ADMIT_INVITED)
        if admission not in ADMISSIONS:
            raise EigenError(f"channel {channel}: admission must be one of {', '.join(ADMISSIONS)}", code="relay.spec.channel_admission_must")
        rendering = data.get("rendering") or RENDER_STATIC
        if rendering not in RENDERINGS:
            raise EigenError(f"channel {channel}: rendering must be one of {', '.join(RENDERINGS)}", code="relay.spec.channel_rendering_must")
        app_secret_key = data.get("app_secret_key", "")
        if channel in DEFAULT_SECRET_KEYS:
            check_channel_credential(DEFAULT_SECRET_KEYS[channel], secret_key)
        if not isinstance(app_secret_key, str):
            raise EigenError("the Slack app token name must be text", code="relay.spec.channel_app_token_type")
        if app_secret_key:
            if channel != "slack":
                raise EigenError("only Slack takes an app token", code="relay.spec.channel_app_token")
            check_channel_credential("SLACK_APP_TOKEN", app_secret_key)
        return cls(
            channel=channel,
            secret_key=secret_key,
            allow_from=tuple(str(v) for v in allow_from),
            provider_hosts=tuple(str(v).strip().lower() for v in hosts if str(v).strip()),
            admission=admission,
            rendering=rendering,
            app_secret_key=app_secret_key,
        )

    def to_dict(self) -> dict:
        return {
            "channel": self.channel,
            "secret_key": self.secret_key,
            "allow_from": list(self.allow_from),
            "provider_hosts": list(self.provider_hosts),
            "admission": self.admission,
            "rendering": self.rendering,
            **({"app_secret_key": self.app_secret_key} if self.app_secret_key else {}),
        }


def channel_key(channel: str) -> str:
    return channel


def channel_secret_keys(channel: str) -> Tuple[str, ...]:
    """Every keychain entry a built-in channel spends: its credential first, then the others."""
    return (DEFAULT_SECRET_KEYS[channel],) + EXTRA_SECRET_KEYS.get(channel, ())


def check_channel_credential(role: str, name: str) -> None:
    """Accept the standard token for a role or a named variant of that token."""
    if role not in (*DEFAULT_SECRET_KEYS.values(), *EXTRA_SECRET_KEYS["slack"]):
        raise EigenError(f"{role} is not a channel token role", code="relay.spec.channel_token_role")
    if not isinstance(name, str) or len(name) > 48 or not re.fullmatch(role + r"(?:_[A-Z0-9_]+)?", name):
        raise EigenError(f"use {role} or a name starting with {role}_ (up to 48 characters)",
                         code="relay.spec.channel_token_name")


def default_channel_spec(channel: str) -> ChannelSpec:
    """The spec a built-in channel starts with: its own secret, hosts and admission, and nobody invited."""
    name = str(channel or "").strip().lower()
    if name not in DEFAULT_SECRET_KEYS:
        raise EigenError(f"unknown channel: {channel}", code="relay.spec.unknown_channel")
    return ChannelSpec(
        channel=name,
        secret_key=DEFAULT_SECRET_KEYS[name],
        provider_hosts=DEFAULT_PROVIDER_HOSTS.get(name, ()),
        admission=DEFAULT_ADMISSION.get(name, ADMIT_INVITED),
    )
