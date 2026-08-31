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
- **Docker**, or another Docker-compatible CLI, for the agent runtime and managed egress proxy.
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

Build the two images once, for the default backend — the agent runtime, and the
egress proxy that decides what an agent may reach:

```bash
docker build -t semagentic/runtime:dev .
docker build -f Dockerfile.proxy -t semagentic/proxy:dev .
```

API keys are read from the OS keychain — never from config files, `.env` files, or environment variables. To put them there, copy `.secrets.local.example` to `.secrets.local`, fill in the keys you have, and import them:

```bash
python tools/import_secrets_to_os_keychain.py --dry-run   # preview
python tools/import_secrets_to_os_keychain.py             # write
```

Then clear the values out of `.secrets.local`; nothing reads that file again. See [API keys](docs/user/users.md#api-keys) and [Where secrets are stored](docs/user/users.md#where-secrets-are-stored) for the per-platform details, including the passphrase prompt on Linux.

## Usage

Start the supervisor and open the URL it prints:

```bash
python -m semagentic
```

```
supervisor listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=3e1bc62718c0d746...
  press q to stop, or Ctrl-C
```

The page is the client: a workflow editor. Add a task, give it a prompt and a
model, and test it — that chat is a graph of one agent node, run the same way
any other is. See [The workflow editor](docs/user/users.md#the-workflow-editor).

A node has its own prompt, its own workspace and its own sandbox. Nodes are
declared in `~/.semagentic/nodes/<name>.json` and wired together in
`~/.semagentic/graph.json`:

```json
{
  "edges": [
    {"from": "researcher:draft", "to": "critic:draft"},
    {"from": "researcher:draft", "to": "scorer:draft"}
  ]
}
```

A node is usually an agent; it can also be a python function or a single tool
call. Nodes whose dependencies are met run at the same time, each in its own
sandbox with its own grant; two edges out of one port is fan-out, giving both
consumers the same thing to work on. What no edge carries away is the run's
result. See [The graph](docs/user/users.md#the-graph).

Models route to a provider by name prefix:

- `claude-*` → Anthropic
- `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…`, `vllm/…`, `sglang/…` → OpenAI-compatible API
- `qwen*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*`, `ollama/…`, or any bare Ollama tag (e.g. `codellama:13b`) → local Ollama at `http://localhost:11434`

The supervisor listens on loopback only; a client on another machine reaches it through an SSH tunnel. See [The server](docs/user/users.md#the-server-and-the-address-it-prints).

Each node works in a folder of its own, `~/.semagentic/workspace/<name>`, and file tools are confined to it. Mutating tools — `Write`, `Edit`, `Bash` — require approval under the default `ask` permission mode; `auto` approves automatically, and `plan` refuses mutations entirely.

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
