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

The first `semagentic serve` downloads the two container images. The user guide has
the exact steps from a new machine for [macOS](docs/user/users.md#macos) and
[Linux](docs/user/users.md#linux), and for [credentials](docs/user/users.md#api-keys).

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

A workflow defines tasks and their connections. It lives in a project folder.
Create a project and serve its editor:

```bash
semagentic init ~/bots/gameday       # or add: --from some-project-file.zip
semagentic serve ~/bots/gameday
```

```
supervisor listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=3e1bc62718c0d746...
  press q to stop, or Ctrl-C
```

In the editor, add a task, give it a prompt and a model, and test it. Press
**Start server** to run the workflow and accept messages on its configured
channel. See [The workflow editor](docs/user/users.md#the-workflow-editor).

Export with `semagentic export ~/bots/gameday --to gameday.zip`. For a light
export, use `semagentic export ~/bots/gameday --to gameday.yaml -l`.

A task on a voice model takes [voice calls](docs/user/users.md#voice-calls) through the editor's **Chat** channel.

A node has its own prompt, its own workspace and its own sandbox. The authored
workflow is the project's `workflow.yaml`:

```json
{
  "edges": [
    {"name": "draft", "from": "researcher", "to": "critic"},
    {"name": "draft", "from": "researcher", "to": "scorer"}
  ]
}
```

An edge's name is the port at both of its ends, so a node's ports are the names
of the edges that reach it — two edges leaving under one name is fan-out, and two
arriving under different names is a join the node waits on. A node takes a turn whenever
its ports hold what it needs, so feedback loops are ordinary. One node is marked
interactive, and that node is the workflow's way in and out: everything from
outside arrives on its `input` port and what it emits on `result` is the answer.
A node is usually an agent; it can also be a python function. Nodes ready for a turn
run at the same time, each in its own sandbox with its own grant. See
[The graph](docs/user/users.md#the-graph).

A task can also start on a schedule, from inside the running server. A task can
publish files for other tasks to use, and the tasks listening to its `publish`
event post in every chat when new files are out. See
[Running on a schedule](docs/user/users.md#running-on-a-schedule) and
[Publishing files](docs/user/users.md#publishing-files).

Models route to a provider by name prefix:

- `claude-*` → Anthropic
- `gemini-*` → Google's Gemini API
- `accounts/…` → Fireworks
- `mistral/…` → Mistral's hosted API
- `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…`, `vllm/…` → OpenAI-compatible API
- `qwen*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*` without the slash, `phi*`, `ollama/…`, or any bare Ollama tag (e.g. `codellama:13b`) → local Ollama at `http://localhost:11434`

The supervisor listens on loopback only; a client on another machine reaches it through an SSH tunnel. Several projects can be served on one machine at once, each with its own proxy, port and keychain store. See [The server](docs/user/users.md#the-server-and-the-address-it-prints).

Each node works in a folder of its own under the project's `.semagentic/`. Task documents live on the host under `docs/<name>/`, and agents retrieve indexed passages through `DocumentSearch`. See [Searching a source folder](docs/user/users.md#searching-a-source-folder). Tools such as `Write`, `Edit`, `Bash`, and registered task code require approval in the default `ask` mode. In `auto`, tool calls run without prompting.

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
