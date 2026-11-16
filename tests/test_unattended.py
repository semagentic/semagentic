"""The serve options that let a server run with nobody at the editor."""

from __future__ import annotations

import json
import os
import time

import pytest

from semagentic.root import unattended
from semagentic.root.scheduler import Scheduler
from semagentic.root.unattended import (
    StatusWriter,
    read_option_file,
    read_token_file,
    remember_running,
    require_passphrase_store,
    unlock_with_file,
    was_running,
)
from semagentic.runtime.errors import EigenError, error_code


def _private(path, text: str):
    path.write_bytes(text.encode("utf-8"))
    os.chmod(path, 0o600)
    return str(path)


def _code(call) -> str:
    with pytest.raises(EigenError) as raised:
        call()
    return error_code(raised.value)


# -- files holding a credential -----------------------------------------------


def test_an_option_file_gives_its_value_without_the_line_ending(tmp_path):
    path = _private(tmp_path / "passphrase", "  two spaces each side  \n")
    assert read_option_file(path, "--passphrase-file") == "  two spaces each side  "


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_an_option_file_others_may_read_is_refused(tmp_path):
    path = _private(tmp_path / "passphrase", "secret\n")
    os.chmod(path, 0o640)
    assert _code(lambda: read_option_file(path, "--passphrase-file")) == "root.unattended.option_file_not_private"


def test_an_empty_missing_or_multi_line_option_file_is_refused(tmp_path):
    empty = _private(tmp_path / "empty", "\n")
    lines = _private(tmp_path / "lines", "one\ntwo\n")
    assert _code(lambda: read_option_file(empty, "--token-file")) == "root.unattended.option_file_empty"
    assert _code(lambda: read_option_file(lines, "--token-file")) == "root.unattended.option_file_lines"
    missing = str(tmp_path / "missing")
    assert _code(lambda: read_option_file(missing, "--token-file")) == "root.unattended.option_file_unreadable"


def test_a_token_file_takes_a_minted_token_and_refuses_a_guessable_one(tmp_path):
    good = "ab" * 32
    assert read_token_file(_private(tmp_path / "good", good + "\n")) == good
    short = _private(tmp_path / "short", "abc123")
    assert _code(lambda: read_token_file(short)) == "root.unattended.token_not_usable"
    # A character a URL would have to escape, which the page does not expect.
    unsafe = _private(tmp_path / "unsafe", "a" * 40 + "&b")
    assert _code(lambda: read_token_file(unsafe)) == "root.unattended.token_not_usable"


# -- unlocking from a file ----------------------------------------------------


class FakeGateway:
    def __init__(self, locked=True, passphrase="right", takes_passphrase=True):
        self.locked = locked
        self.passphrase = passphrase
        self.takes_passphrase = takes_passphrase
        self.given = []

    def needs_unlock(self, rid):
        return self.locked

    def unlock(self, passphrase, rid):
        self.given.append(passphrase)
        if passphrase != self.passphrase:
            raise EigenError("did not open", code="secrets.keychain_did_not_open")
        self.locked = False

    def secrets_status(self, rid):
        return {"groups": [], "takes_passphrase": self.takes_passphrase, "has_stored": False}


class FakeRelay:
    def __init__(self, locked=True):
        self._locked = locked
        self.given = []

    def locked(self):
        return self._locked

    def unlock(self, passphrase):
        self.given.append(passphrase)
        self._locked = False
        return True


def test_unlocking_gives_the_passphrase_to_the_gateway_then_the_relay(tmp_path):
    path = _private(tmp_path / "passphrase", "right\n")
    gateway, relay = FakeGateway(), FakeRelay()
    assert unlock_with_file(path, gateway, relay, 1) is True
    assert gateway.given == ["right"]
    assert relay.given == ["right"]


def test_a_relay_restarted_locked_is_unlocked_after_the_gateway_checks_the_passphrase(tmp_path):
    path = _private(tmp_path / "passphrase", "right\n")
    gateway, relay = FakeGateway(locked=False), FakeRelay(locked=True)
    assert unlock_with_file(path, gateway, relay, 1) is True
    assert gateway.given == ["right"]
    assert relay.given == ["right"]


def test_a_wrong_passphrase_never_reaches_the_relay(tmp_path):
    path = _private(tmp_path / "passphrase", "wrong\n")
    gateway, relay = FakeGateway(), FakeRelay()
    assert _code(lambda: unlock_with_file(path, gateway, relay, 1)) == "secrets.keychain_did_not_open"
    assert relay.given == []


def test_nothing_is_read_when_neither_store_is_locked(tmp_path):
    # A path with no file behind it: reading it would raise.
    gateway, relay = FakeGateway(locked=False), FakeRelay(locked=False)
    assert unlock_with_file(str(tmp_path / "missing"), gateway, relay, 1) is False
    assert gateway.given == [] and relay.given == []


def test_a_passphrase_file_is_refused_where_the_store_takes_none():
    gateway = FakeGateway(takes_passphrase=False)
    assert _code(lambda: require_passphrase_store(gateway, 1, "f")) == "root.unattended.store_takes_no_passphrase"
    require_passphrase_store(FakeGateway(), 1, "f")


# -- whether the workflow was running -----------------------------------------


def test_the_running_record_follows_start_and_stop():
    assert was_running() is False
    remember_running(True)
    assert was_running() is True
    remember_running(False)
    assert was_running() is False


def test_an_unreadable_running_record_is_not_running():
    from semagentic.home import semagentic_home

    (semagentic_home() / unattended.RUNNING_FILE).write_bytes(b"not json")
    assert was_running() is False


# -- the status file ----------------------------------------------------------


def test_the_status_file_is_written_at_start_kept_current_and_removed_at_close(tmp_path):
    path = tmp_path / "status.json"
    count = {"n": 0}

    def snapshot():
        count["n"] += 1
        return {"n": count["n"]}

    writer = StatusWriter(str(path), snapshot, interval=0.05)
    writer.start()
    try:
        first = json.loads(path.read_text(encoding="utf-8"))["n"]
        deadline = time.monotonic() + 5
        while json.loads(path.read_text(encoding="utf-8"))["n"] == first and time.monotonic() < deadline:
            time.sleep(0.02)
        assert json.loads(path.read_text(encoding="utf-8"))["n"] > first
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o644
    finally:
        writer.close()
    assert not path.exists()


def test_a_status_file_that_cannot_be_written_stops_the_start(tmp_path):
    writer = StatusWriter(str(tmp_path / "no-such-folder" / "status.json"), dict)
    assert _code(writer.start) == "root.unattended.status_file_unwritable"


def test_the_scheduler_reports_its_soonest_armed_schedule(tmp_path):
    scheduler = Scheduler(lambda schedule, at: True, tmp_path / "schedules.json", threaded=False)
    assert scheduler.next_due() is None
    scheduler._next = {"a": 200.0, "b": 100.0}
    assert scheduler.next_due() == 100.0
