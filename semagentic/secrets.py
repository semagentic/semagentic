"""Keychain-backed secret storage.

API keys live in the OS keychain rather than env vars. This module provides a
small wrapper around ``keyring``.

Two backends implement the same :class:`Secret` contract:

* :class:`KeyringSecret` - delegates to whichever backend ``keyring`` selects
  (Secret Service / gnome-keyring on Linux, Keychain on macOS).
* :class:`WindowsKeyringSecret` - pins ``keyring``'s Windows Credential Manager
  backend instead of relying on ``keyring``'s auto-selection.

:func:`default_secret_backend` picks between them by platform. Callers only ever
use the module-level helpers (:func:`get_secret`, :func:`set_secret`, ...), so
adding a platform does not change any call site.
"""

from __future__ import annotations

import os
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

from .runtime.errors import SecretStoreError

try:
    import keyring
    from keyring.errors import KeyringError, NoKeyringError

    _KEYRING_IMPORT_ERROR: Optional[str] = None
except ImportError as e:  # pragma: no cover - dependency missing is a setup bug
    keyring = None
    _KEYRING_IMPORT_ERROR = str(e)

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
        # Name the interpreter: the usual cause is running a different Python
        # than the one the dependencies were installed into (e.g. system Python
        # instead of the project venv).
        detail = f" ({_KEYRING_IMPORT_ERROR})" if _KEYRING_IMPORT_ERROR else ""
        raise SecretStoreError(
            f"keyring is not installed for {sys.executable}{detail}\n"
            f"Install the project dependencies into that interpreter:\n"
            f"    {sys.executable} -m pip install -r requirements.txt"
        )
    return keyring


def _wrap_keyring_error(exc: Exception, hint: str = "") -> SecretStoreError:
    message = f"keychain access failed: {exc}"
    if hint:
        message = f"{message}\n{hint}"
    return SecretStoreError(message)


class KeyringSecret(Secret):
    """Secret backend backed by the OS keychain via keyring.

    Uses whatever backend ``keyring`` selects for the current platform.
    Subclasses pin a specific backend by overriding :meth:`_resolve_keyring`.
    """

    #: Appended to wrapped errors to point at platform setup docs.
    error_hint: str = ""

    def __init__(self, service_name: str = SERVICE_NAME, keyring_backend: Any = None):
        self.service_name = service_name
        # Explicit backend injection, mainly for tests. ``None`` means "resolve
        # lazily", which keeps import of this module side-effect free.
        self._keyring_backend = keyring_backend

    def _resolve_keyring(self) -> Any:
        """Return the object exposing get/set/delete_password."""
        if self._keyring_backend is not None:
            return self._keyring_backend
        # The keyring module itself proxies to its auto-selected backend.
        return _get_keyring()

    def _check_value(self, secret_name: str, value: str) -> None:
        """Hook for backends with storage limits. Base imposes none."""

    def get(self, secret_name: str) -> Optional[str]:
        kr = self._resolve_keyring()
        try:
            return kr.get_password(self.service_name, secret_name)
        except SecretStoreError:
            raise
        except Exception as e:
            # Deliberately broad, and safe because of how tightly it is scoped:
            # the try body is a single call into keyring, whose backends raise
            # whatever their platform layer produces — ValueError from the
            # encrypted backend's MAC check, OSError from Win32, KeyringError
            # from keyring itself. There is no list to enumerate. Nothing of
            # ours runs inside the try, so this cannot swallow one of our bugs.
            raise _wrap_keyring_error(e, self.error_hint)

    def set(self, secret_name: str, value: str) -> None:
        kr = self._resolve_keyring()
        self._check_value(secret_name, value)
        try:
            kr.set_password(self.service_name, secret_name, value)
        except SecretStoreError:
            raise
        except Exception as e:  # scoped to the keyring call — see get()
            raise _wrap_keyring_error(e, self.error_hint)

    def delete(self, secret_name: str) -> None:
        kr = self._resolve_keyring()
        try:
            kr.delete_password(self.service_name, secret_name)
        except SecretStoreError:
            raise
        except Exception as e:  # scoped to the keyring call — see get()
            raise _wrap_keyring_error(e, self.error_hint)


# Windows Credential Manager caps the credential blob at 2560 bytes
# (CRED_MAX_CREDENTIAL_BLOB_SIZE). keyring stores the password as UTF-16-LE,
# so an over-long key fails with an opaque error from the Win32 layer unless
# we check it first.
WINDOWS_MAX_BLOB_BYTES = 2560

WINDOWS_BACKEND_HINT = (
    "Windows Credential Manager backend is unavailable. Install the Windows "
    "keyring support with `pip install pywin32-ctypes`, then verify with "
    "`python -c \"import keyring; print(keyring.get_keyring())\"`."
)


def _load_win_vault_keyring() -> Any:
    """Return a WinVaultKeyring instance, or raise SecretStoreError."""
    _get_keyring()  # surface "keyring is not installed" first
    try:
        from keyring.backends import Windows as windows_backend
    except ImportError as e:
        raise SecretStoreError(f"{WINDOWS_BACKEND_HINT}\n({e})") from e

    cls = getattr(windows_backend, "WinVaultKeyring", None)
    if cls is None:
        raise SecretStoreError(WINDOWS_BACKEND_HINT)
    # ``viable`` is False when pywin32-ctypes is missing or the Win32 API is
    # not reachable. Without this check keyring silently falls back elsewhere.
    if not getattr(cls, "viable", True):
        raise SecretStoreError(WINDOWS_BACKEND_HINT)
    return cls()


class WindowsKeyringSecret(KeyringSecret):
    """Secret backend pinned to the Windows Credential Manager.

    Behaviourally identical to :class:`KeyringSecret` from a caller's point of
    view. The difference is that the Credential Manager backend is selected
    explicitly rather than inferred by ``keyring``'s backend priority scan, so a
    misconfigured environment fails loudly instead of quietly writing secrets to
    some other store.
    """

    error_hint = WINDOWS_BACKEND_HINT

    def _resolve_keyring(self) -> Any:
        if self._keyring_backend is None:
            self._keyring_backend = _load_win_vault_keyring()
        return self._keyring_backend

    def _check_value(self, secret_name: str, value: str) -> None:
        size = len(value.encode("utf-16-le"))
        if size > WINDOWS_MAX_BLOB_BYTES:
            raise SecretStoreError(
                f"secret {secret_name!r} is {size} bytes when UTF-16 encoded, "
                f"which exceeds the Windows Credential Manager limit of "
                f"{WINDOWS_MAX_BLOB_BYTES} bytes"
            )


def _encrypted_file_keyring() -> Optional[Any]:
    """Return the active keyring backend if it is a passphrase-locked file.

    Only the class is inspected. ``keyring_key`` is a property whose getter
    unlocks the store, prompting for the passphrase on the way — so reading it
    off the instance would be the very prompt callers use this to avoid.
    """
    if keyring is None:
        return None
    try:
        backend = keyring.get_keyring()
    except Exception:
        # No usable backend is not an unlockable one either, and the callers
        # here are asking a yes/no question during startup. Whatever is wrong
        # surfaces with a better message on the first real read.
        return None
    if not hasattr(type(backend), "keyring_key"):
        return None
    return backend


def secret_store_needs_passphrase() -> bool:
    """Whether the active store is a keyring file waiting to be unlocked.

    False when the file does not exist yet. Supplying a passphrase then creates
    a new empty keyring rather than opening one, so that case belongs to
    ``tools/import_secrets_to_os_keychain.py`` and not to a startup prompt.
    """
    backend = _encrypted_file_keyring()
    if backend is None:
        return False
    try:
        return os.path.exists(backend.file_path)
    except Exception:
        return False


def unlock_secret_store(passphrase: str) -> None:
    """Unlock the active keyring file so later reads do not prompt.

    The passphrase is the key the store is encrypted with, so this both opens
    it and checks it: ``keyring`` decrypts the file's reference entry and
    raises when the result does not match. A caller that returns without an
    exception has a store it can read.
    """
    backend = _encrypted_file_keyring()
    if backend is None:
        raise SecretStoreError("the active secret store does not take a passphrase")
    try:
        backend.keyring_key = passphrase
    except SecretStoreError:
        raise
    except Exception as e:  # scoped to the keyring call — see KeyringSecret.get()
        # Backends report this differently — "Incorrect Password" from the
        # reference-entry check, "MAC check failed" from the AEAD tag — and a
        # corrupt file is indistinguishable from a mistyped passphrase, since
        # both are a decryption that did not verify. Say what is known, and
        # keep the backend's own words for the case where it was not a typo.
        raise SecretStoreError(f"the keychain did not open with that passphrase ({e})")


def default_secret_backend() -> Secret:
    """Return the secret backend appropriate for the current platform."""
    if sys.platform == "win32":
        return WindowsKeyringSecret()
    return KeyringSecret()


_secret_backend: Secret = default_secret_backend()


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
