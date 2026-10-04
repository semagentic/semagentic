"""Draining a child's log stream into the parent's log.

The supervisor is the only process that writes the log file, so every child it
starts streams entries to it instead of writing its own. These cover what that
drain has to get right: the entries arrive intact, the bytes that are *not*
entries are not thrown away, and the tail of a dying child is read rather than
left in a pipe.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from support import log_into  # noqa: E402

import semagentic.supervisor.log_drain as log_drain_mod  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402
from semagentic.supervisor.log_drain import LogDrain  # noqa: E402
from test_process_logging import assert_hops_read_forwards  # noqa: E402


def _entry(rid: int, *, frm: str = "gate", to: str = "agent") -> dict:
    return {
        "time": "2020-01-01T00:00:00",
        "status": "send",
        "from": frm,
        "to": to,
        "message": {"rid": rid},
    }


def _drained(lines: str, monkeypatch) -> list[dict]:
    """Run a drain over ``lines`` and return the entries it wrote."""
    written: list[dict] = []
    monkeypatch.setattr(log_drain_mod, "write_entry", written.append)

    drain = LogDrain(io.StringIO(lines), name="gate")
    drain.start()
    drain.join()
    return written


def test_drain_writes_each_entry_it_reads(monkeypatch):
    lines = "".join(json.dumps(_entry(i)) + "\n" for i in range(3))

    written = _drained(lines, monkeypatch)

    assert [e["message"]["rid"] for e in written] == [0, 1, 2]
    # The producing process's own tags and time survive the hop.
    assert {e["from"] for e in written} == {"gate"}
    assert {e["time"] for e in written} == {"2020-01-01T00:00:00"}


def test_drain_forwards_lines_that_are_not_entries(monkeypatch, capsys):
    """A child that dies before its logger exists still has something to say.

    A traceback is the only account of that failure there is, so it is passed
    through rather than dropped for failing to parse.
    """
    lines = (
        "Traceback (most recent call last):\n"
        '  File "worker.py", line 1, in <module>\n'
        "ModuleNotFoundError: No module named 'keyring'\n"
        + json.dumps(_entry(1))
        + "\n"
    )

    written = _drained(lines, monkeypatch)

    assert [e["message"]["rid"] for e in written] == [1]
    err = capsys.readouterr().err
    assert "ModuleNotFoundError" in err
    assert "[gate]" in err  # attributed, so a merged stderr stays readable


def test_drain_reads_to_eof_before_join_returns(monkeypatch):
    """The entries explaining why a session ended are written on the way out.

    Stopping the drain with the child would lose exactly those.
    """
    written: list[dict] = []
    monkeypatch.setattr(log_drain_mod, "write_entry", written.append)

    read_started = threading.Event()

    class SlowStream(io.StringIO):
        def readline(self, *a, **kw):
            read_started.set()
            return super().readline(*a, **kw)

    lines = "".join(json.dumps(_entry(i)) + "\n" for i in range(200))
    drain = LogDrain(SlowStream(lines), name="gate")
    drain.start()
    read_started.wait(timeout=2)
    drain.join()

    assert len(written) == 200


def test_drain_survives_a_broken_pipe(monkeypatch):
    """The child is gone. That must not take the supervisor with it."""
    monkeypatch.setattr(log_drain_mod, "write_entry", lambda entry: None)

    class BrokenStream(io.StringIO):
        def readline(self, *a, **kw):
            raise OSError("pipe closed")

    drain = LogDrain(BrokenStream(), name="gate")
    drain.start()
    drain.join()  # returns rather than hanging or raising


def test_gateway_entries_reach_the_supervisors_log(monkeypatch, tmp_path):
    """End to end, with a real child process.

    The gateway forces stream mode as a ``__main__`` and never opens the log
    file. Its entries appear in the parent's log all the same, which is the
    whole claim: one writer, every process's entries.
    """
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    link = GatewayProcess()
    link.start()
    try:
        assert link.ping() is True
    finally:
        link.close(rid=0)

    lines = log_path.read_text(encoding="utf-8").splitlines()
    # Every line parses. With several processes appending on their own this is
    # what eventually fails on Windows, where append is a seek and a write.
    entries = [json.loads(line) for line in lines]

    # The supervisor's own record of the hop, and the gateway's, drained.
    assert any(e["from"] == "super" and e["to"] == "gate" for e in entries)
    assert any(e["from"] == "gate" for e in entries)

    # The gateway's reply reaches the file by a different pipe than the
    # supervisor's record of receiving it, so this is where the two arrive out
    # of order and where the timestamp has to earn its precision.
    assert_hops_read_forwards(entries)


def test_the_gateway_child_never_writes_the_log_itself(monkeypatch, tmp_path):
    """``LOG_OUTPUT_TYPE`` is the supervisor's switch, not everyone's.

    The child inherits the environment saying "file" and still streams, because
    where the install's log goes is one decision made in one process.
    """
    log_path = tmp_path / "log.jsonl"

    proc = subprocess.run(
        [sys.executable, "-m", "semagentic.gateway.worker"],
        input=json.dumps({"rid": 1, "method": "ping"}) + "\n",
        capture_output=True,
        text=True,
        env={
            **{k: v for k, v in __import__("os").environ.items()},
            "LOG_PATH": str(tmp_path),
            "LOG_OUTPUT_TYPE": "file",
        },
        cwd=str(Path(__file__).resolve().parent.parent),
        timeout=60,
    )

    assert '"pong"' in proc.stdout
    assert not log_path.exists()
    # It logged — to stderr, as JSON, for its parent.
    assert any(json.loads(line).get("from") == "gate" for line in proc.stderr.splitlines() if line.strip())


def test_the_gateway_makes_no_entries_for_an_unaudited_conversation():
    """Root marks a frame ``log: false`` when nothing keeps that conversation's entries."""
    def stderr_of(frame: dict) -> str:
        return subprocess.run(
            [sys.executable, "-m", "semagentic.gateway.worker"],
            input=json.dumps(frame) + "\n",
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parent.parent),
            timeout=60,
        ).stderr

    ping = {"rid": 1, "method": "ping", "log_tag": "abc"}
    assert any(json.loads(line).get("tag") == "abc" for line in stderr_of(ping).splitlines())
    assert stderr_of({**ping, "log": False}) == ""
