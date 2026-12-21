"""Tests for keychain-backed secrets."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.config import AgentConfig  # noqa: E402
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


class FakeEncryptedKeyring(FakeKeyring):
    """Stands in for the cryptfile backend: a file locked by a passphrase.

    The ``keyring_key`` getter raises instead of returning a value, because on
    the real backend reading it is what unlocks the store — and prompts for the
    passphrase to do it. Anything that reads it fails this test loudly.
    """

    PASSPHRASE = "correct horse battery staple"

    def __init__(self, file_path: str):
        super().__init__()
        self.file_path = file_path
        self.unlocked = False
        # Where the real backend caches an accepted passphrase, and the only
        # readable sign that the store is already open — the property above
        # cannot be asked without prompting.
        self._keyring_key = None

    @property
    def keyring_key(self):
        raise AssertionError("reading keyring_key prompts; nothing may read it")

    @keyring_key.setter
    def keyring_key(self, value):
        # The messages the real backend raises, which callers match on.
        if not value.strip():
            raise ValueError("Invalid blank password")
        if value != self.PASSPHRASE:
            raise ValueError("Incorrect Password")
        self._keyring_key = value
        self.unlocked = True


class FakeKeyringModule:
    """The one part of the ``keyring`` module that ``secrets`` reaches for."""

    def __init__(self, backend):
        self._backend = backend

    def get_keyring(self):
        return self._backend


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


def test_no_config_or_settings_path_loads_a_dotenv_secret(monkeypatch):
    """Neither layer that reads files may carry a key out of one.

    A key lives in the OS keychain, put there by
    ``tools/import_secrets_to_os_keychain.py``. Loading the settings and
    building a config are the two things a startup does that read files, and
    neither may pick a key up from one sitting in the working directory.
    """
    from semagentic.supervisor.settings import load_system_settings

    old, fake = _swap_keyring()
    monkeypatch.setattr(os, "environ", dict(os.environ))
    try:
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".env.local").write_text(
                "ANTHROPIC_API_KEY=from-env-file\n", encoding="utf-8"
            )
            Path(d, ".secrets.local").write_text(
                "ANTHROPIC_API_KEY=from-secrets-file\n", encoding="utf-8"
            )
            os.environ.pop("ANTHROPIC_API_KEY", None)
            # From inside the directory holding them, so anything reading the
            # current one finds these files.
            monkeypatch.chdir(d)

            load_system_settings()
            AgentConfig()

            assert os.environ.get("ANTHROPIC_API_KEY") is None
            assert fake.get_password(secrets_mod.SERVICE_NAME, "anthropic_api_key") is None
    finally:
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


def test_each_platform_gets_its_own_store():
    old_platform = sys.platform
    try:
        sys.platform = "win32"
        assert isinstance(
            secrets_mod.default_secret_backend(), secrets_mod.WindowsKeyringSecret
        )
        sys.platform = "linux"
        assert isinstance(
            secrets_mod.default_secret_backend(), secrets_mod.CryptFileKeyringSecret
        )
        sys.platform = "darwin"
        backend = secrets_mod.default_secret_backend()
        assert type(backend) is secrets_mod.KeyringSecret
    finally:
        sys.platform = old_platform


def test_the_shell_cannot_choose_where_api_keys_are_stored(monkeypatch):
    """``keyring``'s own variable, and the store it names would be the one an
    API key is written to. The platform's pinned store answers instead."""
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    old_platform = sys.platform
    try:
        sys.platform = "linux"
        assert isinstance(
            secrets_mod.default_secret_backend(), secrets_mod.CryptFileKeyringSecret
        )
        sys.platform = "win32"
        assert isinstance(
            secrets_mod.default_secret_backend(), secrets_mod.WindowsKeyringSecret
        )
    finally:
        sys.platform = old_platform


def test_another_store_is_chosen_in_process_and_not_by_a_variable():
    """The one way to a store not pinned here, and it is a call: the process
    that writes an API key is the one that chose where it goes."""
    original = secrets_mod.active_secret_backend()
    chosen = secrets_mod.KeyringSecret()
    secrets_mod.configure_secret_backend(chosen)
    try:
        assert secrets_mod.active_secret_backend() is chosen
    finally:
        secrets_mod.configure_secret_backend(original)


def test_the_linux_store_is_resolved_lazily():
    """Constructing the backend must not touch the keyring file.

    ``default_secret_backend()`` runs at import, in every process that imports
    the module. Resolving there would open — or create — the user's store as a
    side effect of an import that may never read a secret.
    """
    backend = secrets_mod.CryptFileKeyringSecret()
    assert backend._keyring_backend is None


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


def _swap_keyring_module(backend):
    """Install a stand-in for the ``keyring`` module and a backend reading it.

    The active backend is pinned to the generic KeyringSecret, which is the one
    that goes through the module. The platform default may pin a store of its
    own and would ignore the stand-in entirely.
    """
    old = (secrets_mod.keyring, secrets_mod.active_secret_backend())
    secrets_mod.keyring = FakeKeyringModule(backend)
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret())
    return old


def test_a_store_with_no_passphrase_is_not_asked_for_one():
    old = _swap_keyring_module(FakeKeyring())
    try:
        assert secrets_mod.secret_store_needs_passphrase() is False
    finally:
        _restore_keyring(old)


def test_a_locked_keyring_file_needs_a_passphrase():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        with open(path, "wb") as fh:
            fh.write(b"encrypted")
        old = _swap_keyring_module(FakeEncryptedKeyring(path))
        try:
            assert secrets_mod.secret_store_needs_passphrase() is True
        finally:
            _restore_keyring(old)


def test_a_store_already_unlocked_in_this_process_is_not_asked_again():
    """The question is whether it is *still* locked, not whether a file exists.

    The backend is resolved once and kept for the life of the process, and the
    passphrase is cached on it — so a store opened for one session is open for
    the next. Answering from the file's existence alone asks every session for
    a passphrase that was already given, which is what a long-lived gateway
    makes visible.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        with open(path, "wb") as fh:
            fh.write(b"encrypted")
        backend = FakeEncryptedKeyring(path)
        old = _swap_keyring_module(backend)
        try:
            assert secrets_mod.secret_store_needs_passphrase() is True
            secrets_mod.unlock_secret_store(FakeEncryptedKeyring.PASSPHRASE)
            # Same file, same process, and now open.
            assert os.path.exists(path)
            assert secrets_mod.secret_store_needs_passphrase() is False
        finally:
            _restore_keyring(old)


def test_a_wrong_passphrase_leaves_the_store_asking():
    """Only an accepted passphrase counts as open, so a typo asks again."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        with open(path, "wb") as fh:
            fh.write(b"encrypted")
        old = _swap_keyring_module(FakeEncryptedKeyring(path))
        try:
            try:
                secrets_mod.unlock_secret_store("wrong")
            except secrets_mod.SecretStoreError:
                pass
            else:
                raise AssertionError("expected SecretStoreError")
            assert secrets_mod.secret_store_needs_passphrase() is True
        finally:
            _restore_keyring(old)


def test_a_keyring_file_that_does_not_exist_yet_is_not_unlocked_at_startup():
    """Supplying a passphrase would create an empty store, not open one.

    Populating the keychain is the import tool's job, and a prompt here would
    silently make a second, empty keyring out of a first-run typo.
    """
    with tempfile.TemporaryDirectory() as tmp:
        missing = os.path.join(tmp, "cryptfile_pass.cfg")
        old = _swap_keyring_module(FakeEncryptedKeyring(missing))
        try:
            assert secrets_mod.secret_store_needs_passphrase() is False
        finally:
            _restore_keyring(old)


def test_unlocking_opens_the_store_without_reading_the_locked_property():
    backend = FakeEncryptedKeyring("/nonexistent")
    old = _swap_keyring_module(backend)
    try:
        secrets_mod.unlock_secret_store(FakeEncryptedKeyring.PASSPHRASE)
        assert backend.unlocked is True
    finally:
        _restore_keyring(old)


def test_a_wrong_passphrase_raises_secret_store_error():
    backend = FakeEncryptedKeyring("/nonexistent")
    old = _swap_keyring_module(backend)
    try:
        secrets_mod.unlock_secret_store("wrong")
    except secrets_mod.SecretStoreError as e:
        # Plain language first, then the backend's own words for a failure
        # that was not a typo.
        assert "did not open with that passphrase" in str(e)
        assert "Incorrect Password" in str(e)
        assert backend.unlocked is False
    else:
        raise AssertionError("expected SecretStoreError")
    finally:
        _restore_keyring(old)


def test_a_blank_passphrase_is_refused():
    backend = FakeEncryptedKeyring("/nonexistent")
    old = _swap_keyring_module(backend)
    try:
        secrets_mod.unlock_secret_store("")
    except secrets_mod.SecretStoreError as e:
        assert "blank password" in str(e)
    else:
        raise AssertionError("expected SecretStoreError")
    finally:
        _restore_keyring(old)


def test_unlocking_a_store_that_takes_no_passphrase_is_an_error():
    old = _swap_keyring_module(FakeKeyring())
    try:
        secrets_mod.unlock_secret_store("anything")
    except secrets_mod.SecretStoreError as e:
        assert "does not take a passphrase" in str(e)
    else:
        raise AssertionError("expected SecretStoreError")
    finally:
        _restore_keyring(old)


class RotatableEncryptedKeyring(FakeKeyring):
    """Models the real backend's file-existence-dependent ``keyring_key``.

    ``FakeEncryptedKeyring`` above always checks a fixed passphrase, which
    cannot tell a rotate (file removed, then recreated) from an ordinary wrong
    guess. This one accepts whatever passphrase is given when its file does
    not exist and only checks one given against an existing file — the same
    split ``keyrings.cryptfile``'s own ``_init_file``/``_unlock`` makes.
    """

    def __init__(self, file_path: str, initial_passphrase: Optional[str] = None):
        super().__init__()
        self.file_path = file_path
        self._keyring_key = None
        self._file_passphrase = initial_passphrase
        if initial_passphrase is not None:
            Path(file_path).write_text("reference entry")

    @property
    def keyring_key(self):
        raise AssertionError("reading keyring_key prompts; nothing may read it")

    @keyring_key.setter
    def keyring_key(self, value):
        if not value.strip():
            raise ValueError("Invalid blank password")
        if os.path.exists(self.file_path):
            if value != self._file_passphrase:
                raise ValueError("Incorrect Password")
        else:
            Path(self.file_path).write_text("reference entry")
            self._file_passphrase = value
        self._keyring_key = value

    @keyring_key.deleter
    def keyring_key(self):
        self._keyring_key = None


def _use_encrypted_backend(backend):
    """Configure the active backend to read and write through ``backend`` directly.

    Unlike ``_swap_keyring_module``, this is for exercising ``get_secret``/
    ``set_secret`` themselves, not just the passphrase helpers that go through
    ``keyring_backend()`` — those calls resolve ``self._keyring_backend``
    directly rather than by way of a module-level ``keyring`` proxy.
    """
    old = secrets_mod.active_secret_backend()
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret(keyring_backend=backend))
    return old


def test_set_secrets_rotates_the_passphrase_of_a_cleared_store():
    """A store cleared to empty keeps its file and its old passphrase.

    ``set_secrets`` is given the whole of what should be stored, so a
    different passphrase does not need the old one to still open it — it
    starts the file fresh, and only what is in ``values`` afterwards.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        backend = RotatableEncryptedKeyring(path, initial_passphrase="old-passphrase")
        old = _use_encrypted_backend(backend)
        try:
            stored = secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-new"}, "brand-new-passphrase")
            assert stored is True
            assert backend._file_passphrase == "brand-new-passphrase"
            assert secrets_mod.get_secret("anthropic_api_key") == "sk-new"
        finally:
            secrets_mod.configure_secret_backend(old)


def test_set_secrets_requires_a_passphrase_when_the_backend_takes_one():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        backend = RotatableEncryptedKeyring(path)
        old = _use_encrypted_backend(backend)
        try:
            secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-new"}, "")
        except secrets_mod.SecretStoreError as e:
            assert "a passphrase is required" in str(e)
        else:
            raise AssertionError("expected SecretStoreError")
        finally:
            secrets_mod.configure_secret_backend(old)


def test_set_secrets_clears_a_blank_field_and_reports_status():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        backend = RotatableEncryptedKeyring(path)
        old = _use_encrypted_backend(backend)
        try:
            assert secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-1"}, "pw") is True
            assert secrets_mod.set_secrets({"ANTHROPIC_API_KEY": ""}, "pw") is False
            assert secrets_mod.get_secret("anthropic_api_key") is None
        finally:
            secrets_mod.configure_secret_backend(old)



def test_every_built_in_secret_is_in_exactly_one_group():
    """A dialog writes back the fields it drew, so a secret in no group would be cleared."""
    grouped = [name for group in secrets_mod.known_secret_groups() for name in group["fields"]]

    assert sorted(grouped) == sorted(secrets_mod.SECRET_NAMES)
    assert len(grouped) == len(set(grouped))


# -- custom secrets ---------------------------------------------------------

def _use_memory_backend():
    """A store that takes no passphrase, as the macOS and Windows ones take none."""
    old = secrets_mod.active_secret_backend()
    backend = MemorySecret()
    secrets_mod.configure_secret_backend(backend)
    return old, backend


def test_a_custom_secret_is_stored_beside_the_built_in_ones_and_read_back():
    old, backend = _use_memory_backend()
    try:
        stored = secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-1", "ACME_API_KEY": " acme-1 "}, "")

        assert stored is True
        assert secrets_mod.custom_secret_names() == ["ACME_API_KEY"]
        assert secrets_mod.get_secrets()["ANTHROPIC_API_KEY"] == "sk-1"
        assert secrets_mod.get_secrets()["ACME_API_KEY"] == "acme-1"
        # Under a name of its own, which no built-in secret's reader asks for.
        assert backend.data["custom_acme_api_key"] == "acme-1"
        assert not set(backend.data) & {"acme_api_key", "ACME_API_KEY"}
    finally:
        secrets_mod.configure_secret_backend(old)


def test_a_custom_secret_alone_counts_as_something_stored():
    old, _ = _use_memory_backend()
    try:
        assert secrets_mod.set_secrets({"ACME_API_KEY": "acme-1"}, "") is True
    finally:
        secrets_mod.configure_secret_backend(old)


def test_a_custom_secret_left_out_of_the_next_save_is_deleted():
    """The save is the whole of what the store should hold, custom secrets included."""
    old, backend = _use_memory_backend()
    try:
        secrets_mod.set_secrets({"ACME_API_KEY": "acme-1", "OTHER_TOKEN": "other-1"}, "")

        secrets_mod.set_secrets({"OTHER_TOKEN": "other-2"}, "")

        assert secrets_mod.custom_secret_names() == ["OTHER_TOKEN"]
        assert "custom_acme_api_key" not in backend.data
        assert backend.data["custom_other_token"] == "other-2"

        assert secrets_mod.set_secrets({"OTHER_TOKEN": ""}, "") is False
        assert backend.data == {}
    finally:
        secrets_mod.configure_secret_backend(old)


@pytest.mark.parametrize("name", ["acme_api_key", "ACME-KEY", "1ST_KEY", "_KEY", "ACME KEY", "A" * 49, ""])
def test_a_custom_name_has_the_shape_of_an_environment_variable_name(name):
    with pytest.raises(secrets_mod.SecretStoreError) as raised:
        secrets_mod.check_custom_secret_name(name)
    assert raised.value.code == "secrets.not_secret_name_use"


def test_a_custom_secret_may_not_take_a_built_in_name():
    """Each built-in name has one reader and one place it is sent."""
    for name in secrets_mod.SECRET_NAMES:
        with pytest.raises(secrets_mod.SecretStoreError) as raised:
            secrets_mod.check_custom_secret_name(name)
        assert raised.value.code == "secrets.built_secret_cannot_added"


def test_a_refused_custom_name_leaves_the_store_as_it_was():
    """Checked before the encrypted file is started fresh, which deletes it."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cryptfile_pass.cfg")
        backend = RotatableEncryptedKeyring(path)
        old = _use_encrypted_backend(backend)
        try:
            secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-1"}, "first-passphrase")

            with pytest.raises(secrets_mod.SecretStoreError) as raised:
                secrets_mod.set_secrets({"ANTHROPIC_API_KEY": "sk-2", "bad name": "x"}, "second-passphrase")
            assert raised.value.code == "secrets.not_secret_name_use"

            assert backend._file_passphrase == "first-passphrase"
            assert secrets_mod.get_secret("anthropic_api_key") == "sk-1"
        finally:
            secrets_mod.configure_secret_backend(old)


def test_a_blank_custom_secret_is_not_stored_and_its_name_is_not_checked():
    old, backend = _use_memory_backend()
    try:
        assert secrets_mod.set_secrets({"not a name": "   "}, "") is False
        assert backend.data == {}
    finally:
        secrets_mod.configure_secret_backend(old)


def test_more_custom_secrets_than_the_store_indexes_are_refused():
    old, backend = _use_memory_backend()
    try:
        too_many = {f"KEY_{n}": "v" for n in range(secrets_mod.MAX_CUSTOM_SECRETS + 1)}
        with pytest.raises(secrets_mod.SecretStoreError) as raised:
            secrets_mod.set_secrets(too_many, "")
        assert raised.value.code == "secrets.most_custom_secrets_can"
        assert backend.data == {}
    finally:
        secrets_mod.configure_secret_backend(old)


def test_the_largest_index_fits_the_smallest_store():
    names = ["A" * secrets_mod.CUSTOM_NAME_MAX_CHARS] * secrets_mod.MAX_CUSTOM_SECRETS
    assert len(json.dumps(names).encode("utf-16-le")) <= secrets_mod.WINDOWS_MAX_BLOB_BYTES


def test_an_index_that_does_not_parse_lists_no_custom_secret():
    old, backend = _use_memory_backend()
    try:
        backend.data[secrets_mod.CUSTOM_INDEX_NAME] = "not json"
        assert secrets_mod.custom_secret_names() == []

        backend.data[secrets_mod.CUSTOM_INDEX_NAME] = json.dumps(["ACME_API_KEY", "ANTHROPIC_API_KEY", "bad name", 7])
        assert secrets_mod.custom_secret_names() == ["ACME_API_KEY"]
    finally:
        secrets_mod.configure_secret_backend(old)


class ThreadedEncryptedKeyring(FakeKeyring):
    """An unlocked encrypted file whose reads can be made to wait for each other."""

    def __init__(self, file_path: str, barrier=None, unreadable=()):
        super().__init__()
        self.file_path = file_path
        self._keyring_key = "passphrase"
        self.barrier = barrier
        self.unreadable = set(unreadable)

    def get_password(self, service, username):
        if self.barrier is not None:
            self.barrier.wait()
        if username in self.unreadable:
            raise ValueError("MAC check failed")
        return super().get_password(service, username)


def test_the_encrypted_store_reads_its_entries_at_the_same_time(tmp_path, monkeypatch):
    """Each read waits until all three have started, so reads one after another never finish."""
    monkeypatch.setattr(secrets_mod.os, "cpu_count", lambda: 4)
    fake = ThreadedEncryptedKeyring(str(tmp_path / "store.cfg"), barrier=threading.Barrier(3, timeout=5))
    backend = secrets_mod.CryptFileKeyringSecret(keyring_backend=fake)
    for name in ("a", "b", "c"):
        fake.set_password(backend.service_name, name, name + "-value")

    assert backend.get_each(["a", "b", "c"]) == {"a": "a-value", "b": "b-value", "c": "c-value"}


def test_get_secrets_reads_the_encrypted_store_in_parallel_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets_mod.os, "cpu_count", lambda: 4)
    fake = ThreadedEncryptedKeyring(str(tmp_path / "store.cfg"))
    backend = secrets_mod.CryptFileKeyringSecret(keyring_backend=fake)
    fake.set_password(backend.service_name, "anthropic_api_key", "sk-1")
    fake.set_password(backend.service_name, "custom_acme_api_key", "acme-1")
    fake.set_password(backend.service_name, secrets_mod.CUSTOM_INDEX_NAME, json.dumps(["ACME_API_KEY"]))
    old = secrets_mod.active_secret_backend()
    secrets_mod.configure_secret_backend(backend)
    try:
        values = secrets_mod.get_secrets()
    finally:
        secrets_mod.configure_secret_backend(old)

    assert values["ANTHROPIC_API_KEY"] == "sk-1"
    assert values["ACME_API_KEY"] == "acme-1"
    assert values["OPENAI_API_KEY"] == ""


def test_a_locked_encrypted_store_is_not_read_on_threads(tmp_path, monkeypatch):
    """A read with no key would make the library prompt for the passphrase."""
    monkeypatch.setattr(secrets_mod.os, "cpu_count", lambda: 4)
    path = tmp_path / "store.cfg"
    path.write_text("reference entry")

    class Locked(FakeKeyring):
        file_path = str(path)
        _keyring_key = None

        def get_password(self, service, username):
            raise AssertionError("a read of a locked file prompts for the passphrase")

    backend = secrets_mod.CryptFileKeyringSecret(keyring_backend=Locked())

    assert backend.get_each(["a", "b"]) == {"a": "", "b": ""}


def test_one_unreadable_entry_leaves_the_others_read(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets_mod.os, "cpu_count", lambda: 4)
    fake = ThreadedEncryptedKeyring(str(tmp_path / "store.cfg"), unreadable={"b"})
    backend = secrets_mod.CryptFileKeyringSecret(keyring_backend=fake)
    for name in ("a", "b", "c"):
        fake.set_password(backend.service_name, name, name + "-value")

    assert backend.get_each(["a", "b", "c"]) == {"a": "a-value", "b": "", "c": "c-value"}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux encrypted keyring backend")
def test_linux_shared_store_can_be_opened_by_a_second_worker_after_rotation(tmp_path, monkeypatch):
    def worker():
        keyring_backend = secrets_mod._load_crypt_file_keyring()
        keyring_backend.file_path = str(tmp_path / secrets_mod.USER_STORE_FILE)
        return secrets_mod.CryptFileKeyringSecret(keyring_backend=keyring_backend)

    writer, reader = worker(), worker()
    monkeypatch.setattr(secrets_mod, "_secret_backend", writer)
    assert secrets_mod.set_secrets({"OPENAI_API_KEY": "first"}, "one")
    monkeypatch.setattr(secrets_mod, "_secret_backend", reader)
    assert secrets_mod.secret_store_needs_passphrase()
    secrets_mod.unlock_secret_store("one")
    assert secrets_mod.get_secret("openai_api_key") == "first"

    monkeypatch.setattr(secrets_mod, "_secret_backend", writer)
    assert secrets_mod.set_secrets({"OPENAI_API_KEY": "second"}, "two")
    monkeypatch.setattr(secrets_mod, "_secret_backend", reader)
    assert secrets_mod.secret_store_needs_passphrase()
    secrets_mod.unlock_secret_store("two")
    assert secrets_mod.get_secret("openai_api_key") == "second"


if __name__ == "__main__":
    test_provider_kind_credential_flags()
    test_appconfig_does_not_load_dotenv_secrets()
    test_secret_backend_can_be_swapped_without_changing_callers()
    test_failing_encrypted_backend_raises_secret_store_error()
    test_unlocked_encrypted_backend_missing_secret_is_not_error()
    test_each_platform_gets_its_own_store()
    test_naming_a_keyring_backend_hands_the_choice_back_to_keyring()
    test_the_linux_store_is_resolved_lazily()
    test_windows_backend_honours_the_same_secret_contract()
    test_windows_backend_rejects_oversized_secret()
    test_windows_backend_errors_carry_setup_hint()
    test_windows_backend_resolution_fails_loudly_without_backend()
    test_a_store_with_no_passphrase_is_not_asked_for_one()
    test_a_locked_keyring_file_needs_a_passphrase()
    test_a_keyring_file_that_does_not_exist_yet_is_not_unlocked_at_startup()
    test_unlocking_opens_the_store_without_reading_the_locked_property()
    test_a_store_already_unlocked_in_this_process_is_not_asked_again()
    test_a_wrong_passphrase_leaves_the_store_asking()
    test_a_wrong_passphrase_raises_secret_store_error()
    test_a_blank_passphrase_is_refused()
    test_unlocking_a_store_that_takes_no_passphrase_is_an_error()
    print("all tests passed")
