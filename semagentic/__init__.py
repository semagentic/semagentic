"""semagentic — a core agent loop/engine.

A faithful, runnable re-implementation of the *core* of a native-Rust AI
agent harness.

Scope of this port (as requested): the core agent engine only, CLI-only,
with three providers — Anthropic, OpenAI, and a local provider (Ollama,
e.g. Qwen 3.5). GUI, agent teams, messenger bridges, cloud/SSO, KMS,
skills/plugins and MCP are intentionally out of scope.

The architecture mirrors the original engine:

  * ``types``      — canonical Anthropic-shaped message/content types.
  * ``providers``  — a ``Provider`` base that streams ``ProviderEvent``s;
                     concrete adapters translate their own wire format
                     to/from the canonical types. Provider is chosen by
                     model-name prefix.
  * ``tools``      — a ``Tool`` base + ``ToolRegistry`` of built-in tools.
  * ``agent``      — the loop that assembles streamed events into an
                     assistant message and dispatches tool calls until no
                     more ``tool_use`` blocks appear (``max_iterations`` cap).
  * ``config``     — ``AgentConfig``, one session's knobs, with a layered
                     precedence chain.
  * ``prompts``    — system prompt + ``AGENTS.md`` walk-up.
  * ``cli``        — REPL + one-shot ``-p`` entrypoint.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
