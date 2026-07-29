"""Tests for keychain-backed secrets and migration helpers."""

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


def _swap_keyring():
    fake = FakeKeyring()
    old = secrets_mod.keyring
    secrets_mod.keyring = fake
    return old, fake


class MemorySecret(secrets_mod.Secret):
    def __init__(self):
        self.data = {}

    def get(self, secret_name: str):
        return self.data.get(secret_name)

    def set(self, secret_name: str, value: str) -> None:
        self.data[secret_name] = value

    def delete(self, secret_name: str) -> None:
        self.data.pop(secret_name, None)


def test_import_env_secrets_writes_to_keychain():
    old, fake = _swap_keyring()
    try:
        imported = secrets_mod.import_env_secrets(
            {
                "ANTHROPIC_API_KEY": "a",
                "OPENAI_API_KEY": "o",
            }
        )
        assert imported == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
        assert fake.get_password(secrets_mod.SERVICE_NAME, "anthropic_api_key") == "a"
        assert fake.get_password(secrets_mod.SERVICE_NAME, "openai_api_key") == "o"
    finally:
        secrets_mod.keyring = old


def test_provider_kind_uses_keychain_for_credentials():
    old, fake = _swap_keyring()
    try:
        fake.set_password(secrets_mod.SERVICE_NAME, "anthropic_api_key", "secret")
        assert ProviderKind.ANTHROPIC.has_credentials() is True
        fake.delete_password(secrets_mod.SERVICE_NAME, "anthropic_api_key")
        assert ProviderKind.ANTHROPIC.has_credentials() is False
    finally:
        secrets_mod.keyring = old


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
        secrets_mod.keyring = old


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


if __name__ == "__main__":
    test_import_env_secrets_writes_to_keychain()
    test_provider_kind_uses_keychain_for_credentials()
    test_appconfig_does_not_load_dotenv_secrets()
    test_secret_backend_can_be_swapped_without_changing_callers()
    print("all tests passed")
