"""The host's remote access boundary for built-in chat."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class SharingError(Exception):
    """An operator-facing provider failure with a stable code."""

    def __init__(self, message: str, *, code: str):
        super().__init__(message)
        self.code = code

    def as_reply(self) -> dict[str, str]:
        return {"error": str(self), "code": self.code}


@dataclass(frozen=True)
class SharingStatus:
    provider: str
    hostname: str
    active: bool
    client: str = ""


class SharingProvider(Protocol):
    """Configure a reusable hostname separately from exposing a visitor port.

    Only the editor receives the short-lived authorization URL. Status is
    safe for ordinary channel replies. An empty start hostname requests a
    temporary address. Stopping preserves the configuration across runs.
    """

    def configure(self, hostname: str) -> dict[str, str]: ...
    def finish(self, setup_id: str) -> None: ...
    def cancel(self, setup_id: str | None = None) -> None: ...
    def status(self) -> SharingStatus: ...
    def start(self, port: int, hostname: str) -> str: ...
    def stop(self) -> None: ...
    def disconnect(self, hostname: str) -> None: ...
