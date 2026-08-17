# Semagentic

A multi-agent harness where every agent runs inside a secure sandbox with its own workspace, access, and granted capabilities — deployable locally or on a host you control.

Each user runs many agents (a researcher, a code reviewer, a bookkeeper…), each scoped to a declared set of folders, tools, and credentials. The sandbox keeps an agent inside its workspace; a tool gateway controls which capabilities it can invoke; an egress proxy controls what can leave. No agent can reach another agent's files, secrets, or session. Credentials live outside every agent process and are never visible to model-authored code.

The adversary is not another customer — it is the agent itself, behaving badly on its owner's machine with its owner's credentials, through prompt injection in a page it fetched or a repo it cloned. The design bounds that damage, makes every write reviewable and revertible, and stops data leaving the workspace without approval.

<p align="center">
  <img src="images/arch_drawing_exc.jpg" alt="Semagentic architecture" width="80%" />
</p>

## Requirements

- **Python 3.9+**
- **`keyring`, plus `keyrings.cryptfile` on Linux.** `pyproject.toml` is the source of truth; `requirements.txt` mirrors it.
- **Docker**, or another Docker-compatible CLI, for the default `container` runtime backend. `--runtime-backend subprocess` needs none.
- **Linux or macOS.** On Windows, install inside a WSL2 distribution — see [Windows](docs/user/users.md#windows).
- **A model to talk to** — an Anthropic or OpenAI API key, a local [Ollama](https://ollama.com), or an OpenAI-compatible server such as vLLM.

The agent runtime itself imports only the standard library, which is why its container image has no `pip install` step. The dependencies above belong to the processes that stay on your machine.

## Install

```bash
pip install -e .        # provides a `semagentic` command
```

Or install just the dependencies and run from the source tree:

```bash
pip install -r requirements.txt
python -m semagentic
```

Build the agent runtime image once, for the default backend:

```bash
docker build -t semagentic/runtime:dev .
```

API keys are read from the OS keychain — never from config files, `.env` files, or environment variables. To put them there, copy `.secrets.local.example` to `.secrets.local`, fill in the keys you have, and import them:

```bash
python tools/import_secrets_to_os_keychain.py --dry-run   # preview
python tools/import_secrets_to_os_keychain.py             # write
```

Then clear the values out of `.secrets.local`; nothing reads that file again. See [API keys](docs/user/users.md#api-keys) and [Where secrets are stored](docs/user/users.md#where-secrets-are-stored) for the per-platform details, including the passphrase prompt on Linux.

## Usage

Interactive REPL:

```bash
python -m semagentic --model vllm/nvidia/Qwen3.6-35B-A3B-NVFP4
```

One-shot — run a single turn and exit:

```bash
python -m semagentic -m vllm/nvidia/Qwen3.6-35B-A3B-NVFP4 -p "list the python files here and summarize agent.py"
```

Models route to a provider by name prefix:

- `claude-*` → Anthropic
- `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…`, `vllm/…` → OpenAI-compatible API
- `qwen*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*`, `ollama/…`, or any bare Ollama tag (e.g. `codellama:13b`) → local Ollama at `http://localhost:11434`

Both commands start a supervisor of their own. It also runs as a server on a loopback socket — `python -m semagentic.supervisor` — for a client on another machine to reach through an SSH tunnel; see [Running the supervisor as a server](docs/user/users.md#running-the-supervisor-as-a-server).

That server serves a browser dashboard on the same port: open the tokenized URL it prints, pick a hosted or local model, and chat to the agent with the same slash commands as the REPL. See [The dashboard](docs/user/users.md#the-dashboard).

Each agent works in a folder of its own, `~/.semagentic/workspace/<agent_id>`, and file tools are confined to it — not the directory you ran the command in. Mutating tools — `Write`, `Edit`, `Bash` — require approval under the default `ask` permission mode; `--permissions auto` approves automatically, and `plan` refuses mutations entirely.

### REPL commands

```
/help                 show help
/model [id]           show or switch model (re-routes the provider)
/provider             show the active provider and model
/models               list models the active provider offers
/tools                list registered tools
/permissions [mode]   ask (approve mutations) / auto / plan (read-only)
/history  /clear      inspect or reset conversation
/quit, /exit          leave the REPL
! <command>           run a shell command directly (no model round-trip)
```

## Documentation

| | |
| --- | --- |
| [User guide](docs/user/users.md) | Install, keychain setup per platform, CLI flags, settings, environment variables, logs, troubleshooting. |
| [Design guide](docs/design/designs.md) | The processes and the boundaries between them: how the secret store is chosen, how tools split across the gateway, what the container backend guarantees. |
| [Architecture](docs/design/semagentic-architecture.md) | The design itself — reasoning, target topology, and the staged plan. |

## Tests

```bash
python -m pytest tests
```

The suite runs offline. It drives the full agent loop with a scripted provider — a Write→Read→answer tool cycle end to end, denied mutations reported back to the model, path escapes blocked by the sandbox — and holds down the process boundaries: that only the gateway process can reach the keychain, that the runtime package imports nothing from outside itself, and that no session token or passphrase reaches the log. Tests needing Docker skip when the runtime image is not built.
