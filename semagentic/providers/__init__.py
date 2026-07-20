"""Provider layer.

The parts of the provider layer that matter for the core engine:

  * ``Usage``            — token accounting with ``accumulate``.
  * ``ProviderEvent``    — the streamed events a provider yields.
  * ``StreamRequest``    — the request shape passed to ``Provider.stream``.
  * ``Provider``         — the base class every backend implements.
  * ``ProviderKind`` + ``kind_from_model`` — prefix-based provider routing.
  * ``build_provider``   — construct the right provider for a model id.

A provider's single job: translate the canonical ``StreamRequest`` into its
own wire format, stream the response, and yield canonical ``ProviderEvent``s
back. The agent loop never sees provider-specific shapes.
"""

from __future__ import annotations

import enum
import os
from dataclasses import dataclass, field
from typing import Iterator, List, Optional

from ..errors import ProviderError
from ..types import Message, ToolDef


# --------------------------------------------------------------------------
# Usage
# --------------------------------------------------------------------------

@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: Optional[int] = None
    cache_read_input_tokens: Optional[int] = None
    reasoning_output_tokens: Optional[int] = None

    def accumulate(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_creation_input_tokens = _add_opt(
            self.cache_creation_input_tokens, other.cache_creation_input_tokens
        )
        self.cache_read_input_tokens = _add_opt(
            self.cache_read_input_tokens, other.cache_read_input_tokens
        )
        self.reasoning_output_tokens = _add_opt(
            self.reasoning_output_tokens, other.reasoning_output_tokens
        )

    def summary(self) -> str:
        parts = [f"in={self.input_tokens}", f"out={self.output_tokens}"]
        if self.cache_read_input_tokens:
            parts.append(f"cache_read={self.cache_read_input_tokens}")
        if self.reasoning_output_tokens:
            parts.append(f"reasoning={self.reasoning_output_tokens}")
        return " ".join(parts)


def _add_opt(a: Optional[int], b: Optional[int]) -> Optional[int]:
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


# --------------------------------------------------------------------------
# Streamed events
# --------------------------------------------------------------------------

class ProviderEvent:
    """Base for the display/content events a provider streams.

    Mirrors the original ``ProviderEvent`` enum. Subclasses below are the
    variants; the agent's ``assemble`` step folds them into an assistant
    ``Message``.
    """


@dataclass
class MessageStart(ProviderEvent):
    model: str


@dataclass
class TextDelta(ProviderEvent):
    text: str


@dataclass
class ThinkingDelta(ProviderEvent):
    text: str


@dataclass
class ToolUseStart(ProviderEvent):
    id: str
    name: str
    thought_signature: Optional[str] = None


@dataclass
class ToolUseDelta(ProviderEvent):
    partial_json: str


@dataclass
class ContentBlockStop(ProviderEvent):
    pass


@dataclass
class MessageStop(ProviderEvent):
    stop_reason: Optional[str] = None
    usage: Optional[Usage] = None


# --------------------------------------------------------------------------
# Request
# --------------------------------------------------------------------------

@dataclass
class StreamRequest:
    model: str
    messages: List[Message]
    tools: List[ToolDef] = field(default_factory=list)
    system: Optional[str] = None
    max_tokens: int = 8192
    thinking_budget: Optional[int] = None
    temperature: Optional[float] = None


class Provider:
    """Base provider. Concrete providers override :meth:`stream`."""

    kind: "ProviderKind"

    def name(self) -> str:
        return self.kind.value

    def stream(self, req: StreamRequest) -> Iterator[ProviderEvent]:
        raise NotImplementedError

    def list_models(self) -> List[str]:
        raise ProviderError("list_models not supported by this provider")

    def get_model_max_context(self, model: str) -> Optional[int]:
        """Best-effort context-window discovery for a model id.

        Returns max context length in tokens when available; otherwise None.
        """
        return None


# --------------------------------------------------------------------------
# Prefix-based routing
# --------------------------------------------------------------------------

class ProviderKind(enum.Enum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    OLLAMA = "ollama"

    def api_key_env(self) -> Optional[str]:
        return {
            ProviderKind.ANTHROPIC: "ANTHROPIC_API_KEY",
            ProviderKind.OPENAI: "OPENAI_API_KEY",
            ProviderKind.OLLAMA: None,  # local, no auth
        }[self]

    def default_model(self) -> str:
        return {
            ProviderKind.ANTHROPIC: "claude-sonnet-4-6",
            ProviderKind.OPENAI: "gpt-4o",
            ProviderKind.OLLAMA: "qwen3.5",
        }[self]

    def has_credentials(self) -> bool:
        env = self.api_key_env()
        if env is None:
            return True  # local provider
        val = os.environ.get(env, "")
        return bool(val.strip())


def kind_from_model(model: str) -> ProviderKind:
    """Route a model id to a provider by name prefix.

    Only the three in-scope backends are recognised. ``vllm/`` opts into the
    OpenAI-compatible provider path for locally hosted models such as Qwen on
    vLLM; bare ``qwen`` family names still route to the local Ollama provider.
    """
    m = model.strip()
    if m.startswith("claude-"):
        return ProviderKind.ANTHROPIC
    if (
        m.startswith("gpt-")
        or m.startswith("o1-")
        or m.startswith("o3-")
        or m.startswith("o3")
        or m.startswith("o4-")
        or m.startswith("oai/")
        or m.startswith("vllm/")
    ):
        return ProviderKind.OPENAI
    if (
        m.startswith("ollama/")
        or m.startswith("qwen")
        or m.startswith("qwq-")
        or m.startswith("llama")
        or m.startswith("gemma")
        or m.startswith("deepseek-")
        or m.startswith("mistral")
        or m.startswith("phi")
    ):
        return ProviderKind.OLLAMA
    # Default: assume a local Ollama tag (covers arbitrary `ollama pull`ed
    # models the user names directly, e.g. "codellama:13b").
    return ProviderKind.OLLAMA


def strip_prefix(model: str) -> str:
    """Strip a routing prefix like ``ollama/``, ``oai/``, or ``vllm/`` from a model id
    so the bare tag reaches the backend."""
    for pfx in ("ollama/", "oai/", "vllm/"):
        if model.startswith(pfx):
            return model[len(pfx):]
    return model


def build_provider(model: str, cfg=None) -> Provider:
    """Construct the right provider for ``model``."""
    from .anthropic import AnthropicProvider
    from .openai import OpenAIProvider
    from .ollama import OllamaProvider

    kind = kind_from_model(model)
    if kind is ProviderKind.ANTHROPIC:
        return AnthropicProvider()
    if kind is ProviderKind.OPENAI:
        return OpenAIProvider()
    base = None
    if cfg is not None:
        base = getattr(cfg, "ollama_base_url", None)
    return OllamaProvider(base_url=base or OllamaProvider.DEFAULT_BASE_URL)
