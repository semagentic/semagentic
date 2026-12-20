"""Supervisor-owned channel config, state and invite files."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.root.server import Root  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.transport import is_unlogged  # noqa: E402
from semagentic.supervisor.channel_store import (  # noqa: E402
    add_allowed_sender,
    channel_config_path,
    channel_invites_path,
    channel_state_path,
    create_invite,
    ensure_channel,
    read_channel_config,
    read_channel_state,
    read_invites,
    redeem_invite,
    rendering_for_input,
    set_channel_admission,
    set_channel_rendering,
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


def test_telegram_editor_commands_create_private_one_use_invite():
    responses = []
    root = Root.__new__(Root)
    token = {"present": False}
    root.gateway = SimpleNamespace(secret_present=lambda rid, name: name == "TELEGRAM_BOT_TOKEN" and token["present"])
    root.dispatcher = SimpleNamespace(
        send_result=lambda rid, result: responses.append(result),
        send_error=lambda rid, error, code="": responses.append({"error": error, "code": code}),
        _send=lambda frame, record=True: responses.append((frame, record)),
    )
    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["configured"] is False
    assert responses[-1]["token_present"] is False
    assert read_channel_config("telegram") is None
    token["present"] = True
    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["token_present"] is True
    assert read_channel_config("telegram") is None

    root._handle_channel({"rid": 2, "method": "create_channel_invite", "params": {"channel": "telegram", "label": "Unit 4B"}})
    assert read_channel_config("telegram").secret_key == "TELEGRAM_BOT_TOKEN"
    frame, recorded = responses[-1]
    code = frame["result"]["code"]
    assert recorded is False
    assert is_unlogged(frame)
    assert code not in channel_invites_path("telegram").read_text(encoding="utf-8")
    assert redeem_invite("telegram", code, "123456789").ok is True
    root._handle_channel({"rid": 3, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["allow_from"] == ["123456789"]

    root._handle_channel({"rid": 4, "method": "get_channel", "params": {"channel": "telegram"}})
    assert read_channel_config("telegram").allow_from == ("123456789",)
    assert ensure_channel("telegram").allow_from == ("123456789",)
    root._handle_channel({"rid": 5, "method": "create_channel_invite", "params": ["label"]})
    assert responses[-1]["code"] == "root.server.channel_settings_must_object"


def test_a_built_in_channel_is_stored_with_its_own_defaults():
    spec = ensure_channel("discord")

    assert spec.secret_key == "DISCORD_BOT_TOKEN"
    assert "gateway.discord.gg" in spec.provider_hosts
    assert read_channel_config("discord") == spec
    assert read_channel_config("telegram") is None


def test_a_channel_that_is_not_built_in_is_not_stored():
    with pytest.raises(EigenError) as raised:
        ensure_channel("carrier-pigeon")
    assert raised.value.code == "relay.spec.unknown_channel"
    assert read_channel_config("carrier-pigeon") is None


def test_editor_commands_name_their_channel():
    responses = []
    asked = []
    root = Root.__new__(Root)
    root.gateway = SimpleNamespace(secret_present=lambda rid, name: asked.append(name) or True)
    root.channel_running = lambda channel: channel == "discord"
    root.dispatcher = SimpleNamespace(
        send_result=lambda rid, result: responses.append(result),
        send_error=lambda rid, error, code="": responses.append({"error": error, "code": code}),
        _send=lambda frame, record=True: responses.append((frame, record)),
    )

    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "discord"}})
    assert asked == ["DISCORD_BOT_TOKEN"]
    assert responses[-1]["running"] is True
    root._handle_channel({"rid": 2, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["running"] is False

    root._handle_channel({"rid": 3, "method": "create_channel_invite", "params": {"channel": "discord"}})
    code = responses[-1][0]["result"]["code"]
    assert redeem_invite("discord", code, "123456789").ok is True
    assert read_channel_config("discord").allow_from == ("123456789",)
    assert read_channel_config("telegram") is None

    for params in ({}, {"channel": "carrier-pigeon"}, {"channel": ["discord"]}):
        root._handle_channel({"rid": 4, "method": "get_channel", "params": params})
        assert responses[-1]["code"] == "root.server.unknown_channel"


def test_who_is_admitted_is_stored_and_survives_an_invite():
    assert set_channel_admission("telegram", "anyone").admission == "anyone"
    assert read_channel_config("telegram").secret_key == "TELEGRAM_BOT_TOKEN"

    add_allowed_sender("telegram", "123")
    assert read_channel_config("telegram").admission == "anyone"
    assert read_channel_config("telegram").allow_from == ("123",)

    with pytest.raises(EigenError) as raised:
        set_channel_admission("telegram", "everyone")
    assert raised.value.code == "supervisor.channel_store.admission_must"
    assert read_channel_config("telegram").admission == "anyone"


def test_how_visuals_are_shown_is_stored_and_survives_an_invite():
    assert read_channel_config("discord") is None
    assert set_channel_rendering("discord", "html").rendering == "html"

    add_allowed_sender("discord", "123")
    assert read_channel_config("discord").rendering == "html"

    with pytest.raises(EigenError):
        set_channel_rendering("discord", "video")
    assert read_channel_config("discord").rendering == "html"


def test_a_channel_shows_static_images_until_its_operator_chooses():
    assert rendering_for_input("telegram") == "static"
    assert read_channel_config("telegram") is None, "asking does not configure the channel"
    assert ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN"}).rendering == "static"


def test_the_browser_hosts_html_and_is_not_a_setting():
    assert rendering_for_input("local") == "html"
    assert rendering_for_input("") == "html"


def test_a_channel_tells_its_workflow_what_its_operator_chose():
    set_channel_rendering("telegram", "html")

    assert rendering_for_input("telegram") == "html"
    assert rendering_for_input("discord") == "static"


def test_a_stored_rendering_that_is_not_a_known_one_is_refused():
    with pytest.raises(EigenError):
        ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN", "rendering": "video"})


def test_a_stored_admission_that_is_not_a_known_one_is_refused():
    with pytest.raises(EigenError) as raised:
        ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN", "admission": "everyone"})
    assert raised.value.code == "relay.spec.channel_admission_must"


def test_the_editor_reads_and_sets_who_is_admitted():
    responses = []
    root = Root.__new__(Root)
    root.gateway = SimpleNamespace(secret_present=lambda rid, name: True)
    root.dispatcher = SimpleNamespace(
        send_result=lambda rid, result: responses.append(result),
        send_error=lambda rid, error, code="": responses.append({"error": error, "code": code}),
    )

    # Before anything is stored, each channel answers with its default.
    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "discord"}})
    assert responses[-1]["admission"] == "anyone"
    root._handle_channel({"rid": 2, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["admission"] == "invited"
    assert read_channel_config("discord") is None

    root._handle_channel({"rid": 3, "method": "set_channel_admission",
                          "params": {"channel": "discord", "admission": "invited"}})
    assert responses[-1]["admission"] == "invited"
    assert read_channel_config("discord").admission == "invited"

    for admission, code in [
        ("everyone", "supervisor.channel_store.admission_must"),
        (None, "root.server.admission_must_string"),
        (["anyone"], "root.server.admission_must_string"),
    ]:
        root._handle_channel({"rid": 4, "method": "set_channel_admission",
                              "params": {"channel": "discord", "admission": admission}})
        assert responses[-1]["code"] == code
    assert read_channel_config("discord").admission == "invited"


def test_the_editor_reads_and_sets_how_visuals_are_shown():
    responses = []
    root = Root.__new__(Root)
    root.gateway = SimpleNamespace(secret_present=lambda rid, name: True)
    root.dispatcher = SimpleNamespace(
        send_result=lambda rid, result: responses.append(result),
        send_error=lambda rid, error, code="": responses.append({"error": error, "code": code}),
    )

    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "telegram"}})
    assert responses[-1]["rendering"] == "static"

    root._handle_channel({"rid": 2, "method": "set_channel_rendering",
                          "params": {"channel": "telegram", "rendering": "html"}})
    assert responses[-1]["rendering"] == "html"
    assert responses[-1]["admission"] == "invited", "choosing a rendering leaves admission alone"
    assert read_channel_config("telegram").rendering == "html"

    for rendering in ("video", None, ["html"]):
        root._handle_channel({"rid": 3, "method": "set_channel_rendering",
                              "params": {"channel": "telegram", "rendering": rendering}})
        assert "error" in responses[-1]
    assert read_channel_config("telegram").rendering == "html"
