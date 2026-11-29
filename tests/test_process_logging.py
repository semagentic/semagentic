"""Tests for structured inter-process JSONL logging."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
import importlib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from support import declare_settings, log_into  # noqa: E402

from semagentic import home as home_mod  # noqa: E402

import semagentic.logger as logger_mod  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402

IMAGE = os.environ.get("AGENT_RUNTIME_IMAGE", "semagentic/runtime:dev")


def _image_is_built() -> bool:
    try:
        done = subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


needs_image = pytest.mark.skipif(
    not _image_is_built(),
    reason=f"no {IMAGE} image; build it with: docker build -t {IMAGE} .",
)


def assert_hops_read_forwards(entries: list[dict]) -> None:
    """Sorted by time, every hop reads send then receive.

    Deliberately not asserted of the file's own order. Entries reach the writer
    over separate pipes — the gateway puts its reply on stdout and its entry
    about that reply on stderr — so where a line lands is arrival order, and a
    reply's send routinely lands after the receive it caused. Recovering the
    sequence is the timestamp's job, and this is the claim that has to hold.
    """
    seen = [(e["from"], e["to"], e["status"]) for e in sorted(entries, key=lambda e: e["time"])]
    for sender, receiver in {(f, t) for f, t, _ in seen}:
        if (sender, receiver, "receive") not in seen:
            continue  # one-sided at the edges of a session, and legitimately so
        assert (sender, receiver, "send") in seen, f"{sender} -> {receiver} was received but never sent"
        assert seen.index((sender, receiver, "send")) < seen.index(
            (sender, receiver, "receive")
        ), f"{sender} -> {receiver} reads backwards once sorted"


def _reload_logger():
    """A fresh logger module, with its process-wide state back at defaults.

    ``_SINK`` and ``_FORCED_OUTPUT`` are per-process settings, so a test that
    installs one must not leave it for the next.
    """
    return importlib.reload(logger_mod)


def test_process_logging_writes_required_fields(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    payload = {"id": 7, "method": "run_turn", "params": {"prompt": "hello"}}
    logger.log_message("cli", "super", payload, "send")

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1

    raw = lines[0]
    assert raw.startswith('{"time":')
    entry = json.loads(raw)
    assert entry["from"] == "cli"
    assert entry["to"] == "super"
    assert entry["message"] == payload
    assert entry["status"] == "send"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}", entry["time"]) is not None


def test_process_logging_preserves_actual_rids_when_set(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    payload = {"rid": -4, "method": "run_graph", "params": {"inputs": {"operator:input": ["hello"]}}}
    logger.log_message("root", "super", payload, "send")

    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["message"]["rid"] == -4


def test_session_tokens_never_reach_the_log(monkeypatch, tmp_path):
    """A log that records session tokens is a credential store by accident.

    The token is what proves a caller may spend the user's credentials, and the
    supervisor logs every frame it exchanges with the gateway — so the scrub
    has to happen in the logger, not at each call site that might forget.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    payload = {
        "rid": 0,
        "method": "register_session",
        "session_id": "abc123",
        "token": "super-secret-token",
        "headers": {"Authorization": "Bearer sk-live-key", "Accept": "text/event-stream"},
    }
    logger.log_message("super", "gate", payload, "send")

    raw = log_path.read_text(encoding="utf-8")
    assert "super-secret-token" not in raw
    assert "sk-live-key" not in raw

    entry = json.loads(raw)
    assert entry["message"]["token"] == "<redacted>"
    assert entry["message"]["headers"]["Authorization"] == "<redacted>"
    # Redaction is targeted: everything that is not a secret survives, or the
    # log stops being useful for the debugging it exists for.
    assert entry["message"]["session_id"] == "abc123"
    assert entry["message"]["method"] == "register_session"
    assert entry["message"]["headers"]["Accept"] == "text/event-stream"


def test_a_keychain_passphrase_never_reaches_the_log(monkeypatch, tmp_path):
    """It crosses two hops to reach the gateway, and both of them log frames.

    Worse than a leaked API key: the passphrase decrypts the store holding all
    of them.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_message(
        "cli", "super",
        {"rid": 1, "method": "unlock", "params": {"passphrase": "correct horse"}},
        "send",
    )
    logger.log_message(
        "super", "gate",
        {"rid": 1, "method": "unlock", "passphrase": "correct horse"},
        "send",
    )
    logger.log_message(
        "super", "relay",
        {"type": "unlock", "passphrase": "correct horse"},
        "send",
    )
    logger.log_message(
        "super", "relay",
        {"type": "unlock", "passphrase": "correct horse"},
        "receive",
    )

    raw = log_path.read_text(encoding="utf-8")
    assert "correct horse" not in raw

    client_hop, gateway_hop, relay_send, relay_receive = [json.loads(line) for line in raw.splitlines()]
    assert client_hop["message"]["params"]["passphrase"] == "<redacted>"
    assert gateway_hop["message"]["passphrase"] == "<redacted>"
    assert relay_send["message"]["passphrase"] == "<redacted>"
    assert relay_receive["message"]["passphrase"] == "<redacted>"
    # The frame is still recognisable as the unlock that happened.
    assert gateway_hop["message"]["method"] == "unlock"


def test_the_fatal_entry_writes_its_null_rather_than_omitting_it(monkeypatch, tmp_path):
    """A fatal entry belongs to no turn, and its null ``rid`` says so.

    A missing key leaves a reader to guess whether the entry belongs to no turn
    or nobody set its turn, and the two mean opposite things about whether
    something went wrong.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_fatal("gate", "keychain access failed: MAC check failed")

    message = json.loads(log_path.read_text(encoding="utf-8").strip())["message"]
    assert "rid" in message, "the fatal entry omitted its rid instead of nulling it"
    assert message["rid"] is None


def test_redaction_leaves_the_caller_payload_untouched(monkeypatch, tmp_path):
    # The caller is logging a live frame on its way to another process. A
    # scrub that mutated it in place would send "<redacted>" over the wire.
    logger = _reload_logger()
    log_into(monkeypatch, str(tmp_path))

    payload = {"token": "still-needed", "nested": [{"password": "hunter2"}]}
    logger.log_message("super", "gate", payload, "send")

    assert payload["token"] == "still-needed"
    assert payload["nested"][0]["password"] == "hunter2"


def test_process_logging_ignores_invalid_status(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_message("cli", "super", {"id": 1}, "invalid")

    assert not log_path.exists()


def test_process_logging_defaults_to_the_file(monkeypatch, tmp_path):
    """A supervisor nobody has configured still leaves a record of its run."""
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path), output_type=None)

    assert logger._output_type() == logger.LOG_OUTPUT_FILE
    logger.log_message("cli", "super", {"id": 1}, "send")

    assert json.loads(log_path.read_text(encoding="utf-8"))["message"] == {"id": 1}


def test_an_unrecognised_output_type_falls_back_to_the_file(monkeypatch, tmp_path):
    # A typo must not be the reason a session cannot start.
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))
    logger.set_output_type("flie")

    logger.log_message("cli", "super", {"id": 1}, "send")

    assert log_path.exists()


def test_none_produces_no_output_but_stops_nothing(monkeypatch, tmp_path, capsys):
    """Entries are still made and still travel; nothing is written down.

    The supervisor produces no artefact, so a child streaming to it and a
    client sending to it both carry on exactly as before — they are talking to
    a process that drops what it receives.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path), output_type="none")

    logger.log_message("cli", "super", {"id": 1}, "send")
    logger.write_entry(
        {"time": "2020-01-01T00:00:00.000000", "status": "send", "from": "gate", "to": "super", "message": {}}
    )
    logger.log_fatal("super", "boom")

    assert not log_path.exists()
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""

    # And the sink still runs, so the client's entries still reach the
    # supervisor — silencing the writer is not silencing the pipeline.
    seen = []
    logger.set_sink(seen.append)
    logger.log_message("cli", "super", {"id": 2}, "send")
    logger.set_sink(None)
    assert [e["message"] for e in seen] == [{"id": 2}]


def test_a_process_that_keeps_nothing_makes_nothing(monkeypatch, tmp_path):
    """On ``none`` with no sink, no entry is built, so none is redacted either."""
    logger = _reload_logger()
    log_into(monkeypatch, str(tmp_path), output_type="none")
    redacted = []
    monkeypatch.setattr(logger, "_redact", lambda value: redacted.append(value) or value)

    logger.log_message("cli", "super", {"id": 1}, "send")
    logger.write_entry(
        {"time": "2020-01-01T00:00:00.000000", "status": "send", "from": "gate", "to": "super", "message": {}}
    )
    logger.log_fatal("super", "boom")

    assert logger.discarding()
    assert redacted == []


def test_a_child_told_to_keep_nothing_streams_nothing():
    """The runtime streams entries to its parent unless the parent said not to."""
    request = json.dumps({"rid": 1, "method": "status"}) + "\n"
    root = str(Path(__file__).resolve().parent.parent)

    def stderr_of(*flags: str) -> str:
        return subprocess.run(
            [sys.executable, "-m", "semagentic.runtime", "--stdio", *flags],
            input=request, capture_output=True, text=True, cwd=root, timeout=60,
        ).stderr

    assert any(json.loads(line).get("to") == "agent" for line in stderr_of().splitlines())
    assert stderr_of(logger_mod.NO_LOG_FLAG) == ""


def test_a_coordination_frame_without_a_request_id_is_left_as_is(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_message("root", "super", {"type": "configure"}, "send")

    assert json.loads(log_path.read_text(encoding="utf-8"))["message"] == {
        "type": "configure",
    }


def test_clear_log_removes_file_in_file_mode(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.log_message("cli", "super", {"id": 1}, "send")
    assert log_path.exists()

    logger.clear_log()

    assert not log_path.exists()


def test_the_log_defaults_into_the_install_and_not_the_current_directory(monkeypatch, tmp_path):
    """The supervisor writes the log and can be started from anywhere.

    A log that landed wherever that happened to be would be one nobody can find
    twice, so the default is the install's own folder.
    """
    logger = _reload_logger()
    home_mod.set_project(tmp_path / "install")
    monkeypatch.chdir(tmp_path / "elsewhere" if (tmp_path / "elsewhere").mkdir() is None else tmp_path)
    log_into(monkeypatch)

    logger.log_message("cli", "super", {"id": 1}, "send")

    assert (tmp_path / "install" / ".semagentic" / "logs" / "root_log.jsonl").exists()
    assert not (tmp_path / "elsewhere" / "logs").exists()


def test_process_log_path_creates_the_directory_it_will_write_in(monkeypatch, tmp_path):
    logger = _reload_logger()
    home_mod.set_project(tmp_path)
    log_into(monkeypatch)

    path = logger.process_log_path()

    assert path == tmp_path / ".semagentic" / "logs" / "root_log.jsonl"
    assert (tmp_path / ".semagentic" / "logs").exists()


def test_a_relative_log_path_uses_the_execution_root_and_instance_filename(monkeypatch, tmp_path):
    logger = _reload_logger()
    from semagentic import system_settings as settings_mod

    execution_root = tmp_path / "conv" / "r_123"
    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings.from_dict({"log_path": "logs"}))
    logger.set_execution_log_root(execution_root)
    try:
        assert logger.process_log_path() == execution_root / "logs" / "r_123_log.jsonl"
    finally:
        logger.set_execution_log_root(None)


def test_a_relative_log_path_is_relative_to_the_install(monkeypatch, tmp_path):
    logger = _reload_logger()
    home_mod.set_project(tmp_path / "install")
    log_into(monkeypatch)
    from semagentic import system_settings as settings_mod
    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings.from_dict({"log_path": "root-logs"}))

    assert logger.process_log_path() == tmp_path / "install" / ".semagentic" / "root-logs" / "root_log.jsonl"

    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings.from_dict({"log_path": str(tmp_path / "elsewhere")}))
    assert logger.process_log_path() == tmp_path / "elsewhere" / "root_log.jsonl"


def test_file_mode_clears_once_then_appends_within_session(monkeypatch, tmp_path):
    log_path = tmp_path / "root_log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger = _reload_logger()
    log_path.write_text("old line\n", encoding="utf-8")
    logger.log_message("cli", "super", {"id": 1}, "send")
    logger.log_message("cli", "super", {"id": 2}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 3

    # Still same session/process: no second clear.
    logger.log_message("cli", "super", {"id": 3}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert json.loads(lines[-1])["message"]["id"] == 3


# -- one writer: the modes and seams that get entries to it ----------------
#
# Four processes appending to one file only works while they share a
# filesystem, and relies on an atomic append that Windows does not give. So
# every process hands its entries to the supervisor instead. These cover the
# three ways an entry gets there and the one way it must not come back.


def test_stream_mode_emits_one_whole_json_line_on_stderr(monkeypatch, tmp_path, capsys):
    """The format a parent can drain.

    Not the console format: that trims the body to keep a terminal readable,
    and a trimmed body cannot be reassembled by the process that has to keep it.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))
    logger.force_stream_output()

    body = "x" * 4000
    logger.log_message("gate", "agent", {"body": body, "token": "secret-token"}, "send")

    err = capsys.readouterr().err.splitlines()
    assert len(err) == 1
    entry = json.loads(err[0])
    assert entry["from"] == "gate"
    assert entry["message"]["body"] == body          # whole, not summarised
    assert entry["message"]["token"] == "<redacted>"  # scrubbed before it left
    # A forced child never writes the file, whatever the environment says.
    assert not log_path.exists()


def test_write_entry_keeps_the_producing_process_time_and_tags(monkeypatch, tmp_path):
    """An arriving entry is recorded, not re-observed.

    Restamping here would fold the drain's latency into the number
    ``tools/log_to_csv.py`` reports as the hop's own.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.write_entry(
        {
            "time": "2020-01-01T00:00:00",
            "status": "send",
            "from": "agent",
            "to": "gate",
            "message": {"rid": 3, "token": "leaked-token"},
        }
    )

    entry = json.loads(log_path.read_text(encoding="utf-8"))
    assert entry["time"] == "2020-01-01T00:00:00"
    assert entry["from"] == "agent" and entry["to"] == "gate"
    # Redacted again on arrival: the sender is across a boundary, and the
    # second scrub costs one line.
    assert entry["message"]["token"] == "<redacted>"


def test_write_entry_ignores_anything_that_is_not_an_entry(monkeypatch, tmp_path):
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger.write_entry({"status": "send", "from": "cli", "to": "super"})  # no message
    logger.write_entry({"message": {}, "status": "chatter"})              # not a status
    logger.write_entry("not an entry at all")

    assert not log_path.exists()


def test_a_sink_takes_entries_instead_of_the_file(monkeypatch, tmp_path):
    """How the client gets its entries to the writer.

    It is the one process above the supervisor, so it has no parent to drain
    its stderr and hands entries to the transport it already holds.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    seen = []
    logger.set_sink(seen.append)
    logger.log_message("cli", "super", {"rid": 1, "token": "secret-token"}, "send")

    assert not log_path.exists()
    assert len(seen) == 1
    # Redacted before it left, not on arrival: a sink is a way out of the
    # process that holds the secret.
    assert seen[0]["message"]["token"] == "<redacted>"
    assert seen[0]["from"] == "cli"


def test_log_frames_are_never_themselves_logged(monkeypatch, tmp_path):
    """Otherwise the client's own log frame produces another, without end."""
    from semagentic.supervisor.transport import ServerSideRemoteTransport

    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    server_sock, client_sock = socket.socketpair()
    transport = ServerSideRemoteTransport(server_sock)
    try:
        client_sock.sendall(
            (
                json.dumps({"method": "log", "entry": {"message": {}}})
                + "\n"
                + json.dumps({"rid": 1, "method": "status"})
                + "\n"
            ).encode()
        )
        assert transport.receive()["method"] == "log"
        assert transport.receive()["method"] == "status"
    finally:
        client_sock.close()
        transport.close()

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [e["message"]["method"] for e in entries] == ["status"]


def test_an_approval_decision_is_logged_when_the_runtime_reads_it(monkeypatch, tmp_path):
    """The approval round-trip is read outside the main loop, and still logged.

    The runtime reads stdin in two places: the verb loop, and the blocking wait
    inside ``approve``. Only the first used to log, which left the supervisor's
    send of the decision with no matching receive anywhere — the one exchange
    in the system that `tools/log_to_csv.py` could never pair, and so the one
    hop with no measurable latency.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    from semagentic.runtime.__main__ import _Session

    writer = io.StringIO()

    class AnsweringReader:
        """Approves whatever it is asked, quoting the id it was asked with."""

        def readline(self) -> str:
            request = json.loads(writer.getvalue().splitlines()[-1])
            return json.dumps(
                {
                    "rid": request["rid"],
                    "method": "approval_decision",
                    "params": {"approval_id": request["approval_id"], "approved": True},
                }
            ) + "\n"

    assert _Session(AnsweringReader(), writer).approve(7, "WriteFiles", {"path": "x"}) is True

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    asked = [e for e in entries if e["message"].get("type") == "approval_request"]
    answered = [e for e in entries if e["message"].get("method") == "approval_decision"]

    assert len(asked) == 1 and asked[0]["status"] == "send"
    assert len(answered) == 1, "the decision the runtime read was never logged"
    assert answered[0]["status"] == "receive"
    assert (answered[0]["from"], answered[0]["to"]) == ("super", "agent")
    assert answered[0]["message"]["params"]["approval_id"] == asked[0]["message"]["approval_id"]


def _one_client_supervisor():
    """Start :mod:`serve_one_client` and connect a real client to it.

    Yields the client. The supervisor is a process of its own because the sink
    that carries a client's entries is process-global: in one process the
    client's would collect the supervisor's, and the hop would never cross a
    boundary at all.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve().parent / "serve_one_client.py"),
            # Its own process, so it inherits nothing of what this one is
            # running with. It is told which install to read and whether to
            # write a log the way a supervisor is told: on the command line.
            "--project", str(home_mod.project_root()),
            "--log-output-type", "file",
        ],
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        port = int(proc.stdout.readline().strip())
        from supervisor_client import SupervisorClient
        from semagentic.supervisor.transport import ClientSideRemoteTransport

        client = SupervisorClient(
            transport=ClientSideRemoteTransport(f"127.0.0.1:{port}", connect_timeout=30)
        )
        client.transport.open()
        yield client, proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        logger_mod.set_sink(None)


@needs_image
def test_the_clients_last_entry_still_reaches_the_writer(monkeypatch, tmp_path):
    """Every hop of a shutdown is a pair, including the last one.

    The client records receiving the final result after the supervisor has
    answered it and left the request loop, so the entry arrives with nothing
    left to collect it unless the supervisor reads on to end-of-file. Without
    that drain it is the one hop in the system logged as a send with no
    receive, and `tools/log_to_csv.py` reports the session ending mid-sentence.
    """
    logger = _reload_logger()
    log_path = tmp_path / "root_log.jsonl"
    log_into(monkeypatch, str(tmp_path))
    # The supervisor below is a separate process and reads the settings file
    # for itself, so where it writes has to be in the file.
    declare_settings(log_path=str(tmp_path))

    served = _one_client_supervisor()
    client, proc = next(served)
    client.start(node="solo")
    client.close()
    # Its own process, so the drain has run by the time it is gone.
    assert proc.wait(timeout=30) is not None
    for _ in served:
        pass

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    final = [
        e for e in entries
        if isinstance(e["message"], dict) and e["message"].get("result") == {"bye": True}
        and (e["from"], e["to"]) == ("super", "cli")
    ]
    # A session really ran, so the shutdown below is the end of one rather
    # than of a connection nothing happened on.
    assert any(
        isinstance(e["message"], dict) and e["message"].get("method") == "start_session"
        for e in entries
    )
    statuses = sorted(e["status"] for e in final)
    assert statuses == ["receive", "send"], f"the final result was logged as {statuses}"
    assert_hops_read_forwards(entries)


def test_timestamps_can_order_hops_that_share_a_second(monkeypatch, tmp_path):
    """The timestamp is the log's only ordering key, so it has to be usable.

    Entries reach the writer from several processes over separate pipes, so
    where a line lands in the file is arrival order rather than causal order.
    A whole-second stamp collapses a session onto one or two values and orders
    nothing; recovering the sequence means the clock has to be finer than the
    hops it is timing.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    for i in range(20):
        logger.log_message("gate", "super", {"rid": i}, "send")

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    times = [e["time"] for e in entries]

    assert times == sorted(times)
    # And they are not all the same value, or sorting by them would be a
    # no-op that happens to look right.
    assert len(set(times)) > 1
    assert logger._parse_utc(times[-1]) > logger._parse_utc(times[0])


def test_the_clients_own_entries_reach_the_log(monkeypatch, tmp_path):
    """Both halves of a hop, from a real client and a real supervisor.

    The supervisor records what it receives whatever the client does, so a
    client whose entries never arrive still leaves a log that looks populated —
    with every ``send`` from ``cli`` missing and no gap where they were. Asserting
    on the status rather than on the pair of tags is what makes that visible.
    """
    log_path = tmp_path / "root_log.jsonl"
    log_into(monkeypatch, str(tmp_path))
    declare_settings(log_path=str(tmp_path))

    served = _one_client_supervisor()
    client, proc = next(served)
    for _ in range(2):
        # Unknown methods are refused and the supervisor keeps serving, so
        # this exercises the frame path without needing a live session.
        with pytest.raises(EigenError):
            client.request("no_such_method", {})
    client.close()
    assert proc.wait(timeout=30) is not None
    for _ in served:
        pass

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    hops = [(e["from"], e["to"], e["status"]) for e in entries]

    assert ("cli", "super", "send") in hops        # the client's own record
    assert ("cli", "super", "receive") in hops     # the supervisor's
    assert ("super", "cli", "send") in hops
    assert ("super", "cli", "receive") in hops     # the client's own

    # The client makes an entry while sending the frame it describes, so
    # forwarding it there puts it on the wire ahead of that frame and the
    # supervisor writes the pair in order. An entry held for a later flush
    # would land after the receive it precedes, carrying an earlier time than
    # the line above it — which reads as a corrupt log rather than a late one.
    assert hops.index(("cli", "super", "send")) < hops.index(("cli", "super", "receive"))

    # Sorted by time, every hop reads send then receive. Not asserted of the
    # file itself: entries reach the writer over separate pipes, so where a
    # line lands is arrival order. Recovering the sequence is the timestamp's
    # job, and this is the claim that has to hold.
    assert_hops_read_forwards(entries)


def test_concurrent_writers_never_lose_or_tear_an_entry(monkeypatch, tmp_path):
    """The bug this whole design exists to remove, at its last hiding place.

    Making the supervisor the only writing *process* is not enough on its own:
    it writes from its main loop and from a drain thread per child, and on
    Windows an append is a seek followed by a write. Without the lock this
    loses entries outright — two threads pick the same offset and one lands on
    top of the other.
    """
    logger = _reload_logger()
    log_path = tmp_path / "log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    writers, per_writer = 8, 60

    def hammer(tag: str) -> None:
        for i in range(per_writer):
            # Large enough that a torn write is visible rather than lucky.
            logger.log_message(tag, "super", {"i": i, "pad": "x" * 3000}, "send")

    threads = [threading.Thread(target=hammer, args=(f"w{n}",)) for n in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == writers * per_writer
    for line in lines:
        json.loads(line)  # every entry whole


class _RecordingTransport:
    """A supervisor that streams events and records what the client sends."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.sent = []

    def open(self):
        return None

    def is_open(self):
        return True

    def send(self, payload):
        self.sent.append(payload)

    def receive(self):
        return self.frames.pop(0) if self.frames else None

    def close(self):
        return None

    def log_frames(self):
        return [f for f in self.sent if f.get("method") == "log"]


def test_the_client_holds_its_entries_until_the_supervisor_is_reading(monkeypatch):
    """The one piece of timing this design depends on.

    While a turn is streaming, the supervisor is writing events and is not
    reading its stdin. A client that sent an entry per event would fill that
    pipe and block — while the supervisor blocked writing the next event to a
    client that had stopped reading. So entries wait for a moment where the
    next frame is a request, which is where the supervisor is known to be at
    its receive loop.
    """
    from supervisor_client import SupervisorClient

    logger = _reload_logger()
    monkeypatch.setattr("supervisor_client.set_sink", logger.set_sink)

    transport = _RecordingTransport(
        [
            {"id": 1, "rid": 1, "type": "event", "event": {"type": "text_chunk", "text": "hi"}},
            {"id": 1, "rid": 1, "type": "event", "event": {"type": "text_chunk", "text": "there"}},
            {"id": 1, "rid": 1, "type": "result", "ok": True, "result": {"done": True}},
            {"id": 2, "rid": 2, "type": "result", "ok": True, "result": {}},
        ]
    )
    client = SupervisorClient(transport=transport)

    for _ in client.run_turn("go"):
        # Stand in for the transport's own logging of each event received.
        logger.log_message("super", "cli", {"rid": 1, "type": "event"}, "receive")
        assert transport.log_frames() == [], "sent mid-turn, into a pipe nobody is draining"

    # The next request is the safe moment, and the entries are still there.
    client.status()
    assert len(transport.log_frames()) == 2

    logger.set_sink(None)


def test_file_mode_clears_again_after_module_reload(monkeypatch, tmp_path):
    log_path = tmp_path / "root_log.jsonl"
    log_into(monkeypatch, str(tmp_path))

    logger = _reload_logger()
    logger.log_message("cli", "super", {"id": 1}, "send")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 1

    # Simulate new process/session by module reload (flag resets to 0).
    logger = _reload_logger()
    logger.log_message("cli", "super", {"id": 2}, "send")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[-1])["message"]["id"] == 2
