# Semagentic

An agentic workflow harness where every agent runs inside a secure sandbox with its own workspace, access, and granted capabilities — deployable locally or on a host you control.

Each user runs many agents (a researcher, a code reviewer, a bookkeeper…), each scoped to a declared set of folders, tools, and credentials. The sandbox keeps an agent inside its workspace; a tool gateway controls which capabilities it can invoke; an egress proxy controls what can leave. No agent can reach another agent's files, secrets, or session. Credentials live outside every agent process and are never visible to model-authored code.

The adversary is not another customer — it is the agent itself, behaving badly on its owner's machine with its owner's credentials, through prompt injection in a page it fetched or a repo it cloned. The design bounds that damage, makes every write reviewable and revertible, and stops data leaving the workspace without approval.

<p align="center">
  <img src="docs/design/diagrams/03-process-boundaries.svg" alt="Semagentic architecture" width="80%"/>
</p>

## Requirements

- **Python 3.10+**
- **`keyring`, plus `keyrings.cryptfile` on Linux.** `pyproject.toml` is the source of truth; `requirements.txt` mirrors it.
- **Docker**, or another Docker-compatible CLI, for the agent runtime and managed egress proxy: Docker Desktop on macOS and Windows, Docker Engine on Linux.
- **macOS on Apple silicon, Linux, or Windows through WSL2.** Windows needs extra setup; see [Windows](docs/user/users.md#windows).
- **A model to talk to** — an Anthropic, OpenAI, Gemini, Fireworks or Mistral API key, a local [Ollama](https://ollama.com), or an OpenAI-compatible server such as vLLM.

The agent runtime itself imports only the standard library, which is why its container image has no `pip install` step. The dependencies above belong to the processes that stay on your machine.

## Install

With Docker installed and running, and [uv](https://docs.astral.sh/uv/) installed:

```bash
uv tool install --python 3.12 semagentic
```

The first `semagentic serve` downloads the two container images. The user
guide has installation instructions for [macOS](docs/user/users.md#macos),
[Linux](docs/user/users.md#linux), and [Windows through WSL2](docs/user/users.md#windows).
It also explains how to [set up credentials](docs/user/users.md#api-keys).

### Development from source

Until a release is published, or when contributing, clone the repository and
install it in editable mode:

```bash
git clone <repository URL>
cd semagentic
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

A source checkout never downloads images, so build the development images
yourself:

```bash
docker build -t semagentic/runtime:dev .
docker build -f Dockerfile.proxy -t semagentic/proxy:dev .
```

`requirements.txt` mirrors the runtime dependencies in `pyproject.toml`. Use
`python -m pip install -r requirements.txt` only when running directly from a
source checkout without installing the package. See the [user guide](docs/user/users.md)
for source keychain setup and platform details.

## Usage

Choose a new folder for your first project. Running `init` on an existing
Semagentic project clears its contents.

```bash
semagentic init ~/bots/gameday
semagentic serve ~/bots/gameday
```

`semagentic serve` prints the browser editor's URL in the terminal.

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

Leave the command running and open the full URL from your terminal,
including the token.

1. Click **Add task**. The first task is interactive and can respond to user
   messages.
2. On **Agent**, choose a **Model**. For a hosted model, save its API key under
   **System > Settings > Danger Zone > Manage secrets**. For a local model,
   choose **Local model…** and enter its name and server address.
3. Give the task a **System prompt**, for example *“Help plan a game-day
   get-together. Suggest a simple menu that fits the group size and budget.
   Ask for any missing details.”*
4. Under **Workflow > Settings > Channel**, select **Chat**.
5. Press **Start server** to start the chat server that runs the workflow.
6. In **Conversations**, click **Begin chat**. Try *“I’m hosting six people
   with a $50 budget. What should I serve?”* and press **Enter**.

For more on building workflows, using other channels, scheduling tasks,
and importing or exporting projects, see the [user guide](docs/user/users.md).

## Documentation

| | |
| --- | --- |
| [User guide](docs/user/users.md) | Install, keychain setup per platform, CLI flags, system and workflow settings, logs, troubleshooting. |
| [Design guide](docs/design/designs.md) | The processes and the boundaries between them: how the secret store is chosen, how tools split across the gateway, what the container backend guarantees. |
| [Architecture](docs/design/semagentic-architecture.md) | The design itself — reasoning, boundaries, and what is designed but not yet built. |

## Tests

```bash
python -m pytest tests
```

The suite runs offline. It drives the full agent loop with a scripted provider — a Write→Read→answer tool cycle end to end, denied mutations reported back to the model, path escapes blocked by the sandbox — and holds down the process boundaries: that only the gateway process can reach the keychain, that the runtime package imports nothing from outside itself, and that no session token or passphrase reaches the log. Tests needing Docker skip when the runtime image is not built.
