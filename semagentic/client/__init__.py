"""Client package for the thin CLI frontend."""

from .cli import SupervisorClient, main, one_shot, repl

__all__ = ["SupervisorClient", "main", "one_shot", "repl"]