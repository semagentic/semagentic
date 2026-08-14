"""Tests for runtime date/time context in system-prompt assembly."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.prompts import build_system_prompt  # noqa: E402


def test_build_system_prompt_includes_runtime_context_date():
    cfg = AgentConfig()
    prompt = build_system_prompt(cfg, ["WebSearch"])

    assert "# Runtime context" in prompt
    assert "Current local date:" in prompt
    assert "Current local datetime:" in prompt

    m = re.search(r"Current local date:\s*(\d{4}-\d{2}-\d{2})", prompt)
    assert m is not None


if __name__ == "__main__":
    test_build_system_prompt_includes_runtime_context_date()
    print("all tests passed")
