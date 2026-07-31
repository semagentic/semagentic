# Copilot Instructions for semagentic

Before making any changes, read [docs/semagentic-architecture.md](docs/semagentic-architecture.md) to understand the project structure, design goals, and boundaries.

Work in small, focused steps and prefer the smallest change that fixes the issue or satisfies the request. Keep edits consistent with the existing style, avoid unrelated refactors, and do not change public behavior unless the user asks for it.

When investigating a problem, focus on identifying and fixing the root cause. Avoid short-term patches or hacks that only mask symptoms.

When modifying code, check nearby tests first and add or update tests when behavior changes. Validate the touched area with the narrowest useful command or test before widening scope.

Dependency management: treat `[project].dependencies` in `pyproject.toml` as the source of truth for runtime dependencies. If `requirements.txt` is present, keep it in sync with the runtime dependency set.
