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
- [MCP servers](#mcp-servers)
- [Models and providers](#models-and-providers)
- [Permissions and the workspace](#permissions-and-the-workspace)
- [Settings](#settings)
- [System settings](#system-settings)
- [Logs](#logs)
- [Troubleshooting](#troubleshooting)

## Requirements

| | |
| --- | --- |
| Python | 3.10 or newer |
| Packages | `keyring`, plus `keyrings.cryptfile` on Linux. `pip install -e .` or `pip install -r requirements.txt` installs the right set for the platform. |
| Container runtime | Docker. Required for the agent runtime and the managed egress proxy. On macOS and Windows, Docker Desktop is the tested path. |
| Operating system | Linux or macOS. On Windows, install inside a WSL2 distribution with Docker Desktop WSL2 integration enabled — see [Windows](#windows). |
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

The runtime needs two locally built images — the agent runtime, and the egress
proxy that stands in front of it:

```bash
docker build -t semagentic/runtime:dev .
docker build -f Dockerfile.proxy -t semagentic/proxy:dev .
```

Rebuild the runtime image after changing the runtime or provider code. The
agents run the copy packaged in the image, not the host's source tree.
Existing agent containers keep their original image: end the affected chat or
task test, then start a new one to use the rebuilt image. Rebuild the proxy
image after changing its packaged code or configuration template.

Neither is pulled from a registry. If one is missing, the session fails at startup
with the `docker build` command to run — the supervisor checks for both before
starting anything, so a missing image is a plain error message rather than pull
progress written into the runtime's protocol stream.

The proxy is started once per served project, not per session, and is what
decides whether an agent's outbound request leaves this machine — see
[Gateway and egress](#gateway-and-egress).

### macOS

Install Docker Desktop for Mac before building the images. macOS does not run
Linux containers directly; Docker Desktop provides the Linux container runtime
Semagentic uses for both the agent runtime and the managed egress proxy. Other
Docker-compatible runtimes may work if they support user-defined networks,
`--internal` networks, DNS aliases and loopback port publishing, but Docker
Desktop is the tested path.

### Windows

Everything above runs inside a WSL2 distribution rather than on Windows itself.
The supervisor, the gateway and the agent containers are the server side of this
install, and that side needs a Linux container runtime. Install Docker Desktop
for Windows, enable its WSL2 backend and integration for the distribution, then
open that distribution, clone there, and follow the steps above unchanged. Docker
inside the distribution is the container runtime, and the keychain is the Linux
one below, not Credential Manager. Native Windows Python is not a supported
runtime path.

Keep the clone on the distribution's own filesystem (`~/…`, not `/mnt/c/…`).
A workspace on the Windows drive goes through a translation layer that makes
every file operation slower and the ownership of a bind mount harder to reason
about.

## API keys

Semagentic reads API keys from the OS keychain only. No component reads them from
a config file, a `.env` file, or the environment, so the keychain is the only
place a key can come from.

The practical way to put them there, or change them later, is the workflow
editor's **Manage secrets** dialog, under System → Danger Zone. It has a field
for each of the names below, grouped under **Models**, **Tools** and
**Channels**, with the secrets you add yourself under **Custom**. Opening it
may ask for the keychain passphrase
first — see [below](#the-keychain-passphrase-linux) — before showing you what is
actually stored, one field per key. **Clear** blanks every field on screen
and removes every custom secret, without writing anything; **OK** writes the
whole set, and a field left blank is removed rather than left alone, so
blanking every field and pressing OK is how all of them are removed from the
keychain.

**Add secret** stores a secret under a name you choose, for a service that has
no field of its own, such as a third-party tool server's API key. Each custom
secret is a row with a name, a value and a remove button.

- A name uses capital letters, digits and `_`, starts with a letter, and is at
  most 48 characters. `ACME_API_KEY` is a name.
- A name may not be one of the built-in names in the table below. Enter those
  in their own fields.
- A project stores at most 24 custom secrets.
- A row needs a value. To delete a custom secret, remove its row and press OK.

A custom secret is what an [MCP server](#mcp-servers) is sent. Nothing else
reads one.

**A new project opens the dialog for you.** Each project has a keychain store of
its own, and a new one is empty. The first time a browser attaches to a project
whose store holds nothing, the editor opens **Manage secrets** by itself, so a
workflow is not started with no keys to call its models with. It does this once
per project: close it without saving and it is not offered again, though the
Danger Zone button still opens it. If you imported keys with the script below
before the first attach, there is nothing to ask for and it does not open.

**OK asks for a passphrase of its own before it writes**, separate from the one
that opened the dialog (when it did). This is the passphrase your keychain is
left protected by once the write is done — type the same one back to leave it
unchanged, or a different one to change it there and then. Either way it takes:
what unlocked the dialog only proved you could see and edit what was already
there, and OK's own passphrase is what the write actually uses. On a fresh
install with nothing stored yet there is nothing to unlock first, so this is
the only passphrase prompt you see, and it is what the keychain is created
with.

The import script does the same write from a file instead of a browser, which is
convenient for a fresh project or a scripted one. Each project has a keychain
store of its own, so the script is told which project to write into:

```bash
python tools/import_secrets_to_os_keychain.py --project ~/bots/gameday --dry-run   # preview
python tools/import_secrets_to_os_keychain.py --project ~/bots/gameday             # write
```

Copy `.secrets.local.example` to `.secrets.local` and fill in the keys you have
first. Delete the values from `.secrets.local` afterwards; nothing reads that
file again. It is in `.gitignore`, but the keychain is the store, not the file.

The built-in names, and the keychain entry each becomes in the project's
store:

| Field name | Keychain entry | Used for |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | `anthropic_api_key` | `claude-*` models |
| `OPENAI_API_KEY` | `openai_api_key` | `gpt-*`, `o1-*`, `o3-*`, `o4-*`, `oai/…`, `vllm/…` models |
| `PARALLEL_API_KEY` | `parallel_api_key` | WebSearch via Parallel |
| `BRAVE_SEARCH_API_KEY` | `brave_search_api_key` | WebSearch via Brave |
| `TAVILY_API_KEY` | `tavily_api_key` | WebSearch via Tavily |
| `SERPAPI_API_KEY` | `serpapi_api_key` | WebSearch via SerpAPI |
| `TELEGRAM_BOT_TOKEN` | `telegram_bot_token` | Telegram channel relay |
| `DISCORD_BOT_TOKEN` | `discord_bot_token` | Discord channel relay |
| `SLACK_BOT_TOKEN` | `slack_bot_token` | Slack channel relay: the bot token, `xoxb-…` |
| `SLACK_APP_TOKEN` | `slack_app_token` | Slack channel relay: the app-level token, `xapp-…` |

A custom secret named `ACME_API_KEY` becomes the keychain entry
`custom_acme_api_key`. The store also keeps one entry of its own,
`secret_index`, which lists the custom names.

The import script writes the built-in names only. A custom secret is added in
the dialog.

WebSearch needs at least one of the four search keys. With none stored, every
search fails with:

```text
no web search key is configured; set PARALLEL_API_KEY, BRAVE_SEARCH_API_KEY, TAVILY_API_KEY, SERPAPI_API_KEY to use WebSearch
```

## Where secrets are stored

The store is chosen by platform, in code. There is nothing to configure.

Each project has a store of its own, named by the project's instance id — the
`id` in `<project>/.semagentic/instance.json`. Keys stored for one project are
not visible to another, and changing or clearing them in one leaves the others
as they were. Two projects can each hold a different `TELEGRAM_BOT_TOKEN`.

| Platform | Store | Notes |
| --- | --- | --- |
| Linux, and Windows under WSL2 | encrypted keyring file per project | `keyrings.cryptfile`, at `~/.local/share/python_keyring/semagentic-<instance-id>.cfg`, encrypted with a passphrase you choose. Works over SSH and on a headless server. Kept outside the project folder, so copying or pushing the folder does not take the keys with it. |
| macOS | login Keychain | Whichever backend `keyring` selects, which on macOS is the Keychain. Each project's keys are under the service `semagentic:<instance-id>`. |

Linux uses the encrypted file everywhere, desktop included, because Secret Service
needs a D-Bus session and a running keyring daemon that an SSH login or a
scheduled job does not have. Pinning one store also means a session cannot write a
key into one store and read from another.

A WSL2 distribution is Linux, so it is that row: the keys live in a keyring file
inside the distribution, and Windows Credential Manager holds nothing.

To use a store not listed here, call `configure_secret_backend()` with a `keyring`
backend's dotted class path before the process starts, and `keyring`'s own
selection is used instead.

### The keychain passphrase (Linux)

The encrypted keyring file is locked with the passphrase you chose the first
time a key was stored in it — through the import script or through **Manage
secrets**. Something has to supply it, so the editor asks once, at the door,
before it will show you anything:

```
Keychain passphrase:
```

The prompt is asked only when the project has something stored: a project
where every field was cleared through **Manage secrets**, or where nothing was
ever imported, opens straight to the workflow editor with no prompt at all — a
workflow that reaches no credentialed model, no keyed search fallback and no
message channel needs none.

You get three attempts. The client does the asking because it is the only part
of the system with a user in front of it. The two processes that actually read
the keychain have no terminal and no page: the gateway, for model and tool keys,
and the relay, for channel tokens such as the Telegram bot token. The answer is
forwarded to both, and nothing keeps a copy.

With nothing able to ask — a supervisor under a service manager, with no client
attached — the prompt is skipped rather than failing the run, because a session
may never reach a secret at all. A session that does then reach a locked store
is on its own: `keyrings.cryptfile` asks for the passphrase itself, and in a
process with nowhere to ask that question goes unanswered — expect a failed read
or a stalled one, not a clean error. Unlock through the editor, or use a model
that needs no key (a local Ollama one) for runs nobody is watching.

## Running

A workflow lives in a **project**: a folder you choose, holding the workflow,
the files its nodes run, and the state that running it produces. Make a folder
a project once, then serve it:

```bash
semagentic init ~/bots/gameday                       # an empty workflow
semagentic init ~/bots/gameday --from gameday.yaml   # or start from a project file
semagentic serve ~/bots/gameday                      # or: cd ~/bots/gameday && semagentic serve
semagentic export ~/bots/gameday --to gameday.yaml   # write the project back out as a project file
```

`python -m semagentic` is the same command. `serve` prints a tokenized URL —
open that, and the page is the client; see
[The workflow editor](#the-workflow-editor).

| Command | Meaning |
| --- | --- |
| `semagentic init DIR` | Make `DIR` a project, creating it if needed. It may already hold other files, such as a git repository, and they are left alone. A `DIR` that is already a project is cleared and made again; see below. A `DIR` that is not a project may not hold a `workflow.yaml`. |
| `semagentic init DIR --from FILE` | The same, starting from the [project file](#the-project-file) `FILE`, which is checked first. A `sources/<name>/` folder is made for each of its nodes; copy any files the nodes need into them. |
| `semagentic export [DIR] --to FILE` | Write the [project file](#the-project-file) of the project in `DIR`, or in the current folder, to `FILE`. `FILE` is replaced if it exists. |
| `semagentic serve [DIR]` | Serve the project in `DIR`, or in the current folder. |
| `semagentic serve [DIR] --listen ADDRESS` | Serve on `ADDRESS` instead of the project's remembered port. Loopback only: a client elsewhere reaches it through an SSH tunnel. |

**Running `init` on a project again clears it.** It does not ask first. The
project's `workflow.yaml`, `sources/`, `system/` and everything under
`.semagentic/` are deleted, as [Project reset](#the-workflow-editor) deletes
them, and the new workflow is written in their place. With `--from FILE`, the
file is read first, so a file that is missing or does not load leaves the
project as it was. What stays:

- The project's identity, so the secrets you stored for it stay reachable, and
  the port it last served on.
- Any file in the folder that semagentic did not create.

`init` prints `cleared and re-created the semagentic project in DIR` when it
did this. A project that is being served is refused, with `DIR is being
served. Stop its server before running init on it`: stop the server first.

### The project file

A project file is one YAML document that holds a project's configuration: the
workflow, and the settings of each chat channel. `init --from` reads one to
make a project, and `semagentic export` writes one from a project. The file can
have any name.

```yaml
format: semagentic.project
version: 0.1
workflow:                 # the workflow document, as in the project's workflow.yaml
  format: semagentic.workflow
  version: 0.1
  ...
channels:
  telegram:
    admission: invited    # or: anyone
    rendering: static     # or: html
mcp_servers:
  acme:
    url: https://mcp.acme.com/mcp
    secret: ACME_API_KEY  # the name of a custom secret; leave out to send none
    header: X-Api-Key     # leave out to send Authorization: Bearer <secret>
    # query: apiKey       # instead of a header: send it as ?apiKey=<secret> in the URL
```

`channels` has an entry for the channel the workflow takes its input from,
`telegram`, `discord` or `slack`, and is empty when the channel is **Local**. An export
leaves out a channel the workflow used earlier and no longer does.
An entry holds two settings. `admission`: `invited` admits
only senders on the channel's allowed list, and `anyone` admits whoever can
message the bot. `rendering`: how tasks show visuals, `static` or `html`, as
in **Rendering mode** on the channel's page; a file that leaves it out gets `static`. `init` prints who each channel admits, so check that line
when the file came from someone else.

`mcp_servers` has an entry for each [MCP server](#mcp-servers) the project
configures: its URL, and optionally the name of the secret it is sent and the
header or URL query parameter that carries it. `init` prints each server's URL
and the secret it is sent, for the same reason. An entry holds nothing else. A
file cannot carry a server's tools or its approval: every server in a project
made from a file is reviewed and approved again there.

A project file never holds:

- **Secrets.** It names no API key or bot token. Store those with **Manage
  secrets** after `init`.
- **Who a channel has admitted.** The allowed senders and pending invites stay
  with the project they were admitted on. A project made from the file admits
  nobody until you invite them.
- **System settings.** `system/settings.yaml` describes one machine.
- **The known models list.** A project made from the file starts with the list
  this build ships. See [The known models list](#the-known-models-list).
- **An MCP server's approval.** The approved tools stay with the project they
  were approved on. Review each server in the new project.
- **Files in `sources/`.** Copy any files the nodes need into the new project.

A project's own `workflow.yaml` is not a project file, and `init --from`
refuses it with `FILE: 'format' must be 'semagentic.project'`. Export the
project instead.

`export` runs on the machine that holds the project and writes `FILE` there. It
works whether or not the project is being served. It writes what is saved on
disk, so if an editor is open, wait for its `saved` line before you export: a
change the editor has not saved yet is not in the file.

`init` refuses a file with a top-level key it does not know, with `FILE: this
version does not know KEY`. The file was written by a newer version, and
running it without that section would leave out configuration it declares.

**The port is remembered.** The first `serve` uses `127.0.0.1:8080` if it is
free, otherwise a free port, and the project keeps using that port while it
stays free. The browser keeps the page's own preferences, such as the theme, per
address, so a stable port is what keeps them across restarts.

**One server per project, several projects per machine.** Each project runs its
own gateway, relay and egress proxy, scoped by its instance id, so two projects
served at once never share a proxy, a network or a keychain store. A second
`serve` of a project that is already being served is refused.

Projects are separate from each other. A Telegram bot token can serve only one
project at a time: Telegram answers a second poller of the same bot with a 409.
Use a Discord bot token in one project at a time as well. Discord accepts a
second connection for the same bot, and then both projects receive every
message and both answer it. The same goes for a Slack app. Slack accepts several
connections for one app and sends each message to only one of them, so each
project receives only some of the messages.

There is no terminal client and no interactive command loop. A session belongs
to a node and exists because something started one — the editor's Test tab
starts one by running a graph of a single node, which is what its chat is.

**Running a multi-node graph** is a supervisor verb (`run_graph`) rather than a
command you type: it schedules every node in the graph and runs the pass as one
job. The request is answered as soon as the pass is accepted. What each task
does, and the pass's end, reach the browser as updates to that job. **Start
workflow** in the editor saves the authored graph and opens **Conversations**;
each chat's transcript labels each task as work transitions through the graph. A workflow whose channel is **Local** starts from
what you type in that transcript's prompt box, and that prompt goes to the one
task nothing else feeds. Every other task has to be reachable from it: a second
task with nothing wired into it has no input to run on, and the run is refused
naming it.

## The graph

A graph is authored by root while nothing is running, then each execution runs
from its own snapshot. The authored document is the project's `workflow.yaml`:

```
<project>/
  workflow.yaml             the complete versioned workflow configuration
  sources/<name>/           files you give that node to read and run, mounted read-only
  system/settings.yaml      this project's system settings
  system/known_models.yaml  the hosted models offered in the picker; yours to edit
  system/last_models.json   the model ids this project has run, offered in the picker
  .semagentic/              what running the project produces; ignored by git
    instance.json           the project's instance id and remembered port
    channels/<channel>/     channel configuration, state, participant invites, and the chats an event is delivered in
    conv/<id>/              one conversation's execution, kept while it runs and while it is suspended
      mount/<name>/         that node's host-side mount point — the one folder it can reach
      queue/<name>/<port>/  supervisor-only pending graph messages
      media/                the images the conversation's tasks sent, one file per image
      conversation.json     which conversation the folder holds, and whether it is suspended or ended
      transcript.jsonl      the conversation's events, as Conversations shows them
      publishing/<task>/    what a task that publishes is writing in this conversation, published when a pass succeeds
    published/<task>/       what a task that publishes last published; current links to the newest version
    schedules.json          when each schedule last fired, what became of it, and its failures in a row
```

The editor writes `workflow.yaml` as well, so a workflow authored in the page
and one authored by hand use the same format, and the file can be kept under
version control with the project. Model history and each node's workspace
remain supervisor-managed data in `.semagentic/`, outside the workflow document.

A node is given `.semagentic/conv/<id>/mount/<name>/`, and `sources/<name>/`
read-only when you have put something in it. A node that reads published files
is also given each `published/<task>/` it listens to, read-only, and a node that
publishes is given its own `publishing/<task>/` in its conversation's folder. Nothing else: it cannot read the
project's `workflow.yaml`, or reach another node's mount point or another node's
files. A copy of its own node
configuration and prompt is placed inside its workspace before each run, so
editing that copy changes nothing. The supervisor is the only thing that sees
the complete workflow, which is what lets it carry an output from one node to
another.

A node's **name** is its identity: it names its workflow entry, workspace folder,
source folder, and both ends of every edge. Names are lowercase letters, digits, `-` and `_`.

### workflow.yaml

```yaml
format: semagentic.workflow
version: 0.1
defaults:
  max_tokens: 32768
settings:
  name: Research desk
  max_parallel: 4
  idle_timeout_minutes: 5
  suspended_timeout_minutes: 90
  max_saved_conversations: 64
  egress_allowlist: []
nodes:
- name: operator
  kind: agent
  description: the workflow's way in and out
  can_interact: true
  config:
    model: claude-opus-5-5
  prompt: |-
    You take the request, hand the work to the researcher, and report back.
- name: researcher
  kind: agent
  description: drafts the section
  config:
    model: claude-opus-5-5
    permissions: auto
  prompt: |-
    You are a research analyst. You are meticulous and always cite sources.
    Work only from what arrives on your inputs.

edges:
- name: brief
  from: operator
  to: researcher
- name: draft
  from: researcher
  to: operator
```

`format` identifies the document type and `version` is mandatory. A future
version will be handled by an explicit parser or migration rather than guessed
at. `defaults` applies before each node's `config`; settings such as
`max_parallel` apply to the workflow. Prompts use YAML block scalars so prose
stays readable and multiline.

| Setting | Meaning |
| --- | --- |
| `name` | The workflow's display name, set under Workflow settings in the editor. Blank by default, which the editor shows as "Untitled workflow". |
| `max_parallel` | How many tasks may run at once. Default 4. |
| `input` | The workflow's channel, shown as **Channel** in the editor. `local` (default) is the chat in the browser client, and supplies the pass's one input to the first open input port; `telegram`, `discord` or `slack` is that chat service. |
| `permissions` | The permission mode every task in a conversation starts with: `ask` (default), `auto` or `plan`, shown as **Tool's permission** in the editor. Tasks a schedule starts always use `auto`, because nobody is there to approve. |
| `idle_timeout_minutes` | How many minutes a chat, from the browser or a channel such as Telegram, waits for its user's next message before it is suspended. A suspended chat keeps what the workflow remembers and carries on when its user writes again. A whole number from 1 to 60; a fraction or anything outside that is refused. Default 5. |
| `suspended_timeout_minutes` | How many minutes a suspended chat waits for its user before it is ended, counted from when it was suspended. An ended chat remembers nothing into the next one: a channel user's next message starts a new conversation, and an ended browser chat opens read-only. A whole number from 60 to 300; a fraction or anything outside that is refused. Default 90. |
| `max_saved_conversations` | How many conversations that are not running are kept, suspended and ended together, each with everything its tasks wrote. Past this, the least recently active is deleted, and a deleted suspended chat's user starts afresh on their next message. A whole number from 1 to 256; a fraction or anything outside that is refused. Default 64. |
| `egress_allowlist` | Host patterns this workflow's tasks may reach through the managed proxy, on top of the ones semagentic always allows. Empty narrows nothing. |

The remaining node fields are:

| Key | Meaning |
| --- | --- |
| `kind` | `agent` (default) or `function`. |
| `description` | What this node is for. |
| `config` | Settings for this node only — any key from the settings table below. |
| `entrypoint` | A function node's `<path in its workspace>:<callable>`. |
| `can_interact` | Whether this node is the workflow's way in and out. Default `false`. Turning it on gives it an `input` port and an `output` port. |
| `schedules` | When this node starts on its own: a list of at most one schedule. A schedule has a `name` (lowercase letters, digits, `-` and `_`, unique in the workflow), a `repeat` (`quarter-hour`, `hour`, `day`, `weekday`, `week` or `month`), a `timezone` such as `America/Los_Angeles`, an optional `message`, and `enabled` (default `true`). A `day`, `weekday`, `week` or `month` schedule has `at`, a 24-hour time such as `"07:00"`. A `week` schedule has `on`, a weekday such as `monday`, and a `month` schedule has `on`, a day from 1 to 28. An `hour`, `day`, `week` or `month` schedule may have `every`, from 1 (the default) to 10, to fire on every second, third, and so on, and then has `starting`, the date counting starts from. An `hour` schedule whose `every` is more than 1 also has `at`: its first firing on `starting`. See [Running on a schedule](#running-on-a-schedule). |
| `publishes` | Whether this node publishes files, shown as **Publishes files** in the editor: `true` or `false`. A node that publishes raises the event `publish` each time it runs and its work succeeds, whether or not its files changed. Default `false`. See [Publishing files](#publishing-files). |
| `uses_files_from` | The names of nodes whose published files this node reads, shown as **Uses files from** in the editor. Each must be a node whose `publishes` is `true`, other than this node, and outside its own background run. Reading wakes nothing. Default none. |
| `listens_to` | The events of other nodes this node listens to, each `<node>:<event>` such as `research:publish`, shown as **Listens to** in the editor. When one is raised, the node takes a turn in every chat. Each must name an event that node raises, not this node's own, and not one from its own background run. A node listening to `<node>:publish` must also list `<node>` in `uses_files_from`. Default none. |
| `prompt` | The complete prompt for an agent node. Function nodes need none. |

You do not declare a node's other ports. **An edge carries a name, and that name
is the port at both of its ends** — so a node's ports are the names of the edges
that reach it. Two edges leaving one node under the same name are one output
port, and the message is copied to every destination: that is fan-out. Two edges
arriving under *different* names are two input ports, and the node waits for
both. Two edges arriving under the *same* name are one port fed from two places,
and whichever arrives first fires the node — which is also how feedback closes a
loop without adding a port the first pass would wait on forever.

An edge's name follows the same rule as a node's name: lowercase letters,
digits, `-` and `_`, starting with a letter or digit, at most 64 characters.
Use `plan-budget`, not `plan budget`. A workflow file with an edge name outside
the rule still opens in the editor, and a run is refused with a message that
names the edge.

**A workflow's interface is its interactive nodes, and nothing else.** You never
declare a port. Every port that is not an edge is one of the two `can_interact`
opens: `input`, where everything from outside arrives, and `output`, which is
what leaves. A worker node has neither, so its answer has nowhere to go but back
into the workflow — which is what makes "what reaches the outside" a question
with one answer instead of a rule about which dangling port counts.

**Every workflow needs at least one interactive node**, and one without any is
refused: nothing can reach it, and nothing it produces can leave. A graph like
that still fires — it would just run and tell nobody anything, which is why it is
reported rather than left to be discovered. In the editor the first task you add
is interactive for this reason; tasks after it are workers until you say
otherwise.

Those two ports are deliberately not called chat ports. What arrives on `input`
may be somebody typing in the browser or a message from a chat service. The node
cannot tell which, and does not need to.

```yaml
edges:
- from: researcher:draft
  to: critic:draft
- from: researcher:draft
  to: scorer:draft
```

### Function nodes

A **function node** runs a Python function from its own workspace — one you
wrote, or had a coding agent write. It imports nothing from this project:

```yaml
name: scorer
kind: function
entrypoint: fn/score.py:score
inputs: [draft]
outputs: [score]
```

```python
def score(inputs):
    """inputs maps each port to a list of envelopes."""
    return {"score": str(len(inputs["draft"][0]["text"]))}
```

Return a dict keyed by output port, or — for a node with exactly one output
port — the value on its own. Anything that is not a string is written as JSON.

Calling a tool is not a kind of node — it is something an agent decides to do
inside its turn, and the tools it may use are its `allowed_tools` config.

<!--
The workflow document supersedes the former graph.json, nodes/, prompts/, and
defaults.json layout. The runtime workspace section below remains applicable.
-->

<!-- legacy examples retained below temporarily -->
<!--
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
| `idle_timeout_minutes` | How many whole minutes a chat waits for its user before it is suspended, from 1 to 60. Default 5. |
| `suspended_timeout_minutes` | How many whole minutes a suspended chat waits for its user before it is ended, from 60 to 300. Default 90. |
| `max_saved_conversations` | How many suspended and ended conversations are kept, from 1 to 256. Default 64. |
| `egress_allowlist` | Host patterns this workflow's nodes may reach through the managed proxy, on top of the ones semagentic always allows. Empty by default, which narrows nothing. |

### nodes/&lt;name&gt;.json

| Key | Meaning |
| --- | --- |
| `kind` | `agent` (default) or `function`. |
| `description` | What this node is for. |
| `config` | Settings for this node only — any key from the settings table below. |
| `entrypoint` | A function node's `<path in its workspace>:<callable>`. |
| `can_interact` | Whether this node is the workflow's way in and out. Default `false`; turning it on gives it an `input` port and an `output` port. |

An **agent node** runs the agent loop and produces its outputs with the `Emit`
tool. Its prompt is required: a node's prompt is the whole of its instruction,
so there is nothing to fall back on.

```json
{
  "kind": "agent",
  "description": "drafts the section",
  "inputs": ["brief"],
  "outputs": [{"name": "draft", "description": "the section text"}],
  "config": {"model": "claude-opus-5-5", "permissions": "auto"}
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
# <project>/.semagentic/conv/<id>/mount/scorer/fn/score.py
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
-->

### Inside a node's workspace

```
mount/<name>/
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

### Giving a node code and data to run

A node's workspace starts empty. When a node needs files prepared in advance —
a script it runs, a dataset it reads, a template it fills in — put them in
`<project>/sources/<node name>/`. Saving a graph creates that folder for
every node in it, so it is already there waiting.

The node sees the folder as `/src`, and it is read-only: the node can read and
run what is there, and cannot change it. Anything it needs to write goes in its
own workspace. One folder serves every run of the node, which is why nothing is
copied and why the node may not write it — two conversations can be running the
same node at once.

An empty folder is not given to the node at all, so a node with no files has no
`/src`, and nothing in its prompt mentions one. Put a file in and it appears the
next time that node starts; a file dropped in while a node is mid-conversation
appears when it next starts, not immediately.

`/src` is keyed on the node's name, so renaming a node moves its folder along
with it. Removing a node leaves the folder alone and tells you where it is —
those are your files, not the system's.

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

The editor lists these under **Actions allowed** by a label of their own. A task's
activity, `allowed_tools`, and the permission rules use the tool's name.

| Action | Tool |
| --- | --- |
| Run shell commands | `Bash` |
| Read files | `Read` |
| Write files | `Write` |
| Change files | `Edit` |
| List files in folder | `Ls` |
| Find files | `Glob` |
| Search content in files | `Grep` |
| Keep to-do list | `TodoWrite` |
| Search web | `WebSearch` |
| Fetch web page content | `WebFetch` |

The tools of an [MCP server](#mcp-servers) run there too. Each is named
`mcp__<server>__<tool>`.

`WebFetch` returns an HTML page as its readable text: the title, headings,
paragraphs, list items and table rows, without scripts, styles, markup or link
addresses. Other content types are returned as they arrive. The `max_bytes`
limit applies to the text.

`allowed_tools` and `disallowed_tools` in a node's config narrow that list for
one node, and narrowing it matters: a node handed tools its job has no use for
can wander into them. A node that only talks to other nodes wants
`allowed_tools: []`.

The grant is enforced, not just advertised. A model can name a tool it was never
offered, so a call to one it does not have comes back as a tool error saying
which tools it does have. That fails the call, not the turn and not the
conversation — the node can carry on and still answer.

Leaving `allowed_tools` unset gives a node every tool. `[]` gives it none.

`Emit` is a name on the list like any other. A node that has to answer needs
`Emit` written into its `allowed_tools`, and a list that leaves it out describes
a node that runs, ends its turn and delivers nothing — every firing, with no
error anywhere. `graph check` reports that before you run it:

```text
task 'operator': 'allowed_tools' does not include 'Emit', so it cannot produce
anything on triage, output. Add 'Emit', or remove 'allowed_tools' to give it
every tool
```

The editor does not put `Emit` in the tool picker, because answering is not one
of the choices an author makes — but it does write `Emit` into the list it
saves, so the file still says exactly what the node may call.

`WebSearch` takes `engine=auto` by default and tries Parallel, then Brave, then
Tavily, then SerpAPI, skipping any whose key is not in the keychain. A node can
instead name one engine with `engine=parallel`, `brave`, `tavily` or `serpapi`;
that engine is the only one tried, and a missing key for it is an error. The
result names the engine that answered. Parallel results put the page's publish
date, when it has one, in front of the snippet:

```text
Source: Parallel (web search)

1. Title (https://example.com)
  [2026-09-28] Snippet text...

2. Another Title (https://example.org)
  Snippet text...
```

### The server, and the address it prints

Serving is all this process does, so listening is what it does when asked for
nothing else: `--listen` says where, not whether.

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
supervisor ends the running session too.

**q** stops it, as does Ctrl-C and the SIGTERM a service manager sends. The key
is offered only when the supervisor was started in a terminal — with its input
piped or under a service manager the line says `press Ctrl-C to stop`, and the
signals are the way. All three ask for the same thing, so the shutdown below is
the same shutdown whichever you use. A turn already
running is allowed to finish first — the client sees the rest of it, and is then
told the server is shutting down. After that the supervisor stops what it
started, in order: the agent, then its access to your keys, then the gateway,
then the egress proxy container.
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

VS Code Remote may forward that remote port to a different available port on
your local machine, such as `localhost:8081`. Open the rewritten URL VS Code
offers: it still reaches the supervisor on its remote loopback port.

The CLI in this tree always starts a supervisor of its own, so the client that
connects to a server is the browser editor below.

### The workflow editor

Open the URL the supervisor printed. That is the whole of the setup — the page
is served by the supervisor itself, on the same port that carries the session,
and the token on the end of the URL is what admits it. Opening `127.0.0.1:8080`
without the token loads the page and then says what is missing, because a
connection without it is refused.

**The first thing the page does is connect**, and the editor behind it is
covered until that has worked. If this host's keychain is locked, the cover is
where the passphrase is asked for: the gateway and the relay are the processes
that open the store, and neither has a terminal to ask on. It is forwarded to
both and kept nowhere, and
a mistyped one is asked again — three tries, on the connection already open, so
a locked keychain never costs you the session. A supervisor that has stopped,
or a page with no token, says so in the same place.

**Once per server, not once per session.** The gateway and the relay hold the
unlocked store and are started with the server rather than with each client, so
a second session against a running supervisor is not asked again, and neither is
**Start workflow**. Restarting the supervisor locks it again, because that is a
new gateway and a new relay with a store neither has opened. If the relay alone
stopped and was restarted, the next page to connect, or the next **Start
workflow**, asks once more.

Workflow conversations write audit logs only when `audit_mode: true`. The setting
defaults to false, so no conversation audit file is created otherwise.

#### Tasks

A workflow is a graph of tasks, and one task is one agent node: its own name,
its own prompt, its own model, its own workspace. **Add task** makes one and
puts the cursor in its title with the placeholder selected, so the next thing
you type is what the task is called. Beside the title is the node name — the
task's name in lowercase with dashes — and that name is the node's identity: it
names the task's entry in `workflow.yaml`, its workspace folder under the
execution's `mount/`, and both ends of every edge.

It follows the task's name, before and after the first save: renaming a task to
**Chat** makes it the node `chat`, and once the task has been saved the rename
moves its entry in `workflow.yaml` and its current execution's `mount/` folder
with it, so the state the task kept from its last run is still its own. Tasks
that depend on a renamed one are rewired as it is renamed.

A rename is refused, with the old name left in place, if another task is already
called that, or if a folder under an execution's `mount/` is. Deleting a task
leaves its workspace behind on purpose, so that second case is usually the
leftovers of a task you deleted.

Each task has these tabs:

| | |
| --- | --- |
| **Agent** | The model and the limits it runs under, the system prompt, the tools this task may call, and the tasks it depends on. |
| **Graph** | A read-only drawing of the dependencies, top-down. Clicking a node selects that task. There is nothing to draw on: an edge is added by naming a task in **Depends on**. |
| **Test** | Runs this one task as a session, and chats with it. |

On the Agent tab, **Model** opens a menu in three parts:

- **Recent** — the last three ids this install has run, whatever they were. An
  id you type once is offered from then on, in any tab, because the supervisor
  remembers what it was asked to run rather than the browser doing it. The trash
  button beside a row drops it; only these rows have one, since the rest are not
  a list of what ran.
  The browser refreshes Recent after both browser and channel passes, when a
  chat ends or is removed, and when the workflow is stopped.
- **A section per provider** — **OpenAI** and **Anthropic**, the hosted ids in
  the project's [known models list](#the-known-models-list). Picking one still
  needs that provider's key.
- **Another id…** — for anything neither list has, which on a machine serving
  its own models is most of them. It opens two controls: an **engine** — `vllm`,
  `ollama`, or `<none>` — and a box for the model name. The engine
  becomes the id's prefix, so `vllm` and `nvidia/Qwen3.6-35B-A3B-NVFP4` compose
  `vllm/nvidia/Qwen3.6-35B-A3B-NVFP4`; `<none>` adds no prefix, which is how a
  bare `ollama pull` tag such as `codellama:13b` is typed. Below them is a third
  box, the **address** this model is served at — one machine may serve several
  models on several ports, so every local model names its own. It is filled in
  with the last address you typed for a local model (`http://localhost:8000/v1`
  until you type one) under every engine, `<none>` included, so the usual one is
  never typed. Clear it for a model that
  is not served here: empty means the provider's own address, which is what a
  hosted id typed under `<none>` wants.

  The id is built as you type and shown above the controls; **Enter** closes
  them. Opening the helper on an id already set puts its halves back in the
  controls, address included, so an id is edited rather than retyped.

  Changing the engine clears the name and resets the address. Both belong to
  the engine serving the model: carrying a name over composes something like
  `vllm/gpt-5.6-luna` — two halves each right once, an id that looks typed and
  is served nowhere — and carrying a port over sends the new engine's id to the
  old engine's server. The task keeps the model it had until a name is typed
  for the new engine.

There is no curated list of local model ids, because what a machine serves is
whatever was pulled or loaded on it. The menu is a convenience either way: the
prefix is what decides the provider, so any form in the routing table works
whether or not it appears here.

The address is written into the task, as `base_url` in its node's `config`, so
a graph may hold two tasks on two servers on two ports of the same machine.
Picking a ready-made id out of the menu settles it from the id alone, because a
menu row has nowhere to say a port: a hosted id under a provider section clears
it — a `claude-…` task must not carry a local address — and one under an engine
gets the last address you typed if it has none yet.

Whenever the task's model is served here — an id under an engine, or a bare id
that was given an address — the address is shown in a box under the model, and
you can change it there. A change is written to this task only. The address you
type also becomes what the next local model is filled in with; that default is
remembered by this browser, like the theme, and never changes where an existing
task is dialled.

**Max output tokens** caps one response, and is `max_tokens` in the node's spec.
For a model served by vLLM on this machine, **More options** asks the
server for its context window and shows it, read-only, as **Context window** and
as **Max output tokens**, since a reply may use whatever the prompt leaves.
**History budget** shows the figure the task will use, and you can change it.
While the server is not running, or for an Ollama model, they read *Unknown*.
**Thinking** follows the selected model's capabilities. Claude Opus 5.5 and
Claude Fable 5.1 show a read-only **Adaptive — always on** control. Claude Sonnet 5.5
offers **Adaptive — on** and **Between tools only**; the latter disables up-front
thinking but still permits reasoning between tool calls. Claude Sonnet 5 offers
ordinary off when entered manually. Claude Haiku 4.5 and models without known
thinking capabilities keep the ordinary on/off control. Off is sent as a request
for *none* rather than left unsaid.

Switching models never silently removes a saved thinking setting. If an off
setting or a numeric budget is incompatible with the selected model, the Agent
tab shows a warning and **Use model defaults**. Click it before running to enable
thinking and remove the numeric budget. The same warning appears when opening an
existing task or typing a known model id through **Another id…**. Numeric budgets
remain supported for manual-thinking models; the tab does not expose a budget
editor or an effort control.

**Context** is what happens when a conversation
outgrows the model's window: `compaction` summarises the oldest turns and keeps
the recent ones, which is also what lets an overflow be retried, and `default`
sends the history as it stands and leaves the outcome to the provider.

A task's tools are in two fields. **Actions allowed** holds the built-in tools,
and **MCP tools** holds the tools of [MCP servers](#mcp-servers), drawn with a
box icon. **MCP tools** appears once a server is added. Both left empty give
the task no tool but `Emit`, so it can answer and do nothing else. Each tool
you add is one more it may call. The editor always writes the list, as
`allowed_tools` in the node's spec, under each tool's own name (see
[Tools the model can call](#tools-the-model-can-call)). Hover an action in
the `+` menu for one line on what it does. **Depends on** is authored by
picking a task from the `+` menu and cleared by clicking a tag. The connection's
name is typed in the tag before you press Enter, and it is corrected as you
type: letters are lowercased and lose their accents, and spaces and other
characters become `-`, so "Plan Budget" becomes `plan-budget`.

**Interactive** is `can_interact` in the node's spec, and it makes this task the
workflow's front door. Turning it on opens two ports — `input`, where everything
from outside arrives, and `output`, which is what leaves. Only an interactive
task holds a conversation. Every other task works from its wiring: it is handed
messages on its input ports, does what its prompt says, and emits. Typing at a
non-interactive task in the Test tab is not a chat — it delivers one message on
the port its upstream would have used, so you can see what the task makes of it.

**A task remembers the conversation.** It carries what it has said from one turn
to the next, so a prompt can describe a procedure that takes several — *ask for
the details, wait for them, then file it, then answer* — and the task can
actually carry it out. The memory lasts until the conversation ends: **End this
chat**, and nothing shorter. Closing the tab does not end it, so a reload picks
up where you left off. Every task forgets at that moment, not only the
interactive one.

Each task is also told, every turn, that it will run again whenever a message
reaches one of its ports, and which of its output ports come back to it. So a
task can hand work to another and wait for the answer, rather than guessing at
one because the turn it is in looks like its only chance. You do not have to
describe any of that in a prompt — it comes from the connections you drew.

A task's answer leaves it through the `Emit` tool, on whichever port you name.
The workflow's own output is what its interactive task puts on `output`,
and a task without one is not asked to produce at all.
The system instructions tell a task addressed by a user, including in its Test
tab, to send a reply through `Emit` on an open output port before ending its
turn. Plain assistant text is shown as a note in the full transcript, not
delivered as a reply. Every task answers every message it is given, through
`Emit`, even if only to say it has nothing to add. A task that answers in plain
text, or not at all, is reminded once, and usually answers then. If it still
does not call `Emit`, it is shown as failed with `finished without answering: it
did not call Emit, even after a reminder`. A task whose response reaches its
output limit before it calls `Emit` is not reminded, because the reminder would
be answered under the same limit. It is shown as failed with `finished without
answering: the response reached the output limit of N tokens before it called
Emit`. Raise **Default output tokens** under **More options**. A reasoning model
can spend the whole limit thinking. If no output is produced, the full transcript shows a
no-reply error; the prompt does not guarantee model compliance. A task waiting
on another task may end its turn without sending a status placeholder.

Adding a dependency is two steps: name the task it depends on, then name the
connection. **That second name is the port at both ends**, which is why you are
asked for it rather than having one derived silently — give two connections the
same name and they become one port fed from both places, give them different
names and the task waits for both. A suggestion is filled in so the ordinary case
is a click and Enter.

The ports themselves are never authored. They appear under **Inputs** and
**Outputs** on the Agent tab, each marked `wired` or `open`, and they are read
off the connections every time the page draws them — so renaming a connection
renames the port, and dropping the last connection wearing a name takes the port
with it.

The **Workflow** section of the sidebar holds what is not one task's:
**Settings** has the workflow's name, **Channel**, **Timeouts** (**Idle**
and **Suspended**, side by side), **Saved conversations**, **Tool's
permission** — the permission mode every session starts with (`ask`, `auto` or
`plan`, the same three as `--permissions`) — and the egress allowlist. The two timeouts and Saved conversations
take whole numbers only, each in its own range: Idle from 1 to 60, Suspended
from 60 to 300, and Saved conversations from 1 to 256. A fraction or anything
outside the range puts back the value that was there. A pass ends when no task has anything left to do. Nothing else
ends a loop between tasks: a reviewer that never approves keeps sending work
back until you press **End this chat** or **Stop workflow**, or stop the
server. Which model and
provider a session is actually running is on the chat itself, where it applies.

To use Telegram, create a bot with BotFather and keep its token and bot username.
In **System > Channels**, open **Telegram**. Use **Manage secrets** to set
`TELEGRAM_BOT_TOKEN` to the token. In **Workflow > Settings**, select **Telegram**
as the **Channel** and start the workflow. The token is stored in the project's secret
store, not in the workflow. Until the token is stored, the Telegram option is
unavailable in the Channel menu; hover over it for the reason, or use its setup
button to open **System > Channels > Telegram**. Once Manage secrets closes,
the picker refreshes. A workflow
already set to Telegram keeps that selection visible if the token is removed.
The workflow saves only `input: telegram`.
The install creates Telegram's channel configuration on the first invite or
when a Telegram-bound workflow starts; opening the Channels page does not
create it. The passphrase you gave when the page connected also unlocked the
relay, so starting a Telegram workflow does not ask for it again. The relay runs
for as long as the server does, but the channel connects only while a
Telegram-bound workflow runs; a Local workflow gives the relay no channel. A missing or
invalid token prevents the relay from connecting; the channel status reports
relay activity, not a separate operator-controlled enable switch. "Plugin
running" means the transport started, not that Telegram has verified the bot
token; missing credentials and connection failures are reported when the
workflow runs.

Each Telegram chat appears in the browser's **Conversations**. Select it to
watch the conversation and the task's live workflow events. This view is read-only
and remains available across browser reconnects. The bot acknowledges an admitted
message when work begins, and says when another message is queued behind an
active pass. A pass can still take time to run. If it completes without an
outward reply, the bot says so instead of remaining silent. The bot shows the
model's Markdown as Telegram formatting: bold, italics, inline code, code
blocks, links and lists. A long reply is split into several messages. The interactive
task must use `Emit` on its open `output` port to send a substantive answer.
Telegram has no way to end a chat, so the server suspends one when no new
message has arrived for the workflow's **Idle** timeout (five minutes unless
you set another) after its last pass finished. Suspending stops the chat's
containers and keeps what each task remembers. A chat is never suspended while a
pass is running or a message is queued. The bot sends nothing when it suspends a
chat. The person's next message resumes it: the chat carries on with its earlier
messages remembered, under the workflow as it is saved now. A task removed from
the workflow since loses what it remembered. The suspended chat stays in
Conversations, marked *suspended*, and resuming it continues the same entry.
A suspended chat whose person has not written again within the workflow's
**Suspended** timeout (90 minutes unless you set another) is ended. Their next
message starts a new conversation that remembers nothing of the old one, so a
chat that is never closed does not grow without end. The bot sends nothing when
it ends a chat.
**Stop workflow** and stopping the server suspend every Telegram conversation as
well, cutting off any pass or queued message still running. A suspended chat
survives a server restart. Suspended chats count toward the workflow's **Saved
conversations**; past that, the least recently active one is deleted, and its
person's next message starts a conversation with no memory of the last one.
With **Audit mode** off, no per-conversation audit log is written. Turn on
Audit mode before a run if you need a retained trace in the configured log
directory.

**Who can use this bot**, on each channel's page, decides who may drive the
workflow through that channel.

| Choice | Who is admitted | Default for |
| --- | --- | --- |
| **Invited users only** | People who redeemed an invite you created. Anyone else is told they are not allowed. | Telegram |
| **Anyone who can message it** | Everyone who can reach the bot. No invite is needed, and the invite controls are hidden. | Discord, Slack |

The defaults differ because the services do. Anyone who learns a Telegram
bot's username can message it. A Discord bot is reached only through a server
it was added to, and you decide who may add it: with **Public Bot** turned off
in the Discord Developer Portal, only you can. A Slack app is reached only from
the workspace it is installed in, and from Slack Connect channels shared with
that workspace that the app has been added to.

Every admitted message runs the workflow on your model and tool keys, and
every conversation starts containers on your machine. Nothing limits how many
conversations run at once. Choose **Anyone** only for a bot you mean to be
public. A change applies to the next message, with no restart. The choice is
stored in the project's channel configuration, not in the workflow, so a
workflow file you receive cannot open your bot.

**Rendering mode**, on each channel's page, decides how the workflow's tasks
show maps, charts and other visuals. Some tools can return the same visual two
ways: as an interactive HTML view, or as a static image. The Mapbox server's
`render_map_tool` and `static_map_image_tool` are one such pair. The mode tells
every task which kind to make, so a task can be given all of a server's tools
and still pick the right one.

| Choice | What tasks are told | Default for |
| --- | --- | --- |
| **Static images** | Make a static image. | Telegram, Discord, Slack |
| **HTML** | Make an interactive view. Telegram, Discord and Slack show it as plain text. | Local |

**Local**, the chat in the browser client, uses **HTML** and has no setting.
The browser supports read-only Mapbox MCP Apps; other maps and charts use
static images. Telegram, Discord and Slack still default to **Static images**.
The mode is added to each task's system prompt when the task starts, so a
change reaches a task the next time it starts. A task already running in a
conversation keeps the mode it started with. Like admission, the choice is
stored in the project's channel configuration, not in the workflow.

With **Static images**, a map or chart a tool returns is shown as a picture:
in the chat on the editor page, and as a photo in Telegram, Discord or Slack, sent
after the text of the message. A task shows an image only by attaching it to a
message it sends, which it is told how to do when a tool hands it one. Images
are PNG, JPEG, WebP or GIF of up to 10 MB. SVG is not shown, because it can
carry script. Each image is kept once in the conversation's folder, under
`media/`, and goes when the conversation is deleted. A task passing an image on
to another task passes a reference to that one copy. The editor's test of a
single task shows no images.

With **HTML**, a Mapbox `render_map_tool` result has an **Open interactive map**
button beside the tool result in the browser conversation. Open it to pan and
zoom; **Close interactive map** releases the running map. Maps are not started
automatically when a conversation is opened. The single-task Test view can
also display the map while the server retains that Test session.

Review and approve the Mapbox MCP server again if it was approved before its
UI metadata was supported. Starting a new node picks up the local HTML mode.
An old result whose server configuration or approval changed must be regenerated.
Referenced map data is saved with the conversation, so temporary MCP data need
not survive a reload. A snapshot accepts at most 16 resources and 4 MiB of data;
an unavailable, expired or oversized resource is reported beside the result.
The app HTML is fetched on demand, is limited to 1 MiB, and is not saved in the
conversation or sent to the model.

The map runs in an isolated frame. It can read its saved map resources but
cannot call tools or access the editor's credentials. The browser downloads
Mapbox scripts, styles and tiles directly from `api.mapbox.com` and can contact
`events.mapbox.com`; these browser requests do not pass through the agent's
egress proxy. Mapbox's browser-visible public token is used by the map, not
the editor's connection token. Custom Mapbox API origins and arbitrary HTML
applications are not supported. Place photos that were not included in the
saved resources are unavailable. Telegram, Discord and Slack do not host these apps,
even when their rendering setting is changed to HTML.

With **Invited users only**, each participant needs an invite.
For each one, optionally enter a name or unit as an invite label and
press **Create invite**. Share the displayed `/start CODE` command privately
and tell them the bot's username, so they can open that bot in Telegram and
send the command to it. The code is shown once, expires after seven days and
can be redeemed once. They do not need to give you their Telegram user ID or
phone number first: redemption records their numeric Telegram sender ID in
the channel's allowed-user list. The label is for the operator; it does not
restrict who may redeem the code. Treat the code as a bearer grant, send a
different one to each person, and use **Refresh channel and allowed users**
to see who has joined. Invite creation works before the workflow starts.
Leaving the Telegram page clears the displayed code;
it cannot be retrieved later. A person who already has a known numeric Telegram user
ID can also be listed directly in the project's channel configuration.

To use Discord, create an application in the Discord Developer Portal, add a
bot to it and copy the bot's token. The bot needs no privileged intents. Add the
bot to a server that your participants are in: Discord lets a person message a
bot directly only when they share a server with it. In **System > Channels**,
open **Discord** and use **Manage secrets** to set `DISCORD_BOT_TOKEN`. In
**Workflow > Settings**, select **Discord** as the **Channel** and start the workflow. The
workflow saves only `input: discord`.

Discord works as Telegram does, with these differences:

- **Direct messages and mentions.** The bot answers a person who messages it
  directly. In a server it answers a message that mentions it with `@`, or that
  replies to one of its messages, and it answers as a reply to that message. It
  ignores every other message in a server. Mention the bot itself: Discord
  also offers a role with the bot's name, and the bot does not see a mention of
  that role.
- **Conversations.** Each person's direct messages are one conversation. A
  server channel is one conversation too, shared by everyone who mentions the
  bot there, so they share what the workflow remembers.
- **Anyone can use the bot unless you change it.** Discord starts as **Anyone
  who can message it**: every member of a server the bot is in can message it
  or mention it. Set **Who can use this bot** to **Invited users only** to
  require an invite.
- **A server channel is public.** Every member of the channel can read the
  answers, whoever asked. Keep a workflow that answers from private data to
  direct messages.
- **Invites**, when they are required. The participant sends the `/start CODE`
  command to the bot as a direct message. Redemption records their numeric
  Discord user ID, and it covers direct messages and every server the bot is
  in. Someone who mentions the bot without an invite is told they are not
  allowed.
- **Status.** *Running* means Discord accepted the bot token. A token Discord
  rejects shows `Discord rejected the bot token`, and the channel stays stopped
  until you correct the token and start the workflow again. A connection that
  drops shows the reason while the relay retries.
- **Messages sent while the workflow is stopped are lost.** Discord does not
  keep them for the bot. Telegram keeps a stopped bot's messages for about a
  day and delivers them when the workflow runs again.
- **Replies.** Discord renders the model's Markdown itself, except tables. A
  table is sent as a code block with its columns lined up. A reply longer than
  2000 characters is split into several messages, and a code block that crosses
  a split is closed and reopened. A reply cannot mention `@everyone`, a role or
  a person, whatever the model wrote.
- **Egress.** The relay reaches `discord.com`, `gateway.discord.gg` and
  `*.discord.gg`. An organization's proxy must allow them.

To use Slack, create an app at [api.slack.com/apps](https://api.slack.com/apps)
and set it up there:

1. Under **Socket Mode**, turn Socket Mode on. Slack has you create an
   app-level token with the `connections:write` scope. Copy it. It starts with
   `xapp-`.
2. Under **Event Subscriptions**, subscribe to the bot events `message.im` and
   `app_mention`. Socket Mode needs no request URL.
3. Under **App Home**, turn on the **Messages Tab** and allow users to send
   messages from it. Without this, nobody can message the app directly.
4. Under **OAuth & Permissions**, give the bot the scopes `chat:write`,
   `files:write`, `im:history` and `app_mentions:read`. Add `users:read` and
   `channels:read` too, so conversations are listed by name. Install the app
   to your workspace and copy the **Bot User OAuth Token**. It starts with
   `xoxb-`.

In **System > Channels**, open **Slack** and use **Manage secrets** to set
`SLACK_BOT_TOKEN` to the bot token and `SLACK_APP_TOKEN` to the app-level
token. In **Workflow > Settings**, select **Slack** as the **Channel** and start
the workflow. The workflow saves only `input: slack`.

Slack works as Discord does, with these differences:

- **Direct messages and mentions.** The app answers a person who messages it
  directly. In a channel it answers a message that mentions it with `@`, and it
  answers in that message's thread. A mention written inside a thread is
  answered in that thread. Add the app to a channel before mentioning it there.
- **Conversations.** A channel is one conversation, threads included, shared by
  everyone who mentions the app there.
- **Anyone can use the app unless you change it.** Slack starts as **Anyone who
  can message it**: every member of the workspace can message it.
- **Invites**, when they are required. The participant sends the `/start CODE`
  command to the app as a direct message, with a space before the `/`. Slack
  takes a message that starts with `/` for a command and does not send it.
  Redemption records their Slack member ID, such as `U0123ABCD`.
- **Status.** *Running* means Slack accepted both tokens and opened the
  connection. A token Slack refuses shows which token it was, such as
  `Slack refused the bot token (invalid_auth)`. Turning Socket Mode off in the
  app's settings shows `Socket Mode is turned off for this Slack app`. Either
  way the channel stays stopped until you fix it and start the workflow again.
- **Names.** Slack is asked for each person's and channel's name, which needs
  the `users:read` and `channels:read` scopes. A private channel's name also
  needs `groups:read`. Without them, rows show no name.
- **Replies.** Slack renders the model's Markdown, tables included. A reply
  longer than 12,000 characters is split into several messages. A reply cannot
  notify `@channel`, `@here`, `@everyone`, a user group or a person, whatever
  the model wrote. Images are uploaded as files after the text, in the same
  thread.
- **Egress.** The relay reaches `slack.com` and `*.slack.com`. An
  organization's proxy must allow them.

**Conversations** holds every conversation, whether it came from **Begin chat**
or from a channel. Running ones are listed first, marked *working* while a pass
runs and *waiting* while the chat waits for its next message. Several can run
at once. A conversation that is not running is either *suspended* or *ended*:

- **Suspended** carries on when its person writes again. Any chat, browser or
  channel, is suspended when it has gone quiet for the workflow's **Idle**
  timeout. **Stop workflow**, which is available at any time, and stopping
  the server suspend every running conversation too. A pass still running is
  stopped at once rather than finished. The chat keeps what was said before
  that pass, but not the reply that was cut short. A suspended browser chat
  is picked up from its prompt box, once the workflow is running.
- **Ended** is a chat you ended with **End this chat**, or any chat that
  stayed suspended for the workflow's **Suspended** timeout. It is kept, but
  opens read-only and takes no more prompts. **Begin chat** starts a new
  browser chat, and a channel user's next message starts a new conversation.
  A chat service has no way to end a chat, so **End this chat** on a Discord,
  Slack or Telegram conversation is how you start one afresh: what the workflow
  remembered of it is not carried into the next. The person is not told.

Suspended and ended conversations are listed below the running ones, most
recently active first.

A row says which conversation it is and what was said in it. A browser chat is
listed by its first prompt. A channel conversation is listed by its name and
its latest message, so its row changes as the conversation goes on. The name
depends on where the conversation is:

- **One person.** A Discord or Slack direct message or a private Telegram chat
  is named after the person.
- **Several people.** A Discord server channel or a Slack channel is named
  after the channel, such as `#general`. A Telegram group is named by its title. The row also names who
  sent the latest message, as in `#general · Ada: what is the score?`.

Discord and Slack are asked for a channel's name. If they do not give one, the
row shows the latest sender's name instead.

An open chat shows its status in its lower right corner,
in the same words as its row in the list. The copy button in a chat's corner puts the whole
exchange on the clipboard: what was asked and what each task answered, without
the tool calls in between.

The server keeps every suspended and ended conversation on disk, whole: its
transcript, what each task remembers, and every file a task wrote in its
workspace. That is what lets a suspended one carry on, and lets both be listed
again after a restart, in any browser, at any address. They are kept up to the
workflow's **Saved conversations**, 64 unless you set another. Past that, the
least recently active is deleted, folder and all. **Audit mode** decides what
happens then: with it on, the deleted conversation's folder is kept for review
instead, along with its audit log in the log directory, but it is no longer
listed.

Conversations can be opened at any time. **Begin chat** appears only while the
workflow is running. The prompt box in a chat can be dragged taller, and a task
can still be tested on its own from its Test tab. A prompt sent while the chat
is working is queued, as a channel message is, and runs after the current work
finishes. It does not reach a task in the middle of that work.

A job's chat has a **conversation** toggle in the corner. On, the screen shows
only what was asked and what a task put on a communication port — the exchange a
caller would see. Off, it shows everything the run did: every tool call, every
`Emit` and how many bytes it wrote, and each task thinking aloud. It hides
nothing from the record, so a run copied while the toggle is on is still the
whole run, and turning it back off brings the working back as it was.

#### Running on a schedule

A task can start on its own at set times, while the rest of the workflow keeps
answering chats. A workflow that does periodic research in the background and
answers users from the results is built this way. A task's schedules are on the
**Schedule** tab of its page, beside **Test**, on any channel.

**A schedule starts one task, and the tasks connected to it.** That task and
every task joined to it by connections, in either direction, run together as a
background run. The rest of the workflow serves conversations. The two parts
share no connection, so they never send each other messages. A background run
is not part of any conversation: a Discord workflow with chats in five servers
still runs each schedule once per firing.

**Background tasks share what they find by publishing files.** Conversation
tasks use those files when they need them. A task that listens to the
background task's `publish` event also takes a turn in every chat each time
new files are published. See
[Publishing files](#publishing-files).

A schedule fires from inside the running server, not from the system's cron.
It fires only while the server is up and the workflow is ready. The sidebar's
**Start workflow** button activates the workflow, making it ready to receive
schedule triggers; activation does not start a run. **Stop workflow**
deactivates the workflow and disarms its schedules.

To set one up:

1. Add the task the schedule starts. Write its prompt as the whole job. It has
   no connections into it, and it is not interactive. Connect it to the other
   tasks of the background job, if it has any.
2. Grant the tools the job needs. Nobody is there to approve a tool call, so
   every task in a background run approves automatically, whatever **Tool's
   permission** says. That setting applies to conversations only.
3. Open that task's **Schedule** tab and press **Add schedule**. The schedule
   starts the task whose tab it is on. Adding it turns the task's **Interactive**
   setting to **No**, and the setting stays greyed out while the task has any
   schedules. A workflow file that gives a scheduled task `can_interact: true`
   is opened with it turned off. After **Every**, choose how often it repeats:
   every day, weekday, week, month, hour or 15 minutes. For hours, days, weeks
   and months, the number before it skips: **Every 2 weeks** fires every other
   week. It then asks for **starting**, the first day it may fire, and counts
   from there. **Every 3 hours** also asks for **at**, its first firing on that
   day, and fires every three hours after it. A weekly schedule asks for the weekday, and a monthly one for the day,
   from 1 to 28 so that every month has it. Click the time to choose the hour,
   minute and AM/PM. Changes apply immediately; click outside the picker or
   press Escape to close it.
   The card shows the next start time and repeat pattern, or why it cannot be scheduled.
4. Choose a time zone using the searchable drop-down, or enter a full IANA time
   zone name directly. New schedules use your browser's time zone. Times are
   local to the zone you choose. Labels include its standard UTC offset, such
   as **(UTC-08:00) America/Los_Angeles**. This offset excludes daylight saving;
   scheduled times still follow the zone's daylight-saving rules automatically.
5. On each background task whose files conversations should use, set
   **Publishes files** to **Yes**. This also adds **Read files**, **Write
   files** and **List files in folder** under **Actions allowed**, since the task
   writes what it publishes as files.
6. On each conversation task that should read the results, click `+` under
   **Uses files from** and pick the background task. This also adds **Read
   files** and **List files in folder** under **Actions allowed**. To also have it take a
   turn in every chat when new results are published, click `+` under
   **Listens to** and pick the background task's `publish`. See
   [Publishing files](#publishing-files).
7. Press **Start workflow** in the sidebar to put the workflow in its ready state.
   **Start now** on a schedule starts a background run immediately; it is not a
   dry run, it publishes like any other run, and it does not change the next
   scheduled time.

Each card's **Enabled / Paused** switch controls automatic runs for that
schedule, without deleting it or affecting the others. **Start now** is available
even for a paused schedule while the workflow is ready. Expand **Message
(optional)** to add instructions sent with each run.
The message box grows and shrinks with its contents, like an agent's system prompt.

**What the task receives.** One line saying which schedule started the run and
when, followed by the schedule's **Message** if it has one.

**Each run is listed under Conversations**, with a clock and the schedule's
name, and it ends when its work does. Nobody can reply to it.

**Only published files carry over between runs.** Each run starts with empty
workspaces and no memory of the last one. A task that publishes can keep what
it found in `/publish`.

**The editor checks the workflow as you edit it.** Each save, every few seconds
after a change, and opening the workflow both ask root for the same check **Start
workflow** makes. When it finds problems, an **Errors** row appears under
**Workflow** in the sidebar with how many, and clicking it lists them; the list follows
your edits while it is open. Each says what to change in the editor. Hover one
to see the check's own wording, which is what the command line prints. A workflow file edited by hand is checked the same way when
the editor opens it, and again when you run it. These are refused with the
reason: a connection into a task that has a schedule, an interactive
task in a background run, two tasks with schedules in one background run, a
task with more than one schedule, two schedules with one name, a **Uses files from** entry that names a task that
publishes nothing, the task itself, or a task in its own background run, a
**Listens to** entry that names an event there is not, an event its task does
not raise, the task's own event, or an event from its own background run, and
listening to a task's `publish` without using its files. Schedules written
under `settings` rather than under a task are refused when the file is read. When
**Start workflow** is refused, the detail panel lists each problem, and the line
above the button says how many and opens that list again. Any other error on
that line is cut to fit; click it to read it in full.

**Missed and skipped firings.** A firing missed while the server was down, the
machine was asleep or the workflow was stopped runs once when the workflow next
runs, if it came due within the last hour. Older ones are recorded as missed.
Runs of one background job never overlap: a firing that comes due while its
last run is going, or still being published, is skipped. A run that takes
longer than 60 minutes is stopped, and publishes nothing.

**Failures.** After three failed runs in a row, the schedule stops firing. Its
card says so, with a **Resume** button. Each card also shows when the schedule
next runs and what became of its last firing.

**Counting weeks.** A schedule that fires every few weeks counts from the
week its **starting** date falls in, Monday first. A weekday in that week that
comes before the date does not fire.

**Daylight saving.** A time that a daylight-saving change skips does not fire
that day, and a time it repeats fires once. Hours are counted on the clock, so
a schedule that fires every few hours has one gap an hour longer or shorter on
the day of a change.

#### Publishing files

A task can publish files for other tasks to use later, in every conversation.
Each time it publishes, it raises the event `publish`, and the tasks listening
to that event take a turn in every chat. The files are what is shared; the
event only says that new ones are there. A workflow that gathers news on a
schedule, posts it in every chat, and answers questions about it later is
built this way:

| Task | Publishes files | Uses files from | Listens to |
| --- | --- | --- | --- |
| Gatherer, on a schedule | **Yes** | none | none |
| Announcer, interactive | **No** | Gatherer | `gatherer:publish` |

A task that only answers questions from the files, and should not post when
new ones arrive, uses the files and listens to nothing.

**Publishes files** is an action, and `publish` is the event it raises. The
event is named by its action: it means the task ran and published its files,
which may be unchanged. Nothing else needs turning on: every task that publishes raises it, and
only the tasks listening to it are woken.

**A task writes what it publishes in `/publish`.** Any task may publish,
whether it runs on a schedule or in a conversation. The folder starts with the
latest version published. A pass is the work one message starts: a chat
message, a schedule firing, or an event. When a pass finishes without an
error, root publishes what is in `/publish` as the next version, if it
changed. Either way, each task in the pass that publishes raises `publish`, so
its listeners hear of every run. When any task in the pass fails, nothing is
published, `/publish` goes back to the latest version, and no event is raised.
A pass that changed nothing makes no new version, so readers keep the files
and the time they were last published.

**Conversations that publish the same task take turns.** Each conversation
writes its own `/publish`. Before each pass, it is brought up to the latest
version. When two conversations publish one after the other, the later version
replaces the earlier one. A task that many chats update at once can lose one
chat's changes this way. Work that gathers on its own is better done by a
background task, which never overlaps itself.

**A task uses another task's files.** Click `+` under **Uses files from** on a
task's **Agent** tab and pick a task that publishes. Every such task is
offered, but never the task itself, and none from its own background run. The
files appear at `/published/<task>/current/`, read-only. Each message the task
is given says when each folder was last published. Using the files wakes
nothing: the task reads them when its own work calls for it. A tag with a
dashed border names a task that no longer publishes; click a tag to stop
using its files.

**A task listens to events.** Click `+` under **Listens to** and pick an event,
shown as the task and the event, such as **Gatherer:publish**. Every event
another task raises is offered, but never the task's own, and none from its
own background run. Picking a `publish` event also adds that task under **Uses
files from**, because the event is about its files. A tag with a dashed border
names an event that is no longer raised; click a tag to stop listening. In the
**Graph** tab, a dashed line with a bolt halfway along it runs from each task
that raises an event to each task that listens to it.

**An event wakes its listeners in every chat.** When an event is raised, root
gives each conversation task listening to it a turn in every chat of the
workflow's input. It is told which event, which task raised it, and when, and
reads the files itself. What it says goes to that chat, as a reply would. When
someone answers, the conversation carries on as usual, with the event in its
history.

- **Telegram, Discord and Slack:** every chat the bot has admitted a message
  from, in a group, a channel or a direct message. A chat whose conversation
  has ended or was deleted is still reached, in a new conversation. A group
  the bot has joined but nobody there has written to is not reached until
  someone does. Nothing is sent while the channel is not running.
- **Local:** the browser conversation that was active most recently and has
  not ended, or a new one when there is none.

A background task that listens reads the files but is not woken: it runs only
on its schedule. A pass that an event started raises no events, so two tasks
that listen to each other cannot keep waking each other. The workflow must be
running.

The **System** section below it holds what is not this workflow's: **Channels**
lists install-level input services, with each channel's configuration and
participants on its own page. **MCP servers** lists the tool servers the
project is configured with, each with its own page for its settings and for
reviewing its tools; see [MCP servers](#mcp-servers). **Settings**
has the history policy, the egress proxy URL, where the log goes and the
autosave interval — all of them written to
`<project>/system/settings.yaml` as you change them. One row in it stays
in this browser instead: the colour **Theme** — `System`, which follows the
device and changes with it while the page is open, or `Light` or `Dark`
outright. It also shows the project folder this supervisor serves,
and holds **Manage secrets** and **Project reset**.

Under those rows is the **Danger Zone**. **Manage secrets** is the dialog
described under [API keys](#api-keys) above. **Project reset** returns the
project to what `semagentic init` made. It deletes `workflow.yaml`, `sources/`
and `system/` — the project's settings, its known models list and the model
ids it remembered — and everything under the project's `.semagentic/` folder:
what each task wrote in its workspace, the conversations, the logs and channel
state. An empty `workflow.yaml`, an empty `sources/` and this build's known
models list are written back, and the settings return to their defaults.

Three things stay. The project's identity stays, and it names the keychain
store, so your stored keys stay reachable. The keychain store itself is outside
the project folder and is not touched. Any file in the project folder that
semagentic did not create stays too: a git repository, a README, your own
notes.

The running server's egress proxy is restarted by the reset, so `proxy/` and
`logs/proxy/` reappear straight away, holding only the proxy's fresh
configuration and new, empty logs. An `egress_proxy_url` that was set is read
when the server starts, so the server keeps using that proxy until it is
restarted.

There is no going back and nothing is backed up first, so it opens a dialog
that wants you to type `yes` — the button in it does nothing until you have.
It is refused while the workflow is running, with `stop the workflow before
resetting the project`: stop the workflow first. It is also refused while a
test session is running, with `end the session before resetting the project`:
end the session first, because a running task's workspace is mounted into its
sandbox.

#### Saving, and what is loaded when you open the page

**Save graph** writes the whole workflow: every task as its
`nodes/<name>.json` and `prompts/<name>.md`, and the dependencies between them
as `graph.json`. It is one act on the graph rather than one per task — a change
to one task is still a changed graph — and the line above the button says what
happened, including why a save was refused. Saving is manual for now; nothing is
written as you type.

Opening the page loads that graph back, so a new tab starts where the last one
left off rather than with an empty canvas. It is read once per page: if the
connection drops and you reconnect, what is on screen is kept rather than being
replaced by what is on disk.

The trash can beside a task's name deletes it at once: its entry in
`workflow.yaml`, including its prompt, and any dependency on it. There is no
confirmation and no undo. What the task wrote in its own workspace is
kept — that is its work rather than its definition, and it stays at
`mount/<name>/`. A task you have never saved has no files yet, so deleting
one is nothing but closing it.

The page saves graph changes in the background. If it could not read the graph
when it connected, it does not save rather than replacing files it never saw.
An agent task without a system prompt remains a draft until its prompt is
written, then the next background save writes the graph.

One thing is not saved yet, because `graph.json` has nowhere to keep it: the
workflow's name. It is the page's until then.

The theme is not saved there either, and not on the supervisor at all: it is
remembered by the browser you chose it in. A theme is a fact about where you are
sitting rather than about the graph, so two machines opening the same graph may
honestly want different ones.

#### Testing a task

**Chat** on the Test tab does two things in order. It saves the graph — the same
write the background saver does, including this task's entry and prompt in
the project's `workflow.yaml` — and then starts a session on that node. It is that way round because a node's prompt
is not a setting a client may send — it lives in a file the node's workspace is
built from — so a test that skipped the write would be a test of a different
agent.

An agent task with no system prompt is refused, for the same reason: its
objective is the whole of its system prompt, and there is no default underneath
it. **Chat** stays pressable anyway and says so when you press it, rather than
sitting greyed out for a reason you would have to go and find.

An interactive task opens an ordinary chat session. Enter sends and Shift+Enter
starts a newline. A non-interactive task first opens a one-message box; sending
it starts the test and delivers that seed on the task's wired input port. Its
result page has no message box: it shows the one firing, then **End this test**
returns to the setup card. Leaving an interactive Test tab and coming back
redraws the conversation from the supervisor's transcript. Under `ask`
permissions, a tool call that mutates something stops the turn and asks in
place, with Approve and Deny.

Each task's Test tab has its own session, status and transcript. Switching to
another task's Test tab neither ends nor shows the first task's test.

The test keeps the task's actual system prompt and ports. It does not run the
other tasks: an emission on a wired port is shown as an `[intended message]` note,
while an emission on the interactive `output` port is shown as the reply.
Every Test chat starts without saved history, and **End this test** removes the
history it created.

Under the message box is what the session is running — the model and its
provider — then what it is doing at the moment, and **End this test**. The state
is only ever here: *thinking*, *session live*, *stopping* are about a
conversation, and there is no conversation to report on anywhere else. What
happens before one exists is said where it can be acted on — the gate says why a
connection was refused or asks for the keychain passphrase, and a save reports
itself under the **Save graph** button.

**End this chat** is the one thing that ends a session. It ends that session and
nothing else: the runtime stops, its transcript goes with it, and the editor
stays exactly where it is — the Test tab goes back to its setup card, ready to
start another. The supervisor keeps serving, so nothing needs restarting and no
new URL is printed. Switching tabs and closing the page do not end a session
either; they leave it running.

Testing a second task ends the first task's session and starts one on the new
node — one supervisor holds one session at a time.

**Changing the model while a chat is running** does not reach it: the model is
the node's own and is read when the session starts. The chat says which model it
is actually running and asks you to test again to apply a change.

There is no `!` shell escape. It would run a command on the supervisor's host
outside the sandbox, which is the thing the sandbox exists to prevent. There is
no command line either — the model, the tools and the permission mode are the
controls above, and the session verbs the CLI spells `/model`, `/tools` and
`/permissions` are what those controls send.

The agent's answers are rendered as Markdown — headings, lists, tables, links,
and fenced code in a block you can scroll — because that is what models tend to
write in. Thinking output stays plain text. Nothing in an answer becomes markup
beyond that: the renderer builds elements rather than HTML, so a page the agent
read cannot put anything of its own into this one, and a link that is not
`http`, `https` or `mailto` is shown as text rather than made clickable.

#### A node from a graph you already have

Adding `?node=<name>` to the page's URL opens it on a node of your real graph
instead of on a task authored here — a way to go straight to one node before
wiring the rest of it in. The graph is loaded either way, so that node is an
ordinary task with its prompt and config in the fields, and editing and saving
it works as it does for any other.

The one task that is not editable is the agent an interactive session runs when
no node was named. No graph holds it — the supervisor builds it — so the Agent
tab says so and a save leaves it alone rather than adding a node you never
authored.

The same happens on a reload. A session belongs to the supervisor and outlives
the page watching it, so a page opened onto a running session takes it up and
replays what it missed, rather than starting a second one.

If the page cannot connect at all, the usual cause is that the supervisor is no
longer running: it stops on Ctrl-C or when its terminal closes, and the next one
mints a **new token**, which makes the URL in an open tab stale. Restart it and
open the URL it prints.

Closing the tab is not ending anything — that session keeps running, and the
next page to open attaches to it. Ending it is the stop button in the chat, and
the supervisor stops serving once it has answered.

## MCP servers

An MCP server is an external tool that can be used by an agent to complete a
task, reached over HTTPS. Adding one
gives your tasks the tools it offers, such as searching a vendor's catalog or
reading a ticket. Set them up under **System → MCP servers** in the editor.

Only remote servers over the protocol's Streamable HTTP transport are
supported. A server that runs as a local program, the older two-endpoint HTTP
transport, and OAuth sign-in are not.

### Adding a server

1. **Add the server.** Give it its URL and a name. The URL must be `https`.
   Plain `http` is accepted only for a server on this machine. The name is
   filled in from the URL as you type it, such as `skiplagged` for
   `https://mcp.skiplagged.com/mcp`, and you can change it. It uses letters,
   digits and `-`, at most 24 characters. It is saved in lowercase and becomes
   part of every tool's name.
2. **Store its API key, if it needs one.** Add the key under **Custom** in
   **Manage secrets**, then enter the secret's name on the server's page. By
   default the key is sent as `Authorization: Bearer <key>`. To send it in a
   different header, enter the header's name under **Secret header**, and the
   key is sent as that header's whole value. For a server that takes its key in
   the URL, such as `https://mcp.liteapi.travel/api/mcp?apiKey=YOUR_API_KEY`,
   enter the URL without the key and the parameter's name, `apiKey`, under
   **Secret parameter**. The key is added to the URL on each request and is
   never stored in it. A URL that already carries that parameter is refused.
   A built-in secret, such as `ANTHROPIC_API_KEY`, cannot be sent to an MCP
   server.
3. **Allow its host.** Add the server's host to the egress allowlist in
   **Workflow → Settings**. It is not added for you. **Allowed hosts**, beside
   the URL on the server's page, opens those settings. A server on this
   machine needs no entry.
4. **Review and approve its tools.** **Review tools** fetches what the server
   offers and shows each tool's name, arguments and description, with any
   Markdown in the description formatted. Settings changed on the page are
   saved first, and a review is refused if they cannot be. A review, and any
   setting typed and not yet saved, stay on the server's page when you leave
   it, until you approve the tools or save the server. A model reads each description as
   part of its instructions, so read them. **Approve** records them. The server's page lists the approved tools from then on, with
   the same names, arguments and descriptions, under **Approved tools**.
   While any server waits to be reviewed, the **MCP servers** row in the
   sidebar shows an eye icon.
5. **Give each task the tools it needs.** Open the task and click `+` under
   **MCP tools**. Each approved server is one row, such as
   `acme (10 tools)`. Picking it opens a second menu of the server's tools.
   Tick the ones the task needs, or **All 10 tools** for every one. Hovering a
   tool shows the first sentence of the description you approved. The menu
   stays open until you click outside it. The task shows one tag for the
   server, such as `acme (3 of 10 tools)`, and clicking the tag removes all of
   them. A server you have not reviewed yet is listed in the `+` menu too, as
   a row that opens its page.

**Remove** on a server's page deletes the server and its approval. It also
takes the server's tools out of every task that had them, so a server added
again later under the same name gives no task its tools until you tick them.

### What approval covers

An approval is for three things together: the server's URL, the secret sent to
it, and the text of every tool it offered when you reviewed it.

- **Change the URL or the secret** and the approval is withdrawn. Review the
  server again.
- **The server changes its tools** and every call to it is refused, with
  `MCP server NAME no longer offers the tools that were approved`. Review the
  server again. The check is made before a conversation's first call to the
  server.
- **A model is shown the text you approved**, not what the server sends later.

An approval belongs to one project on one machine. A project file carries a
server's URL and the name of its secret, and never its tools or its approval,
so a project made from a file starts with every server unapproved.

### What a task can do with a server

- **A task is offered only the MCP tools in its `allowed_tools`.** Ticking a
  tool in the editor writes it there, as `mcp__<server>__<tool>`. Give a task
  only the tools it needs: a tool it does not have is never described to its
  model and cannot be called by it. A task that names none of a server's tools
  is told nothing about that server. A hand-written task with no
  `allowed_tools` at all has every tool, which includes every approved MCP
  tool.
- **A tool the server adds later is not given to any task.** If you approve the
  server again with more tools, a task keeps the ones it had, and its tag
  reads `acme (10 of 11 tools)`. Tick the new tool to give it to the task.
- **Approving a server's tools approves their use.** Under `ask` and `auto` a
  call to an approved tool runs without asking again. Under `plan` it is
  refused: nothing says whether another party's tool changes something, so
  each one is treated as if it does. A task can call only the tools ticked for
  it, so untick a tool that books, pays or deletes for any task that should not
  use it.
- **Only text comes back.** An image, audio or a link in a result is replaced
  with a note that it was left out. A result is cut at 100 KB.

**Everything a task passes to an MCP tool is sent to that server.** A task
that has been misled by something it read can be told to pass along what it can
see. Give MCP tools to a task that has nothing private in its `sources/`, and
send it only what it needs over an edge.

### When a call fails

| Message | What to do |
| --- | --- |
| `'mcp__acme__search' is not one of this node's tools` | The task was not given the tool. Tick it in the server's menu under the task's **MCP tools**. |
| `the secret ACME_API_KEY for MCP server acme is not stored` | Add it under **Custom** in **Manage secrets**. |
| `MCP server acme refused the request (HTTP 401). Check the secret configured for it` | The key is wrong, or the server wants it in another header or in a query parameter. |
| `cannot reach MCP server acme: the proxy refused its host` | Add the host under **Allowed hosts** in **Workflow → Settings**. |
| `mcp.acme.com is not in the workflow's host allowed list` | The same, shown when you review a server before allowing its host. |
| `MCP server acme answered with a redirect` | A redirect is never followed. Enter the URL the server is served from. |
| `MCP server acme no longer offers the tools that were approved` | Review the server again and approve what it offers now. |
| `MCP server acme has changed since it was reviewed` | The server or its settings changed between **Review tools** and **Approve**. Review it again. |
| `MCP server acme speaks protocol version …` | The server is too old or too new for this version. |

## Models and providers

A model id routes to a provider by prefix:

| Prefix | Provider | Credential |
| --- | --- | --- |
| `claude-*` | Anthropic | `anthropic_api_key` |
| `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/…`, `vllm/…` | OpenAI-compatible API | `openai_api_key` |
| `ollama/…`, `qwen*`, `qwq-*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*` | local Ollama | none |
| anything else | local Ollama | none |

Anything unrecognized is treated as a local Ollama tag, which is what makes
`codellama:13b` work without a prefix. Every routed provider is reached at the
node's own `base_url` when it names one; Ollama otherwise uses
`http://localhost:11434`.

The Anthropic default and Opus picker entry are `claude-opus-5-5`. This model
requires always-on adaptive thinking: keep `thinking` enabled and leave
`thinking_budget` unset. Setting a numeric budget or `thinking: false` fails
with `requires always-on adaptive thinking`. Leave `temperature` unset;
custom temperatures fail with `does not support custom temperature`.
Claude Fable 5.1 likewise requires always-on adaptive thinking. Claude Sonnet 5.5
maps `thinking_budget: 0` to `thinking: {type: "between_tools"}`, not fully disabled
thinking, and does not accept a numeric budget. Claude Sonnet 5 permits thinking
off but not a numeric budget. Models with these known
restrictions fail explicitly when given an incompatible setting, even outside
the browser editor. Earlier Claude models that support manual extended thinking still accept
`thinking_budget`, and `thinking: false` sends an explicit disabled setting.

### The known models list

The hosted models the **Model** picker offers come from
`<project>/system/known_models.yaml`. `semagentic init` writes this build's
list there, and the file is yours to edit after that. Add an entry to offer a
new model, and remove one to stop offering it. The editor reads the list when
it connects, so reload the page to see an edit. You do not need to restart the
server.

```yaml
models:
  - provider: Anthropic
    model: claude-opus-5-5
    context_window: 1000000
    max_output_tokens: 128000
    default_output_tokens: 32768
```

| Field | Meaning |
| --- | --- |
| `provider` | The picker section the model is listed under: `OpenAI` or `Anthropic`. The model id's prefix still decides which provider is called. |
| `model` | The model id sent to the provider. |
| `context_window` | Tokens the model accepts in one request. A task that leaves `max_history_chars` unset sizes its history from this. |
| `max_output_tokens` | The most tokens the model can write in one reply. The editor will not accept a larger response budget. |
| `default_output_tokens` | The response budget a task is given when you pick this model. |

The picker lists the entries in file order, so keep each provider's entries
together. An entry with a missing field, or a number that is not a positive
whole number, is skipped. If the file cannot be read as YAML, the picker offers
no hosted models until you fix it. If the file is missing, the server writes
this build's list there again. A model id that is not in the list still works
when you type it. A project reset and `init` on an existing project both
replace the file with this build's list.

### Local models on vLLM

Use a `vllm/` prefix and name the address the server is listening on. Both are the node's, so both go in that node's `config` — which is where the
editor's **Model** picker writes them too:

```json
{"kind": "agent", "prompt": "…", "config": {
  "model": "vllm/Qwen2.5-Coder-32B-Instruct",
  "base_url": "http://localhost:8000/v1"
}}
```

`base_url` is per node deliberately. An engine listens wherever it was started,
so no port can be inferred from a prefix — and a graph may well hold two vLLM
servers on different ports, which one address for the whole install cannot be.

A node that names none gets the provider's own default, which for the
OpenAI-compatible provider is the hosted API. So a `vllm/…` node with no
`base_url` reaches `api.openai.com` rather than your server — name the address.
There is no install-wide setting for it, because a graph may hold two nodes on
two engines on two ports and one value cannot be both. The editor fills a new
node's address box with the last address you typed, but the node's own
`base_url` is what is dialled.

The request is made by the gateway on this machine, so `localhost` means this
machine and not the container. Gateway requests to `localhost` and literal loopback addresses
bypass the egress proxy; all other model hosts, including cloud providers, use
the session proxy and its allowlist.

`sh/serve_qwen3_6_35b.sh` is a worked example of the vLLM side: a `docker run` of
`vllm/vllm-openai` serving an NVFP4 Qwen on port 8000, with the tool-call and
reasoning parsers set.

## Permissions and the workspace

Each node works in a folder of its own,
`<project>/.semagentic/conv/<id>/mount/<name>`, created when that execution
first runs. File tools are confined to it, and paths that resolve outside it are
rejected. Under the `container` backend it is mounted into the sandbox at `/workspace`;
the node is told nothing about where it sits on your disk. The only other host
folder a node can reach is its own `sources/<name>/`, at `/src` and read-only —
see [Giving a node code and data to run](#giving-a-node-code-and-data-to-run).

The directory you started the supervisor from is not a node's workspace, and
there is no way to make it one — nor does it configure anything. Give a node a file by
putting it in that node's folder, or by wiring an edge to one of its input ports.

Two nodes never share a folder, which is what keeps one node out of another's
work. Nothing is deleted when a run ends — apart from the two mailboxes, which
describe one run — so a node's files are still there the next time it runs, and
clearing them out is yours to do.

| Mode | Behavior |
| --- | --- |
| `ask` (default) | Mutating tools — `Write`, `Edit` and `Bash` — pause for approval. Shell commands that look destructive are flagged in the prompt. An MCP tool runs, because approving its server's tools approved it. |
| `auto` | Approve everything. |
| `plan` | Read-only; mutations are refused, and so is every MCP tool. |

## Settings

These are one node's settings — the model, its limits, the tools it may use.
They are resolved in this order, highest first:

1. What the client asked for, for that session or run — the editor's
   **Tool's permission** picker sends exactly this
2. `config` in that node's entry in the project's `workflow.yaml` — where the
   editor's **Model**, **Temperature**, **Actions allowed** and **MCP tools** are written, because those
   are the node's own rather than the run's
3. `defaults` in the project's `workflow.yaml` — what every node starts from
4. Compiled-in defaults

The directory you run the command in decides none of it. A node works in a
folder of its own and cannot see where you launched from, so a settings file
sitting there would configure a node with no access to it.

A node's **prompt** is not one of these. It is not a setting but the node's own
objective. It is stored with the node in `workflow.yaml`, and only that node's
sandbox is ever given it.

API keys are never read from these files.

| Key | Default | Meaning |
| --- | --- | --- |
| `model` | `claude-sonnet-5` | Model id; routes the provider by prefix. |
| `base_url` | *(unset)* | Where the server serving `model` listens, for a model served on this machine. Unset uses the provider's own default. |
| `max_tokens` | `32768` | Max output tokens per turn. |
| `thinking` | `true` | Whether the model may reason before answering. `false` asks the provider for none, rather than leaving it to the model. |
| `permissions` | `ask` | `ask`, `auto`, or `plan`. |
| `thinking_budget` | unset | Extended thinking budget, in tokens. |
| `temperature` | unset | Sampling temperature; unset leaves it to the provider. |
| `max_iterations` | `200` | Tool-call rounds in a single turn before the loop stops. |
| `context_management` | `compaction` | `compaction` summarises old history when it grows too large and retries a context overflow; `default` sends the history as it stands. The former spellings `auto` and `off` are still read as these two. |
| `max_history_messages` | `80` | Messages kept before compaction. |
| `max_history_chars` | unset | Characters of history kept before compaction. Unset sizes it from the model's context window: from the [known models list](#the-known-models-list) for a hosted model, from what the server reports for a local one, and `120000` when neither knows. A number set here is used as given. The task editor shows it under **More options** as **History budget**. |
| `context_overflow_retries` | `2` | Retries after a provider reports context overflow. |
| `allowed_tools` | unset | If set, only these tool names are offered to the model. `[]` offers none. |
| `disallowed_tools` | unset | Tool names withheld from the model. |
| `stream_chunk_timeout_secs` | `120` | Seconds to wait for the next chunk of a stream before giving up. The gateway stops waiting on the provider at the same point, and the task fails with `no response from <url> in <n> s`. A model served on this machine can take minutes to read a long prompt before its first token, so raise it for one. The task editor shows it under **More options** as **Response timeout (seconds)**. |

Example `defaults` in `workflow.yaml`:

```yaml
defaults:
  context_management: compaction
  max_history_messages: 80
  context_overflow_retries: 2
```

## System settings

These are the project's server settings. They live in one file,
`<project>/system/settings.yaml`, and the easiest way to change them is the
**System → Settings** panel in the editor, which writes that file for you.

Nothing here is read from an environment variable. A value in your shell is
ignored, and there is no `.env.local` for settings — the file above is the only
place a setting comes from. Anything the file does not set uses the built-in
default below.

| Key | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `log_path` | a path relative to the project's `.semagentic/` folder or an absolute path | `logs/` | Directory for root-owned per-conversation audit logs, named `<instance-id>_log.jsonl`. |
| `auto_save_interval_seconds` | a positive number of seconds | `5` | How often an open editor checks for changed graph content and saves it. Invalid or non-positive values use the default. |
| `channel_message_max_chars` | a positive whole number | `8000` | The largest message admitted from a configured chat channel into the workflow. Invalid or non-positive values use the default. |
| `audit_mode` | `true`, `false` | `false` | Write a conversation's root-owned audit log, and keep its execution directory and log when it falls past the workflow's `max_saved_conversations` rather than deleting them. When false, no audit log is written. |
| `history_policy` | `compaction`, `default` | `compaction` | What is done with a conversation that outgrows the model's context window. `compaction` summarizes the oldest turns and keeps the recent ones, which is also what lets an overflow be retried; `default` sends the history as it stands and leaves the outcome to the provider. The editor writes this into every task's `context_management` as it saves the graph, so a task already on disk keeps the policy it was saved with until the next save. Anything unrecognized uses `compaction`. |
| `egress_proxy_url` | a proxy URL, e.g. `http://proxy.corp:8080` | empty, meaning run one | An egress proxy this project did **not** start — your organisation's. Setting it stops semagentic starting or configuring one of its own: no proxy container, no session networks, and no allowlist semagentic enforces. Tasks are pointed at this address and what they may reach is whatever that proxy allows, so a workflow's own egress allowlist has no effect while this is set. |
| `secrets_stored` | `true`, `false` | `false` | Whether the OS keychain holds any non-blank secret, as of the last write from **Manage secrets** or the import script. Not a setting you send — the gateway computes it, and the editor reads it to decide whether to ask for the keychain passphrase at all. |

### Where the project lives

The project folder is named on the command line — `semagentic serve DIR`, or the
current folder — and nowhere else. It is deliberately not settable from the
environment: it is what locates the settings file, so anything that could
change it from outside would be choosing which project every other setting is
read from.

### What you cannot configure

Some values are fixed at the version rather than per install: the container
image and CLI, the workspace folder name, the provider base URLs, the address
the tool gateway binds, and whether a log is written at all. They decide things
like whether an agent runs in a container and where your API key is sent, so
they are not left to a file or a variable. They are in `semagentic/constants.py`
if you need to read them.

A task that needs a model at another address sets `base_url` on the task itself,
in **Agent → Model**. That is the level that can differ: one workflow may hold
two tasks on two engines on two ports.

### What a workflow carries instead

These travel with the workflow document, so a workflow you share runs the same
way on somebody else's install. They are in the editor's **Workflow → Settings**
panel.

| Setting | Meaning |
| --- | --- |
| Name, Input, Tool's permission | What the whole workflow runs with. |
| Egress allowlist | The hosts this workflow's tasks may reach through the managed proxy, on top of the ones semagentic always allows. `*` and `?` match, so `*.example.com` covers subdomains, and matching ignores case. An entry is a host: one typed as a URL, or with a path or port, is saved as its host, so `https://mcp.example.com/api/mcp` becomes `mcp.example.com`. What remains must be a host name: letters, digits, `-` and dots, with `*` and `?` as wildcards. Anything else, such as a space, an `_`, or two dots in a row, is marked under the entry when you leave it, and the workflow is not saved until it is fixed. A plain domain also covers its `www.` host: `espn.com` allows `www.espn.com`, but not `site.api.espn.com`. An empty list narrows nothing. One proxy serves the whole install, so the workflow that starts last sets the policy for every workflow then running. Ignored entirely when `egress_proxy_url` names an org proxy; that proxy owns destination policy. |

### Notes

The runtime container passes none of the host environment to the runtime. The only
variables set inside the container are `PYTHONUNBUFFERED=1`,
`PYTHONDONTWRITEBYTECODE=1` and the proxy address in `HTTP_PROXY`/`HTTPS_PROXY`,
and none of the first two is read by this code — they are Python's
own, for a process whose stdout the supervisor reads a line at a time and whose
root filesystem is read-only. The session token is not there either; it arrives in
the `start_session` frame.

API keys are not settings. The names in `.secrets.local` are read from that file
by `tools/import_secrets_to_os_keychain.py` and stored in the OS keychain.
Nothing reads them from the environment at run time, and only the gateway
process reads them from the keychain.

## Logs

With `audit_mode: true`, root writes one audit log per workflow conversation at
`<project>/.semagentic/logs/<id>_log.jsonl`. It routes the child supervisor's
stream and the root-side gateway and child-supervisor frames for that workflow
to the same file, so the complete execution trace is together. `log_path: logs/`
is relative to the project's `.semagentic/` folder. Set an absolute `log_path`, such
as `~/semagentic/logs/`, to place audit logs elsewhere. With audit mode off
(the default), no conversation audit log is created, and a conversation's
execution directory is removed when it falls past the workflow's **Saved
conversations**. With audit mode on, both are retained.

Every entry passes through a redactor first: fields named `token`, `session_token`,
`api_key`, `authorization`, `x-api-key`, `passphrase`, `password` and the like are
replaced with `<redacted>`, so a log handed to someone else carries no credential.

Entries written by the gateway carry a `tag` field naming the conversation they
belong to — the same `<instance-id>` the file is named after. The gateway serves
every conversation at once, and the tag is how its entries reach the right log.

Every log entry carries a `rid`: the number root gave the request that caused
it, whether a message from a channel or a request from the editor page. Rids
count up across the whole project and are never reused, so one number finds
the same request in root's log and in a conversation's. Entries that no request
caused, such as the teardown of a chat that went idle, have none.

To read a log as a spreadsheet, where entries are grouped by `rid`, and each
message's send and receive fold into one row with the time it took:

```bash
python tools/log_to_csv.py logs/<instance-id>_log.jsonl -o session.csv
```

With no log named, it converts the root log of the project in the current
directory.

The `session` column keeps a session's entries grouped when an audit log
contains multiple node sessions. The tool cuts the log into sessions before
grouping, which preserves their order and prevents one session's message from
being folded together with the next one's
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

**`Server error: … (code: …)`** — the server reported an error the editor has
no message of its own for, so it shows the server's words. The code names the
place in the server that raised it; include it when you report the error.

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
`docker build` command in the error.

**A schedule did not fire.** Schedules fire only while the server is up and the
workflow is running. After a restart, someone has to unlock the keychain in the
browser and press **Start workflow** again. The schedule's card on its task's
**Schedule** tab says when it next runs and what became of its last
firing: *missed* if it came due more than an hour before the workflow ran
again, *skipped* if a run was still going, or stopped after three failures in a
row.

**A conversation still reads old published files.** Nothing is published until
every task in the pass finishes without an error, and a pass that changed
nothing publishes nothing. For a background task, the schedule's card shows
why the last run failed, or says **Last run published nothing new** when the
run finished but left `/publish` as it was. A task needs `Write` to put files
there.

**An event reached no chat.** Only chats the bot has admitted a message from
are reached, so someone has to write to the bot from a new group first. The
publishing task must have **Publishes files** on, a conversation task must
list its event under **Listens to** and the task under **Uses files from**, the
workflow must be running, and so must its channel.

**A node cannot reach a host it should be able to.** With the managed proxy,
the running workflow's egress allowlist decides what its nodes may reach. Add
the host under **Workflow → Settings → Egress allowlist**. The proxy writes every
allowed and refused request to `<project>/.semagentic/logs/proxy/access.log`, one line
each, naming the node — a refusal appears there as `TCP_DENIED/403` against the
host that was asked for.

**Everything a node does fails at once, with a proxy error.** The proxy is
configured against the tool gateway's address, and the gateway takes a fresh port
each time it starts. A proxy left over from an earlier run is re-pointed
automatically when the supervisor restarts the gateway; if one is somehow
stranded, `docker rm -f semagentic-proxy-<instance-id>` (the `id` in the
project's `.semagentic/instance.json`) and restart the supervisor.

**`'docker' is not installed`** — install Docker or another container runtime
that provides a `docker` command.

**The model is unreachable with an allowlist set** — the curated baseline
already names the hosted providers, so a workflow's own list does not have to.
If your model is served somewhere else, add that host to the workflow's egress
allowlist. Requests to `localhost` and literal loopback addresses go direct and
need no entry.
