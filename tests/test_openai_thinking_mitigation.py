"""Tests for OpenAI/vLLM thinking-output mitigation helpers."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.providers.openai import _qwen_thinking_setting, _split_think_content  # noqa: E402


def test_qwen_thinking_setting_is_optional():
    assert _qwen_thinking_setting("vllm/Qwen3.6-35B", "Qwen3.6-35B", None) is False
    assert _qwen_thinking_setting("vllm/Qwen3.6-35B", "Qwen3.6-35B", 0) is False
    assert _qwen_thinking_setting("vllm/Qwen3.6-35B", "Qwen3.6-35B", 1024) is True
    assert _qwen_thinking_setting("vllm/DeepSeek", "DeepSeek", 1024) is None
    assert _qwen_thinking_setting("gpt-4o", "gpt-4o", 1024) is None


def test_split_think_content_separates_visible_and_thinking():
    parts, state = _split_think_content("hello<think>abc</think>world", False)
    assert state is False
    assert parts == [(False, "hello"), (True, "abc"), (False, "world")]


def test_split_think_content_tracks_open_block_across_chunks():
    parts1, state1 = _split_think_content("<think>abc", False)
    assert parts1 == [(True, "abc")]
    assert state1 is True

    parts2, state2 = _split_think_content("def</think>ok", state1)
    assert parts2 == [(True, "def"), (False, "ok")]
    assert state2 is False


if __name__ == "__main__":
    test_qwen_thinking_setting_is_optional()
    test_split_think_content_separates_visible_and_thinking()
    test_split_think_content_tracks_open_block_across_chunks()
    print("all tests passed")
