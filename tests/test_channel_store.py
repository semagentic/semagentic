"""Supervisor-owned channel config, state and invite files."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.supervisor.channel_store import (  # noqa: E402
    add_allowed_sender,
    channel_config_path,
    channel_invites_path,
    channel_state_path,
    create_invite,
    read_channel_config,
    read_channel_state,
    read_invites,
    redeem_invite,
    write_channel_config,
    write_channel_state,
)


NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)


def test_channel_config_lives_under_the_channel_directory():
    spec = ChannelSpec(
        channel="telegram",
        secret_key="TELEGRAM_BOT_TOKEN",
        allow_from=("123",),
        provider_hosts=("api.telegram.org",),
    )

    path = write_channel_config(spec)

    assert path == channel_config_path("telegram")
    assert path.parts[-3:] == ("channels", "telegram", "config.json")
    assert read_channel_config("telegram") == spec


def test_channel_state_is_separate_from_config():
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))

    path = write_channel_state("telegram", {"cursor": "48213", "last_state": "connected"})

    assert path == channel_state_path("telegram")
    assert read_channel_state("telegram") == {"cursor": "48213", "last_state": "connected"}
    assert read_channel_config("telegram").allow_from == ()


def test_invite_records_store_hashes_not_raw_codes():
    code, invite = create_invite("telegram", label="Unit 4B", days=7, now=NOW)

    path = channel_invites_path("telegram")
    text = path.read_text(encoding="utf-8")
    assert code not in text
    assert invite.label == "Unit 4B"
    assert invite.remaining_uses == 1
    assert read_invites("telegram") == [invite]


def test_redeeming_invite_adds_sender_to_allow_from_and_consumes_it():
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, invite = create_invite("telegram", days=7, now=NOW)

    result = redeem_invite("telegram", code, "123456789", now=NOW + timedelta(days=1))

    assert result.ok is True
    assert result.invite_id == invite.id
    assert read_channel_config("telegram").allow_from == ("123456789",)
    assert read_invites("telegram") == []


def test_expired_invite_is_refused_and_pruned():
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, _ = create_invite("telegram", days=1, now=NOW)

    result = redeem_invite("telegram", code, "123456789", now=NOW + timedelta(days=2))

    assert result.ok is False
    assert read_channel_config("telegram").allow_from == ()
    assert read_invites("telegram") == []


def test_multi_use_invite_keeps_remaining_uses():
    write_channel_config(ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN"))
    code, invite = create_invite("telegram", uses=2, now=NOW)

    assert redeem_invite("telegram", code, "123", now=NOW).ok is True

    remaining = read_invites("telegram")
    assert len(remaining) == 1
    assert remaining[0].id == invite.id
    assert remaining[0].remaining_uses == 1
    assert add_allowed_sender("telegram", "123").allow_from == ("123",)