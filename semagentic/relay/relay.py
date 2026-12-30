"""Relay core: plugin contract and process-local lifecycle."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from ..runtime.errors import EigenError, ReportedError, error_code
from ..secrets import (
    SECRET_NAMES,
    custom_stored_name,
    get_secret,
    secret_name_from_env,
    secret_store_needs_passphrase,
    unlock_secret_store,
)
from .channel_http import ChannelHttp, HttpResponse, private_chat_http
from .channel_ws import ChannelSocket, ChannelWebSocket
from .voice import VisitorCalls
from .message import InboundMessage, OutboundMessage
from .spec import DEFAULT_SECRET_KEYS, EXTRA_SECRET_KEYS, ChannelSpec, channel_key, channel_secret_keys, check_channel_credential


@dataclass(frozen=True)
class ChannelStatus:
    state: str
    detail: str = ""


@dataclass
class ChannelContext:
    spec: ChannelSpec
    cursor: Optional[str]
    credential: str
    proxy_url: str
    deliver: Callable[[InboundMessage], None]
    checkpoint: Callable[[str], None]
    http: Callable[..., HttpResponse]
    websocket: Callable[..., ChannelSocket]
    # Tells root this channel's connection state and why: "connected",
    # "degraded" while the plugin is retrying, "failed" once it has given up.
    report: Callable[[str, str], None]
    stopping: threading.Event
    log: Callable[[str], None]
    # The keychain entries the channel spends beside ``credential``, by name.
    secrets: Mapping[str, str] = field(default_factory=dict)
    memory_revision: Optional[str] = None


class ChannelPlugin(ABC):
    """One chat service, owning its provider protocol."""

    id: str
    # Whether the plugin reports its own connection state through
    # ``ChannelContext.report``. One that does not is reported connected as
    # soon as ``start`` returns.
    reports_state: bool = False

    @abstractmethod
    def start(self, ctx: ChannelContext) -> None:
        pass

    @abstractmethod
    def stop(self) -> None:
        pass

    @abstractmethod
    def send(self, message: OutboundMessage) -> None:
        pass

    @abstractmethod
    def probe(self) -> ChannelStatus:
        pass


def context_http(proxy_url: str) -> Callable[..., HttpResponse]:
    return ChannelHttp(proxy_url).request


class Relay:
    """Process-local owner of configured channel plugin instances."""

    def __init__(self, registry, emit: Callable[[dict], None], log: Callable[[str], None]):
        self.registry = registry
        self.emit = emit
        self.log = log
        self._plugins: dict[str, ChannelPlugin] = {}
        self.content = None
        self.calls = None
        self._stopping: dict[str, threading.Event] = {}

    def locked(self) -> bool:
        return secret_store_needs_passphrase()

    def unlock(self, passphrase: str) -> None:
        unlock_secret_store(passphrase)

    def configure(
        self,
        specs: list[ChannelSpec],
        *,
        cursors: Optional[Mapping[str, str]] = None,
        proxies: Optional[Mapping[str, str]] = None,
        chat_socket: str = "",
        memory_policy: Optional[Mapping[str, str]] = None,
    ) -> None:
        # Reattaching the editor reconfigures the relay. Calls belong to
        # the running chat server, whose private socket is stable.
        keep = chat_socket if any(spec.builtin for spec in specs) else ""
        self.close(keep_calls=keep)
        if keep and not self.calls:
            self.calls = VisitorCalls(keep, self.emit)
        cursors = cursors or {}
        proxies = proxies or {}
        for spec in specs:
            key = spec.key
            try:
                names = spec.credential_names() if spec.channel in DEFAULT_SECRET_KEYS else {}
                if spec.builtin and not chat_socket:
                    raise ReportedError("missing private chat socket", code="relay.relay.missing_chat_socket")
                credential = "" if spec.builtin else _channel_secret(spec.secret_key, DEFAULT_SECRET_KEYS.get(spec.channel))
                if not spec.builtin and not credential:
                    raise ReportedError(f"missing channel secret {spec.secret_key}", code="relay.relay.missing_channel_secret")
                secrets = {role: _channel_secret(names[role], role) for role in EXTRA_SECRET_KEYS.get(spec.channel, ())}
                missing = [name for name, value in secrets.items() if not value]
                if missing:
                    raise ReportedError(f"missing channel secret {missing[0]}", code="relay.relay.missing_extra_channel_secret")
                plugin = self.registry.create(spec.channel)
                stopping = threading.Event()
                ctx = ChannelContext(
                    spec=spec,
                    cursor=cursors.get(key),
                    credential=credential,
                    proxy_url=proxies.get(key, ""),
                    deliver=self._deliver,
                    checkpoint=lambda value, _spec=spec: self._checkpoint(_spec, value),
                    http=private_chat_http(chat_socket) if spec.builtin else context_http(proxies.get(key, "")),
                    websocket=ChannelWebSocket(proxies.get(key, "")).connect,
                    report=lambda state, detail, _spec=spec: self._state(_spec, state, detail),
                    stopping=stopping,
                    log=self.log,
                    secrets=secrets,
                    memory_revision=(memory_policy or {}).get(key),
                )
                # Before ``start``, so it cannot overwrite a state the plugin's
                # own thread reports.
                self._state(spec, "connecting" if plugin.reports_state else "connected", "")
                plugin.start(ctx)
                self._plugins[key] = plugin
                self._stopping[key] = stopping
                if spec.builtin and spec.rendering == "html":
                    from .content import ContentRelay
                    self.content = ContentRelay(chat_socket, self.emit, stopping)
            except EigenError as e:
                if not e.recoverable:
                    raise
                self._state(spec, "failed", str(e))
        self.emit({"type": "ready"})

    def send(self, message: OutboundMessage) -> None:
        key = channel_key(message.channel)
        plugin = self._plugins.get(key)
        if plugin is None:
            self.emit({"type": "sent", "id": message.id, "ok": False, "error": "channel is not running", "code": "relay.channel_not_running"})
            return
        try:
            plugin.send(message)
            self.emit({"type": "sent", "id": message.id, "ok": True})
        except EigenError as e:
            if not e.recoverable:
                raise
            self.emit({"type": "sent", "id": message.id, "ok": False, "error": str(e), "code": error_code(e)})

    def close(self, *, keep_calls="") -> None:
        if self.calls is not None and self.calls.path != keep_calls:
            self.calls.close()
            self.calls = None
        for event in self._stopping.values():
            event.set()
        self.content = None
        for plugin in self._plugins.values():
            plugin.stop()
        self._plugins.clear()
        self._stopping.clear()

    def _deliver(self, message: InboundMessage) -> None:
        if message.starts_call:
            if self.calls is not None:
                self.calls.open(message)
            return
        self.emit(message.to_wire())

    def _checkpoint(self, spec: ChannelSpec, value: str) -> None:
        self.emit({
            "type": "cursor",
            "channel": spec.channel,
            "value": str(value),
        })

    def _state(self, spec: ChannelSpec, state: str, detail: str) -> None:
        event = {"type": "channel_state", "channel": spec.channel, "state": state}
        if detail:
            event["detail"] = detail
        self.emit(event)


def _channel_secret(credential: str, role: Optional[str] = None) -> str:
    if secret_store_needs_passphrase():
        raise ReportedError("channel keychain is locked; unlock it in the browser before starting the server", code="relay.relay.channel_keychain_locked_unlock")
    if role is None and not any(credential in channel_secret_keys(channel) for channel in DEFAULT_SECRET_KEYS):
        raise ReportedError(f"{credential} is not a channel token", code="relay.relay.not_channel_token")
    try:
        check_channel_credential(role or credential, credential)
    except EigenError as error:
        raise ReportedError(str(error), code=error_code(error)) from error
    secret_name = secret_name_from_env(credential) if credential in SECRET_NAMES else custom_stored_name(credential)
    return get_secret(secret_name) or ""
