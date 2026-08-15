"""CLI - interactive REPL and one-shot entrypoint.

The CLI is a thin client: it launches the supervisor, receives serialized
runtime events, and renders them. It reads no long-lived credential. The one
it handles is the keychain passphrase, which it collects because it is the
only process here with a terminal, and forwards to the gateway without
opening the store itself.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict
import getpass
import json
import os
import subprocess
import sys
from typing import Optional

from .. import __version__
from ..config import AgentConfig
from ..prompts import PRODUCT
from ..runtime.errors import EXIT_ERROR, EXIT_FATAL, EXIT_OK, EigenError, FatalError
from ..runtime.providers import kind_from_model
from ..supervisor.backends import BACKEND_ENV, BACKEND_NAMES, DEFAULT_BACKEND
from ..supervisor.memory import apply_settings_to_environment
from ..supervisor.transport import ClientSideLocalTransport, Transport
from ..logger import set_sink



_USE_COLOR = sys.stdout.isatty()

# How many times to re-ask for a keychain passphrase before giving up. A
# mistyped one is ordinary; an unbounded loop in front of a store that will
# never open is not.
_UNLOCK_ATTEMPTS = 3


def _c(code: str, s: str) -> str:
    return f"\x1b[{code}m{s}\x1b[0m" if _USE_COLOR else s


DIM = lambda s: _c("2", s)
BOLD = lambda s: _c("1", s)
CYAN = lambda s: _c("36", s)
GREEN = lambda s: _c("32", s)
YELLOW = lambda s: _c("33", s)
RED = lambda s: _c("31", s)


BANNER = r"""
   _____                                       __  _
  / ___/___  ____ ___  ____  ____  ___  ____  / /_(_)____
  \__ \/ _ \/ __ `__ \/ __ `/ __ `/ _ \/ __ \/ __/ / ___/
 ___/ /  __/ / / / / / /_/ / /_/ /  __/ / / / /_/ / /__
/____/\___/_/ /_/ /_/\__,_/\__, /\___/_/ /_/\__/_/____/
                          /____/
"""


def _short_output(text: str, limit: int = 400) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + DIM(f" … (+{len(text) - limit} chars)")


def _compact_args(input: dict) -> str:
    if not isinstance(input, dict):
        return ""
    bits = []
    for k, v in input.items():
        sv = str(v)
        if len(sv) > 60:
            sv = sv[:60] + "…"
        bits.append(f"{k}={sv}")
    return " ".join(bits)


def input_prompt(prompt: str) -> str:
    return input(prompt)


def _interactive_approver(name: str, input: dict) -> bool:
    from ..runtime.tools.bash import is_destructive

    detail = ""
    if name == "Bash":
        cmd = input.get("command", "")
        detail = f": {cmd}"
        if is_destructive(cmd):
            detail = ": " + RED(cmd) + YELLOW(" (looks destructive)")
    elif "path" in input:
        detail = f": {input['path']}"
    try:
        ans = input_prompt(YELLOW(f"⚠ approve {name}{detail}? [y/N] "))
    except (EOFError, KeyboardInterrupt):
        return False
    return ans.strip().lower() in ("y", "yes")


# How many of the client's own entries to hold before the oldest are lost.
#
# The realistic ceiling is one turn's events, so this is a bound on a runaway
# rather than a working limit. Dropping the oldest is the right end to lose:
# the entries nearest a failure are the ones worth having.
_LOG_QUEUE_MAX = 10000


class SupervisorClient:
    def __init__(self, backend: Optional[str] = None, transport: Optional[Transport] = None):
        self.transport = transport or ClientSideLocalTransport(backend or DEFAULT_BACKEND)
        self._seq = 0
        self._pending_approval_ids: set[int] = set()
        # Whether a session has been started on this connection. Not the same
        # question as whether the transport is open: a supervisor this process
        # started has no session until it is asked for one, and one it merely
        # connected to was serving before this client existed.
        self._started = False

        # This process does not write the log; the supervisor does.
        self._log_queue: deque[dict] = deque(maxlen=_LOG_QUEUE_MAX)
        self._streaming = False
        set_sink(self._log_sink)

    def _log_sink(self, entry: dict) -> None:
        """Take one entry from the logger and get it to the writer.

        An entry recording a frame is made while that frame is being sent, so
        forwarding it here puts it on the wire ahead of the frame it describes,
        and the supervisor writes the two in the order they happened.

        The exception is a streaming turn, which is why the queue exists: the
        supervisor is writing events then and is not reading its stdin, so a
        client that forwarded an entry per received event would fill the pipe
        and block — while the supervisor blocked writing the next event to a
        client that had stopped reading. Two processes wedged, on the path that
        exists to observe them.
        """
        self._log_queue.append(entry)
        if not self._streaming:
            self._flush_logs()

    def _flush_logs(self) -> None:
        """Hand queued entries to the supervisor, at a moment it is reading."""
        while self._log_queue:
            entry = self._log_queue.popleft()
            try:
                self.transport.send({"method": "log", "params": {"entry": entry}})
            except Exception:
                # The supervisor is gone or not yet started. Everything still
                # queued shares that fate, so stop rather than spin.
                self._log_queue.appendleft(entry)
                return

    def start(self, overrides: Optional[dict] = None) -> dict:
        """Start a session, asking for the settings this run named explicitly.

        Only those. The rest of the chain — the agent's own file, the user's
        defaults — is resolved by the supervisor, which is the process that
        knows which agent is running. Sending a fully resolved config from here
        would overwrite the agent's own with this end's guess at it.
        """
        if self._started:
            return self.status()
        self.transport.open()
        self._unlock_keychain()
        status = self.request("start_session", {"config": dict(overrides or {})})
        self._started = True
        return status

    def _unlock_keychain(self) -> None:
        """Collect the keychain passphrase when the store is locked by one.

        The gateway is the process that reads the keychain, but it runs on a
        pipe with no terminal to ask on — and asking there would write the
        prompt behind this process's own output, or read the answer off the
        supervisor's control channel. This end has the terminal, so it asks
        here, before the first session, and forwards the answer.

        The passphrase stays in a local for the length of the call that
        forwards it. This process keeps no copy and reads no secret with it.

        Whether a passphrase is wanted at all is the gateway's answer, not a
        guess made here: it is the process that opens the store, and asking it
        is what keeps this one from importing the secret module to find out.
        """
        if not sys.stdin.isatty():
            # No terminal, so there is nothing to ask on. Not an error: a
            # session may never reach a secret at all, and refusing to start
            # would fail every run that does not. One that does need a secret
            # gets the store's own failure from the gateway that read it.
            return
        if not self.request("needs_unlock", {}).get("needed"):
            return

        for attempts_left in range(_UNLOCK_ATTEMPTS - 1, -1, -1):
            try:
                passphrase = getpass.getpass("Keychain passphrase: ")
            except (EOFError, KeyboardInterrupt):
                raise EigenError("keychain unlock cancelled")
            try:
                self.request("unlock", {"passphrase": passphrase})
                return
            except FatalError:
                # The far end is dying, not disagreeing about the passphrase.
                raise
            except EigenError as e:
                if attempts_left == 0:
                    raise
                print(RED(f"  {e}"), file=sys.stderr)

    def close(self) -> None:
        # The client's record of *receiving* the shutdown result is the one
        # entry that cannot reach the log: by the time it is made, the process
        # that writes the log has already been told to stop. The supervisor's
        # record of sending that result stands in its place.
        if not self.transport.is_open():
            return
        self._started = False
        try:
            self.request("shutdown", {})
        except Exception:
            pass
        finally:
            self.transport.close()

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def _send(self, payload: dict) -> None:
        self.transport.send(payload)

    def _read(self) -> dict:
        msg = self.transport.receive()
        if msg is None:
            # What the end of the input means is the transport's to say: a
            # supervisor this process started has an exit code, and one it
            # connected to has an address that stopped answering.
            raise EigenError(self.transport.disconnect_reason())
        return msg

    def request(self, method: str, params: dict) -> dict:
        self._flush_logs()
        rid = self._next_id()
        self._send({"rid": rid, "method": method, "params": params})
        while True:
            msg = self._read()
            if msg.get("rid") != rid:
                continue
            if msg.get("type") != "result":
                continue
            if not msg.get("ok", False):
                if msg.get("fatal") is True:
                    raise FatalError(msg.get("error", "supervisor reported a fatal error"))
                raise EigenError(msg.get("error", f"supervisor {method} failed"))
            return msg.get("result", {})

    def send_approval(self, approval_id: int, approved: bool) -> None:
        rid = self._next_id()
        self._pending_approval_ids.add(rid)
        self._send(
            {
                "rid": rid,
                "method": "approval_decision",
                "params": {"approval_id": approval_id, "approved": bool(approved)},
            }
        )

    def run_turn(self, prompt: str):
        rid = self._next_id()
        self._send({"rid": rid, "method": "run_turn", "params": {"prompt": prompt}})
        # The supervisor is writing events from here until its result arrives,
        # and is not reading. The client's entries wait that out.
        self._streaming = True
        try:
            yield from self._stream_turn(rid)
        finally:
            self._streaming = False
            self._flush_logs()

    def _stream_turn(self, rid: int):
        while True:
            msg = self._read()
            mid = msg.get("rid")
            if mid in self._pending_approval_ids and msg.get("type") == "result":
                self._pending_approval_ids.discard(mid)
                continue
            if mid != rid:
                continue
            mtype = msg.get("type")
            if mtype == "event":
                yield msg.get("event", {})
                continue
            if mtype == "result":
                if not msg.get("ok", False):
                    if msg.get("fatal") is True:
                        raise FatalError(msg.get("error", "supervisor reported a fatal error"))
                    raise EigenError(msg.get("error", "run_turn failed"))
                return

    def status(self) -> dict:
        return self.request("status", {})


def _run_turn(client: SupervisorClient, user_input: str, *, show_thinking: bool = False) -> None:
    at_line_start = True
    for ev in client.run_turn(user_input):
        etype = ev.get("type")
        if etype == "text_chunk":
            text = str(ev.get("text", ""))
            sys.stdout.write(text)
            sys.stdout.flush()
            at_line_start = text.endswith("\n")
        elif etype == "thinking_chunk":
            if show_thinking:
                text = str(ev.get("text", ""))
                sys.stdout.write(DIM(text))
                sys.stdout.flush()
        elif etype == "tool_call":
            if not at_line_start:
                print()
            print(CYAN(f"● {ev.get('name', '')}") + DIM(f" {_compact_args(ev.get('input', {}))}"))
            at_line_start = True
        elif etype == "tool_result":
            tag = RED("✗") if bool(ev.get("is_error", False)) else GREEN("✓")
            print(f"  {tag} " + DIM(_short_output(str(ev.get("output", "")))))
            at_line_start = True
        elif etype == "notice":
            print(YELLOW(f"! {ev.get('text', '')}"))
            at_line_start = True
        elif etype == "turn_done":
            if not at_line_start:
                print()
            usage = ev.get("usage") or {}
            print(DIM(f"[{ev.get('stop_reason') or 'done'} · {usage.get('summary', '')}]"))
        elif etype == "approval_request":
            name = str(ev.get("tool_name", ""))
            input_dict = ev.get("input") if isinstance(ev.get("input"), dict) else {}
            approved = _interactive_approver(name, input_dict)
            client.send_approval(int(ev.get("approval_id", 0)), approved)


HELP = """\
Commands:
  /help                 show this help
  /model [id]           show or switch the active model
  /provider             show the active provider + credential status
  /models               list models available from the active provider
  /tools                list registered tools
  /permissions [mode]   show or set permission mode (ask/auto/plan)
  /history              show conversation length
  /clear                clear conversation history
  /quit, /exit          leave the REPL
  ! <command>           run a shell command directly (no model round-trip)
"""


def _handle_slash(line: str, client: SupervisorClient, cfg: AgentConfig) -> bool:
    parts = line.strip().split(maxsplit=1)
    cmd = parts[0]
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/quit", "/exit"):
        return False
    if cmd == "/help":
        print(HELP)
    elif cmd == "/clear":
        client.request("clear_history", {})
        print(DIM("history cleared."))
    elif cmd == "/history":
        status = client.status()
        print(DIM(f"{status.get('history_messages', 0)} messages in history."))
    elif cmd == "/tools":
        status = client.status()
        for name in status.get("tool_names", []):
            print(f"  {GREEN('·')} {BOLD(name)}")
    elif cmd == "/provider":
        kind = kind_from_model(cfg.model)
        print(f"  provider: {BOLD(kind.value)}  model: {cfg.model}")
    elif cmd == "/models":
        models = client.request("models", {})
        print("\n".join("  " + m for m in models) if models else DIM("(none)"))
    elif cmd == "/model":
        if not arg:
            print(f"  current model: {BOLD(cfg.model)}")
        else:
            cfg.model = arg
            client.request("set_config", {"config": {"model": arg}})
            print(DIM(f"model → {arg} (provider: {kind_from_model(arg).value})"))
    elif cmd == "/permissions":
        if not arg:
            print(f"  permissions: {BOLD(cfg.permissions)}")
        elif arg in ("ask", "auto", "plan"):
            cfg.permissions = arg
            client.request("set_config", {"config": {"permissions": arg}})
            print(DIM(f"permissions → {arg}"))
        else:
            print(RED("mode must be one of: ask, auto, plan"))
    else:
        print(RED(f"unknown command: {cmd} (try /help)"))
    return True


def _shell_escape(command: str) -> None:
    if not command:
        return
    try:
        # The user's own shell, in the directory they started this one from.
        # Not the agent's workspace: this runs on the host with the user's
        # privileges, and is theirs rather than anything the agent reaches.
        proc = subprocess.run(command, shell=True)
        if proc.returncode != 0:
            print(DIM(f"[exit {proc.returncode}]"))
    except OSError as e:
        print(RED(f"shell error: {e}"))


def _exit_code(e: EigenError) -> int:
    """Unrecoverable failures exit distinctly, so a caller can tell a bad turn
    from a session that could not continue."""
    return EXIT_ERROR if e.recoverable else EXIT_FATAL


def _runtime_backend() -> str:
    """Where the runtime should run, and a readable error when that is a typo.

    Checked here rather than left to the supervisor's argument parser. The name
    can come from the supervisor's settings file, and the parser's answer to a
    bad one is a usage message about a flag the user never typed.
    """
    name = os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND
    if name not in BACKEND_NAMES:
        raise EigenError(
            f"unknown runtime backend '{name}'. Set {BACKEND_ENV}, runtime_backend "
            f"in the supervisor's settings, or --runtime-backend to one of: "
            f"{', '.join(BACKEND_NAMES)}."
        )
    return name


def _sync_view(cfg: AgentConfig, status: dict) -> None:
    """Point this end's view at what the session reports it is running with."""
    for key in ("model", "permissions"):
        if status.get(key):
            setattr(cfg, key, status[key])


def repl(cfg: AgentConfig, overrides: Optional[dict] = None) -> int:
    try:
        client = SupervisorClient(_runtime_backend())
    except EigenError as e:
        print(RED(f"error: {e}"))
        return _exit_code(e)
    try:
        started = client.start(overrides)
    except EigenError as e:
        print(RED(f"error: {e}"))
        client.close()
        return _exit_code(e)

    # What the session actually runs with, which this end only learns by
    # asking: the agent's own file is merged where the agent is known, and
    # ``cfg`` here is this process's view for display.
    _sync_view(cfg, started)

    print(CYAN(BANNER))
    kind = kind_from_model(cfg.model)
    print(f"  {PRODUCT} v{__version__}  ·  model {BOLD(cfg.model)}  ·  provider {kind.value}")
    # The workspace comes from the answer rather than from this end: the
    # supervisor decides which agent this is and where its folder lives, and
    # this process would only be guessing.
    print(DIM(f"  agent {started.get('agent_id', '?')}  ·  workspace: {started.get('workspace', '?')}"))
    print(DIM(f"  permissions: {cfg.permissions}"))
    print(DIM("  type /help for commands, /quit to exit\n"))

    try:
        while True:
            try:
                line = input(BOLD("❯ "))
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print(DIM("  (^C — /quit to exit)"))
                continue

            if not line.strip():
                continue
            if line.startswith("!"):
                _shell_escape(line[1:].strip())
                continue
            if line.startswith("/"):
                if not _handle_slash(line, client, cfg):
                    break
                continue

            try:
                _run_turn(client, line)
            except KeyboardInterrupt:
                print(DIM("\n  (turn interrupted)"))
            except EigenError as e:
                print(RED(f"error: {e}"))
                if not e.recoverable:
                    # The supervisor is gone or unusable; keeping the prompt up
                    # would just fail every subsequent turn.
                    return _exit_code(e)
        return EXIT_OK
    finally:
        client.close()


def one_shot(cfg: AgentConfig, prompt: str, overrides: Optional[dict] = None) -> int:
    try:
        client = SupervisorClient(_runtime_backend())
    except EigenError as e:
        print(RED(f"error: {e}"), file=sys.stderr)
        return _exit_code(e)
    try:
        _sync_view(cfg, client.start(overrides))
    except EigenError as e:
        print(RED(f"error: {e}"), file=sys.stderr)
        client.close()
        return _exit_code(e)
    try:
        try:
            _run_turn(client, prompt)
        except EigenError as e:
            print(RED(f"error: {e}"), file=sys.stderr)
            return _exit_code(e)
        return EXIT_OK
    finally:
        client.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="semagentic",
        description="Python port of a core agent engine (CLI).",
    )
    parser.add_argument("-p", "--prompt", help="run a single turn non-interactively and exit")
    parser.add_argument("-m", "--model", help="model id (routes provider by prefix)")
    parser.add_argument("--cli", action="store_true", help="force interactive REPL (default)")
    parser.add_argument("--permissions", choices=["ask", "auto", "plan"], help="permission mode")
    parser.add_argument("--max-tokens", type=int, help="max output tokens")
    parser.add_argument("--thinking-budget", type=int, help="enable extended thinking budget")
    parser.add_argument(
        "--runtime-backend",
        choices=list(BACKEND_NAMES),
        default=None,
        help="where the agent runtime runs (default: %s)" % DEFAULT_BACKEND,
    )
    parser.add_argument("--version", action="version", version=f"semagentic {__version__}")
    args = parser.parse_args(argv)

    # The install's own settings, applied to this environment before anything
    # reads one and before the supervisor is started with it. After
    # ``.env.local``, which is loaded when this module is imported, so a
    # variable set anywhere still wins over the file.
    apply_settings_to_environment()

    # No cwd flag, and the directory this ran in configures nothing: the agent
    # works in a folder the supervisor hands out, and is configured by its own
    # file there.
    # What this run asks for, and only that: the rest of the chain is resolved
    # by the supervisor, which knows which agent is running.
    overrides = {
        key: value
        for key, value in (
            ("model", args.model),
            ("permissions", args.permissions),
            ("max_tokens", args.max_tokens),
            ("thinking_budget", args.thinking_budget),
        )
        if value is not None
    }
    cfg = AgentConfig()
    cfg.apply_overrides(overrides)
    if args.runtime_backend:
        os.environ[BACKEND_ENV] = args.runtime_backend

    if args.prompt:
        return one_shot(cfg, args.prompt, overrides)
    return repl(cfg, overrides)


if __name__ == "__main__":
    main()