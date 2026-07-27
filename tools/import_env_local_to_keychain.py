#!/usr/bin/env python3
"""Import API keys from a .env.local file into the OS keychain.

This script reads known Semagentic API key env vars and stores them using
the keychain service/name mapping defined in semagentic.secrets.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(PROJECT_ROOT))

from semagentic.secrets import SECRET_NAMES, SecretStoreError, set_secret


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        values[key] = value
    return values


def format_secret_store_error(error: SecretStoreError) -> str:
    message = str(error)
    if "Prompt dismissed" in message:
        return (
            f"{message}\n"
            "The OS keychain prompt was dismissed. Re-run this command and unlock or create the keychain when prompted."
        )
    return message


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import Semagentic API keys from .env.local into OS keychain."
    )
    parser.add_argument(
        "--file",
        default=".env.local",
        help="Path to env file (default: .env.local)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be imported without writing to keychain.",
    )
    args = parser.parse_args()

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
        for env_name, secret_name in SECRET_NAMES.items():
            value = values.get(env_name)
            if value:
                if not args.dry_run:
                    set_secret(secret_name, value)
                imported.append((env_name, secret_name))
            else:
                missing.append(env_name)
    except SecretStoreError as e:
        print(format_secret_store_error(e))
        return 2

    if imported:
        mode = "Would import" if args.dry_run else "Imported"
        print(f"{mode} {len(imported)} key(s) from {env_path}:")
        for env_name, secret_name in imported:
            print(f"  {env_name} -> {secret_name}")
    else:
        print(f"No recognized API keys found in {env_path}.")

    if missing:
        print("Missing keys:")
        for env_name in missing:
            print(f"  {env_name}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
