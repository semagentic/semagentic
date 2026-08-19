# Semagentic user guide

Everything needed to install Semagentic, give it credentials, and run it. For how
the pieces work internally, see [designs.md](../design/designs.md); for the design
itself, [semagentic-architecture.md](../design/semagentic-architecture.md).

- [Requirements](#requirements)
- [Install](#install)
- [API keys](#api-keys)
- [Where secrets are stored](#where-secrets-are-stored)
- [Running](#running)
- [The graph](#the-graph)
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
| Container runtime | Docker, or another Docker-compatible CLI named by `CONTAINER_CLI`. Needed only for the default `container` runtime backend; `--backend subprocess` needs none. |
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
import. Something has to supply it, so the dashboard asks once, before the
first session:

```
Keychain passphrase:
```

You get three attempts. The client does the asking because it is the only part
of the system with a user in front of it — the gateway, which is the process
that actually reads the keychain, has no terminal and no page. It forwards the
answer and keeps no copy.

With nothing able to ask — a supervisor under a service manager, with no client
attached — the prompt is skipped rather than failing the run, because a session
may never reach a secret at all. A session that does then reach a locked store
is on its own: `keyrings.cryptfile` asks for the passphrase itself, and in a
process with nowhere to ask that question goes unanswered — expect a failed read
or a stalled one, not a clean error. Unlock through the dashboard, or use a model
that needs no key (a local Ollama one) for runs nobody is watching.

## Running

There is one thing to run: the supervisor. It serves the browser dashboard on
its own client port, and every session and graph run happens behind it.

```bash
python -m semagentic                          # 127.0.0.1:8080
python -m semagentic --listen 127.0.0.1:9000  # somewhere else
python -m semagentic --backend subprocess     # no container runtime installed
```

Installed as a package, `semagentic` is the same entry point. It prints a
tokenized URL — open that, and the page is the client; see
[The dashboard](#the-dashboard).

| Flag | Meaning |
| --- | --- |
| `--listen [ADDRESS]` | Serve clients on a socket. Default `127.0.0.1:8080`, and loopback only: a client elsewhere reaches it through an SSH tunnel. |
| `--stdio` | Serve one client over stdin and stdout, the way a program that started this process speaks to it. |
| `--backend {container,subprocess,local}` | Where each node's runtime runs. `container` is the default and the isolation the design targets; the others are for a machine with no container runtime, and for working on the code. |

There is no terminal client and no interactive command loop. A session belongs
to a node and exists because something started one — the dashboard starts one by
running a graph of a single node, which is what its chat is.

**Running a multi-node graph** is a supervisor verb (`run_graph`) rather than a
command you type: it schedules every node in the graph, streams what each one
does, and returns what came out. The dashboard does not offer it — what it
starts is a single-node session — so a graph is run by a client that speaks the
protocol directly.

## The graph

A graph is authored while nothing is running, then run. It is written as files
under `~/.semagentic`, which you edit directly:

```
~/.semagentic/
  graph.json          the nodes in play and the edges between them
  nodes/<name>.json   one node: its kind, ports, prompt and config
  prompts/<name>.md   a node's prompt, when it is longer than a JSON string suits
  defaults.json       the config every node starts from
  workspace/<name>/   that node's own storage — the one folder it can reach
```

You edit the first four. The last is written for you.

A node is given `workspace/<name>/` and nothing else: it cannot read
`graph.json`, cannot see `nodes/`, and cannot reach another node's workspace. In
particular the spec you author in `nodes/<name>.json` is *not* the file the node
runs from — a copy is placed inside its workspace before each run, so editing
that copy changes nothing. The supervisor is the only thing that sees the whole
folder, which is what lets it carry an output from one node to another.

A node's **name** is its identity: it names the spec file, the workspace folder,
and both ends of every edge. Names are lowercase letters, digits, `-` and `_`.

### graph.json

```json
{
  "nodes": ["researcher", "critic", "scorer"],
  "edges": [
    {"from": "researcher:draft", "to": "critic:draft"},
    {"from": "researcher:draft", "to": "scorer:draft"}
  ],
  "max_parallel": 4
}
```

| Key | Meaning |
| --- | --- |
| `nodes` | The names in play. Omit it and every spec in `nodes/` is used, which is how a spec is kept on disk without being in the graph. |
| `edges` | `from` and `to` are each `node:port`. Two edges out of one output port is fan-out: both consumers get the same thing. |
| `max_parallel` | How many nodes may run at once. Default 4. |

### nodes/&lt;name&gt;.json

| Key | Meaning |
| --- | --- |
| `kind` | `agent` (default) or `function`. |
| `description` | What this node is for. |
| `inputs` | Input ports. `"brief"` or `{"name": "brief", "required": false}`. |
| `outputs` | Output ports. Same two forms. |
| `config` | Settings for this node only — any key from the settings table below. |
| `entrypoint` | A function node's `<path in its workspace>:<callable>`. |

An **agent node** runs the agent loop and produces its outputs with the `Emit`
tool. Its prompt is required: a node's prompt is the whole of its instruction,
so there is nothing to fall back on.

```json
{
  "kind": "agent",
  "description": "drafts the section",
  "inputs": ["brief"],
  "outputs": [{"name": "draft", "description": "the section text"}],
  "config": {"model": "claude-opus-5", "permissions": "auto"}
}
```

### prompts/&lt;name&gt;.md

A node's prompt is the file in `prompts/` with the same name as the node —
`prompts/researcher.md` for `nodes/researcher.json`. Nothing in the spec points
at it; the name is the link.

```markdown
You are a research analyst. You are meticulous and you always cite sources.
Work only from what arrives on your inputs.
```

That prompt is the whole of an agent node's system prompt: there is no shared
text underneath it, so whatever a node needs to know has to be in its own file.
An agent node with no prompt file is refused when the graph is checked; function
nodes need none.

Writing a `prompt` key into the spec instead is refused rather than ignored,
with a message naming the file to write. Prose belongs in markdown: escaped into
a JSON string it becomes one long line that re-writes itself whole every time
you change a sentence.

A **function node** runs a python function from its own workspace — one you
wrote, or had a coding agent write. It imports nothing from this project:

```json
{"kind": "function", "entrypoint": "fn/score.py:score",
 "inputs": ["draft"], "outputs": ["score"]}
```

```python
# ~/.semagentic/workspace/scorer/fn/score.py
def score(inputs):
    """inputs maps each port to a list of {node, port, id, content_type, text}."""
    return {"score": str(len(inputs["draft"][0]["text"]))}
```

Return a dict keyed by output port, or — for a node with exactly one output
port — the value on its own. Anything that is not a string is written as JSON.

Calling a tool is not a kind of node — it is something an agent decides to do
inside its turn, and the tools it may use are its `allowed_tools` config. A node
that existed only to make one call would be a second, weaker way to reach the
same tools.

### Inside a node's workspace

```
workspace/<name>/
  spec/          what this node is: its spec and its prompt, written before it
                 runs and read by the node itself — where it gets its prompt
  inbox/<port>/  what was delivered for this run
  outbox/<port>/ what this node produced
  state/         whatever it keeps between runs
  …              its own working files
```

`inbox/` and `outbox/` are cleared at the start of every run — they describe one
run. `state/` and everything else the node wrote survive, which is what lets a
node be stateful.

An agent node produces output with `Emit(port, content)`. Anything else left in
`outbox/<port>/` — a file written by `Write`, or by a shell command — is
collected as output too, so a node's real result does not depend on which tool
it happened to use.

Messages between nodes are JSON files with the content inline or in a file
beside them. The supervisor is the only process that touches two workspaces;
nodes never address each other.

### What a run produces

The outputs no edge carries away are the run's result. They are printed and
returned to whoever asked for the run. They are not filed anywhere: an archive
would be a second copy of something the run already reported, going stale as
soon as that node ran again. The producing node's own `outbox/<port>/` keeps
them until then, which is where to look afterwards — and the reason to keep a
result you care about is that the node's *next* run clears it.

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

### The server, and the address it prints

Serving is all this process does, so listening is what it does when asked for
nothing else. `--stdio` is the other way to serve — one client, over this
process's own stdin and stdout — which is how a program that started the
supervisor itself speaks to it, rather than over a socket. The two are mutually
exclusive.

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

**The session is the server's, and the page is a view of it.** Closing the tab
does not end anything: the agent keeps working, its history is kept, and a turn
already running runs to its end. Open the URL again and you are back where you
were, with everything that happened while the page was shut in the transcript
above the prompt. Closing your laptop and coming back is the same thing.

That also means nothing queues. A second tab on the same supervisor takes the
session over rather than waiting for the first to finish — the first is told it
was detached, and can take it back by pressing Start session. No client ever
waits for another to release a session, and nothing has to be stopped anywhere
for a new page to work.

Since leaving no longer ends a session, ending one is something you ask for:
`/exit` in the chat, or Stop. That stops the agent, releases its container and
revokes its credentials; the next page starts a fresh session. Stopping the
supervisor ends the running session too. `--backend` is chosen once, for every
client it serves.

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
starts the session: the gateway is the process that opens the store, and it has
no terminal to ask on. It is forwarded and kept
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

What follows is a chat with one node, and it takes these commands:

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
Deny.

There is no `!` shell escape. It would run a command on the supervisor's host
outside the sandbox, which is the thing the sandbox exists to prevent.

**Which node the chat is with.** Starting a session with nothing else named runs
a graph of one agent node, called `session`. It is an ordinary node — its own
workspace at `workspace/session`, its own prompt, its own sandbox — and writing
`~/.semagentic/prompts/session.md` is how you give it a prompt, and
`~/.semagentic/nodes/session.json` a model.
Without that file it runs with no prompt at all, since a node's prompt is the
whole of its instruction and there is no shared text underneath it. Adding
`?node=<name>` to the page's URL attaches the chat to a node of your real graph
instead, which is a way to try one node's prompt before wiring it in.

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

Use a `vllm/` prefix and point the OpenAI-compatible provider at your server.
The model id is a node's, so it goes in that node's `config` (or the dashboard's
model box); the address is the machine's:

```bash
export OPENAI_BASE_URL=http://localhost:8000/v1
python -m semagentic --backend subprocess
```

```json
{"kind": "agent", "prompt": "…", "config": {"model": "vllm/Qwen2.5-Coder-32B-Instruct"}}
```

If `OPENAI_BASE_URL` is unset, `vllm/` models default to `http://localhost:8000/v1`,
so a server on that port needs no export at all.

`OPENAI_BASE_URL` is read in the agent runtime process, and the container backend
starts that process with a scrubbed environment, so an exported value reaches it
only under `--backend subprocess` or `local`. A vLLM server on the default
port works under every backend, because the URL then comes from the built-in
default. Either way the request is made by the gateway on this machine, so
`localhost` means this machine and not the container.

`sh/serve_qwen3_6_35b.sh` is a worked example of the vLLM side: a `docker run` of
`vllm/vllm-openai` serving an NVFP4 Qwen on port 8000, with the tool-call and
reasoning parsers set.

## Permissions and the workspace

Each node works in a folder of its own, `~/.semagentic/workspace/<name>`,
created the first time that node runs. File tools are confined to it, and paths
that resolve outside it are rejected. Under the `container` backend it is the one
host folder mounted into the sandbox, at `/workspace`; the node is told nothing
about where it sits on your disk.

The directory you started the supervisor from is not a node's workspace, and
there is no way to make it one — nor does it configure anything. Give a node a file by
putting it in that node's folder, or by wiring an edge to one of its input ports.

Two nodes never share a folder, which is what keeps one node out of another's
work. Nothing is deleted when a run ends — apart from the two mailboxes, which
describe one run — so a node's files are still there the next time it runs, and
clearing them out is yours to do.

| Mode | Behavior |
| --- | --- |
| `ask` (default) | Mutating tools — `Write`, `Edit`, `Bash` — pause for approval. Shell commands that look destructive are flagged in the prompt. |
| `auto` | Approve everything. |
| `plan` | Read-only; mutations are refused. |

## Settings

These are one node's settings — the model, its limits, the tools it may use.
They are resolved in this order, highest first:

1. What the client asked for, for that session or run — the dashboard's model
   and permissions pickers send exactly this
2. `config` in that node's own spec, `~/.semagentic/nodes/<name>.json`
3. `~/.semagentic/defaults.json` — what every node starts from
4. Compiled-in defaults

The directory you run the command in decides none of it. A node works in a
folder of its own and cannot see where you launched from, so a settings file
sitting there would configure a node with no access to it.

A node's **prompt** is not one of these. It is not a setting but the node's own
objective, and it lives in `prompts/<name>.md` so that only that node ever sees
it.

API keys are never read from these files.

| Key | Default | Meaning |
| --- | --- | --- |
| `model` | `claude-sonnet-5` | Model id; routes the provider by prefix. |
| `max_tokens` | `8192` | Max output tokens per turn. |
| `permissions` | `ask` | `ask`, `auto`, or `plan`. |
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

Example `~/.semagentic/defaults.json`:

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
| `AGENT_WORKSPACE_ROOT` | a directory path | `<SEMAGENTIC_HOME>/workspace` | The folder the per-node workspaces are created under. Each node gets `<root>/<name>`, and the `container` backend mounts that at `/workspace`. Read in the supervisor process, which is what makes it a per-install setting rather than something a session can move. |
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
| `LOG_PATH` | a directory | `~/.semagentic/logs` | The directory the log file is written in. It is created if it does not exist. |
| `LOG_FILE` | a file name | `log.jsonl` | The name of that file. A name, not a path: any directory in it is discarded, since where the log goes is `LOG_PATH`'s business. |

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

One JSONL file, written only by the supervisor, at `~/.semagentic/logs/log.jsonl`.
It sits with everything else the install keeps rather than in whatever directory
the supervisor was started from — under a service manager that could be
anywhere. `LOG_PATH` moves the directory and `LOG_FILE` renames the file;
`LOG_OUTPUT_TYPE=none` stops it being written.

It is emptied when the process that writes it starts, so it covers one
supervisor run — every client it served, in order,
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
latency between them. Every client reports its own half, so a row with one
timestamp and no latency means one end of that hop never filed its record.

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
`docker build` command in the error, or use `--backend subprocess`.

**`'docker' is not installed`** — install a container runtime, name a different
one with `CONTAINER_CLI`, or run with `--backend subprocess`.

**The model is unreachable with an allowlist set** — `GATEWAY_EGRESS_ALLOWLIST`
covers provider traffic too. Add the provider host to it.
