"""CLI — the interactive REPL + one-shot paths (core subset).

Two surfaces from one entrypoint, matching the original engine:

  * Interactive REPL — ``semagentic`` (or ``semagentic --cli``): a prompt loop
    with slash commands and a ``!`` shell escape.
  * One-shot — ``semagentic -p "prompt"``: run a single turn, print, exit.

Slash commands implemented: ``/help /model /provider /models /tools /clear
/history /permissions /quit``. Any line beginning with ``!`` runs a shell
command directly (no model round-trip, no tokens), like the original shell escape.
"""

from __future__ import annotations

import argparse
import difflib
import subprocess
import sys
from typing import Optional

from .startup_env import load_local_env_file

load_local_env_file()

from . import __version__
from .runtime.agent import (
    Agent,
    Notice,
    TextChunk,
    ThinkingChunk,
    ToolCallEvent,
    ToolResultEvent,
    TurnDone,
)
from .config import AppConfig
from .runtime.errors import EigenError
from .prompts import PRODUCT, build_system_prompt
from .runtime.providers import Provider, ProviderError, build_provider, kind_from_model, strip_prefix
from .runtime.workspace_path import WorkspacePath
from .runtime.tools import ToolRegistry

# -- ANSI helpers -----------------------------------------------------------

_USE_COLOR = sys.stdout.isatty()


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


# -- approval -----------------------------------------------------------

def _interactive_approver(name: str, input: dict) -> bool:
    from .runtime.tools.bash import is_destructive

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


def input_prompt(prompt: str) -> str:
    return input(prompt)


# -- turn rendering -----------------------------------------------------

def _run_turn(agent: Agent, user_input: str, *, show_thinking: bool = False) -> None:
    at_line_start = True
    for ev in agent.run(user_input):
        if isinstance(ev, TextChunk):
            sys.stdout.write(ev.text)
            sys.stdout.flush()
            at_line_start = ev.text.endswith("\n")
        elif isinstance(ev, ThinkingChunk):
            if show_thinking:
                sys.stdout.write(DIM(ev.text))
                sys.stdout.flush()
        elif isinstance(ev, ToolCallEvent):
            if not at_line_start:
                print()
            print(CYAN(f"● {ev.name}") + DIM(f" {_compact_args(ev.input)}"))
            at_line_start = True
        elif isinstance(ev, ToolResultEvent):
            tag = RED("✗") if ev.is_error else GREEN("✓")
            print(f"  {tag} " + DIM(_short_output(ev.output)))
            at_line_start = True
        elif isinstance(ev, Notice):
            print(YELLOW(f"! {ev.text}"))
            at_line_start = True
        elif isinstance(ev, TurnDone):
            if not at_line_start:
                print()
            print(DIM(f"[{ev.stop_reason or 'done'} · {ev.usage.summary()}]"))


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


def _model_aliases(model: str) -> set[str]:
    raw = model.strip()
    base = strip_prefix(raw)
    return {raw, base}


def _validate_model_against_discovery(
    model: str, cfg: AppConfig
) -> tuple[Optional[Provider], Optional[str]]:
    """Best-effort model validation using provider discovery.

    Returns ``(provider, warning)`` when model is accepted, and ``(None, err)``
    when discovery proves the model is invalid.
    """
    provider = build_provider(model, cfg)
    try:
        discovered = provider.list_models()
    except ProviderError as e:
        # Discovery unavailable: do not block execution.
        return provider, f"could not validate model via discovery: {e}"

    if not discovered:
        return provider, None

    seen = set(discovered)
    aliases = _model_aliases(model)
    if any(name in seen for name in aliases):
        return provider, None

    hints = difflib.get_close_matches(strip_prefix(model), discovered, n=5, cutoff=0.5)
    hint_text = ", ".join(hints) if hints else "(no close matches)"
    return None, (
        f"model '{model}' not found in provider discovery list. "
        f"Closest matches: {hint_text}."
    )


# -- slash commands -----------------------------------------------------

HELP = """\
Commands:
  /help                 show this help
  /model [id]           show or switch the active model (re-routes provider)
  /provider             show the active provider + credential status
  /models               list models available from the active provider
  /tools                list registered tools
  /permissions [mode]   show or set permission mode (ask/auto/plan)
  /history              show conversation length
  /clear                clear conversation history
  /quit, /exit          leave the REPL
  ! <command>           run a shell command directly (no model round-trip)
"""


def _handle_slash(line: str, agent: Agent, cfg: AppConfig) -> bool:
    """Return True to continue the REPL, False to exit."""
    parts = line.strip().split(maxsplit=1)
    cmd = parts[0]
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/quit", "/exit"):
        return False
    if cmd == "/help":
        print(HELP)
    elif cmd == "/clear":
        agent.history.clear()
        print(DIM("history cleared."))
    elif cmd == "/history":
        print(DIM(f"{len(agent.history)} messages in history."))
    elif cmd == "/tools":
        for name in agent.tool_names():
            tool = agent.registry.get(name)
            if tool is None and agent.gateway_registry is not None:
                tool = agent.gateway_registry.get(name)
            mark = YELLOW("⚠") if tool.requires_approval({}) else GREEN("·")
            print(f"  {mark} {BOLD(name)} — {tool.description[:80]}")
    elif cmd == "/provider":
        kind = kind_from_model(cfg.model)
        ok = GREEN("ready") if kind.has_credentials() else RED("no credentials")
        print(f"  provider: {BOLD(kind.value)}  ({ok})  model: {cfg.model}")
    elif cmd == "/models":
        try:
            models = build_provider(cfg.model, cfg).list_models()
            print("\n".join("  " + m for m in models) or DIM("(none)"))
        except ProviderError as e:
            print(RED(f"could not list models: {e}"))
    elif cmd == "/model":
        if not arg:
            print(f"  current model: {BOLD(cfg.model)}")
        else:
            try:
                provider, message = _validate_model_against_discovery(arg, cfg)
            except EigenError as e:
                print(RED(str(e)))
                return True

            if provider is None:
                print(RED(message or "invalid model"))
                return True

            if message:
                print(YELLOW(f"  ⚠ {message}"))

            cfg.model = arg
            agent.model = arg
            agent.provider = provider
            print(DIM(f"model → {arg} (provider: {kind_from_model(arg).value})"))
    elif cmd == "/permissions":
        if not arg:
            print(f"  permissions: {BOLD(cfg.permissions)}")
        elif arg in ("ask", "auto", "plan"):
            cfg.permissions = arg
            agent.permissions = arg
            print(DIM(f"permissions → {arg}"))
        else:
            print(RED("mode must be one of: ask, auto, plan"))
    else:
        print(RED(f"unknown command: {cmd} (try /help)"))
    return True


# -- REPL ---------------------------------------------------------------

def repl(cfg: AppConfig) -> int:
    registry = ToolRegistry.default()
    gateway_registry = ToolRegistry.gateway_default()
    system = build_system_prompt(cfg, registry.names() + gateway_registry.names())
    approver = (lambda n, i: True) if cfg.permissions == "auto" else _interactive_approver
    agent = Agent.build(cfg, system, registry, approver=approver, gateway_registry=gateway_registry)

    print(CYAN(BANNER))
    kind = kind_from_model(cfg.model)
    print(f"  {PRODUCT} v{__version__}  ·  model {BOLD(cfg.model)}  ·  provider {kind.value}")
    print(DIM(f"  cwd: {WorkspacePath.root}  ·  permissions: {cfg.permissions}"))
    if not kind.has_credentials():
        print(YELLOW(f"  ⚠ {kind.value} has no credentials — set its API key or switch /model"))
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
                if not _handle_slash(line, agent, cfg):
                    break
                continue

            try:
                _run_turn(agent, line)
            except ProviderError as e:
                print(RED(f"provider error: {e}"))
            except KeyboardInterrupt:
                print(DIM("\n  (turn interrupted)"))
            except EigenError as e:
                print(RED(f"error: {e}"))
        return 0
    finally:
        agent.close()


def _shell_escape(command: str) -> None:
    if not command:
        return
    try:
        proc = subprocess.run(command, shell=True, cwd=str(WorkspacePath.root))
        if proc.returncode != 0:
            print(DIM(f"[exit {proc.returncode}]"))
    except OSError as e:
        print(RED(f"shell error: {e}"))


# -- one-shot -----------------------------------------------------------

def one_shot(cfg: AppConfig, prompt: str) -> int:
    registry = ToolRegistry.default()
    gateway_registry = ToolRegistry.gateway_default()
    system = build_system_prompt(cfg, registry.names() + gateway_registry.names())
    # Non-interactive: auto-approve (headless runs have no one to ask),
    # unless the user forced plan mode.
    approver = (lambda n, i: cfg.permissions != "plan")
    agent = Agent.build(cfg, system, registry, approver=approver, gateway_registry=gateway_registry)
    try:
        try:
            _run_turn(agent, prompt)
        except ProviderError as e:
            print(RED(f"provider error: {e}"), file=sys.stderr)
            return 1
        except EigenError as e:
            print(RED(f"error: {e}"), file=sys.stderr)
            return 1
        return 0
    finally:
        agent.close()


# -- argparse -----------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="semagentic",
        description="Python port of a core agent engine (CLI).",
    )
    parser.add_argument("-p", "--prompt", help="run a single turn non-interactively and exit")
    parser.add_argument("-m", "--model", help="model id (routes provider by prefix)")
    parser.add_argument("--cli", action="store_true", help="force interactive REPL (default)")
    parser.add_argument(
        "--permissions", choices=["ask", "auto", "plan"], help="permission mode"
    )
    parser.add_argument("-C", "--cwd", help="working directory (sandbox root)")
    parser.add_argument("--max-tokens", type=int, help="max output tokens")
    parser.add_argument("--thinking-budget", type=int, help="enable extended thinking budget")
    parser.add_argument("--version", action="version", version=f"semagentic {__version__}")
    args = parser.parse_args(argv)

    cwd = args.cwd or None
    cfg = AppConfig.load(cwd=cwd)
    cfg.apply_cli_overrides(
        model=args.model,
        permissions=args.permissions,
        max_tokens=args.max_tokens,
        thinking_budget=args.thinking_budget,
    )
    WorkspacePath.set_root(cfg.working_dir)

    try:
        _, model_message = _validate_model_against_discovery(cfg.model, cfg)
    except EigenError as e:
        print(RED(str(e)), file=sys.stderr)
        return 2
    if model_message and "not found in provider discovery list" in model_message:
        print(RED(model_message), file=sys.stderr)
        return 2
    if model_message:
        print(YELLOW(f"warning: {model_message}"), file=sys.stderr)

    if args.prompt:
        return one_shot(cfg, args.prompt)
    return repl(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
