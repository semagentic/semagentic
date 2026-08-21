"""Conversation context-window management.

Encapsulates history compaction and overflow heuristics so the agent loop can
stay focused on provider/tool orchestration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import List, Tuple

from ..config import CONTEXT_COMPACTION, context_mode
from .types import Message, Text, Thinking, ToolResult, ToolUse


@dataclass
class ContextManager:
    """Policy object for managing conversation history size."""

    # ``compaction`` or ``default``. Anything that is not compaction leaves the
    # history alone, which is what makes this one comparison the whole policy.
    mode: str = CONTEXT_COMPACTION
    max_history_messages: int = 80
    max_history_chars: int = 120_000

    def __post_init__(self) -> None:
        # Normalised here rather than only where a config is resolved, because
        # every decision below is one comparison against ``CONTEXT_COMPACTION``:
        # a mode that arrived under its older spelling would read as "not
        # compaction" and turn the whole policy off without saying so.
        self.mode = context_mode(self.mode)

    def apply_model_context_budget(
        self,
        model_max_context_tokens: int,
        *,
        response_tokens_reserve: int,
        history_fraction: float = 0.7,
        chars_per_token: float = 4.0,
    ) -> int:
        """Adapt history character budget using model context metadata.

        Returns the (possibly updated) max_history_chars.
        """
        if self.mode != CONTEXT_COMPACTION:
            return self.max_history_chars
        if model_max_context_tokens <= 0:
            return self.max_history_chars

        reserve = max(256, int(response_tokens_reserve or 0))
        usable_tokens = max(1024, model_max_context_tokens - reserve)
        history_tokens = max(1024, int(usable_tokens * history_fraction))
        derived_chars = int(history_tokens * chars_per_token)

        # Keep existing explicit budgets as a floor while allowing model-aware expansion.
        self.max_history_chars = max(self.max_history_chars, derived_chars)
        return self.max_history_chars

    def compact_history(self, history: List[Message], *, force: bool = False) -> Tuple[List[Message], int]:
        """Return (possibly compacted history, number of dropped messages)."""
        if self.mode != CONTEXT_COMPACTION:
            return history, 0
        if not history:
            return history, 0

        max_msgs = max(8, int(self.max_history_messages or 0))
        max_chars = max(4_000, int(self.max_history_chars or 0))
        current_chars = self._history_char_count(history)
        over_limit = len(history) > max_msgs or current_chars > max_chars
        if not force and not over_limit:
            return history, 0

        keep = min(24, max_msgs)
        if keep >= len(history):
            # Forced compaction still needs to make progress when all history is "kept".
            keep = max(4, len(history) // 2)

        anchor_user = self._latest_user_text_message(history)

        dropped = history[:-keep]
        kept = history[-keep:]

        # Preserve at least one real user text turn for providers that reject
        # chats containing only assistant/tool messages.
        if anchor_user is not None and all(m is not anchor_user for m in kept):
            if len(kept) >= keep:
                kept = kept[1:]
            kept = [anchor_user] + kept

        dropped_count = max(0, len(history) - len(kept))
        if not dropped:
            return history, 0

        summary = self._build_compaction_summary(dropped)
        compacted = [Message.assistant(summary)] + kept

        # Secondary pass for large tails: drop oldest kept messages until under char cap.
        while len(compacted) > 4 and self._history_char_count(compacted) > max_chars:
            if not self._drop_oldest_kept(compacted, protect=anchor_user):
                break

        return compacted, dropped_count

    @staticmethod
    def looks_like_context_overflow(message: str) -> bool:
        m = (message or "").lower()
        needles = (
            "context length",
            "maximum context",
            "max context",
            "token limit",
            "too many tokens",
            "prompt is too long",
            "context window",
        )
        return any(n in m for n in needles)

    def _build_compaction_summary(self, dropped: List[Message]) -> str:
        snippets = []
        for message in dropped[-8:]:
            txt = self._message_text(message)
            if not txt:
                continue
            snippets.append(f"- {message.role.value}: {self._truncate(txt, 220)}")
        if not snippets:
            return (
                "[Context manager] Older conversation messages were compacted to fit the "
                "model context window."
            )
        return (
            "[Context manager] Older conversation messages were compacted to fit the "
            "model context window. Recent dropped excerpts:\n" + "\n".join(snippets)
        )

    def _history_char_count(self, messages: List[Message]) -> int:
        return sum(len(self._message_text(m)) for m in messages)

    def _message_text(self, message: Message) -> str:
        parts = []
        for block in message.content:
            if isinstance(block, Text):
                parts.append(block.text)
            elif isinstance(block, Thinking):
                parts.append(block.content)
            elif isinstance(block, ToolUse):
                parts.append(f"tool_use {block.name}: {json.dumps(block.input, ensure_ascii=False)}")
            elif isinstance(block, ToolResult):
                parts.append(block.content.to_text())
        return "\n".join(p for p in parts if p).strip()

    @staticmethod
    def _is_user_text_message(message: Message) -> bool:
        if message.role.value != "user":
            return False
        return any(isinstance(block, Text) and bool(block.text.strip()) for block in message.content)

    def _latest_user_text_message(self, history: List[Message]) -> Message | None:
        for message in reversed(history):
            if self._is_user_text_message(message):
                return message
        return None

    @staticmethod
    def _drop_oldest_kept(compacted: List[Message], protect: Message | None) -> bool:
        # compacted[0] is the synthetic summary; drop from kept section only.
        for i in range(1, len(compacted)):
            if protect is not None and compacted[i] is protect:
                continue
            del compacted[i]
            return True
        return False

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        return text[:limit] + f" ... (+{len(text) - limit} chars)"
