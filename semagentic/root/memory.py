"""Root's side of per-user memory (docs/design/memory.md).

Root decides whose memory a supervisor's task may use. A Chat server message
names the store account its chat started with. When memory is on, root maps
that account to an opaque ``user_id`` and binds it to the conversation's
supervisor, on root's side of the pipe. The binding gives a memory grant to one
task's gateway session, either the conversation's interactive task or the
user's compaction task. A supervisor's own requests carry no user and no folder.

The editor's requests about users are served here too: the list of users,
one user's profile and facts, and **Forget visitor**.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Callable, Optional

from ..graph.spec import GraphSpec
from ..memory.files import (
    count_facts,
    profile_revision,
    read_fact_markdown,
    read_facts,
    read_profile,
    user_folder,
    valid_user_id,
    write_lock,
    write_profile,
)
from ..memory.grant import MemoryGrant
from ..memory.users import (
    MemoryUser,
    forgetting,
    get_user,
    list_users,
    resolve_user,
    user_for_chat,
)
from ..relay.message import InboundMessage
from ..relay.spec import CHAT_SERVER, MemoryConfig
from ..runtime.errors import MemoryIdentityError, MemoryStoreError
from ..supervisor.channel_store import read_channel_config


@dataclass(frozen=True)
class MemoryBinding:
    """The user root bound one supervisor to, and the one task of it that gets that user's memory."""

    user_id: str
    node: str
    grant: MemoryGrant


def memory_settings() -> Optional[MemoryConfig]:
    """The Chat server channel's memory settings, or ``None`` while memory is off."""
    spec = read_channel_config(CHAT_SERVER)
    return spec.memory if spec is not None and spec.memory.enabled else None


def user_for_message(message: InboundMessage, *, wake: bool = False) -> Optional[str]:
    """The ``user_id`` a Chat server message is from, or ``None`` for a visitor who is not logged in.

    A message with an account is that account's user, made the first time.
    A pass an event starts carries no account, and is the user of the chat it
    is in. Raises :class:`MemoryIdentityError` for a message whose identity
    differs from the one its chat started with.
    """
    recorded = user_for_chat(message.conversation)
    if message.user_account:
        if recorded is not None and recorded.account != message.user_account:
            raise MemoryIdentityError("this chat started with another sign-in",
                                      code="root.memory.identity_changed")
        return resolve_user(message.user_account, message.user_email, message.conversation)
    if recorded is not None and not wake:
        raise MemoryIdentityError("this chat started with a sign-in, and this message has none",
                                  code="root.memory.identity_changed")
    return recorded.user_id if recorded is not None else None


def memory_binding(user_id: str, graph: GraphSpec, config: MemoryConfig, source_conv: str) -> Optional[MemoryBinding]:
    """The binding of ``user_id`` to the interactive task of ``graph``, or ``None`` when it has no single one."""
    interactive = [name for name, node in sorted(graph.nodes.items()) if node.can_interact]
    if len(interactive) != 1:
        return None
    node = graph.nodes[interactive[0]]
    if not node.memory_instructions.strip():
        return None
    grant = MemoryGrant(
        folder=str(user_folder(user_id)),
        instructions=node.memory_instructions,
        max_profile_chars=config.max_profile_chars,
        max_facts=config.max_facts,
        embedding=config.embedding,
        source_conv=source_conv,
    )
    return MemoryBinding(user_id=user_id, node=interactive[0], grant=grant)


# -- the editor's requests ------------------------------------------------------

def has_visitor_memory() -> bool:
    """The sidebar needs only the presence of saved memory, even with the server stopped."""
    for user in list_users():
        folder = user_folder(user.user_id)
        if count_facts(folder) or read_profile(folder).strip():
            return True
    return False


def list_memory_users() -> list:
    """Each user, with how much memory they have."""
    rows = []
    for user in list_users():
        folder = user_folder(user.user_id)
        rows.append({**user.to_dict(), "facts": count_facts(folder), "profile_chars": len(read_profile(folder))})
    return rows


def get_user_memory(user_id) -> dict:
    """One user's email, profile and facts, newest change first."""
    user = _user(user_id)
    folder = user_folder(user.user_id)
    facts, unreadable = read_facts(folder)
    profile = read_profile(folder)
    return {
        "user": user.to_dict(),
        "profile": profile,
        "profile_revision": profile_revision(profile),
        "facts": [fact.to_dict() for fact in facts],
        "unreadable": unreadable,
    }


def read_user_memory_fact(user_id, fact_id) -> str:
    """The editor requests the original file only when viewing a fact as raw text."""
    return read_fact_markdown(user_folder(_user(user_id).user_id), fact_id)


def set_user_memory_profile(user_id, profile, expected_revision) -> None:
    config = memory_settings() or MemoryConfig()
    write_profile(user_folder(_user(user_id).user_id), profile, config.max_profile_chars,
                  expected_revision=expected_revision)


def forget_user_memory(user_id, end_conversations: Callable[[MemoryUser], None],
                       stop_compaction: Callable[[str], None]) -> None:
    """Delete everything kept of one user: their folder and their entry in ``users.json``.

    Their conversations end and their compaction stops first, so no session is
    left writing into the folder as it goes.
    """
    folder = user_folder(user_id)
    with forgetting(user_id) as user:
        end_conversations(user)
        stop_compaction(user.user_id)
        try:
            if folder.exists():
                with write_lock(folder):
                    shutil.rmtree(folder)
        except OSError as e:
            raise MemoryStoreError(f"could not delete the memory of {user.email or user.user_id}: {e}",
                                   code="root.memory.forget") from e


def _user(user_id) -> MemoryUser:
    if not valid_user_id(user_id):
        raise MemoryStoreError(f"{user_id!r} is not a user id", code="root.memory.user_id")
    user = get_user(user_id, prepare=True)
    if user is None:
        raise MemoryStoreError(f"there is no user {user_id}", code="root.memory.no_user")
    return user
