# Semagentic

Editor for creating and publishing agentic workflows designed with AI safety and agent security as the first principle. Agents deliver tasks that run in its own container with its own files, tools, and network. Secrets are stored in the OS keychain and only accessible to a tool gateway outside of agent's containers, out of reach of visitors and AI models. The egress proxy limits external hosts a task can reach on the internet.

An agentic workflow is a graph of agentic tasks with its own model, prompt, tools and documents. The agents can be shared with others either directly via web service endpoints or indirectly through messaging channels such as Telegram, Slack or Discord. They can run locally on a personal device or remotely hosted in the cloud.

<p align="center">
  <img src="docs/design/diagrams/03-process-boundaries.svg" alt="Semagentic host processes and containers for the egress proxy, built-in chat server and agent tasks" width="100%"/>
</p>

## Requirements

- **Python 3.10+**
- **`keyring`, plus `keyrings.cryptfile` on Linux.** `pyproject.toml` is the source of truth; `requirements.txt` mirrors it.
- **A Docker-compatible runtime** for agent tasks, the managed egress proxy and the built-in chat server. On Windows, use Docker Engine inside WSL 2 or Docker Desktop with WSL integration.
- **macOS on Apple silicon, Linux, or Windows through WSL2.** Windows needs extra setup; see [Windows](docs/user/users.md#windows).
- **A model to talk to** — an Anthropic, OpenAI, Gemini, Fireworks or Mistral API key, a local [Ollama](https://ollama.com), or an OpenAI-compatible server such as vLLM.

The agent runtime itself imports only the standard library, which is why its container image has no `pip install` step. The dependencies above belong to the processes that stay on your machine.

## Install

With Docker installed and running, and [uv](https://docs.astral.sh/uv/) installed:

```bash
uv tool install --python 3.12 semagentic
```

The first `semagentic serve` downloads two Docker images for
[three container roles](docs/user/users.md#docker-containers). The proxy image
runs one managed egress proxy per project by default. The runtime image runs
each agent task in its own container per conversation. With **Built-in**
hosting, it also runs a separate chat server container shared by all visitors
to the project.

The user guide has installation instructions for [Linux](docs/user/users.md#linux),
[Windows through WSL2](docs/user/users.md#windows), and [macOS](docs/user/users.md#macos).
It also explains how to [set up credentials](docs/user/users.md#api-keys).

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

![Agent tab for the Navigator task showing its model, system prompt, dependencies, MCP tools, and response limits](docs/user/images/mainframe.jpg)

In the editor, you're the **admin** (the **workflow author**). People who
chat with the running workflow are **visitors**.

1. Click **Add task**. The first task is interactive and can reply to visitors.
2. On **Agent**, choose a **Model**. For a hosted model, save its API key under
   **System > Settings > Danger Zone > Manage secrets**. For a local model,
   choose **Local model…** and enter its name and server address.
3. Give the task a **System prompt**, for example *“Help plan a game-day
   get-together. Suggest a simple menu that fits the group size and budget.
   Ask for any missing details.”*
4. Leave **Workflow > Settings > Channel** on **Chat server** with
   [built-in hosting](docs/user/users.md#built-in-hosting).
5. Press **Start server**, then **Open chat** in the sidebar.
6. In the Chat viewer, try *“I’m hosting six people
   with a $50 budget. What should I serve?”* and press **Enter**.

The Chat viewer starts with local access only. Open **System > History**
in the editor to inspect the conversation and the work each task did.

For more on building workflows, using other channels, scheduling tasks,
and importing or exporting projects, see the [user guide](docs/user/users.md).

Follow the [quick start](docs/user/quickstart.md) on macOS with Apple silicon,
Linux or Windows with WSL 2 to build and share Navigator, a voice agent
for driving directions.

## Development from source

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

To test a commit as an installed package, with its own images, build a test
bundle. See the [build guide](docs/build/build.md).

### Running tests

From the repository root, activate the source environment and install the
`test` extra:

```bash
python -m pip install -e '.[test]'
```

If the environment has no `pip`, use `uv pip install -e '.[test]'` instead.

To run the browser and Docker tests too, install Chromium, build the two
development images shown above, and pull the egress probe image:

```bash
python -m playwright install chromium
docker pull python:3.12-slim
```

On Linux (including WSL), use `python -m playwright install --with-deps chromium`
instead to install Chromium's system libraries as well.

Run the Python suite with `python -m pytest`. Use `python -m pytest -rs` to
see why any tests were skipped. Tests skip when their platform or prerequisites
are unavailable. No model API keys are needed; the tests use scripted providers.

The [Trip Planner acceptance check](tests/live_trip_planner.py) runs
separately. It starts real Docker tasks in a temporary project and sends
fictional visitor messages through the workflow. To use a local vLLM server,
run `python tests/live_trip_planner.py --vllm MODEL --port 8000` with the
served model name. To use the playbook’s OpenAI model, run
`python tests/live_trip_planner.py --as-configured`. That option uses your
stored API key and incurs model charges.

## Documentation

Read the [Quick start](https://docs.semagentic.dev/quickstart/),
[User guide](https://docs.semagentic.dev/guide/) and
[Playbooks](https://docs.semagentic.dev/playbooks/) online.
The [site build guide](docs/build/documentation.md) explains how to preview
and publish them from the Markdown below.

| | |
| --- | --- |
| [Quick start](docs/user/quickstart.md) | Install Semagentic on macOS, Linux or Windows with WSL 2, build a voice agent with interactive maps and share it through a temporary Cloudflare link. |
| [User guide](docs/user/users.md) | Install, keychain setup per platform, CLI flags, system and workflow settings, logs, troubleshooting. |
| [Playbooks](playbook/README.md) | Try six workflows with setup instructions and sample chats. The [original Discord Trip Planner](playbook/trip_planner/README.md) is also available in this repository. |
| [Chat server](docs/user/users.md#chat-server) | Open the built-in Chat viewer, share a temporary link or [your own domain](docs/user/users.md#permanent-chat-address), or [host the chat bubble on your website with the standalone ZIP](chat_serv/README.md). |
| [Build guide](docs/build/build.md) | Build a test bundle from a commit and install it on a test machine. |
| [Release guide](docs/build/release.md) | Set up releases, publish a version to PyPI and GHCR, and check the public install. |
| [Design guide](docs/design/designs.md) | The processes and the boundaries between them: how the secret store is chosen, how tools split across the gateway, what the container backend guarantees. |
| [Architecture](docs/design/semagentic-architecture.md) | The design itself — reasoning, boundaries, and what is designed but not yet built. |

## License

Semagentic is under the [MIT License](LICENSE). It includes fonts, icons and an
editor bundle from other projects. [NOTICE.md](NOTICE.md) lists them with their
licenses.
