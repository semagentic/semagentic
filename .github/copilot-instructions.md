# Copilot Instructions for semagentic

Before making any changes, read [docs/design/semagentic-architecture.md](docs/design/semagentic-architecture.md) to understand the project structure, design goals, and boundaries.

Before changing the UI, read and follow the [UI style guide](../docs/ui/style-guide.md). Use the existing components for the screen you are editing and update the guide when a shared pattern changes.

Work in small, focused steps and prefer the smallest change that fixes the issue or satisfies the request. Keep edits consistent with the existing style, avoid unrelated refactors, and do not change public behavior unless the user asks for it.

When investigating a problem, focus on identifying and fixing the root cause. Avoid short-term patches or hacks that only mask symptoms.

Comments and docstrings describe the code as it is. Do not explain how it used to work, what a change replaced, or why it is different from before — the code is the source of truth for the present, and git history is the record of how it got there. Explaining a constraint the code must satisfy is not history; narrating the edit that satisfied it is.

Every error names where it was raised. Raise an `EigenError` subclass with `code="<area>.<name>"`, or with the code of the error or reply it comes from (`error_code`, `reply_code`); only `ToolError` and `SandboxError`, which go to the model, carry none. Every error reply includes `code` beside `error`, and `send_error` requires it. In the browser, show an error through `errorText`, and turn a server reply into one only with `ProtocolError.fromReply`. `tests/test_error_codes.py` and `tests/test_messages_ui.js` check this. The design guide's "Every error names where it was raised" explains why.

Before changing code or working on tests, read and follow the [test development guide](../docs/design/test-development.md). Check nearby tests first. Add coverage for new behavior. Keep tests of unchanged contracts and design invariants stable across feature work. Explain any changed or removed expectations. Run the narrowest relevant tests before widening scope.

Documentation is split by audience, and a change that outdates one of these updates it in the same step. Which one is decided by who reads it, not by which file you edited:

- [docs/dev/api.md](../docs/dev/api.md) — always keep the production API contract up to date in the same change as the code. Check file formats, commands, settings, task interfaces, admin calls, web endpoints and retained state. Make changes to defaults, permissions, errors and behavior visible in the diff. Flag breaking changes even during 0.x development, when they are allowed. Starting with v1.0.0, upgrades within a major version must preserve existing deployments without requiring admins to retest everything. Exclude development, test and editor-only details that have no effect on deployment.
- [docs/user/users.md](docs/user/users.md) — the user guide. Anything a user runs, sets, or reads: CLI flags, REPL commands, settings keys, environment variables, install and keychain setup, the error messages they will hit. Its environment-variable and settings tables claim to be complete, so a new variable or setting key that does not appear there makes the document wrong rather than merely thin.
- [docs/design/designs.md](docs/design/designs.md) — the design guide, describing the mechanisms as built. Update it when you change one: a process boundary, how the secret store is chosen or unlocked, the split of tools across the gateway, the container launcher's invariants, what the logger redacts. It is for someone about to change this code, so record the constraint a mechanism satisfies, not the history of how it got there.
- [README.md](README.md) — the front page, and deliberately shallow: pitch, requirements, install, usage, REPL commands, links out. Detail added here belongs in one of the guides with a link from here instead.
- [docs/design/semagentic-architecture.md](docs/design/semagentic-architecture.md) — the design itself, including what is designed but not yet built. Treat it as the user's document and change it only when asked. Its section numbers are cited from code comments and from the design guide, so renumbering breaks references far from the edit.

A change can outdate more than one. Moving a setting from an environment variable into code, for instance, is a user-guide edit and a design-guide edit, and touches the README only if the README mentioned it.

Honor the repo's line-ending policy at all times when generating or rewriting code. `.gitattributes` sets `* text=auto eol=lf`, so every text file in the working tree is LF, Windows included — the tree is copied into WSL and Linux images, where a CRLF shebang fails with `bad interpreter: /bin/bash^M`. Scripted whole-file rewrites are how this usually breaks: on Windows a text-mode write turns `\n` into `\r\n`. Rewrite files in binary mode, and never leave a file whose endings you changed as a side effect.

Dependency management: treat `[project].dependencies` in `pyproject.toml` as the source of truth for runtime dependencies. If `requirements.txt` is present, keep it in sync with the runtime dependency set.

Source control is owned by the user. Unless asked, do not stage files, make commits or PRs, and definitely do not push changes to remote branches. If you are unsure about a change, ask for clarification before proceeding.
