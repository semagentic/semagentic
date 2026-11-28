"""Built-in relay plugin registry."""

from __future__ import annotations

from typing import Callable

from ..runtime.errors import ReportedError
from .relay import ChannelPlugin


Factory = Callable[[], ChannelPlugin]


class ChannelRegistry:
    def __init__(self):
        self._factories: dict[str, Factory] = {}

    def register(self, channel: str, factory: Factory) -> None:
        self._factories[channel] = factory

    def create(self, channel: str) -> ChannelPlugin:
        try:
            return self._factories[channel]()
        except KeyError as e:
            raise ReportedError(f"unknown relay channel: {channel}", code="relay.registry.unknown_relay_channel") from e


def default_registry() -> ChannelRegistry:
    from .plugins.discord import DiscordChannel
    from .plugins.slack import SlackChannel
    from .plugins.telegram import TelegramChannel
    from .plugins.chat_server import ChatServerChannel

    registry = ChannelRegistry()
    registry.register(TelegramChannel.id, TelegramChannel)
    registry.register(DiscordChannel.id, DiscordChannel)
    registry.register(SlackChannel.id, SlackChannel)
    registry.register(ChatServerChannel.id, ChatServerChannel)
    return registry
