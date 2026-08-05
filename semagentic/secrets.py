"""Keychain-backed secret storage.

API keys live in the OS keychain rather than env vars. This module provides a
small wrapper around ``keyring``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

from .runtime.errors import EigenError

try:
    import keyring
    from keyring.errors import KeyringError, NoKeyringError
except ImportError as e:  # pragma: no cover - dependency missing is a setup bug
    keyring = None

    class KeyringError(Exception):
        pass

    class NoKeyringError(KeyringError):
        pass


SERVICE_NAME = "semagentic"

# Central registry of secret names used by the keychain backend.
# The keys are the environment variable names used by the app, and the values
# are the corresponding secret names stored in the OS keychain.
SECRET_NAMES = {
    "ANTHROPIC_API_KEY": "anthropic_api_key",
    "OPENAI_API_KEY": "openai_api_key",
    "TAVILY_API_KEY": "tavily_api_key",
    "BRAVE_SEARCH_API_KEY": "brave_search_api_key",
    "SERPAPI_API_KEY": "serpapi_api_key",
}


def secret_name_from_env(env_name: str) -> str:
    try:
        return SECRET_NAMES[env_name]
    except KeyError as e:
        raise KeyError(f"unknown secret env name: {env_name}") from e


def env_name_from_secret(secret_name: str) -> str:
    for env_name, stored_name in SECRET_NAMES.items():
        if stored_name == secret_name:
            return env_name
    raise KeyError(f"unknown secret name: {secret_name}")


class SecretStoreError(EigenError):
    """Raised when the OS keychain cannot be accessed."""


class Secret(ABC):
    """Abstraction for secret storage backends."""

    @abstractmethod
    def get(self, secret_name: str) -> Optional[str]:
        pass

    @abstractmethod
    def set(self, secret_name: str, value: str) -> None:
        pass

    @abstractmethod
    def delete(self, secret_name: str) -> None:
        pass

    def has(self, secret_name: str) -> bool:
        try:
            return bool(self.get(secret_name))
        except SecretStoreError:
            return False


def _get_keyring():
    if keyring is None:
        raise SecretStoreError("keyring is not installed")
    return keyring


def _wrap_keyring_error(exc: Exception) -> SecretStoreError:
    return SecretStoreError(f"keychain access failed: {exc}")


class KeyringSecret(Secret):
    """Secret backend backed by the OS keychain via keyring."""

    def __init__(self, service_name: str = SERVICE_NAME):
        self.service_name = service_name

    def get(self, secret_name: str) -> Optional[str]:
        kr = _get_keyring()
        try:
            return kr.get_password(self.service_name, secret_name)
        except SecretStoreError:
            raise
        except Exception as e:
            raise _wrap_keyring_error(e)

    def set(self, secret_name: str, value: str) -> None:
        kr = _get_keyring()
        try:
            kr.set_password(self.service_name, secret_name, value)
        except SecretStoreError:
            raise
        except Exception as e:
            raise _wrap_keyring_error(e)

    def delete(self, secret_name: str) -> None:
        kr = _get_keyring()
        try:
            kr.delete_password(self.service_name, secret_name)
        except SecretStoreError:
            raise
        except Exception as e:
            raise _wrap_keyring_error(e)


_secret_backend: Secret = KeyringSecret()


def configure_secret_backend(secret_backend: Secret) -> None:
    """Set the active secret backend used by module-level helpers."""
    global _secret_backend
    _secret_backend = secret_backend


def active_secret_backend() -> Secret:
    return _secret_backend


def get_secret(secret_name: str) -> Optional[str]:
    return _secret_backend.get(secret_name)


def has_secret(secret_name: str) -> bool:
    return _secret_backend.has(secret_name)


def set_secret(secret_name: str, value: str) -> None:
    _secret_backend.set(secret_name, value)


def delete_secret(secret_name: str) -> None:
    _secret_backend.delete(secret_name)


@dataclass
class SecretStatus:
    name: str
    present: bool


def secret_status(secret_name: str) -> SecretStatus:
    try:
        return SecretStatus(name=secret_name, present=has_secret(secret_name))
    except SecretStoreError:
        return SecretStatus(name=secret_name, present=False)
