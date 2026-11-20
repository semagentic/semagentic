#!/usr/bin/env python3
"""Import API keys from a .secrets.local file into the user's Semagentic store.

This script reads known Semagentic API key env vars and stores them using
the keychain service/name mapping defined in semagentic.secrets.
"""

from __future__ import annotations

import argparse
from getpass import getpass
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(PROJECT_ROOT))

from semagentic.startup_env import parse_env_file
from semagentic.secrets import (
    SECRET_NAMES,
    SecretStoreError,
    active_secret_backend,
    get_secrets,
    secret_name_from_env,
    secret_store_needs_passphrase,
    secret_store_takes_passphrase,
    set_secret,
    set_secrets,
    unlock_secret_store,
)


def format_secret_store_error(error: SecretStoreError, service: str) -> str:
    message = str(error)
    if "Prompt dismissed" in message:
        return (
            f"{message}\n"
            "The OS keychain prompt was dismissed. Re-run this command and unlock or create the keychain when prompted."
        )
    # A missing dependency is a setup problem, not a keychain problem. The
    # message already says what to install, so don't bury it under keychain
    # troubleshooting advice.
    if "keyring is not installed" in message:
        return message
    if sys.platform == "win32" and "Credential Manager" not in message:
        return (
            f"{message}\n"
            "On Windows, secrets are stored in Credential Manager under the "
            f"'{service}' service. Check Control Panel > Credential Manager > "
            "Windows Credentials if the import does not appear."
        )
    return message


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import Semagentic API keys from .secrets.local into the user's keychain store."
    )
    parser.add_argument(
        "--file",
        default=".secrets.local",
        help="Path to env file (default: .secrets.local)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be imported without writing to keychain.",
    )
    args = parser.parse_args()

    backend = active_secret_backend()

    env_path = Path(args.file).expanduser()
    if not env_path.is_absolute():
        env_path = PROJECT_ROOT / env_path
    env_path = env_path.resolve()
    if not env_path.exists():
        print(f"env file not found: {env_path}")
        return 1

    values = parse_env_file(env_path)

    imported = {name: value for name in SECRET_NAMES if (value := values.get(name))}
    missing = [name for name in SECRET_NAMES if name not in imported]
    try:
        if imported and not args.dry_run:
            if secret_store_takes_passphrase():
                passphrase = getpass("Semagentic keychain passphrase: ")
                if secret_store_needs_passphrase():
                    unlock_secret_store(passphrase)
                set_secrets({**get_secrets(), **imported}, passphrase)
            else:
                for name, value in imported.items():
                    set_secret(secret_name_from_env(name), value)
    except SecretStoreError as e:
        print(format_secret_store_error(e, backend.service_name))
        return 2

    if imported:
        mode = "Would import" if args.dry_run else "Imported"
        backend = type(active_secret_backend()).__name__
        print(f"{mode} {len(imported)} key(s) from {env_path} via {backend}:")
        for name in imported:
            print(f"  {name} -> {secret_name_from_env(name)}")
    else:
        print(f"No recognized API keys found in {env_path}.")

    if missing:
        print("Missing keys:")
        for env_name in missing:
            print(f"  {env_name}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
