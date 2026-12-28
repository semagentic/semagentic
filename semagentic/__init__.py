"""semagentic — a core agent loop/engine.

A faithful, runnable re-implementation of the *core* of a native-Rust AI
agent harness.

Three providers — Anthropic, OpenAI, and a local one (Ollama, e.g. Qwen 3.5).
Messenger bridges, cloud/SSO, KMS and skills/plugins are out of scope.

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
  * ``graph``      — what a node is, what travels an edge, and where it sits.
  * ``cli``        — checking and running a graph.
"""

__version__ = "0.1.0"
CHAT_PROTOCOL_VERSION = __version__

# What this thing is called, where its version is. Both are the package's own
# identity and the client prints them together.
PRODUCT = "semagentic"

__all__ = ["PRODUCT", "__version__", "CHAT_PROTOCOL_VERSION"]
