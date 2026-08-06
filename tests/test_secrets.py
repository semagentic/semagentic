"""Tests for keychain-backed secrets."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.config import AppConfig  # noqa: E402
from semagentic.runtime.providers import ProviderKind  # noqa: E402


class FakeKeyring:
    def __init__(self):
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        self.data.pop((service, username), None)


class FailingEncryptedKeyring(FakeKeyring):
    def get_password(self, service, username):
        print("Please enter password for encrypted keyring:", file=sys.stderr)
        print("error: MAC check failed", file=sys.stderr)
        raise ValueError("MAC check failed")


class UnlockedEncryptedKeyring(FakeKeyring):
    keyring_key = b"unlocked"


def _swap_keyring():
    """Install a fake keyring module and a backend that reads from it.

    The active backend is pinned to the generic KeyringSecret so the test
    behaves identically regardless of the host platform (on Windows the default
    backend is WindowsKeyringSecret, which ignores the module-level keyring).
    """
    fake = FakeKeyring()
    old = (secrets_mod.keyring, secrets_mod.active_secret_backend())
    secrets_mod.keyring = fake
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret())
    return old, fake


def _restore_keyring(old):
    old_keyring, old_backend = old
    secrets_mod.keyring = old_keyring
    secrets_mod.configure_secret_backend(old_backend)


class MemorySecret(secrets_mod.Secret):
    def __init__(self):
        self.data = {}

    def get(self, secret_name: str):
        return self.data.get(secret_name)

    def set(self, secret_name: str, value: str) -> None:
        self.data[secret_name] = value

    def delete(self, secret_name: str) -> None:
        self.data.pop(secret_name, None)


def test_provider_kind_credential_flags():
    # has_credentials() reports whether a provider requires auth at all: the
    # remote providers (Anthropic, OpenAI) do, the local Ollama provider does
    # not. It is a static property of the provider and does not consult the
    # keychain.
    assert ProviderKind.ANTHROPIC.has_credentials() is True
    assert ProviderKind.OPENAI.has_credentials() is True
    assert ProviderKind.OLLAMA.has_credentials() is False


def test_appconfig_does_not_load_dotenv_secrets():
    old, fake = _swap_keyring()
    previous = os.environ.get("ANTHROPIC_API_KEY")
    try:
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".env").write_text("ANTHROPIC_API_KEY=from-env-file\n", encoding="utf-8")
            os.environ.pop("ANTHROPIC_API_KEY", None)
            AppConfig.load(cwd=d)
            assert os.environ.get("ANTHROPIC_API_KEY") is None
            assert fake.get_password(secrets_mod.SERVICE_NAME, "anthropic_api_key") is None
    finally:
        if previous is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = previous
        _restore_keyring(old)


def test_secret_backend_can_be_swapped_without_changing_callers():
    original_backend = secrets_mod.active_secret_backend()
    memory_backend = MemorySecret()
    secrets_mod.configure_secret_backend(memory_backend)
    try:
        secrets_mod.set_secret("openai_api_key", "abc")
        assert secrets_mod.get_secret("openai_api_key") == "abc"
        assert secrets_mod.has_secret("openai_api_key") is True
        secrets_mod.delete_secret("openai_api_key")
        assert secrets_mod.get_secret("openai_api_key") is None
    finally:
        secrets_mod.configure_secret_backend(original_backend)


def test_failing_encrypted_backend_raises_secret_store_error():
    old_keyring = secrets_mod.keyring
    old_backend = secrets_mod.active_secret_backend()
    secrets_mod.keyring = FailingEncryptedKeyring()
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret())
    try:
        try:
            secrets_mod.get_secret("anthropic_api_key")
        except secrets_mod.SecretStoreError as e:
            assert "MAC check failed" in str(e)
        else:
            raise AssertionError("expected SecretStoreError")
    finally:
        secrets_mod.configure_secret_backend(old_backend)
        secrets_mod.keyring = old_keyring


def test_unlocked_encrypted_backend_missing_secret_is_not_error():
    old_keyring = secrets_mod.keyring
    old_backend = secrets_mod.active_secret_backend()
    secrets_mod.keyring = UnlockedEncryptedKeyring()
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret())
    try:
        assert secrets_mod.get_secret("anthropic_api_key") is None
    finally:
        secrets_mod.configure_secret_backend(old_backend)
        secrets_mod.keyring = old_keyring


def test_default_backend_is_windows_on_win32():
    old_platform = sys.platform
    try:
        sys.platform = "win32"
        assert isinstance(
            secrets_mod.default_secret_backend(), secrets_mod.WindowsKeyringSecret
        )
        sys.platform = "linux"
        backend = secrets_mod.default_secret_backend()
        assert isinstance(backend, secrets_mod.KeyringSecret)
        assert not isinstance(backend, secrets_mod.WindowsKeyringSecret)
    finally:
        sys.platform = old_platform


def test_windows_backend_honours_the_same_secret_contract():
    """WindowsKeyringSecret must be a drop-in for KeyringSecret."""
    fake = FakeKeyring()
    backend = secrets_mod.WindowsKeyringSecret(keyring_backend=fake)
    old_backend = secrets_mod.active_secret_backend()
    secrets_mod.configure_secret_backend(backend)
    try:
        assert secrets_mod.get_secret("tavily_api_key") is None
        assert secrets_mod.has_secret("tavily_api_key") is False
        secrets_mod.set_secret("tavily_api_key", "tvly-123")
        assert secrets_mod.get_secret("tavily_api_key") == "tvly-123"
        assert secrets_mod.has_secret("tavily_api_key") is True
        # Stored under the shared service name, same as every other backend.
        assert fake.data[(secrets_mod.SERVICE_NAME, "tavily_api_key")] == "tvly-123"
        secrets_mod.delete_secret("tavily_api_key")
        assert secrets_mod.get_secret("tavily_api_key") is None
    finally:
        secrets_mod.configure_secret_backend(old_backend)


def test_windows_backend_rejects_oversized_secret():
    fake = FakeKeyring()
    backend = secrets_mod.WindowsKeyringSecret(keyring_backend=fake)
    oversized = "x" * (secrets_mod.WINDOWS_MAX_BLOB_BYTES // 2 + 1)
    try:
        backend.set("openai_api_key", oversized)
    except secrets_mod.SecretStoreError as e:
        assert "exceeds the Windows Credential Manager limit" in str(e)
    else:
        raise AssertionError("expected SecretStoreError")
    # Nothing was written.
    assert fake.data == {}
    # A normal-sized key still goes through.
    backend.set("openai_api_key", "sk-short")
    assert backend.get("openai_api_key") == "sk-short"


def test_windows_backend_errors_carry_setup_hint():
    class BrokenKeyring(FakeKeyring):
        def get_password(self, service, username):
            raise OSError("Element not found")

    backend = secrets_mod.WindowsKeyringSecret(keyring_backend=BrokenKeyring())
    try:
        backend.get("anthropic_api_key")
    except secrets_mod.SecretStoreError as e:
        assert "Element not found" in str(e)
        assert "pywin32-ctypes" in str(e)
    else:
        raise AssertionError("expected SecretStoreError")


def test_windows_backend_resolution_fails_loudly_without_backend():
    """No silent fallback to some other store when the Win32 backend is unusable."""
    old_keyring = secrets_mod.keyring
    secrets_mod.keyring = None
    backend = secrets_mod.WindowsKeyringSecret()
    try:
        backend.get("anthropic_api_key")
    except secrets_mod.SecretStoreError as e:
        assert "keyring is not installed" in str(e)
    else:
        raise AssertionError("expected SecretStoreError")
    finally:
        secrets_mod.keyring = old_keyring


if __name__ == "__main__":
    test_provider_kind_credential_flags()
    test_appconfig_does_not_load_dotenv_secrets()
    test_secret_backend_can_be_swapped_without_changing_callers()
    test_failing_encrypted_backend_raises_secret_store_error()
    test_unlocked_encrypted_backend_missing_secret_is_not_error()
    test_default_backend_is_windows_on_win32()
    test_windows_backend_honours_the_same_secret_contract()
    test_windows_backend_rejects_oversized_secret()
    test_windows_backend_errors_carry_setup_hint()
    test_windows_backend_resolution_fails_loudly_without_backend()
    print("all tests passed")
