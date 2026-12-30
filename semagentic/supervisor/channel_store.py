"""Supervisor-owned install state for relay channels."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets as random
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Optional

from ..graph.rendering import RENDER_HTML, RENDER_STATIC, RENDERINGS
from ..relay.spec import (
    ADMISSIONS,
    DEFAULT_SECRET_KEYS,
    CHAT_SERVER,
    ChannelSpec,
    MemoryConfig,
    channel_secret_keys,
    check_channel_credential,
    check_channel_rendering,
    check_max_open_chats,
    check_service_url,
    default_channel_spec,
    service_hosts,
)
from ..runtime.errors import EigenError
from .settings import semagentic_home

CHANNELS_DIR = "channels"
CONFIG_FILE = "config.json"
STATE_FILE = "state.json"
INVITES_FILE = "invites.json"
CHATS_FILE = "chats.json"
DEFAULT_INVITE_DAYS = 7
DEFAULT_INVITE_USES = 1

_CHANNEL = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def channels_dir() -> Path:
    return semagentic_home() / CHANNELS_DIR


def channel_dir(channel: str) -> Path:
    name = _channel_name(channel)
    return channels_dir() / name


def channel_config_path(channel: str) -> Path:
    return channel_dir(channel) / CONFIG_FILE


def _channel_history(channel: str) -> Path:
    folder = channel_dir(channel)
    if channel == CHAT_SERVER and (read_channel_config(channel) or default_channel_spec(channel)).builtin:
        return folder / "builtin"
    return folder


def channel_state_path(channel: str) -> Path:
    return _channel_history(channel) / STATE_FILE


def channel_invites_path(channel: str) -> Path:
    return _channel_history(channel) / INVITES_FILE


def channel_chats_path(channel: str) -> Path:
    return _channel_history(channel) / CHATS_FILE


def read_channel_config(channel: str) -> Optional[ChannelSpec]:
    path = channel_config_path(channel)
    if not path.is_file():
        return None
    data = _read_json(path)
    return ChannelSpec.from_dict(data)


def write_channel_config(spec: ChannelSpec, home: Optional[Path] = None) -> Path:
    """Store ``spec`` in this project, or in the project whose state folder is ``home``.

    ``home`` is for ``semagentic init``, which writes a project this process
    was never pointed at.
    """
    if home is None:
        path = channel_config_path(spec.channel)
    else:
        path = Path(home) / CHANNELS_DIR / _channel_name(spec.channel) / CONFIG_FILE
    _write_json(path, spec.to_dict())
    return path


def ensure_channel(channel: str) -> ChannelSpec:
    """The stored spec of a built-in channel, written with its defaults if there is none."""
    spec = read_channel_config(channel)
    if spec is None:
        spec = default_channel_spec(channel)
        write_channel_config(spec)
    return spec


def add_allowed_sender(channel: str, sender: str) -> ChannelSpec:
    spec = read_channel_config(channel)
    if spec is None:
        raise EigenError(f"channel {channel} is not configured", code="supervisor.channel_store.channel_not_configured")
    value = str(sender)
    allow_from = list(spec.allow_from)
    if value not in allow_from:
        allow_from.append(value)
    updated = replace(spec, allow_from=tuple(allow_from))
    write_channel_config(updated)
    return updated


def set_channel_admission(channel: str, admission: str) -> ChannelSpec:
    """Store who may use a server through a built-in channel."""
    if admission not in ADMISSIONS:
        raise EigenError(f"admission must be one of {', '.join(ADMISSIONS)}", code="supervisor.channel_store.admission_must")
    updated = replace(ensure_channel(channel), admission=admission)
    write_channel_config(updated)
    return updated


def set_channel_rendering(channel: str, rendering: str) -> ChannelSpec:
    """Store how tasks show visuals on a built-in channel."""
    if rendering not in RENDERINGS:
        raise EigenError(f"rendering must be one of {', '.join(RENDERINGS)}", code="supervisor.channel_store.rendering_must")
    spec = ensure_channel(channel)
    check_channel_rendering(channel, rendering, builtin=spec.builtin)
    updated = replace(spec, rendering=rendering)
    write_channel_config(updated)
    return updated


def set_chat_hosting(builtin: bool) -> ChannelSpec:
    spec = ensure_channel(CHAT_SERVER)
    hosts = () if builtin else service_hosts(spec.service_url)
    updated = replace(spec, builtin=builtin, provider_hosts=hosts,
                      rendering=spec.rendering if builtin else RENDER_STATIC)
    write_channel_config(updated)
    return updated


def set_channel_service_url(channel: str, url: str) -> ChannelSpec:
    """Store the chat server channel's chat server address, which is also the one host its relay may reach."""
    if channel != CHAT_SERVER:
        raise EigenError(f"only the chat server channel has a chat server address, not {channel}",
                         code="supervisor.channel_store.service_url_channel")
    address = check_service_url(url)
    spec = ensure_channel(channel)
    updated = replace(spec, builtin=False, rendering=RENDER_STATIC, service_url=address,
                      provider_hosts=service_hosts(address))
    if updated != spec:
        # A cursor is a message id of the chat server it was read from. Another
        # service's ids would skip its messages, or hand on none at all.
        if spec.service_url != address:
            _clear_channel_state(channel, external=True)
        write_channel_config(updated)
    return updated


def set_channel_max_open_chats(channel: str, value) -> ChannelSpec:
    """Store the channel's limit on concurrent chats."""
    limit = check_max_open_chats(value)
    updated = replace(ensure_channel(channel), max_open_chats=limit)
    write_channel_config(updated)
    return updated


_consent_lock = threading.Lock()


def consent_revision(memory: MemoryConfig) -> str:
    """One project-local revision for the wording visitors agreed to. Never exported."""
    if not memory.enabled:
        return ""
    path = channel_dir(CHAT_SERVER) / "consent.json"
    with _consent_lock:
        policy = _read_json(path) if path.is_file() else {}
        if (policy.get("message") != memory.consent_message or not isinstance(policy.get("revision"), str)
                or not re.fullmatch("[0-9a-f]{32}", policy["revision"])):
            policy = {"message": memory.consent_message, "revision": random.token_hex(16)}
            _write_json(path, policy)
        return policy["revision"]


def set_channel_memory(channel: str, data) -> ChannelSpec:
    """Store the chat server channel's memory settings, checked as ``MemoryConfig`` reads them."""
    if channel != CHAT_SERVER:
        raise EigenError(f"only the chat server channel has memory, not {channel}",
                         code="supervisor.channel_store.memory_channel")
    updated = replace(ensure_channel(channel), memory=MemoryConfig.from_data(data))
    write_channel_config(updated)
    return updated


def set_channel_credential(channel: str, role: str, name: str) -> ChannelSpec:
    """Set the keychain name for a channel token."""
    roles = channel_secret_keys(channel)
    if role not in roles:
        raise EigenError(f"{role} is not a token role for {channel}", code="supervisor.channel_store.channel_token_role")
    check_channel_credential(role, name)
    spec = ensure_channel(channel)
    field = "secret_key" if role == roles[0] else "app_secret_key"
    updated = replace(spec, **{field: name})
    if updated != spec:
        # A provider cursor from a different bot can skip its first messages.
        _clear_channel_state(channel, external=channel == CHAT_SERVER)
        write_channel_config(updated)
    return updated


def _clear_channel_state(channel: str, *, external: bool = False) -> None:
    try:
        path = channel_dir(channel) / STATE_FILE if external else channel_state_path(channel)
        path.unlink(missing_ok=True)
    except OSError as e:
        raise EigenError(f"could not clear the {channel} channel state: {e}",
                         code="supervisor.channel_store.could_not_clear_state") from e


def rendering_for_input(workflow_input: str) -> str:
    """How a workflow whose input is ``workflow_input`` shows visuals.

    A built-in channel answers with its stored setting, or its default when
    nobody has configured it. A standalone task test can render interactive maps.
    """
    if workflow_input not in DEFAULT_SECRET_KEYS:
        return RENDER_HTML
    return (read_channel_config(workflow_input) or default_channel_spec(workflow_input)).rendering


def channel_problems(workflow_input: str) -> list[str]:
    """What keeps a workflow whose input is ``workflow_input`` from starting, one line each."""
    if workflow_input not in DEFAULT_SECRET_KEYS:
        # A channel this version does not have, such as one since renamed.
        return [f"the workflow's channel {workflow_input} is not one this version has: "
                "choose its channel under Workflow > Settings > Channel"]
    if workflow_input != CHAT_SERVER:
        return []
    spec = read_channel_config(CHAT_SERVER) or default_channel_spec(CHAT_SERVER)
    if spec.builtin or spec.service_url:
        return []
    return ["the chat server channel has no chat server address: set it under Workflow > Channels > Chat server"]


def read_channel_state(channel: str) -> dict:
    path = channel_state_path(channel)
    if not path.is_file():
        return {}
    return _read_json(path)


def write_channel_state(channel: str, state: dict) -> Path:
    if not isinstance(state, dict):
        raise EigenError("channel state must be an object", code="supervisor.channel_store.channel_state_must_object")
    path = channel_state_path(channel)
    _write_json(path, state)
    return path


def read_chats(channel: str) -> list[dict]:
    """The chats on ``channel`` that the bot has admitted a message from, oldest first.

    Each is ``{"conversation": <chat id>, "label": <what the plugin calls it>}``.
    An event wakes the tasks that listen to it in each of these. The list is
    kept apart from the conversations, which come and go. A web visitor's
    explicit end request removes their chat until they write again.
    """
    path = channel_chats_path(channel)
    if not path.is_file():
        return []
    chats = _read_json(path).get("chats")
    return [
        {"conversation": str(chat["conversation"]), "label": str(chat.get("label") or "")}
        for chat in chats if isinstance(chat, dict) and chat.get("conversation")
    ] if isinstance(chats, list) else []


def record_chat(channel: str, conversation: str, label: str = "") -> None:
    """Add a chat the bot has admitted a message from to ``channel``'s list, or update its label."""
    chats = read_chats(channel)
    for chat in chats:
        if chat["conversation"] == conversation:
            if not label or chat["label"] == label:
                return
            chat["label"] = label
            break
    else:
        chats.append({"conversation": conversation, "label": label})
    _write_json(channel_chats_path(channel), {"chats": chats})


def forget_chat(channel: str, conversation: str) -> None:
    """Remove a chat from event delivery, without changing its visitor's admission."""
    chats = read_chats(channel)
    remaining = [chat for chat in chats if chat["conversation"] != conversation]
    if len(remaining) != len(chats):
        _write_json(channel_chats_path(channel), {"chats": remaining})


@dataclass(frozen=True)
class InviteRecord:
    id: str
    code_hash: str
    created_at: str
    expires_at: str
    remaining_uses: int = DEFAULT_INVITE_USES
    label: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "InviteRecord":
        return cls(
            id=str(data.get("id") or ""),
            code_hash=str(data.get("code_hash") or ""),
            created_at=str(data.get("created_at") or ""),
            expires_at=str(data.get("expires_at") or ""),
            remaining_uses=max(0, int(data.get("remaining_uses") or 0)),
            label=str(data.get("label") or ""),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "code_hash": self.code_hash,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "remaining_uses": self.remaining_uses,
            "label": self.label,
        }


def read_invites(channel: str) -> list[InviteRecord]:
    path = channel_invites_path(channel)
    if not path.is_file():
        return []
    data = _read_json(path)
    rows = data.get("invites") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [InviteRecord.from_dict(row) for row in rows if isinstance(row, dict)]


def write_invites(channel: str, invites: list[InviteRecord]) -> Path:
    path = channel_invites_path(channel)
    _write_json(path, {"invites": [invite.to_dict() for invite in invites]})
    return path


def create_invite(
    channel: str,
    *,
    label: str = "",
    days: int = DEFAULT_INVITE_DAYS,
    uses: int = DEFAULT_INVITE_USES,
    now: Optional[datetime] = None,
) -> tuple[str, InviteRecord]:
    """Create one pending invite and return the raw code once."""
    issued = _utc(now)
    code = _new_code()
    invite = InviteRecord(
        id="inv_" + random.token_hex(4),
        code_hash=_code_hash(code),
        created_at=_stamp(issued),
        expires_at=_stamp(issued + timedelta(days=max(1, int(days)))),
        remaining_uses=max(1, int(uses)),
        label=label,
    )
    invites = prune_invites(channel, now=issued)
    invites.append(invite)
    write_invites(channel, invites)
    return code, invite


@dataclass(frozen=True)
class InviteRedemption:
    ok: bool
    reason: str = ""
    invite_id: str = ""


def redeem_invite(
    channel: str,
    code: str,
    sender: str,
    *,
    now: Optional[datetime] = None,
) -> InviteRedemption:
    """Consume an invite and add the sender to the channel allowlist."""
    current = _utc(now)
    wanted = _code_hash(code)
    kept = []
    matched: Optional[InviteRecord] = None
    for invite in read_invites(channel):
        if _expired(invite, current):
            continue
        if matched is None and hmac.compare_digest(invite.code_hash, wanted):
            matched = invite
            continue
        kept.append(invite)
    if matched is None:
        write_invites(channel, kept)
        return InviteRedemption(False, "invite is not valid")
    if matched.remaining_uses <= 0:
        write_invites(channel, kept)
        return InviteRedemption(False, "invite is not valid")

    remaining = matched.remaining_uses - 1
    if remaining > 0:
        kept.append(InviteRecord(
            id=matched.id,
            code_hash=matched.code_hash,
            created_at=matched.created_at,
            expires_at=matched.expires_at,
            remaining_uses=remaining,
            label=matched.label,
        ))
    add_allowed_sender(channel, sender)
    write_invites(channel, kept)
    return InviteRedemption(True, invite_id=matched.id)


def prune_invites(channel: str, *, now: Optional[datetime] = None) -> list[InviteRecord]:
    current = _utc(now)
    kept = [invite for invite in read_invites(channel) if not _expired(invite, current)]
    write_invites(channel, kept)
    return kept


def _channel_name(channel: str) -> str:
    name = str(channel or "").strip().lower()
    if not _CHANNEL.match(name):
        raise EigenError(
            "a channel name is lowercase letters, digits, '-' or '_', starting with a letter or digit", code="supervisor.channel_store.channel_name_lowercase_letters"
        )
    return name


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise EigenError(f"could not read {path}: {e}", code="supervisor.channel_store.could_not_read")
    except json.JSONDecodeError as e:
        raise EigenError(f"{path} is not valid JSON: {e}", code="supervisor.channel_store.not_valid_json")
    if not isinstance(data, dict):
        raise EigenError(f"{path} must hold a JSON object", code="supervisor.channel_store.must_hold_json_object")
    return data


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name("." + path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as e:
        raise EigenError(f"could not write {path}: {e}", code="supervisor.channel_store.could_not_write")


def _new_code(length: int = 8) -> str:
    return "".join(random.choice(_CODE_ALPHABET) for _ in range(length))


def _code_hash(code: str) -> str:
    digest = hashlib.sha256(str(code).strip().upper().encode("utf-8")).hexdigest()
    return "sha256:" + digest


def _utc(value: Optional[datetime]) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return _utc(value).isoformat().replace("+00:00", "Z")


def _parse_stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _expired(invite: InviteRecord, now: datetime) -> bool:
    try:
        return invite.remaining_uses <= 0 or _parse_stamp(invite.expires_at) <= now
    except ValueError:
        return True
