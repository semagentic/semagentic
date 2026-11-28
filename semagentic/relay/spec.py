"""Channel configuration shared by relay and supervisor."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Tuple
from urllib.parse import urlsplit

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

# The chat server channel: the relay asks a chat server, a chat service on the
# owner's own site, for new messages. Its one host is the host of the service's
# address, so it has no entry in ``DEFAULT_PROVIDER_HOSTS``.
CHAT_SERVER = "chat_server"

# The keychain entry each built-in channel's credential is stored under, by
# the name a user sets it with. Its keys are the channels an install can
# configure.
DEFAULT_SECRET_KEYS = {
    "telegram": "TELEGRAM_BOT_TOKEN",
    "discord": "DISCORD_BOT_TOKEN",
    "slack": "SLACK_BOT_TOKEN",
    CHAT_SERVER: "CHAT_SERVER_TOKEN",
}

# The keychain entries a built-in channel spends beside its credential. Slack
# opens its Socket Mode connection with an app-level token, and posts with the
# bot token that is its credential.
EXTRA_SECRET_KEYS = {
    "slack": ("SLACK_APP_TOKEN",),
}

# Who may use a server through a channel: only senders on its
# ``allow_from`` list, or anyone who can message the bot.
ADMIT_INVITED = "invited"
ADMIT_ANYONE = "anyone"
ADMISSIONS = (ADMIT_INVITED, ADMIT_ANYONE)

# What each built-in channel admits until its operator chooses. Anyone who
# learns a Telegram bot's username can message it. A Discord bot is reached
# only through a server it was added to, and its owner decides in Discord who
# may add it. A Slack app is reached only from the workspace it is installed
# in, and that workspace's admins decide who is in it. A chat server serves a
# bubble on the owner's own site, usually there for every visitor, and the
# site decides who sees it.
DEFAULT_ADMISSION = {
    "telegram": ADMIT_INVITED,
    "discord": ADMIT_ANYONE,
    "slack": ADMIT_ANYONE,
    CHAT_SERVER: ADMIT_ANYONE,
}

# How many conversations on a channel may be open at once, until the operator
# chooses; 0 is no limit. A chat server's bubble is on a page anyone can find,
# and each open conversation runs its own supervisor and spends the owner's
# model credit.
DEFAULT_MAX_OPEN_CHATS = {
    CHAT_SERVER: 10,
}
MAX_OPEN_CHATS_LIMIT = 1000

# The longest chat service address a chat server channel accepts.
MAX_SERVICE_URL_CHARS = 2048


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
    # The chat server channel's chat service: the base address its endpoints are under.
    # Empty until the operator sets it, and on every other channel.
    service_url: str = ""
    # The most conversations on this channel that may be open at once; 0 is
    # no limit.
    max_open_chats: int = 0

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
        service_url = data.get("service_url") or ""
        if not isinstance(service_url, str):
            raise EigenError(f"channel {channel}: service_url must be text", code="relay.spec.channel_service_url_type")
        if channel == CHAT_SERVER:
            # The host comes from the address and from nowhere else, so the
            # channel's proxy grant always names exactly the service it talks to.
            service_url = check_service_url(service_url) if service_url else ""
            hosts = service_hosts(service_url)
        else:
            if service_url:
                raise EigenError(f"only the chat server channel takes a service_url, not {channel}", code="relay.spec.channel_service_url")
            hosts = data.get("provider_hosts") or DEFAULT_PROVIDER_HOSTS.get(channel, ())
            if isinstance(hosts, str) or not isinstance(hosts, (list, tuple)):
                raise EigenError(f"channel {channel}: provider_hosts must be a list", code="relay.spec.channel_provider_hosts_must")
        admission = data.get("admission") or DEFAULT_ADMISSION.get(channel, ADMIT_INVITED)
        if admission not in ADMISSIONS:
            raise EigenError(f"channel {channel}: admission must be one of {', '.join(ADMISSIONS)}", code="relay.spec.channel_admission_must")
        rendering = data.get("rendering") or RENDER_STATIC
        if rendering not in RENDERINGS:
            raise EigenError(f"channel {channel}: rendering must be one of {', '.join(RENDERINGS)}", code="relay.spec.channel_rendering_must")
        check_channel_rendering(channel, rendering)
        max_open_chats = check_max_open_chats(data.get("max_open_chats", DEFAULT_MAX_OPEN_CHATS.get(channel, 0)))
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
            service_url=service_url,
            max_open_chats=max_open_chats,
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
            **({"service_url": self.service_url} if self.service_url else {}),
            # Stored only when the operator chose something other than the
            # channel's default, so a channel that has no cap stores nothing.
            **({"max_open_chats": self.max_open_chats}
               if self.max_open_chats != DEFAULT_MAX_OPEN_CHATS.get(self.channel, 0) else {}),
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


def check_service_url(url: str) -> str:
    """A chat server channel's chat service address, or an error saying what is wrong with it.

    The relay reaches the service through the egress proxy, as every channel
    reaches its provider. So the address is HTTPS on the default port, the one
    port the managed proxy opens, and not this machine's own: the proxy runs in
    a container, where ``localhost`` is the container. No user name, query or
    fragment: the endpoints' paths are added to it, and the token goes in a
    header. The address comes back without a trailing slash.
    """
    if not isinstance(url, str):
        raise EigenError("the chat service address must be text", code="relay.spec.service_url_type")
    text = url.strip()
    if not text:
        raise EigenError("enter the chat service address", code="relay.spec.service_url_empty")
    if len(text) > MAX_SERVICE_URL_CHARS or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise EigenError("the chat service address is not a web address", code="relay.spec.service_url_malformed")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as e:
        raise EigenError(f"the chat service address is not a web address: {e}", code="relay.spec.service_url_unparsed") from e
    if parts.scheme != "https" or not parts.hostname:
        raise EigenError("the chat service address must start with https://", code="relay.spec.service_url_scheme")
    if port not in (None, 443):
        raise EigenError("the chat service must be on port 443", code="relay.spec.service_url_port")
    if _names_this_machine(parts.hostname):
        raise EigenError("the chat service address must not be this machine's own, which the egress proxy cannot reach",
                         code="relay.spec.service_url_local")
    if parts.username is not None or parts.password is not None:
        raise EigenError("the chat service address must not hold a user name or password", code="relay.spec.service_url_userinfo")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise EigenError("the chat service address must not have a query or fragment", code="relay.spec.service_url_query")
    return "https://" + parts.hostname.lower() + parts.path.rstrip("/")


def _names_this_machine(host: str) -> bool:
    """Whether ``host`` is ``localhost`` or a loopback address."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def service_hosts(url: str) -> Tuple[str, ...]:
    """The hosts a chat server channel with chat service address ``url`` may reach: that one, or none without one."""
    return (urlsplit(url).hostname or "",) if url else ()


def check_channel_rendering(channel: str, rendering: str) -> None:
    """Refuse interactive visuals where the channel can show none. A chat server channel's page shows text and images."""
    if channel == CHAT_SERVER and rendering != RENDER_STATIC:
        raise EigenError("the chat server channel shows text and images, not interactive visuals, so its rendering is static",
                         code="relay.spec.chat_server_rendering")


def check_max_open_chats(value) -> int:
    """How many conversations may be open at once, as a whole number from 0, which is no limit."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_OPEN_CHATS_LIMIT:
        raise EigenError(f"open chats must be a whole number from 0 to {MAX_OPEN_CHATS_LIMIT}",
                         code="relay.spec.max_open_chats")
    return value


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
        max_open_chats=DEFAULT_MAX_OPEN_CHATS.get(name, 0),
    )
