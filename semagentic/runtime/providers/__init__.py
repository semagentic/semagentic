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
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple

from ...constants import VLLM_BASE_URL
from ..errors import ProviderError
from ..types import Message, ToolDef


# The local inference servers a model id may name, as the prefix that selects
# one: ``<engine>/<model>``. What is served on a machine is whatever was pulled
# or loaded there, so there is no list of local model ids to offer a client —
# the engine names are the part that can be offered, and the client builds an
# id from one of these and a name the user types. Ordered as a picker shows
# them, and each has a routing rule below. A node can set ``AgentConfig.base_url``
# when its engine listens at a custom address.
LOCAL_ENGINES = ("vllm", "ollama")


@dataclass(frozen=True)
class ThinkingCapabilities:
    mode: str
    can_disable: bool
    supports_budget: bool
    off_mode: str = "disabled"
    # The named depths the model accepts as ``thinking_level``, shallowest
    # first, and the one it uses when none is set. Empty for a model that takes
    # no level.
    levels: Tuple[str, ...] = ()
    default_level: Optional[str] = None

    @classmethod
    def from_wire(cls, data) -> Optional["ThinkingCapabilities"]:
        if not isinstance(data, dict):
            return None
        mode = data.get("mode")
        can_disable = data.get("can_disable")
        supports_budget = data.get("supports_budget")
        if (mode not in ("adaptive", "manual") or not isinstance(can_disable, bool)
                or not isinstance(supports_budget, bool)):
            return None
        levels = data.get("levels", [])
        if not isinstance(levels, list) or not all(isinstance(level, str) and level for level in levels):
            return None
        default_level = data.get("default_level")
        off_mode = data.get("off_mode", "disabled")
        if off_mode not in ("disabled", "between_tools"):
            return None
        return cls(mode, can_disable, supports_budget, off_mode, tuple(levels),
                   default_level if default_level in levels else None)

    def to_wire(self) -> dict:
        return {
            "mode": self.mode,
            "can_disable": self.can_disable,
            "supports_budget": self.supports_budget,
            **({"off_mode": self.off_mode} if self.off_mode != "disabled" else {}),
            **({"levels": list(self.levels), "default_level": self.default_level} if self.levels else {}),
        }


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
class ThinkingSignatureDelta(ProviderEvent):
    signature: str
    provider: Optional[str] = None


@dataclass
class RedactedThinkingStart(ProviderEvent):
    data: str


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
    max_tokens: int = 32768
    # Unset leaves reasoning to the model's default, ``0`` asks for none, and a
    # positive number is a budget. One field, because a request that both
    # allowed thinking and set it to none would be two answers to one question.
    thinking_budget: Optional[int] = None
    # A named depth of thinking, for a model that takes levels rather than a
    # budget. Unset leaves the model's default level.
    thinking_level: Optional[str] = None
    temperature: Optional[float] = None
    # How long to wait for the *next* chunk of a streamed response, not for the
    # whole of one. A turn that runs for ten minutes while tokens keep arriving
    # is healthy; one that goes quiet for two is not, and the difference is only
    # expressible against a stream that arrives in pieces.
    chunk_timeout: Optional[float] = None
    # Set when a response with no tool call cannot answer, which is true of a node
    # with an output port: only Emit delivers. Only the Fireworks adapter sends it,
    # because Kimi K3 writes plain text there after reasoning that it should call Emit.
    tool_required: bool = False
    thinking_capabilities: Optional[ThinkingCapabilities] = None
    supports_temperature: Optional[bool] = None

    def validate_thinking(self) -> None:
        level, budget = self.thinking_level, self.thinking_budget
        if level and budget is not None:
            raise ProviderError(
                f"{self.model} was given both thinking_level and thinking_budget; set one",
                code="providers.thinking.level_and_budget",
            )
        capabilities = self.thinking_capabilities
        if capabilities is None:
            return
        if level and level not in capabilities.levels:
            raise ProviderError(
                f"{self.model} has no thinking level {level!r}; available levels: "
                f"{', '.join(capabilities.levels) or 'none'}",
                code="providers.thinking.unknown_level",
            )
        if budget is not None and budget <= 0 and not capabilities.can_disable:
            raise ProviderError(
                f"{self.model} requires adaptive thinking; leave thinking_budget unset",
                code="providers.thinking.always_on",
            )
        if budget is not None and budget > 0 and not capabilities.supports_budget:
            raise ProviderError(
                f"{self.model} uses adaptive thinking without a numeric budget; leave thinking_budget unset",
                code="providers.thinking.no_numeric_budget",
            )

    def reasoning_effort(self, off: str = "none") -> Optional[str]:
        """Return a named level, including the low effort used for a positive legacy budget."""
        self.validate_thinking()
        if self.thinking_budget is not None:
            return "low" if self.thinking_budget > 0 else off
        return self.thinking_level or None


class Provider:
    """Base provider. Concrete providers override :meth:`stream`."""

    kind: "ProviderKind"

    def name(self) -> str:
        return self.kind.value

    def stream(self, req: StreamRequest, rid: int) -> Iterator[ProviderEvent]:
        raise NotImplementedError

    def list_models(self, rid: int) -> List[str]:
        raise ProviderError("list_models not supported by this provider", code="runtime.providers.list_models_not_supported")

    def get_model_max_context(self, model: str, rid: int) -> Optional[int]:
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
    GOOGLE = "google"
    FIREWORKS = "fireworks"
    MISTRAL = "mistral"
    OLLAMA = "ollama"

    def default_model(self) -> str:
        return {
            ProviderKind.ANTHROPIC: "claude-opus-5-5",
            ProviderKind.OPENAI: "gpt-5.6-luna",
            ProviderKind.GOOGLE: "gemini-3.8-flash",
            ProviderKind.FIREWORKS: "accounts/fireworks/models/kimi-k3",
            ProviderKind.MISTRAL: "mistral/mistral-large-4",
            ProviderKind.OLLAMA: "qwen3.5",
        }[self]

    def has_credentials(self) -> bool:
        return {
            ProviderKind.ANTHROPIC: True,
            ProviderKind.OPENAI: True,
            ProviderKind.GOOGLE: True,
            ProviderKind.FIREWORKS: True,
            ProviderKind.MISTRAL: True,
            ProviderKind.OLLAMA: False  # local, no auth
        }[self]

def kind_from_model(model: str) -> ProviderKind:
    """Route a model id to a provider by name prefix.

    Only the six in-scope backends are recognised. ``vllm/`` opts into the
    OpenAI-compatible provider path for locally hosted models such as Qwen
    served by vLLM; bare ``qwen`` family names still route to the local Ollama
    provider.

    ``mistral/`` selects Mistral's hosted API. Its ids are bare names, and so
    are many Ollama tags of Mistral's open-weight models, such as ``mistral``
    and ``mistral-nemo``. Those keep routing to Ollama.
    """
    m = model.strip()
    if m.startswith("mistral/"):
        return ProviderKind.MISTRAL
    if m.startswith("claude-"):
        return ProviderKind.ANTHROPIC
    if m.startswith("gemini-"):
        return ProviderKind.GOOGLE
    if m.startswith("accounts/"):
        return ProviderKind.FIREWORKS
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
    """Strip a routing prefix like ``ollama/``, ``oai/`` or ``vllm/`` from a
    model id so the bare tag reaches the backend."""
    for pfx in ("ollama/", "oai/", "vllm/"):
        if model.startswith(pfx):
            return model[len(pfx):]
    return model


def build_provider(model: str, cfg=None) -> Provider:
    """Construct the right provider for ``model``, at the address it names.

    A configured ``base_url`` overrides the default for OpenAI-compatible and
    Ollama servers. The ``vllm/`` prefix selects the local vLLM default while
    using the OpenAI Responses API adapter.
    """
    from .anthropic import AnthropicProvider
    from .fireworks import FireworksProvider
    from .gemini import GeminiProvider
    from .mistral import MistralProvider
    from .openai import OpenAIProvider
    from .ollama import OllamaProvider

    # Empty string and unset are the same answer: nothing was named. A client
    # clearing a box must not resolve to an address of "".
    base_url = (getattr(cfg, "base_url", None) or "").strip() or None

    kind = kind_from_model(model)
    if kind is ProviderKind.ANTHROPIC:
        # Nothing to point anywhere: this provider is one hosted service, and a
        # node naming a local address has not named an Anthropic model.
        return AnthropicProvider()
    if kind is ProviderKind.GOOGLE:
        return GeminiProvider()
    if kind is ProviderKind.FIREWORKS:
        return FireworksProvider()
    if kind is ProviderKind.MISTRAL:
        return MistralProvider()
    if kind is ProviderKind.OPENAI:
        if base_url is None and model.strip().startswith("vllm/"):
            base_url = VLLM_BASE_URL
        return OpenAIProvider(base_url=base_url)
    return OllamaProvider(base_url=base_url)
