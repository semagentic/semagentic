"""Conversation context-window management.

Encapsulates history compaction and overflow heuristics so the agent loop can
stay focused on provider/tool orchestration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import List, Tuple

from .types import Message, Text, Thinking, ToolResult, ToolUse


@dataclass
class ContextManager:
    """Policy object for managing conversation history size."""

    mode: str = "auto"
    max_history_messages: int = 80
    max_history_chars: int = 120_000

    def compact_history(self, history: List[Message], *, force: bool = False) -> Tuple[List[Message], int]:
        """Return (possibly compacted history, number of dropped messages)."""
        if self.mode != "auto":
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

        dropped = history[:-keep]
        kept = history[-keep:]
        if not dropped:
            return history, 0

        summary = self._build_compaction_summary(dropped)
        compacted = [Message.assistant(summary)] + kept

        # Secondary pass for large tails: drop oldest kept messages until under char cap.
        while len(compacted) > 4 and self._history_char_count(compacted) > max_chars:
            del compacted[1]

        return compacted, len(dropped)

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
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        return text[:limit] + f" ... (+{len(text) - limit} chars)"
