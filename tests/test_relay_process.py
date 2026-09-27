"""Supervisor handle for the relay child process."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.relay.message import OutboundMessage  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.supervisor.relay_process import RelayProcess  # noqa: E402


class FakeProcess:
    def __init__(self):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self._poll = None

    def poll(self):
        return self._poll

    def wait(self, timeout=None):
        self._poll = 0
        return 0

    def terminate(self):
        self._poll = 0

    def kill(self):
        self._poll = 0


def test_relay_process_configures_and_sends_over_writer_thread():
    process = RelayProcess()
    fake = FakeProcess()
    process._proc = fake
    process._writer = None

    process.configure(
        [ChannelSpec.from_dict({"channel": "telegram", "secret_key": "TELEGRAM_BOT_TOKEN"})],
        cursors={"telegram": "48211"},
        proxies={"telegram": "http://relay:tok@127.0.0.1:3128"},
    )
    process.send(OutboundMessage("telegram", "42", "hello", id="m1"))
    process._queue.put(object())

    # Drive the writer loop synchronously for this fake-process test.
    first = process._queue.get()
    fake.stdin.write(json.dumps(first, ensure_ascii=True) + "\n")
    second = process._queue.get()
    fake.stdin.write(json.dumps(second, ensure_ascii=True) + "\n")

    frames = [json.loads(line) for line in fake.stdin.getvalue().splitlines()]
    assert frames[0]["type"] == "configure"
    assert frames[0]["channels"] == [{
        "channel": "telegram",
        "secret_key": "TELEGRAM_BOT_TOKEN",
        "allow_from": [],
        "provider_hosts": ["api.telegram.org"],
    }]
    assert frames[0]["cursors"] == {"telegram": "48211"}
    assert frames[0]["proxy"] == {"telegram": "http://relay:tok@127.0.0.1:3128"}
    assert frames[1] == {"type": "send", "id": "m1", "channel": "telegram", "conversation": "42", "text": "hello", "reply_to": ""}


def test_relay_process_send_reports_false_when_not_running():
    process = RelayProcess()

    assert process.send(OutboundMessage("telegram", "42", "hello")) is False


def test_running_relay_unlock_precedes_reconfiguration():
    process = RelayProcess()
    process._proc = FakeProcess()
    assert process.unlock("test-passphrase") is True
    assert process.configure(
        [ChannelSpec(channel="telegram", secret_key="TELEGRAM_BOT_TOKEN")],
        cursors={}, proxies={},
    ) is True

    assert process._queue.get() == {"type": "unlock", "passphrase": "test-passphrase"}
    assert process._queue.get()["type"] == "configure"