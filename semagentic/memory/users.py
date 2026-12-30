"""``users.json``: each store account that has used memory, its opaque ``user_id``, email and chats.

Keyed by the store's account id, because that stays fixed when the account's
email address changes. The email is kept beside it. The chats are the Chat
server chats the account has used, newest last, so a pass that an event starts
in one of them finds the same visitor.

Only root reads and writes this file, one change at a time under a lock, and
each change is written to a temporary file renamed over the old one.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from ..runtime.errors import MemoryStoreError
from .files import memory_root, new_user_id, user_folder, valid_user_id

USERS_FILE = "users.json"
# How many of an account's chats are kept: enough for every chat still open.
MAX_CHATS_PER_USER = 100

_lock = threading.Lock()
_deleting: set[str] = set()


@dataclass(frozen=True)
class MemoryUser:
    user_id: str
    account: str
    email: str
    chats: Tuple[str, ...]
    created_at: str
    consent: str = ""

    def to_dict(self) -> dict:
        return {"user_id": self.user_id, "email": self.email, "created_at": self.created_at,
                **({"account_label": self.account.split(":", 1)[1]} if self.account.startswith("\0builtin:") else {}),
                "chats": len(self.chats)}


def users_path() -> Path:
    return memory_root() / USERS_FILE


def _prepare_folder(user_id: str) -> None:
    """Only root creates visitor folders, while the registry lock protects the grant."""
    if user_id in _deleting:
        raise MemoryStoreError("this visitor's memory is being deleted", code="memory.users.deleting")
    try:
        user_folder(user_id).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise MemoryStoreError(f"could not open the visitor's memory: {e}", code="memory.users.folder") from e


def resolve_user(account: str, email: str, chat: str, *, consent: str = "") -> str:
    """The ``user_id`` of ``account``, made the first time, with ``email`` and ``chat`` recorded."""
    if not account:
        raise MemoryStoreError("a visitor needs an account id", code="memory.users.account")
    with _lock:
        accounts = _read()
        entry = accounts.get(account)
        if entry is None:
            entry = {"user_id": new_user_id(), "email": email, "chats": [], "created_at": _now()}
            accounts[account] = entry
        _prepare_folder(entry["user_id"])
        entry["email"] = email
        if entry.get("consent") != consent:
            entry["chats"] = []
            entry["consent"] = consent
        chats = [known for known in entry["chats"] if known != chat] + [chat]
        entry["chats"] = chats[-MAX_CHATS_PER_USER:]
        _write(accounts)
        return entry["user_id"]


def revoke_consent(account: str) -> Optional[MemoryUser]:
    """Detach every chat before stopping the visitor's running sessions and compaction."""
    with _lock:
        accounts = _read()
        entry = accounts.get(account)
        if entry is None or entry["user_id"] in _deleting:
            return None
        user = _user(account, entry)
        entry.update(consent="", chats=[])
        _write(accounts)
        return user


def user_for_chat(chat: str) -> Optional[MemoryUser]:
    """The visitor whose account used ``chat``, or ``None``."""
    with _lock:
        for account, entry in _read().items():
            if chat in entry["chats"]:
                if entry["user_id"] in _deleting:
                    raise MemoryStoreError("this visitor's memory is being deleted", code="memory.users.deleting")
                return _user(account, entry)
    return None


def list_users() -> List[MemoryUser]:
    """Every visitor, by email."""
    with _lock:
        accounts = _read()
        users = [_user(account, entry) for account, entry in accounts.items() if entry["user_id"] not in _deleting]
    return sorted(users, key=lambda user: (user.email.lower(), user.account))


def get_user(user_id: str, *, prepare: bool = False) -> Optional[MemoryUser]:
    with _lock:
        if user_id in _deleting:
            return None
        for account, entry in _read().items():
            if entry["user_id"] == user_id:
                if prepare:
                    _prepare_folder(user_id)
                return _user(account, entry)
    return None


@contextmanager
def forgetting(user_id: str) -> Iterator[MemoryUser]:
    """Block chat and compaction admission for this identity while root drains its sessions."""
    with _lock:
        user = next((_user(account, entry) for account, entry in _read().items()
                     if entry["user_id"] == user_id), None)
        if user is None or user_id in _deleting:
            raise MemoryStoreError("there is no active visitor with this id", code="memory.users.inactive")
        _deleting.add(user_id)
    try:
        yield user
        remove_user(user_id)
    finally:
        with _lock:
            _deleting.discard(user_id)


def remove_user(user_id: str) -> None:
    """Take ``user_id``'s entry out of the file. Its folder is the caller's to delete."""
    with _lock:
        accounts = _read()
        kept = {account: entry for account, entry in accounts.items() if entry["user_id"] != user_id}
        if len(kept) != len(accounts):
            _write(kept)


# -- inside -----------------------------------------------------------------------

def _user(account: str, entry: dict) -> MemoryUser:
    return MemoryUser(user_id=entry["user_id"], account=account, email=entry["email"],
                      chats=tuple(entry["chats"]), created_at=entry["created_at"], consent=entry.get("consent", ""))


def _read() -> Dict[str, dict]:
    path = users_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise MemoryStoreError(f"could not read {path}: {e}", code="memory.users.read") from e
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, dict) or not all(_valid_entry(entry) for entry in accounts.values()):
        raise MemoryStoreError(f"{path} is not a valid visitor registry", code="memory.users.format")
    return accounts


def _valid_entry(entry) -> bool:
    return (isinstance(entry, dict) and valid_user_id(entry.get("user_id"))
            and isinstance(entry.get("email"), str) and isinstance(entry.get("created_at"), str)
            and isinstance(entry.get("consent", ""), str)
            and isinstance(entry.get("chats"), list) and all(isinstance(chat, str) for chat in entry["chats"]))


def _write(accounts: Dict[str, dict]) -> None:
    path = users_path()
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temporary, "wb") as stream:
            stream.write(json.dumps({"accounts": accounts}, indent=2, sort_keys=True).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as e:
        raise MemoryStoreError(f"could not write {path}: {e}", code="memory.users.write") from e
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
