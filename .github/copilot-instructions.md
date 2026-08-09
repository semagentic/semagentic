# Copilot Instructions for semagentic

Before making any changes, read [docs/semagentic-architecture.md](docs/semagentic-architecture.md) to understand the project structure, design goals, and boundaries.

Work in small, focused steps and prefer the smallest change that fixes the issue or satisfies the request. Keep edits consistent with the existing style, avoid unrelated refactors, and do not change public behavior unless the user asks for it.

When investigating a problem, focus on identifying and fixing the root cause. Avoid short-term patches or hacks that only mask symptoms.

Comments and docstrings describe the code as it is. Do not explain how it used to work, what a change replaced, or why it is different from before — the code is the source of truth for the present, and git history is the record of how it got there. Explaining a constraint the code must satisfy is not history; narrating the edit that satisfied it is.

When modifying code, check nearby tests first and add or update tests when behavior changes. Validate the touched area with the narrowest useful command or test before widening scope.

Honor the repo's line-ending policy at all times when generating or rewriting code. `.gitattributes` sets `* text=auto eol=lf`, so every text file in the working tree is LF, Windows included — the tree is copied into WSL and Linux images, where a CRLF shebang fails with `bad interpreter: /bin/bash^M`. Scripted whole-file rewrites are how this usually breaks: on Windows a text-mode write turns `\n` into `\r\n`. Rewrite files in binary mode, and never leave a file whose endings you changed as a side effect.

Dependency management: treat `[project].dependencies` in `pyproject.toml` as the source of truth for runtime dependencies. If `requirements.txt` is present, keep it in sync with the runtime dependency set.

Never commit or make a GitHub PR without first telling the user about the change and getting their approval. If you are unsure about a change, ask for clarification before proceeding, assume the user wants to own source control themselves. 