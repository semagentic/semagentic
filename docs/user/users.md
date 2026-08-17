# Semagentic user guide

Everything needed to install Semagentic, give it credentials, and run it. For how
the pieces work internally, see [designs.md](../design/designs.md); for the design
itself, [semagentic-architecture.md](../design/semagentic-architecture.md).

- [Requirements](#requirements)
- [Install](#install)
- [API keys](#api-keys)
- [Where secrets are stored](#where-secrets-are-stored)
- [Running](#running)
- [Models and providers](#models-and-providers)
- [Permissions and the workspace](#permissions-and-the-workspace)
- [Settings](#settings)
- [Environment variables](#environment-variables)
- [Logs](#logs)
- [Troubleshooting](#troubleshooting)

## Requirements

| | |
| --- | --- |
| Python | 3.9 or newer |
| Packages | `keyring`, plus `keyrings.cryptfile` on Linux. `pip install -e .` or `pip install -r requirements.txt` installs the right set for the platform. |
| Container runtime | Docker, or another Docker-compatible CLI named by `CONTAINER_CLI`. Needed only for the default `container` runtime backend; `--runtime-backend subprocess` needs none. |
| Operating system | Linux or macOS. On Windows, install inside a WSL2 distribution — see [Windows](#windows). |
| A model to talk to | An Anthropic or OpenAI API key, an [Ollama](https://ollama.com) install, or an OpenAI-compatible server such as vLLM. |

The agent runtime itself imports nothing outside the standard library, which is
why its container image has no `pip install` step. The dependencies above are for
the processes that stay on your machine.

## Install

```bash
git clone <this repo>
cd semagentic
python -m venv .venv && source .venv/bin/activate
pip install -e .        # provides a `semagentic` command
```

`pip install -r requirements.txt` installs the same runtime dependencies without
installing the package itself; `python -m semagentic` then runs it from the source
tree.

The default runtime backend needs the agent runtime image built once:

```bash
docker build -t semagentic/runtime:dev .
```

The image is not pulled from a registry. If it is missing, the session fails at
startup with the `docker build` command to run — the supervisor checks for the
image before starting the container, so a missing image is a plain error message
rather than pull progress written into the runtime's protocol stream.

### Windows

Everything above runs inside a WSL2 distribution rather than on Windows itself.
The supervisor, the gateway and the agent containers are the server side of this
install, and that side needs a Linux container runtime — so open your
distribution, clone there, and follow the steps above unchanged. Docker inside
the distribution is the container runtime, and the keychain is the Linux one
below, not Credential Manager.

Keep the clone on the distribution's own filesystem (`~/…`, not `/mnt/c/…`).
A workspace on the Windows drive goes through a translation layer that makes
every file operation slower and the ownership of a bind mount harder to reason
about.

## API keys

Semagentic reads API keys from the OS keychain only. No component reads them from
a config file, a `.env` file, or the environment, so the keychain is the only
place a key can come from.

Keys are put there once, with the import script. Copy `.secrets.local.example` to
`.secrets.local`, fill in the keys you have, then:

```bash
python tools/import_secrets_to_os_keychain.py --dry-run   # preview
python tools/import_secrets_to_os_keychain.py             # write
```

Delete the values from `.secrets.local` afterwards; nothing reads that file again.
It is in `.gitignore`, but the keychain is the store, not the file.

The recognized names, and the keychain entry each becomes under the `semagentic`
service:

| In `.secrets.local` | Keychain entry | Used for |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | `anthropic_api_key` | `claude-*` models |
| `OPENAI_API_KEY` | `openai_api_key` | `gpt-*`, `o1-*`, `o3-*`, `o4-*`, `oai/…`, `vllm/…` models |
| `TAVILY_API_KEY` | `tavily_api_key` | WebSearch via Tavily |
| `BRAVE_SEARCH_API_KEY` | `brave_search_api_key` | WebSearch via Brave |
| `SERPAPI_API_KEY` | `serpapi_api_key` | WebSearch via SerpAPI |

The search keys are optional. WebSearch falls back to keyless DuckDuckGo HTML
when none is present.

## Where secrets are stored

The store is chosen by platform, in code. There is nothing to configure.

| Platform | Store | Notes |
| --- | --- | --- |
| Linux, and Windows under WSL2 | encrypted keyring file | `keyrings.cryptfile`, a file encrypted with a passphrase you choose. Works over SSH and on a headless server. |
| macOS | login Keychain | Whichever backend `keyring` selects, which on macOS is the Keychain. |

Linux uses the encrypted file everywhere, desktop included, because Secret Service
needs a D-Bus session and a running keyring daemon that an SSH login or a
scheduled job does not have. Pinning one store also means a session cannot write a
key into one store and read from another.

A WSL2 distribution is Linux, so it is that row: the keys live in a keyring file
inside the distribution, and Windows Credential Manager holds nothing.

To use a store not listed here, set `PYTHON_KEYRING_BACKEND` to a `keyring`
backend's dotted class path before the process starts, and `keyring`'s own
selection is used instead.

### The keychain passphrase (Linux)

The encrypted keyring file is locked with the passphrase you set during the first
import. Something has to supply it, so the CLI asks once at startup, before the
first session:

```
Keychain passphrase:
```

You get three attempts. The CLI does the asking because it is the only process
here with a terminal — the gateway, which is the process that actually reads the
keychain, runs on a pipe. The CLI forwards the answer and keeps no copy.

With no terminal attached — a piped one-shot, or a run under a service manager —
the prompt is skipped rather than failing the run, because a session may never
reach a secret at all. A session that does then reach a locked store is on its
own: `keyrings.cryptfile` asks for the passphrase itself, and in a process with
no terminal that question has nowhere to go — expect a failed read or a stalled
one, not a clean error. Unlock from a terminal, or use a model that needs no key
(a local Ollama one) in runs that cannot be answered.

## Running

Interactive REPL:

```bash
python -m semagentic --model vllm/nvidia/Qwen3.6-35B-A3B-NVFP4
```

One-shot — run a single turn and exit:

```bash
python -m semagentic -m vllm/nvidia/Qwen3.6-35B-A3B-NVFP4 -p "list the python files here and summarize agent.py"
```

Installed as a package, `semagentic` is the same entry point as `python -m semagentic`.

### Command-line flags

| Flag | Meaning |
| --- | --- |
| `-p`, `--prompt TEXT` | Run one turn non-interactively and exit. |
| `-m`, `--model ID` | Model id; the provider is routed from its prefix. |
| `--cli` | Force the interactive REPL. It is the default. |
| `--permissions {ask,auto,plan}` | Permission mode for this run. |
| `--max-tokens N` | Max output tokens per turn. |
| `--thinking-budget N` | Enable extended thinking with this token budget. |
| `--runtime-backend {container,subprocess,local}` | Where the agent runtime runs, for that run. `container` is the default and the isolation the design targets; the others are for a machine with no container runtime, and for working on the code. |
| `--version` | Print the version and exit. |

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

### Tools the model can call

Workspace tools run inside the agent runtime and are confined to the agent's
workspace: `Ls`, `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `TodoWrite`.

Credentialed tools run in the gateway process, which is the only process holding
your keys: `WebSearch` and `WebFetch`. The runtime can ask for them but never
executes them.

`WebSearch` takes `engine=auto` by default and falls back across Tavily, Brave,
SerpAPI, and keyless DuckDuckGo HTML, using whichever keys are in the keychain.
Its result names the engine that answered:

```text
Source: DuckDuckGo (web search)

1. Title (https://example.com)
  Snippet text...

2. Another Title (https://example.org)
  Snippet text...
```

### Running the supervisor as a server

`python -m semagentic` starts a supervisor of its own and speaks to it over that
child's pipes: one command, and everything on one machine.

The supervisor also runs as a server, with a socket in front of it instead of a
pipe. Same process, same session protocol — the client is simply somewhere else:

```bash
python -m semagentic.supervisor                          # 127.0.0.1:8080
python -m semagentic.supervisor --listen 127.0.0.1:9000
python -m semagentic.supervisor --backend subprocess
```

Serving is all this process does, so listening is what it does when asked for
nothing else. `--stdio` is the other way to serve — one client, over this
process's own stdin and stdout — and it is what `python -m semagentic` passes
when it starts a supervisor of its own. The two are mutually exclusive.

It prints an address with a token in it:

```
supervisor listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=3e1bc62718c0d746...
  press q to stop, or Ctrl-C
```

That URL is what a client connects with. The token is minted per run and is not
optional: the supervisor serves browsers over a WebSocket, and any page you have
open can try to connect to a loopback port, so a connection that cannot produce
the token — or that comes from a site other than this address — is refused. The
loopback bind and the tunnel below still do their own job, which is keeping
other *machines* out; the token decides which program on your own machine may
drive your agents.

It serves one client at a time, and the next waits until the current session
ends — the dashboard says so while it waits rather than sitting silently on
"connecting". Reloading a page, or opening it in another tab, is answered
straight away whether or not a session is running. A client that crashes ends its own session and nothing else — the server
goes back to waiting. `--backend` is the same choice as the CLI's
`--runtime-backend`, made once for every client it serves.

**q** stops it, as does Ctrl-C and the SIGTERM a service manager sends. The key
is offered only when the supervisor was started in a terminal — with its input
piped or under a service manager the line says `press Ctrl-C to stop`, and the
signals are the way. All three ask for the same thing, so the shutdown below is
the same shutdown whichever you use. A turn already
running is allowed to finish first — the client sees the rest of it, and is then
told the server is shutting down. After that the supervisor stops what it
started, in order: the agent, then its access to your keys, then the gateway.
Interrupt a second time and the next one ends the process outright, without any
of that.

The address has to be loopback, and the command refuses anything else: the
protocol carries no authentication of its own, so a routable address would offer
a session with your agents and your credentials to whoever can reach the host.
Reaching it from another machine is an SSH tunnel, which is what authenticates
you and encrypts the traffic:

```bash
ssh -N -L 8080:127.0.0.1:8080 you@server
```

The supervisor then answers at `tcp://127.0.0.1:8080` on your own machine. A
client on the same Windows box as a WSL2 server needs no tunnel: a socket
listening on loopback inside the distribution is reachable at `localhost` from
Windows.

The CLI in this tree always starts a supervisor of its own, so the client that
connects to a server is the browser dashboard below.

### The dashboard

Open the URL the supervisor printed. That is the whole of the setup — the page
is served by the supervisor itself, on the same port that carries the session,
and the token on the end of the URL is what admits it. Opening `127.0.0.1:8080`
without the token loads the page and then says what is missing, because a
connection without it is refused.

The front page starts a session:

| | |
| --- | --- |
| **OpenAI** | A hosted model, through the API key in your keychain. Defaults to `gpt-5.6-luna`. |
| **Local** | A model on this machine. Defaults to `vllm/nvidia/Qwen3.6-35B-A3B-NVFP4` — a `vllm/…` id reaches an OpenAI-compatible server on `http://localhost:8000/v1`, so the header then reads `provider openai` for a model that never leaves the host. A bare tag such as `qwen3.5` goes to Ollama instead. |
| **Model id** | Free text, and it is the id that decides the provider — the two choices above only fill in a default. Any id from the routing table below works, `claude-*` included. |
| **Permissions** | `ask`, `auto` or `plan`, the same three modes as `--permissions`. |

If this host's keychain is locked, the page asks for the passphrase before it
starts the session, for the same reason the CLI does: the gateway is the process
that opens the store and has no terminal to ask on. It is forwarded and kept
nowhere, and a mistyped one is asked again — three tries, on the connection
already open, so a locked keychain never costs you the session.

**Once per server, not once per session.** The gateway holds the unlocked store
and is started with the server rather than with each client, so a second session
against a running supervisor is not asked again. Restarting the supervisor locks
it again, because that is a new gateway with a store it has not opened.

The log follows the same lifetime: `logs/log.jsonl` is emptied when the server
starts and then holds every session it serves, rather than being emptied by each
client in turn. It has no rotation, so a server left running for a long time
keeps growing — `LOG_OUTPUT_TYPE=none` turns the writing off. A CLI run, which
is one session in one process, still starts a fresh log each time.

The session pane stays on screen while a session runs, and the model and
permissions in it stay live: changing either applies to the running session, the
same as `/model` and `/provider`. **Hide chat** in the header collapses the
transcript without ending anything.

If the page cannot connect at all, the usual cause is that the supervisor is no
longer running: it stops on Ctrl-C or when its terminal closes, and the next one
mints a **new token**, which makes the URL in an open tab stale. Restart it and
open the URL it prints.

The agent's answers are rendered as Markdown — headings, lists, tables, links,
and fenced code in a block you can scroll — because that is what models tend to
write in. Thinking output stays plain text. Nothing in an answer becomes markup
beyond that: the renderer builds elements rather than HTML, so a page the agent
read cannot put anything of its own into this one, and a link that is not
`http`, `https` or `mailto` is shown as text rather than made clickable.

What follows is a chat, and it takes the REPL's commands:

```
/help                 show this help
/model [id]           show or switch the active model
/provider             show the active provider and model
/models               list models available from the active provider
/tools                list registered tools
/permissions [mode]   show or set permission mode (ask/auto/plan)
/history              show conversation length
/clear                clear conversation history
/quit, /exit          end the session
```

Enter sends and Shift+Enter starts a newline. Under `ask` permissions, a tool
call that mutates something stops the turn and asks in place, with Approve and
Deny — the same decision the REPL prompts for.

There is no `!` shell escape. In the REPL that runs a command on the machine you
are typing on; the equivalent here would run it on the supervisor's host outside
the sandbox, which is the thing the sandbox exists to prevent.

**Stop session** ends the session and disconnects, as does `/exit`. The
supervisor goes back to waiting, and starting another session reconnects — so
one browser tab can run one session after another against a server that keeps
running. Closing the tab is the same as any client leaving: that session ends
and the server accepts the next client.

## Models and providers

A model id routes to a provider by prefix:

| Prefix | Provider | Credential |
| --- | --- | --- |
| `claude-*` | Anthropic | `anthropic_api_key` |
| `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…`, `vllm/…` | OpenAI-compatible API | `openai_api_key` |
| `ollama/…`, `qwen*`, `qwq-*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*` | local Ollama | none |
| anything else | local Ollama | none |

Anything unrecognized is treated as a local Ollama tag, which is what makes
`codellama:13b` work without a prefix. Ollama's address comes from
`OLLAMA_BASE_URL`, defaulting to `http://localhost:11434` — where a model is
served is a property of the machine rather than of a session, so it sits with
the other provider addresses.

### Local models on vLLM

Use a `vllm/` prefix and point the OpenAI-compatible provider at your server:

```bash
export OPENAI_BASE_URL=http://localhost:8000/v1
python -m semagentic -m vllm/Qwen2.5-Coder-32B-Instruct --runtime-backend subprocess
```

If `OPENAI_BASE_URL` is unset, `vllm/` models default to `http://localhost:8000/v1`,
so a server on that port needs no export at all.

`OPENAI_BASE_URL` is read in the agent runtime process, and the container backend
starts that process with a scrubbed environment, so an exported value reaches it
only under `--runtime-backend subprocess` or `local`. A vLLM server on the default
port works under every backend, because the URL then comes from the built-in
default. Either way the request is made by the gateway on this machine, so
`localhost` means this machine and not the container.

`sh/serve_qwen3_6_35b.sh` is a worked example of the vLLM side: a `docker run` of
`vllm/vllm-openai` serving an NVFP4 Qwen on port 8000, with the tool-call and
reasoning parsers set.

## Permissions and the workspace

Each agent works in a folder of its own, `~/.semagentic/workspace/<agent_id>`,
created the first time that agent runs. File tools are confined to it, and paths
that resolve outside it are rejected. Under the `container` backend it is the one
host folder mounted into the sandbox, at `/workspace`; the agent is told nothing
about where it sits on your disk.

The directory you run `semagentic` from is not the agent's workspace, and there is
no flag to make it one — nor does it configure anything. Give an agent a file by
putting it in that agent's folder; the REPL banner prints the path at startup.

Agent ids are minted, and no id is special. Which agent a session runs is
remembered by the supervisor between runs, so you come back to the same folder
every time; the REPL banner prints the id and the path at startup. Nothing is
deleted when a session ends — an agent's work is still there the next time it
runs, and clearing it out is yours to do.

| Mode | Behavior |
| --- | --- |
| `ask` (default) | Mutating tools — `Write`, `Edit`, `Bash` — pause for approval. Shell commands that look destructive are flagged in the prompt. |
| `auto` | Approve everything. |
| `plan` | Read-only; mutations are refused. |

## Settings

These are one agent's settings — the model, its limits, the tools it may use.
They are read from JSON files, resolved in this order, highest first:

1. Command-line flags, for that run
2. `~/.semagentic/agents/<agent_id>.json` — that agent's own settings
3. `~/.semagentic/agents/defaults.json` — what every agent starts from
4. Compiled-in defaults

The directory you run the command in decides none of it. An agent works in a
folder of its own and cannot see where you launched from, so a settings file
sitting there would configure an agent with no access to it.

The REPL banner prints the agent id at startup, which is the file to create:
`~/.semagentic/agents/3f9a1c4e08b7452d9c6f10a2e7b34d85.json`. With one agent it
is a matter of taste whether a setting goes there or in `defaults.json`; with
several, that is how they differ from each other.

API keys are never read from these files.

| Key | Default | Meaning |
| --- | --- | --- |
| `model` | `claude-sonnet-5` | Model id; routes the provider by prefix. |
| `max_tokens` | `8192` | Max output tokens per turn. |
| `permissions` | `ask` | `ask`, `auto`, or `plan`. |
| `system_prompt` | `""` | Extra text appended to the base system prompt. |
| `thinking_budget` | unset | Extended thinking budget, in tokens. |
| `temperature` | unset | Sampling temperature; unset leaves it to the provider. |
| `max_iterations` | `200` | Tool-call rounds in a single turn before the loop stops. |
| `context_management` | `auto` | `auto` compacts old history when it grows too large; `off` disables it. |
| `max_history_messages` | `80` | Messages kept before compaction. |
| `max_history_chars` | `120000` | Characters kept before compaction. |
| `context_overflow_retries` | `2` | Retries after a provider reports context overflow. |
| `allowed_tools` | unset | If set, only these tool names are offered to the model. |
| `disallowed_tools` | unset | Tool names withheld from the model. |
| `stream_chunk_timeout_secs` | `120` | Seconds to wait for the next chunk of a stream before giving up. |

Example agent file:

```json
{
  "context_management": "auto",
  "max_history_messages": 80,
  "max_history_chars": 120000,
  "context_overflow_retries": 2
}
```

## Environment variables

These are the install's settings. Each one is read from an environment variable,
but **you do not set them in your shell** — a value there is ignored. They are
declared in one of two files, highest first:

1. `~/.semagentic/memory/supervisor.json`, under the key that names each one —
   the table is in [designs.md](../design/designs.md)
2. `.env.local` in the directory you run from, as `NAME=value`, which fills in
   what the file above leaves unset
3. Otherwise the built-in default below

A variable neither file declares is *removed* from the environment at startup, so
the built-in default applies. That is the point: a value inherited from whatever
shell happened to launch the command is an input nobody declared, and one of
these decides whether the agent runs in a container at all.

The code reads three more, all prefixed `DEBUG_`. They take the system off its
normal path while it is being worked on rather than configuring it, they follow
the same rule — `.env.local` or nothing — and they are documented for people
changing the code in [designs.md](../design/designs.md).

`SEMAGENTIC_HOME` is the exception, and has to be: it says where the files are,
so it is read before them and only from the environment.

Each variable below names the process that reads it: the client CLI starts the
supervisor, which starts the gateway and the agent runtime, and all three inherit
what the entry point composed. The exception is the container backend, which
passes none of it on (see the notes).

### The container and the workspaces

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `AGENT_RUNTIME_IMAGE` | a container image reference | `semagentic/runtime:dev` | The image the `container` backend runs. It must already exist locally: the supervisor inspects it first and reports the `build` command to run, rather than letting `docker` write pull progress into the stream the runtime protocol uses. |
| `CONTAINER_CLI` | executable name or path of a Docker-compatible CLI | `docker` | The command used for `run`, `stop`, `image inspect` and `network inspect`, e.g. `podman`. |
| `AGENT_WORKSPACE_ROOT` | a directory path | `<SEMAGENTIC_HOME>/workspace` | The folder the per-agent workspaces are created under. Each agent gets `<root>/<agent_id>`, and the `container` backend mounts that at `/workspace`. Read in the supervisor process, which is what makes it a per-install setting rather than something a session can move. |
| `SEMAGENTIC_HOME` | a directory path | `~/.semagentic` | Where this install keeps everything: the agents' workspaces in `workspace/`, and what the supervisor remembers between runs in `memory/`. Moving it moves both. |

### Gateway

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `GATEWAY_EGRESS_ALLOWLIST` | comma-separated host patterns; `*` and `?` glob, matching is case-insensitive | empty, which allows every host | The hosts the gateway will make outbound requests to. Every HTTP request the runtime makes goes through the gateway, provider API calls included, so a non-empty list must also name the provider hosts (`api.anthropic.com`, `api.openai.com`, a vLLM host) or the model becomes unreachable. Blank entries are ignored. |

### Providers

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `OPENAI_BASE_URL` | base URL of an OpenAI-compatible API, including any `/v1` suffix | `https://api.openai.com/v1`, or `http://localhost:8000/v1` for `vllm/…` models | Where `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…` and `vllm/…` requests are sent. A trailing slash is stripped. Read in the agent runtime process. |
| `ANTHROPIC_BASE_URL` | base URL of an Anthropic-compatible API | `https://api.anthropic.com` | Where `claude-*` requests are sent. A trailing slash is stripped. Read in the agent runtime process. |
| `OLLAMA_BASE_URL` | base URL of an Ollama server | `http://localhost:11434` | Where Ollama models are reached. `localhost` is resolved by the gateway, which is the process that makes the request, so it means this machine and not the container. A trailing slash is stripped. Read in the agent runtime process. |

### Secrets, logging and settings

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `PYTHON_KEYRING_BACKEND` | dotted class path of a `keyring` backend | unset | `keyring`'s own variable, read by that library rather than by this code, which is why it must be set before the process starts. Setting it hands the store choice back to `keyring` instead of the platform default pinned here. |
| `LOG_OUTPUT_TYPE` | `file`, `none` | `file` | Whether the supervisor writes the log file. `none` does not stop entries being made or carried — children still stream theirs to the supervisor — it only stops anything being written. An unrecognized value falls back to `file`, so a typo here cannot be the reason a session fails to start. The gateway and runtime processes force streaming to their parent and ignore this. |
| `LOG_PATH` | path to a JSONL file | `logs/log.jsonl` under the writing process's working directory | Where that log file goes. Missing parent directories are created. |

### Notes

The container backend passes none of the host environment to the runtime. The only
variables set inside the container are `PYTHONUNBUFFERED=1` and
`PYTHONDONTWRITEBYTECODE=1`, and neither is read by this code — they are Python's
own, for a process whose stdout the supervisor reads a line at a time and whose
root filesystem is read-only. The session token is not there either; it arrives in
the `start_session` frame. This is what makes the provider base URLs above a
`subprocess`/`local` setting in practice.

API keys are not environment variables. The names in `.secrets.local` are read
from that file by `tools/import_secrets_to_os_keychain.py` and stored in the OS
keychain. Nothing reads them from the environment at run time, and only the
gateway process reads them from the keychain.

`.env.local` is for these startup variables only. Nothing loads a secret from it.

## Logs

One JSONL file, written only by the supervisor, at `logs/log.jsonl` under the
directory the command was run from. `LOG_PATH` moves it; `LOG_OUTPUT_TYPE=none`
stops it being written.

It is emptied when the process that writes it starts, so what it covers depends
on which process that is. A CLI run is one session in one process, so the file
is that session. A supervisor running as a server serves many sessions in one
process, so the file is the whole server run — every client it served, in order,
rather than only the last one. That file has no rotation and grows for as long
as the server runs.

Every entry passes through a redactor first: fields named `token`, `session_token`,
`api_key`, `authorization`, `x-api-key`, `passphrase`, `password` and the like are
replaced with `<redacted>`, so a log handed to someone else carries no credential.

To read a log as a spreadsheet, where messages are grouped by session and then
by `rid`, and request/response pairs fold into one row with their latency:

```bash
python tools/log_to_csv.py logs/log.jsonl -o session.csv
```

The `session` column matters when the log is a server's: a `rid` is only unique
within one client's conversation, and every client starts counting from 1, so a
log holding several sessions holds several rid 1s. The tool cuts the log into
sessions before grouping, which is what keeps them in the order they ran and
keeps one session's message from being folded together with the next one's
identical frame.

Each hop is recorded twice — once by the process that sent the message and once
by the one that received it — and the two fold into a single row with the
latency between them. Every client reports its own half, the CLI and the
dashboard alike, so a row with one timestamp and no latency means one end of
that hop never filed its record.

Exactly one such row is expected per session, and it is the same one every
time: the client's record of receiving the answer to `shutdown`. By the moment
it is made, the process that writes the log has already been told to stop, so
there is nobody left to file it with. The supervisor's record of *sending* that
result stands in its place.

A row with **both** timestamps and a blank latency is a different thing: the
hop is paired, but its two halves were stamped by two clocks that disagree by
more than the hop itself took. That happens on the `cli↔super` seam when the
client is a browser, whose clock is deliberately coarse — and over an SSH
tunnel, where it is a different machine's clock entirely. The row is real; only
its duration is unknown, and blank says so rather than a negative number
pretending otherwise.

## Troubleshooting

**`keyring is not installed for /path/to/python`** — the dependencies went into a
different interpreter than the one running Semagentic. The message names both;
install into the one it names.

**`keychain access failed: ...` on Linux** — the encrypted keyring file did not
open. A wrong passphrase and a corrupt file look the same to the decryption, so
the error keeps the backend's own words. If you have forgotten the passphrase,
delete `~/.local/share/python_keyring/cryptfile_pass.cfg` and re-import.

**The passphrase prompt never appears** — it is skipped when stdin is not a
terminal, and when the keyring file does not exist yet. Run the import script
first; it is what creates the store.

**`the agent runtime image 'semagentic/runtime:dev' is not built`** — run the
`docker build` command in the error, or use `--runtime-backend subprocess`.

**`'docker' is not installed`** — install a container runtime, name a different
one with `CONTAINER_CLI`, or run with `--runtime-backend subprocess`.

**The model is unreachable with an allowlist set** — `GATEWAY_EGRESS_ALLOWLIST`
covers provider traffic too. Add the provider host to it.
