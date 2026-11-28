"""Keychain-backed secret storage.

API keys live in the OS keychain rather than env vars. This module provides a
small wrapper around ``keyring``.

Three backends implement the same :class:`Secret` contract:

* :class:`KeyringSecret` - delegates to whichever backend ``keyring`` selects
  (Keychain on macOS, Secret Service where one is reachable).
* :class:`WindowsKeyringSecret` - pins ``keyring``'s Windows Credential Manager
  backend instead of relying on ``keyring``'s auto-selection.
* :class:`CryptFileKeyringSecret` - pins the passphrase-encrypted keyring file,
  the store used on Linux.

:func:`default_secret_backend` picks between them by platform. Callers only ever
use the module-level helpers (:func:`get_secret`, :func:`set_secret`, ...), so
adding a platform does not change any call site.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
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
USER_STORE_FILE = "semagentic.cfg"

# ``keyring``'s own variable, read by the library at import time. This module
# never sets it; it only checks whether the user did, in which case
# ``keyring``'s selection stands and no backend is pinned here.

# Central registry of secret names used by the keychain backend.
# The keys are the environment variable names used by the app, and the values
# are the corresponding secret names stored in the OS keychain.
SECRET_NAMES = {
    "ANTHROPIC_API_KEY": "anthropic_api_key",
    "OPENAI_API_KEY": "openai_api_key",
    "GEMINI_API_KEY": "gemini_api_key",
    "FIREWORKS_API_KEY": "fireworks_api_key",
    "MISTRAL_API_KEY": "mistral_api_key",
    "PARALLEL_API_KEY": "parallel_api_key",
    "TAVILY_API_KEY": "tavily_api_key",
    "BRAVE_SEARCH_API_KEY": "brave_search_api_key",
    "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
    "DISCORD_BOT_TOKEN": "discord_bot_token",
    "SLACK_BOT_TOKEN": "slack_bot_token",
    "SLACK_APP_TOKEN": "slack_app_token",
    "CHAT_SERVER_TOKEN": "chat_server_token",
}


# The built-in secrets by what spends them, in the order a "Manage secrets" UI
# draws them. Every name in :data:`SECRET_NAMES` is in exactly one group: a UI
# writes back the fields it drew, and a secret it did not draw is cleared.
SECRET_GROUPS = {
    "Models": ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "FIREWORKS_API_KEY", "MISTRAL_API_KEY"),
    "Tools": ("PARALLEL_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY"),
    "Channels": ("TELEGRAM_BOT_TOKEN", "DISCORD_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "CHAT_SERVER_TOKEN"),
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


# A custom secret is one the user named, for a service this build does not
# know: a third-party tool server's API key, say. It is stored beside the
# secrets above and kept apart from them by name. Each name in
# :data:`SECRET_NAMES` has one reader in the code and one place it is sent, and
# a custom secret that could take one of those names would be sent there too.
#
# The keychain cannot be asked which entries it holds, so the store keeps the
# list of custom names itself, in one entry of its own.
CUSTOM_INDEX_NAME = "secret_index"
_CUSTOM_STORED_PREFIX = "custom_"

# What a custom name may be: the shape of an environment variable name. The
# two limits together keep the index entry under the smallest value a backend
# stores, :data:`WINDOWS_MAX_BLOB_BYTES`.
CUSTOM_NAME_MAX_CHARS = 48
MAX_CUSTOM_SECRETS = 24
_CUSTOM_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def check_custom_secret_name(name: str) -> str:
    """``name`` if a custom secret may be called that, or a :class:`SecretStoreError` saying why not."""
    if not isinstance(name, str) or not _CUSTOM_NAME.match(name) or len(name) > CUSTOM_NAME_MAX_CHARS:
        raise SecretStoreError(
            f"{name!r} is not a secret name: use capital letters, digits and '_', starting "
            f"with a letter, at most {CUSTOM_NAME_MAX_CHARS} characters", code="secrets.not_secret_name_use"
        )
    if name in SECRET_NAMES:
        raise SecretStoreError(f"{name} is a built-in secret and cannot be added as a custom one", code="secrets.built_secret_cannot_added")
    return name


def custom_stored_name(name: str) -> str:
    """The keychain entry a custom secret called ``name`` is stored under."""
    return _CUSTOM_STORED_PREFIX + check_custom_secret_name(name).lower()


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

    def get_each(self, secret_names: list) -> dict:
        """Each name's stored value, "" for one that is not stored or cannot be read.

        Read one after another. A store whose reads are slow overrides this
        to run them at the same time.
        """
        values = {}
        for name in secret_names:
            try:
                values[name] = self.get(name) or ""
            except SecretStoreError:
                values[name] = ""
        return values

    def keyring_backend(self) -> Optional[Any]:
        """The ``keyring`` store this backend reads, when there is one.

        ``None`` for an implementation that is not backed by ``keyring`` at
        all, which the passphrase helpers below read as "nothing to unlock".
        """
        return None


def _get_keyring():
    if keyring is None:
        # Name the interpreter: the usual cause is running a different Python
        # than the one the dependencies were installed into (e.g. system Python
        # instead of the project venv).
        detail = f" ({_KEYRING_IMPORT_ERROR})" if _KEYRING_IMPORT_ERROR else ""
        raise SecretStoreError(
            f"keyring is not installed for {sys.executable}{detail}\n"
            f"Install the project dependencies into that interpreter:\n"
            f"    {sys.executable} -m pip install -r requirements.txt", code="secrets.keyring_not_installed_install"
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

    def keyring_backend(self) -> Optional[Any]:
        kr = self._resolve_keyring()
        # The ``keyring`` module is a proxy in front of the backend it selected,
        # and reaching the backend itself takes the extra hop. A subclass that
        # pins one has resolved to the store already.
        get_keyring = getattr(kr, "get_keyring", None)
        return get_keyring() if get_keyring is not None else kr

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
        raise SecretStoreError(f"{WINDOWS_BACKEND_HINT}\n({e})", code="secrets.windows_backend_missing") from e

    cls = getattr(windows_backend, "WinVaultKeyring", None)
    if cls is None:
        raise SecretStoreError(WINDOWS_BACKEND_HINT, code="secrets.windows_backend_missing")
    # ``viable`` is False when pywin32-ctypes is missing or the Win32 API is
    # not reachable. Without this check keyring silently falls back elsewhere.
    if not getattr(cls, "viable", True):
        raise SecretStoreError(WINDOWS_BACKEND_HINT, code="secrets.windows_backend_missing")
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
                f"{WINDOWS_MAX_BLOB_BYTES} bytes", code="secrets.secret_bytes_utf_encoded"
            )


CRYPTFILE_BACKEND_HINT = (
    "The encrypted keyring file backend is unavailable. Install it with "
    "`pip install keyrings.cryptfile`."
)


def _load_crypt_file_keyring(file_name: Optional[str] = None) -> Any:
    """Return a CryptFileKeyring instance, or raise SecretStoreError.

    ``file_name`` names a store of its own in the same folder as the library's
    default file. ``None`` keeps the default file.
    """
    _get_keyring()  # surface "keyring is not installed" first
    try:
        from keyrings.cryptfile.cryptfile import CryptFileKeyring
    except ImportError as e:
        raise SecretStoreError(f"{CRYPTFILE_BACKEND_HINT}\n({e})", code="secrets.cryptfile_backend_missing") from e
    backend = CryptFileKeyring()
    if file_name:
        backend.file_path = os.path.join(os.path.dirname(backend.file_path), file_name)
    return backend


# The most entries of the encrypted file read at the same time. Each read
# holds 64 MiB for its key derivation while it runs.
MAX_PARALLEL_READS = 8


class CryptFileKeyringSecret(KeyringSecret):
    """Secret backend pinned to a passphrase-encrypted keyring file.

    Linux is the platform with no keychain that is reachable everywhere the
    engine runs: Secret Service needs a D-Bus session and a running daemon,
    which an SSH login, a container, or a scheduled job on a shared server does
    not have. An encrypted file has none of those requirements, so the same
    install works on a desktop and on a headless machine.

    Pinning it also means the store a Linux machine uses is a property of this
    code rather than of what ``keyring`` happened to find, which is what keeps
    a session from writing keys into one store and reading from another.

    No ``error_hint``, unlike the Windows backend: once the file is in use, a
    failed read is a passphrase that did not decrypt it, not a backend that is
    missing. The missing-backend case raises with the hint at resolution.

    ``file_name`` identifies the application store in the OS user's data folder.
    """

    def __init__(
        self,
        service_name: str = SERVICE_NAME,
        keyring_backend: Any = None,
        file_name: Optional[str] = None,
    ):
        super().__init__(service_name, keyring_backend)
        self.file_name = file_name
        self._revision = None

    @staticmethod
    def _file_revision(backend: Any) -> Optional[tuple]:
        try:
            info = os.stat(backend.file_path)
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_mtime_ns

    def _resolve_keyring(self) -> Any:
        if self._keyring_backend is None:
            self._keyring_backend = _load_crypt_file_keyring(self.file_name)
        backend = self._keyring_backend
        if self._revision is not None and backend._keyring_key:
            revision = self._file_revision(backend)
            if self._revision != revision:
                # Another project may have rotated the shared passphrase.
                try:
                    if revision is None:
                        backend._keyring_key = None
                    else:
                        backend.keyring_key = backend._keyring_key
                except (OSError, ValueError):
                    backend._keyring_key = None
                self._revision = revision
        return backend

    def get(self, secret_name: str) -> Optional[str]:
        backend = self._resolve_keyring()
        if not backend._keyring_key and os.path.isfile(backend.file_path):
            raise SecretStoreError("the keychain is locked", code="secrets.keychain_locked")
        return super().get(secret_name)

    def get_each(self, secret_names: list) -> dict:
        """Each name's stored value, read on threads, up to one per CPU.

        Every entry of the file is encrypted with its own salt, so each read
        derives a key from the passphrase with Argon2 (15 passes over 64 MiB,
        about a third of a second). Argon2 releases the GIL while it works,
        so reads on separate threads run at the same time.

        The store is resolved and checked once, before the threads start, and
        the threads read through that backend without resolving it again. A
        resolve that finds the file changed can clear the key, and a read
        that finds no key makes ``keyrings.cryptfile`` prompt for the
        passphrase on a process with no terminal.
        """
        workers = min(len(secret_names), os.cpu_count() or 1, MAX_PARALLEL_READS)
        if workers < 2:
            return super().get_each(secret_names)
        try:
            backend = self._resolve_keyring()
        except SecretStoreError:
            return {name: "" for name in secret_names}
        if not backend._keyring_key and os.path.isfile(backend.file_path):
            return {name: "" for name in secret_names}

        def read(name: str) -> str:
            try:
                return backend.get_password(self.service_name, name) or ""
            except Exception:  # scoped to the keyring call, as in KeyringSecret.get()
                return ""

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="semagentic-secrets") as pool:
            return dict(zip(secret_names, pool.map(read, secret_names)))

    def replace_values(self, values: dict[str, str], passphrase: str) -> None:
        """Write a complete encrypted snapshot and publish it in one operation."""
        backend = self._resolve_keyring()
        destination = Path(backend.file_path)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".semagentic-keychain-") as staging:
                pending = _load_crypt_file_keyring()
                pending.file_path = str(Path(staging) / destination.name)
                pending.keyring_key = passphrase
                for name, value in values.items():
                    pending.set_password(self.service_name, name, value)
                revision = self._file_revision(pending)
                os.replace(pending.file_path, destination)
            backend._keyring_key = passphrase
            self._revision = revision
        except (OSError, KeyringError, ValueError) as e:
            raise SecretStoreError(f"could not replace the encrypted keychain file: {e}",
                                   code="secrets.could_not_replace_encrypted") from e


def _encrypted_file_keyring() -> Optional[Any]:
    """Return the active keyring backend if it is a passphrase-locked file.

    The store is the active backend's, not whichever one ``keyring`` would
    select: those differ whenever a backend is pinned, and unlocking anything
    other than the store the session reads leaves it locked.

    Only the class is inspected. ``keyring_key`` is a property whose getter
    unlocks the store, prompting for the passphrase on the way — so reading it
    off the instance would be the very prompt callers use this to avoid.
    """
    try:
        backend = _secret_backend.keyring_backend()
    except Exception:
        # No usable backend is not an unlockable one either, and the callers
        # here are asking a yes/no question during startup. Whatever is wrong
        # surfaces with a better message on the first real read.
        return None
    if backend is None:
        return None
    if not hasattr(type(backend), "keyring_key"):
        return None
    return backend


def secret_store_needs_passphrase() -> bool:
    """Whether the active store is a keyring file *still* waiting to be unlocked.

    Two ways for the answer to be no, and both matter to a caller deciding
    whether to ask a user for one.

    **There is no file yet.** Supplying a passphrase then creates a new empty
    keyring rather than opening one, so that case belongs to
    ``tools/import_secrets_to_os_keychain.py`` and not to a startup prompt.

    **It is already open in this process.** ``unlock_secret_store`` caches the
    passphrase on the backend, and the backend is resolved once and kept for
    the life of the process — so a store unlocked for one session is still
    unlocked for the next one, and asking again would be asking for something
    already given. This is what makes the prompt once per gateway rather than
    once per session: the gateway outlives the client that unlocked it.

    The cached key is read off the private attribute rather than through
    ``keyring_key``, whose getter unlocks the store and prompts on the way —
    the very prompt this exists to avoid. A key that is set is never blank:
    the setter refuses one.
    """
    backend = _encrypted_file_keyring()
    if backend is None:
        return False
    if getattr(backend, "_keyring_key", None):
        return False
    try:
        return os.path.exists(backend.file_path)
    except Exception:
        return False


def secret_store_takes_passphrase() -> bool:
    """Whether the active backend is unlocked with a passphrase at all.

    Unlike :func:`secret_store_needs_passphrase`, this does not care whether
    the file exists yet or is already open in this process — both answer the
    same way for the life of the backend, which is what lets a caller decide
    whether to collect one before it knows anything else about the store.
    """
    return _encrypted_file_keyring() is not None


def unlock_secret_store(passphrase: str) -> None:
    """Unlock the active keyring file so later reads do not prompt.

    The passphrase is the key the store is encrypted with, so this both opens
    it and checks it: ``keyring`` decrypts the file's reference entry and
    raises when the result does not match. A caller that returns without an
    exception has a store it can read.
    """
    backend = _encrypted_file_keyring()
    if backend is None:
        raise SecretStoreError("the active secret store does not take a passphrase", code="secrets.active_secret_store_does")
    try:
        backend.keyring_key = passphrase
        if isinstance(_secret_backend, CryptFileKeyringSecret):
            _secret_backend._revision = _secret_backend._file_revision(backend)
    except SecretStoreError:
        raise
    except Exception as e:  # scoped to the keyring call — see KeyringSecret.get()
        # Backends report this differently — "Incorrect Password" from the
        # reference-entry check, "MAC check failed" from the AEAD tag — and a
        # corrupt file is indistinguishable from a mistyped passphrase, since
        # both are a decryption that did not verify. Say what is known, and
        # keep the backend's own words for the case where it was not a typo.
        backend._keyring_key = None
        raise SecretStoreError(f"the keychain did not open with that passphrase ({e})", code="secrets.keychain_did_not_open")


def default_secret_backend() -> Secret:
    """Return the secret backend appropriate for the current platform.

    Windows and Linux pin a store; macOS takes ``keyring``'s own choice, which
    is the login Keychain. A caller that wants another store passes it to
    :func:`configure_secret_backend` rather than naming one here, so the
    process that writes an API key is always the one that chose where it goes.
    """
    if sys.platform == "win32":
        return WindowsKeyringSecret()
    if sys.platform.startswith("linux"):
        return CryptFileKeyringSecret(file_name=USER_STORE_FILE)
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


def known_secret_groups() -> list:
    """The built-in env var names a caller may set through :func:`set_secrets`, by group.

    Constants, so answering this costs no read of the store at all — it is
    the fields a "Manage secrets" UI always draws, not what is in any of them.
    The custom names are in the store, and :func:`get_secrets` returns them.
    """
    return [{"label": label, "fields": list(names)} for label, names in SECRET_GROUPS.items()]


def custom_secret_names() -> list:
    """The custom secret names this store holds, in the order they were saved.

    Empty for a store that is locked or holds none. An index entry that does
    not parse, or a name in it that could not have been saved, is left out:
    the index is read back from a store the user can also edit by hand.
    """
    try:
        raw = get_secret(CUSTOM_INDEX_NAME)
    except SecretStoreError:
        return []
    return _custom_names_in(raw)


def _custom_names_in(raw: Optional[str]) -> list:
    """The custom secret names the index entry ``raw`` lists. See :func:`custom_secret_names`."""
    try:
        listed = json.loads(raw) if raw else []
    except ValueError:
        return []
    names = []
    for name in listed if isinstance(listed, list) else []:
        try:
            check_custom_secret_name(name)
        except SecretStoreError:
            continue
        if name not in names:
            names.append(name)
    return names[:MAX_CUSTOM_SECRETS]


def get_secrets() -> dict:
    """Every secret's current value: the built-in ones, then the custom ones.

    A built-in secret is keyed by its env var name and is blank when not set.
    A custom secret is keyed by the name the user gave it and appears only
    while it holds a value. Reading a locked store answers blank for every
    built-in name and no custom one, the same as :func:`has_secret` does — a
    caller populating a dialog with what is stored asks this only once the
    store is already unlocked, so a locked read here is nothing being set
    rather than the wrong question.

    Read in two batches, through :meth:`Secret.get_each`: the built-in
    secrets with the custom index, then the custom secrets the index lists.
    """
    first = _secret_backend.get_each([*SECRET_NAMES.values(), CUSTOM_INDEX_NAME])
    values = {env_name: first[secret_name] for env_name, secret_name in SECRET_NAMES.items()}
    names = _custom_names_in(first[CUSTOM_INDEX_NAME])
    custom = _secret_backend.get_each([custom_stored_name(name) for name in names])
    for name in names:
        value = custom[custom_stored_name(name)]
        if value:
            values[name] = value
    return values


def _custom_values(values: dict) -> dict:
    """The custom secrets in ``values``: every non-blank entry that is not a built-in name."""
    custom = {}
    for name, raw in values.items():
        if name in SECRET_NAMES:
            continue
        value = str(raw or "").strip()
        if value:
            custom[check_custom_secret_name(name)] = value
    if len(custom) > MAX_CUSTOM_SECRETS:
        raise SecretStoreError(f"at most {MAX_CUSTOM_SECRETS} custom secrets can be stored", code="secrets.most_custom_secrets_can")
    return custom


def _restart_encrypted_store(passphrase: str) -> None:
    """Replace the encrypted keyring file with an empty one, keyed by ``passphrase``.

    Removes whatever file is there first — including one left over from a
    store that was fully cleared, which keeps its reference entry and its old
    passphrase otherwise (:func:`secret_store_needs_passphrase`) — so
    ``keyring_key``'s setter always takes the *init* path below rather than
    the *unlock* one, and any passphrase given is accepted rather than checked
    against a previous one.
    """
    backend = _encrypted_file_keyring()
    if backend is None:
        raise SecretStoreError("the active secret store does not take a passphrase", code="secrets.active_secret_store_does")
    try:
        path = backend.file_path
    except Exception:
        path = None
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError as e:
            raise SecretStoreError(f"could not replace the encrypted keychain file: {e}", code="secrets.could_not_replace_encrypted")
    # A cached key from an earlier unlock in this process would otherwise make
    # `_init_keyring` think the store is already open under the old passphrase.
    # Set directly rather than through `del backend.keyring_key`: the deleter
    # is `keyrings.cryptfile`'s to have, not this module's to depend on.
    backend._keyring_key = None
    unlock_secret_store(passphrase)


def set_secrets(values: dict, passphrase: str) -> bool:
    """Apply a full set of secret values, and report whether any is now stored.

    ``values`` maps secret names to what a caller typed. A name in
    :data:`SECRET_NAMES` is a built-in secret, and any other name is a custom
    one. A blank or absent value clears that secret rather than leaving it
    alone, so blanking every field and calling this is how all of them are
    removed, and a custom secret left out of ``values`` is deleted.

    The custom names are checked before anything is written or deleted, so a
    name that is refused leaves the store as it was.

    ``values`` is always the whole of what the store should hold afterwards,
    not an edit to what a passphrase would otherwise have to unlock first — so
    when the active backend takes a passphrase, this starts the encrypted file
    fresh under the one given rather than requiring it to be the one that
    already opens it. A caller choosing to type the same passphrase again gets
    the same store back; one choosing a different one has just rotated it. A
    blank passphrase still raises, since a store with no passphrase at all is
    not what "starting fresh" means here.
    """
    custom = _custom_values(values)
    if isinstance(_secret_backend, CryptFileKeyringSecret):
        if not passphrase:
            raise SecretStoreError("a passphrase is required to store secrets in the OS keychain", code="secrets.passphrase_required_store_secrets")
        entries = {secret_name: str(values.get(env_name) or "").strip()
                   for env_name, secret_name in SECRET_NAMES.items()}
        entries = {name: value for name, value in entries.items() if value}
        if custom:
            entries.update({custom_stored_name(name): value for name, value in custom.items()})
            entries[CUSTOM_INDEX_NAME] = json.dumps(list(custom))
        _secret_backend.replace_values(entries, passphrase)
        return bool(entries)
    if secret_store_takes_passphrase():
        if not passphrase:
            raise SecretStoreError("a passphrase is required to store secrets in the OS keychain", code="secrets.passphrase_required_store_secrets")
        _restart_encrypted_store(passphrase)

    for env_name, secret_name in SECRET_NAMES.items():
        value = str(values.get(env_name) or "").strip()
        if value:
            set_secret(secret_name, value)
        elif has_secret(secret_name):
            delete_secret(secret_name)

    # Read before the index is rewritten: on a store that was not started
    # fresh above, this is the only record of which entries to delete.
    for name in custom_secret_names():
        if name not in custom:
            stored_name = custom_stored_name(name)
            if has_secret(stored_name):
                delete_secret(stored_name)
    for name, value in custom.items():
        set_secret(custom_stored_name(name), value)
    if custom:
        set_secret(CUSTOM_INDEX_NAME, json.dumps(list(custom)))
    elif has_secret(CUSTOM_INDEX_NAME):
        delete_secret(CUSTOM_INDEX_NAME)

    return bool(custom) or any(has_secret(secret_name) for secret_name in SECRET_NAMES.values())

