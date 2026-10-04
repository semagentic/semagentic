"""Supervisor handle for the relay child process."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.message import OutboundMessage  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.relay_process import RelayProcess  # noqa: E402


def test_relay_process_send_reports_false_when_not_running():
    process = RelayProcess()

    assert process.send(OutboundMessage("telegram", "42", "hello")) is False


def _scripted_relay(first_line: str) -> list[str]:
    """A stand-in relay command that prints one line, then waits for stdin to close."""
    script = f"import sys; print({first_line!r}, flush=True); sys.stdin.read()"
    return [sys.executable, "-c", script]


def test_start_reads_the_relays_keychain_state():
    process = RelayProcess(command=_scripted_relay(json.dumps({"type": "keychain", "locked": True})))
    try:
        process.start()
        assert process.locked() is True
        assert process.unlock("test-passphrase") is True
        # Counted as unlocked once queued, so a ``needs_unlock`` straight
        # after does not prompt again while the relay is still replying.
        assert process.locked() is False
    finally:
        process.close()
    assert process.locked() is False


def test_start_fails_when_the_relay_reports_no_keychain_state():
    process = RelayProcess(command=_scripted_relay(json.dumps({"type": "fatal", "error": "boom"})))
    try:
        process.start()
    except EigenError as error:
        assert "boom" in str(error)
    else:
        raise AssertionError("start did not fail")
    assert process.is_running() is False
    assert process._queue.empty()
