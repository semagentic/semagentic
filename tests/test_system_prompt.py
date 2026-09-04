"""What a node's system prompt is made of.

A node's own prompt is the whole of its instruction. There is no shared base
text underneath it: a base prompt describes one agent, and this system runs
several with different scopes, so every node would carry instructions about work
that is not theirs.

What is added is context rather than instruction — the date, and the tools this
node actually has. Both are facts about the run that a node cannot look up.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.server import build_system_prompt  # noqa: E402


def test_the_nodes_own_prompt_is_the_instruction():
    prompt = build_system_prompt(
        "You are the bookkeeper. Reconcile ledgers.", ["Read"], WorkflowSettings(global_system_prompt="")
    )

    assert prompt.startswith("You are the bookkeeper. Reconcile ledgers.")


def test_the_global_prompt_precedes_the_nodes_objective():
    prompt = build_system_prompt(
        "Reconcile ledgers.", ["Read"], WorkflowSettings(global_system_prompt="Introduce yourself first.")
    )

    assert prompt.startswith("Introduce yourself first.\n\n---\n\nReconcile ledgers.")


def test_build_system_prompt_includes_runtime_context_date():
    prompt = build_system_prompt("anything", ["WebSearch"])

    assert "# Runtime context" in prompt
    assert "Current local date:" in prompt
    assert "Current local datetime:" in prompt

    m = re.search(r"Current local date:\s*(\d{4}-\d{2}-\d{2})", prompt)
    assert m is not None


def test_the_tools_a_node_has_are_named_and_no_others():
    prompt = build_system_prompt("anything", ["Read", "Emit"])

    assert "Read, Emit" in prompt


def test_nothing_is_added_to_a_node_that_asked_for_nothing():
    """No base prompt, so a node with an empty prompt gets context and no persona."""
    prompt = build_system_prompt("", [], WorkflowSettings(global_system_prompt=""))

    assert prompt.startswith("# Runtime context")


def test_default_workflow_settings_do_not_add_a_global_prompt():
    prompt = build_system_prompt("Reconcile ledgers.", ["Read"])

    assert prompt.startswith("Reconcile ledgers.")


def test_no_base_prompt_ships_with_the_package():
    """No shared prompt text ships, and no module exists to assemble one.

    A node's prompt is the whole of its instruction, so a base prompt on disk
    would be instruction every node carried without having asked for it. What
    builds a system prompt is a function beside the code that calls it, in the
    process holding the one node it builds for.
    """
    package = Path(__file__).resolve().parent.parent / "semagentic"

    assert not (package / "default_prompts").exists()
    assert not (package / "prompts.py").exists()
