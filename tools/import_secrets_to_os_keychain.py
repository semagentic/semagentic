#!/usr/bin/env python3
"""Import API keys from a .secrets.local file into a project's keychain store.

This script reads known Semagentic API key env vars and stores them using
the keychain service/name mapping defined in semagentic.secrets. Each project
has a store of its own, named by its instance id, so the project is named on
the command line.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(PROJECT_ROOT))

from semagentic.home import instance_id, set_project
from semagentic.startup_env import parse_env_file
from semagentic.secrets import (
    SECRET_NAMES,
    SecretStoreError,
    active_secret_backend,
    configure_secret_backend,
    instance_secret_backend,
    secret_name_from_env,
    set_secret,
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
        description="Import Semagentic API keys from .secrets.local into a project's keychain store."
    )
    parser.add_argument(
        "--project",
        required=True,
        metavar="DIR",
        help="the project folder whose keychain store receives the keys",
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

    set_project(args.project)
    try:
        instance = instance_id()
    except RuntimeError as e:
        print(f"{e}\nCreate the project first with: semagentic init {args.project}")
        return 1
    backend = instance_secret_backend(instance)
    configure_secret_backend(backend)

    env_path = Path(args.file).expanduser()
    if not env_path.is_absolute():
        env_path = PROJECT_ROOT / env_path
    env_path = env_path.resolve()
    if not env_path.exists():
        print(f"env file not found: {env_path}")
        return 1

    values = parse_env_file(env_path)

    imported = []
    missing = []
    try:
        for env_name in SECRET_NAMES:
            secret_name = secret_name_from_env(env_name)
            value = values.get(env_name)
            if value:
                if not args.dry_run:
                    set_secret(secret_name, value)
                imported.append((env_name, secret_name, value))
            else:
                missing.append(env_name)
    except SecretStoreError as e:
        print(format_secret_store_error(e, backend.service_name))
        return 2

    if imported:
        mode = "Would import" if args.dry_run else "Imported"
        backend = type(active_secret_backend()).__name__
        print(f"{mode} {len(imported)} key(s) from {env_path} via {backend}:")
        for env_name, secret_name, value in imported:
            print(f"  {env_name} -> {secret_name} = {value}")
    else:
        print(f"No recognized API keys found in {env_path}.")

    if missing:
        print("Missing keys:")
        for env_name in missing:
            print(f"  {env_name}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())