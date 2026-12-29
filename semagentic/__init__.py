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

import re

__version__ = "0.1.0"
CHAT_PROTOCOL_VERSION = __version__

# What this thing is called, where its version is. Both are the package's own
# identity and the client prints them together.
PRODUCT = "semagentic"

__all__ = ["PRODUCT", "__version__", "CHAT_PROTOCOL_VERSION"]

# MAJOR.MINOR.PATCH and an optional prerelease or build suffix, as in the chat protocol.
_VERSION = re.compile(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})[0-9A-Za-z.+-]{0,40}")


def protocol_major(version: object) -> int | None:
    """Read the major number of a full Semagentic version in a file or chat message."""
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    return int(match.group(1)) if match else None
