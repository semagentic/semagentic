"""System-prompt assembly — the prompt-building path plus the ``AGENTS.md``
walk-up.

The base system prompt (``default_prompts/system.md``) has ``{product}``
substituted, then any project-instruction files found by walking up from the
working directory are appended, then any extra ``system_prompt`` from config.
``AGENTS.md`` (the vendor-neutral project-instruction standard) is honoured.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import List

PRODUCT = "semagentic"
_INSTRUCTION_FILES = ("AGENTS.md",)


def _base_prompt() -> str:
    path = Path(__file__).parent / "default_prompts" / "system.md"
    text = path.read_text(encoding="utf-8")
    return text.replace("{product}", PRODUCT)


def _walk_up_instructions(working_dir: str) -> List[str]:
    """Collect AGENTS.md contents, walking up from ``working_dir``. Nearer
    files come last so the most specific instructions land closest to the
    model's most-recent context."""
    chunks: List[tuple] = []
    cur = Path(working_dir).resolve()
    seen = set()
    while True:
        for fname in _INSTRUCTION_FILES:
            f = cur / fname
            if f.is_file() and f not in seen:
                seen.add(f)
                try:
                    body = f.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if body:
                    chunks.append((cur, fname, body))
        if cur.parent == cur:
            break
        cur = cur.parent
    chunks.reverse()  # farthest first, nearest last
    return [f"# Project instructions ({fname} @ {d})\n\n{body}" for d, fname, body in chunks]


def build_system_prompt(cfg, tool_names: List[str]) -> str:
    parts = [_base_prompt()]

    now = datetime.now().astimezone()
    parts.append(
        "# Runtime context\n\n"
        f"Current local date: {now.date().isoformat()}\n"
        f"Current local datetime: {now.isoformat()}"
    )

    if tool_names:
        parts.append("# Available tools\n\n" + ", ".join(tool_names))

    instructions = _walk_up_instructions(cfg.working_dir)
    parts.extend(instructions)

    extra = (cfg.system_prompt or "").strip()
    if extra:
        parts.append(extra)

    return "\n\n---\n\n".join(parts)
