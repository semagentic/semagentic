# Semagentic user's guide

Semagentic lets you build and run AI workflows on your computer. Each project
is a folder containing one workflow. A workflow can be a single task that
answers questions or several tasks that pass work to one another. For each
task, you choose a model, write instructions, and decide which tools it can use.

As the **admin** (also called the **workflow author**), you configure the
workflow in the editor and decide who can use it. **Visitors** are the
people who chat with the running workflow. When you open the Chat viewer
to try your own workflow, you're using it as a visitor.
In some illustrations, chat and memory settings refer to visitors as *users*.

- **New here?** [Install Semagentic](#install), [connect a model](#api-keys),
  then [start your first chat](#start-your-first-chat).
- **Looking for an example?** [Choose a playbook](../../playbook/README.md)
  and import it into a new project.
- **Returning to a project?** [Reopen it](#running) with `semagentic serve`.
- **Sharing a workflow?** Set up the [Chat viewer](#chat-server) or connect
  a [messaging app](#channels).
- **Automating work?** [Run a task on a schedule](#running-on-a-schedule)
  and [publish its files](#publishing-files).

For implementation details, see the [design guide](../design/designs.md).
The [architecture](../design/semagentic-architecture.md) also covers planned features.

**Contents**

- [Requirements](#requirements)
- [Install](#install)
- [Running](#running)
  - [Docker containers](#docker-containers)
  - [The server, and the address it prints](#the-server-and-the-address-it-prints)
  - [Running with nobody at the editor](#running-with-nobody-at-the-editor)
- [Secrets](#secrets)
  - [API keys](#api-keys)
  - [Where secrets are stored](#where-secrets-are-stored)
- [The workflow editor](#the-workflow-editor)
  - [Agent tab](#agent-tab)
  - [Starting a workflow](#starting-a-workflow)
  - [The graph](#the-graph)
  - [Actions allowed](#actions-allowed)
  - [Choosing a model](#choosing-a-model)
  - [History](#history)
  - [The project file](#the-project-file)
- [Models and providers](#models-and-providers)
  - [Thinking](#thinking)
  - [The known models list](#the-known-models-list)
  - [Local models on vLLM and Ollama](#local-models-on-vllm-and-ollama)
- [Chat server](#chat-server)
  - [Built-in hosting](#built-in-hosting)
  - [Local and remote access](#local-and-remote-access)
  - [Sharing the Chat viewer](#sharing-the-chat-viewer)
  - [Visitor sign-in](#visitor-sign-in)
  - [Inviting visitors](#inviting-visitors)
  - [Using the Chat viewer](#using-the-chat-viewer)
  - [Troubleshooting visitor links](#troubleshooting-visitor-links)
  - [External hosting](#external-hosting)
  - [Putting the chat on your website](#putting-the-chat-on-your-website)
- [Memory](#memory)
  - [Turning memory on](#turning-memory-on)
  - [The Memory tab](#the-memory-tab)
  - [Memory tools](#memory-tools)
  - [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in)
  - [Memory settings and visitors](#memory-settings-and-visitors)
  - [Managing visitors](#managing-visitors)
  - [Compaction](#compaction)
  - [Where memory is kept](#where-memory-is-kept)
- [Voice calls](#voice-calls)
  - [Voice models](#voice-models)
  - [What happens during a call](#what-happens-during-a-call)
  - [Testing a voice task](#testing-a-voice-task)
  - [Outside a call](#outside-a-call)
  - [What is sent to the voice model's provider](#what-is-sent-to-the-voice-models-provider)
- [Searching documents](#searching-documents)
  - [Retrieval-augmented generation (RAG)](#retrieval-augmented-generation-rag)
  - [Building and managing an index](#building-and-managing-an-index)
  - [How DocumentSearch uses the index](#how-documentsearch-uses-the-index)
- [Tasks with functional code](#tasks-with-functional-code)
  - [Upload Python files](#upload-python-files)
  - [Register and test a tool](#register-and-test-a-tool)
  - [Save, run, and remove tools](#save-run-and-remove-tools)
- [Channels](#channels)
  - [Admission and invites](#admission-and-invites)
  - [Telegram](#telegram)
  - [Discord](#discord)
  - [Slack](#slack)
  - [Relay destinations](#relay-destinations)
- [Running on a schedule](#running-on-a-schedule)
- [Publishing files](#publishing-files)
  - [Versions and failures](#versions-and-failures)
  - [Sending chat updates](#sending-chat-updates)
- [MCP servers](#mcp-servers)
  - [Adding a server](#adding-a-server)
  - [What approval covers](#what-approval-covers)
  - [Interactive maps from MCP servers](#interactive-maps-from-mcp-servers)
  - [Static images](#static-images)
  - [When a call fails](#when-a-call-fails)
- [Permissions and the workspace](#permissions-and-the-workspace)
  - [Who can use the workflow](#who-can-use-the-workflow)
  - [Tool permissions](#tool-permissions)
  - [Files each task can access](#files-each-task-can-access)
  - [Gateway and egress](#gateway-and-egress)
  - [Checking the running workflow](#checking-the-running-workflow)
- [Settings](#settings)
  - [Workflow settings](#workflow-settings)
  - [System settings](#system-settings)
    - [Project reset](#project-reset)
- [Project files on disk](#project-files-on-disk)
  - [workflow.yaml](#workflowyaml)
  - [Inside a task's workspace](#inside-a-tasks-workspace)
- [Audit mode and logs](#audit-mode-and-logs)
  - [Audit mode](#audit-mode)
  - [Find audit logs](#find-audit-logs)
  - [Proxy access log](#proxy-access-log)
- [Troubleshooting](#troubleshooting)

## Requirements

| Requirement | Supported setup |
| --- | --- |
| Python | 3.10 or newer. The installation steps use uv to install Python and Semagentic's dependencies. |
| Container runtime | A Docker-compatible runtime for [task, proxy, and chat server containers](#docker-containers). On Windows, make Docker available inside WSL 2. |
| Operating system | [macOS](#macos) on Apple silicon, [Linux](#linux) on arm64 or x86-64, or [Windows](#windows) through WSL 2. |
| Model | Use a [hosted provider](#models-and-providers) with its [API key](#api-keys), or run a [local model with vLLM or Ollama](#local-models-on-vllm-and-ollama). |

## Install

These steps install a published release. When needed, `semagentic serve`
downloads the release's runtime image and its managed proxy image. To run an
unreleased version, use [From a source checkout](#from-a-source-checkout).

### Linux

**1. Install Docker Engine.** Follow [Docker's instructions for your distribution](https://docs.docker.com/engine/install/).
On Ubuntu and Debian, this script does it:

```bash
curl -fsSL https://get.docker.com | sudo sh
```

To let your account use Docker, add it to the `docker` group. Docker reports
`permission denied` for `/var/run/docker.sock` if your account lacks access.
Membership in the `docker` group grants root-level access to the Docker host.

```bash
sudo usermod -aG docker "$USER"
```

Sign out and back in to apply the group change. Over SSH, type `exit` and
reconnect. Run `id -nG` in the new shell and confirm it lists `docker`.
Then check that Docker works from your regular account.

```bash
docker run --rm hello-world
```

**2. Install uv.** It installs Semagentic and the Python it runs on, in your home
folder.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal so it finds the new command.

**3. Install Semagentic.**

```bash
uv tool install --python 3.12 semagentic
```

**4. Create a project in a new folder.** Run this once. **Running `init` on
an existing project deletes everything in that folder.** If you already
have a project, skip to [Running](#running).

```bash
semagentic init ~/bots/first
```

**5. Start the editor.**

```bash
semagentic serve ~/bots/first
```

The terminal shows startup progress and any Docker image downloads. When
the server is ready, it prints the editor URL.

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

Leave the terminal open. Closing it stops the server.

**6. Open the page.** Copy the whole `open` address, including the token, into your
browser. If the server is on another machine, forward the port first; see
[The server, and the address it prints](#the-server-and-the-address-it-prints).

**7. Connect a model.** For a hosted model, enter the provider's
[API key](#api-keys) in **Manage secrets**, press **OK**, and choose a
[keychain passphrase](#the-keychain-passphrase-linux). If the dialog
doesn't open, use **System > Settings > Danger zone > Manage secrets**.
For a [local model](#local-models-on-vllm-and-ollama), dismiss the dialog.

You're ready to [start your first chat](#start-your-first-chat).
Next time, follow [Running](#running).

### Windows

Run Semagentic in a WSL 2 Linux distribution with access to a Docker daemon.

**1. Set up WSL 2.** For a fresh installation, run this command in an
administrator PowerShell window.

```powershell
wsl --install
```

Restart Windows, open Ubuntu, and create your Linux user account. If you
already have a Linux distribution, run `wsl -l -v` in PowerShell and check
that its **VERSION** is `2`. See [Microsoft's WSL install guide](https://learn.microsoft.com/en-us/windows/wsl/install).

**2. Set up Docker in WSL.** Choose one Docker setup for your distribution.

- **Docker Engine inside WSL.** Follow step 1 under [Linux](#linux) in your
  WSL distribution. The installer may print `WSL DETECTED` and recommend
  Docker Desktop. It pauses for 20 seconds, then continues installing
  Docker Engine in WSL. Press **Ctrl+C** during the pause if you want to
  use Docker Desktop. [Docker installer source](https://github.com/docker/docker-install/blob/8ad27bd3ac871feabe62f1d926c4067800c1732f/install.sh)

  After adding your account to the `docker` group, type `exit` and reopen
  your WSL terminal, or reconnect if you are using SSH. Run `id -nG` in
  the new shell and confirm it lists `docker`.

  On Ubuntu, if the Docker service is stopped, run `sudo service docker start`
  before checking that Docker works. [Microsoft's WSL service documentation](https://learn.microsoft.com/en-us/windows/wsl/wsl-config#boot-settings)
- **Docker Desktop with WSL integration.** Install and start
  [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/).
  Enable **Use the WSL 2 based engine** under **Settings > General** if
  shown. Enable your distribution under **Settings > Resources > WSL
  Integration** and apply the changes. See
  [Docker's WSL 2 setup instructions](https://docs.docker.com/desktop/features/wsl/).

Open your Linux distribution's terminal and check that Docker works there.

```bash
docker run --rm hello-world
```

**3. Install and run Semagentic.** Follow steps 2–7 under [Linux](#linux),
starting with **Install uv**. Run the commands in your WSL terminal and keep
the project in the distribution's home folder, such as `~/bots/first`.

Open the full URL printed by `semagentic serve` in your Windows browser.
Windows can reach the WSL 2 editor through localhost. See
[WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking#accessing-linux-networking-apps-from-windows-localhost).
Semagentic stores keys in the Linux distribution's
[encrypted keychain](#the-keychain-passphrase-linux).

### macOS

Use a Mac with Apple silicon. Check [Docker's Mac requirements](https://docs.docker.com/desktop/setup/install/mac-install/)
for supported macOS versions and memory requirements.

**1. Install Docker Desktop.** It runs Semagentic's Linux containers in a small
virtual machine.

1. Download [Docker Desktop for Mac with Apple silicon](https://docs.docker.com/desktop/setup/install/mac-install/).
2. Open `Docker.dmg` and drag Docker to **Applications**. On a standard account,
   macOS may ask for an administrator's name and password.
3. Open **Docker** from Applications and accept the agreement.
4. Wait until Docker Desktop says it is running.

See [Docker's terms](https://www.docker.com/legal/docker-subscription-service-agreement/)
for licensing details.

**2. Install uv.** It installs Semagentic and the Python it runs on, in your home
folder. Open **Terminal** (press Cmd+Space and type "Terminal") and run:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Close Terminal and open it again so it finds the new command.

**3. Install Semagentic.**

```bash
uv tool install --python 3.12 semagentic
```

**4. Create a project in a new folder.** Keep it in your home folder so
Docker can share it with its containers. **Running `init` on an existing
project deletes everything in that folder.** If you already have a project,
skip to [Running](#running).

```bash
semagentic init ~/bots/first
```

**5. Start the editor.**

```bash
semagentic serve ~/bots/first
```

The terminal shows startup progress and any Docker image downloads. When
the server is ready, it prints the editor URL.

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

Leave Terminal open. Closing it stops the server.

**6. Open the page.** Copy the whole `open` address, including the token, into your
browser.

**7. Connect a model.** For a hosted model, enter the provider's
[API key](#api-keys) in **Manage secrets** and press **OK**. If the dialog
doesn't open, use **System > Settings > Danger zone > Manage secrets**.
If macOS asks for Keychain access, enter your login password and choose
**Always Allow**. For a [local model](#local-models-on-vllm-and-ollama),
dismiss the dialog.

You're ready to [start your first chat](#start-your-first-chat).
Next time, start Docker Desktop and follow [Running](#running).

Other Docker-compatible runtimes may work if they support user-defined and
`--internal` networks, DNS aliases and loopback port publishing, and forward
`host.docker.internal` to the Mac's own loopback address. These steps use Docker
Desktop.

### Updating

```bash
uv tool upgrade semagentic
```

The next `semagentic serve` downloads the new release's images. Start fresh
chats and [task tests](#testing-a-task) to use them. Existing containers
keep their original image.

If you use [external hosting](#external-hosting), [upgrade the website chat
server](../../chat_serv/README.md#upgrade-the-service) to the same release
before restarting the workflow.

### From a source checkout

Use this to work on Semagentic, or to run code that has not been released. First
install Docker and uv as in the steps above, and git. On macOS, `xcode-select
--install` installs git.

```bash
git clone https://github.com/semagentic/semagentic.git
cd semagentic
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
docker build -t semagentic/runtime:dev .
docker build -f Dockerfile.proxy -t semagentic/proxy:dev .
```

The editable install provides the `semagentic` command while the environment is
active. Alternatively, `uv pip install -r requirements.txt` installs the runtime
dependencies without installing the package; run `python -m semagentic` from the
source tree. Continue at step 4, **Create a project**, under
[Linux](#linux) or [macOS](#macos). On Windows, follow the Linux steps
inside WSL 2.

A source checkout runs the two `:dev` images and never downloads them. A missing
image produces an error with the build command to run. The runtime image contains
the standard-library-only agent code, not the host's credential store.

Rebuild the runtime image after changing runtime, provider, or packaged graph
code. End affected chats or task tests and start new ones: existing containers
keep their original image. Rebuild the proxy image after changing its packaged
code or configuration template.

## Running

To reopen a project, start Docker, then run the following command in a
terminal. Replace `~/bots/first` with your project folder.

```bash
semagentic serve ~/bots/first
```

1. Open the **entire URL** printed after `open`, including `?token=...`.
   Keep it private. It gives access to the editor. If you're connecting
   from another computer, see [the editor address](#the-server-and-the-address-it-prints).
2. Unlock the [keychain](#where-secrets-are-stored) if prompted. For a new
   workflow, [start your first chat](#start-your-first-chat).
3. For an existing workflow, press **Start server** in the sidebar. This
   starts the selected [channel](#channels) and any [scheduled tasks](#running-on-a-schedule).
   [Where to start a chat](#starting-a-workflow) depends on the channel.

**Stop server** stops the workflow and leaves the editor open. Press **q**
or **Ctrl+C** in the terminal to stop `serve` and the workflow together.

**Use `init` only to create or reset a project.** Running `semagentic init DIR`
on an existing project deletes **everything** in that folder, including
unrelated files. To keep a copy, [export the project](#the-project-file)
to another folder first and back up any files the export omits.

In the commands below, square brackets mark optional arguments.
You can also run `python -m semagentic` in place of `semagentic` in an
environment where the package is installed.

| Command | Meaning |
| --- | --- |
| `semagentic init DIR` | Create an empty project, making `DIR` if needed. A non-project directory containing `workflow.yaml` is refused. **All files and subdirectories inside an existing project are deleted without confirmation.** |
| `semagentic init DIR --from FILE` | Initialize from a [project ZIP or YAML export](#the-project-file). The export is read before an existing project is cleared. |
| `semagentic export [DIR] --to FILE [-l]` | Export from `DIR`, or the current directory. The default is a ZIP with code and documents. Use `-l` for a YAML export of the configuration. Replaces the export file if it exists and works while the project is served. |
| `semagentic serve [DIR]` | Serve the editor for `DIR`, or the current directory. |
| `semagentic serve [DIR] --listen ADDRESS` | Override the listen address, such as `127.0.0.1:8081`. Only loopback addresses are accepted. |
| `semagentic serve [DIR] --allow-origin ORIGIN` | Also accept the editor from a page at `ORIGIN`, such as `https://app.example.com`. Repeatable. See [Running with nobody at the editor](#running-with-nobody-at-the-editor). |
| `semagentic serve [DIR] --token-file FILE` | Use the token in `FILE` instead of a new one each run. |
| `semagentic serve [DIR] --passphrase-file FILE` | Unlock the secret store with the passphrase in `FILE` instead of asking in the browser. Linux only. |
| `semagentic serve [DIR] --start` | Start the server at launch if it was active at the last shutdown. |
| `semagentic serve [DIR] --status-file FILE` | Keep `FILE` up to date with the server's current status. |

`init` creates a fresh [project structure](#project-files-on-disk), including
an empty workflow and a new project ID. `init --from FILE` replaces managed
project files and keeps unrelated files. Stop `serve` before initializing an
existing project.

Only one `serve` process can open a project at a time. You can serve several
projects on the same machine. Each has its own port, [tool gateway and
network proxy](#gateway-and-egress), and relay (the process that exchanges
messages with the selected channel). Projects under the same operating
system account share a [credential store](#where-secrets-are-stored).

Give each running project its own [bot or app](#channels). Reusing one
can cause missed or duplicate messages.

### Docker containers

Semagentic uses two Docker images for three container roles. The number of
running containers depends on your channel and which tasks have run.

| Container | Image | When it runs |
| --- | --- | --- |
| [Managed egress proxy](#gateway-and-egress) | Proxy | One per project by default, from the start of `semagentic serve` until it exits. |
| [Built-in chat server](#built-in-hosting) | Runtime | One per project while a workflow runs on **Chat server** with **Built-in** hosting. All visitors share it. |
| Agent runtime | Runtime | One per task in each active conversation, starting on that task's first turn. It stays up while waiting for a reply and stops when the conversation ends or is suspended. |

For a single-task workflow with the managed proxy and [built-in hosting](#built-in-hosting),
you'll see **two** containers before the first message, **three** with one
active conversation and **twelve** with ten. This assumes each conversation
has used the task and no other runs are active. Task tests, scheduled runs
and memory processing can also start agent containers.

**Stop server** stops the built-in chat server and suspends the workflow's
conversations. The managed proxy stays up while `semagentic serve` is running.
Closing a browser tab leaves the server running. The Cloudflare tunnel runs
on the host. If you issue or revoke a visitor sign-in link while the workflow
is stopped, a short-lived chat container updates the login database and exits.
**External** hosting and other channels skip the built-in chat server.

To list running Semagentic containers across projects, use `docker ps` with
the project label.

```bash
docker ps --filter label=semagentic.instance
```

### The server, and the address it prints

`serve` prints the address to open in your browser:

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

**The token.** Use the full editor URL. By default, each run of `serve`
generates a fresh token, so bookmarks from earlier runs stop working.
To reuse the token, see [`--token-file`](#running-with-nobody-at-the-editor).
To invite someone to chat, send a [visitor link](#local-and-remote-access).
Keep the editor URL and any [external chat server token](#external-hosting)
private.

**The port.** The first run uses port 8080 if it is free. Later runs reuse the
project's last port. If that port is taken, `serve` picks a free one and
remembers it. Browser preferences, such as the theme, are saved per address.

**Closing the page** leaves the workflow running. Reopen the editor and
select a conversation in [History](#history) to see its transcript. Opening
a second editor tab disconnects the first. For [voice calls](#voice-calls),
keep the call tab open.

**Stopping `serve`.** Press **q** or Ctrl-C in its terminal, or send SIGTERM.
The **q** key works only when `serve` runs in a terminal. Stopping suspends
chats but does not erase them. To end one chat and keep the server running,
use **End this chat** or, during a voice call, **Hang up**.

**From another machine.** The server listens only on loopback. Forward its
port over SSH:

```bash
ssh -N -L 8080:127.0.0.1:8080 you@server
```

Then open `http://127.0.0.1:8080/?token=<server-token>` on your machine. If
VS Code Remote forwards to a different local port, use that port with the same
token. WSL 2 on the same Windows machine needs no tunnel.

### Running with nobody at the editor

When a service manager or hosting platform runs `serve`, you can use the
following options to unlock the keychain and start the server without opening
the editor.

```bash
semagentic serve ~/bots/first --start \
  --passphrase-file /run/semagentic/passphrase \
  --token-file /run/semagentic/token \
  --status-file /run/semagentic/status.json
```

**Credential files.** `--token-file` and `--passphrase-file` each name a file
holding one line. Only its owner may read it (`chmod 600`). The server refuses
to start when either file is missing, empty, or readable by others.

- **The token** is at least 32 characters, each a letter, a digit, or one of
  `. _ ~ -`. Make one with `python3 -c "import secrets; print(secrets.token_hex(32))"`.
  It stays the same across restarts. The URL also depends on the port.
- **The passphrase** is the one for the OS user's shared store. It is
  read at startup, and again when a browser connects after the gateway or the
  relay restarted with its store locked. It is not kept in memory. A
  passphrase that does not open the store causes `serve` to exit before listening.
  Keeping it in a file makes the store only as safe as that file. On macOS the
  store is your login Keychain, which takes no passphrase, so the option is
  refused there.

**Starting the workflow at launch.** By default, `serve` opens the editor
with the workflow stopped. Add `--start` to resume a workflow that was
running at the last shutdown. If you clicked **Stop server** before
shutdown, it stays stopped. If the keychain is locked or the workflow
fails validation, `serve` reports the problem and leaves the editor
available so you can fix it.

**Reaching the editor through a front end.** `serve` listens on loopback
only. A front end on the same machine, such as a reverse proxy that adds HTTPS
and signs you in, can forward the editor to it. The page it serves has that
front end's origin, so name it with `--allow-origin https://app.example.com`.
The origin is matched on scheme, host and port. The token is still required.
The front end must forward requests at the root path `/`, and pass WebSocket
upgrades through. For the [built-in chat preview](#built-in-hosting), preserve
the browser's `Host` and `Origin` headers on `/chat/` requests.

**The status file.** `--status-file` writes a JSON file at startup and rewrites
it every 5 seconds. It is removed when `serve` exits. It holds no secret,
and other users may read it.

| Field | Meaning |
| --- | --- |
| `version` | The semagentic version serving. |
| `updated` | When the file was last written, in seconds since 1970. A time that stops moving means `serve` stopped updating the file. |
| `server_running` | Whether the server is running. |
| `workflow_running` | Compatibility alias for `server_running`. |
| `input` | The server's channel, such as `chat_server` or `telegram`. Empty when the server is stopped. |
| `conversations_running` | Conversations with containers running. A conversation stops counting when it is suspended or ended. |
| `next_schedule` | When the soonest schedule next comes due, in seconds since 1970, or `null`. |

## Secrets

### API keys

For a hosted model, open **System > Settings > Danger zone > Manage secrets**.
Under **Models**, paste the key for your [provider](#models-and-providers)
and press **OK**. You can leave the other fields blank when setting up your
first project. [Local models](#local-models-on-vllm-and-ollama) need no
hosted model key.

**Projects under the same operating system account share these secrets.**
Changing or removing a key here affects every project using it.

![Manage secrets dialog showing masked credentials under Models, Tools, Channels, and Custom](images/secrets.jpg)

- **OK** saves the entire set. Emptying a built-in field removes that key.
- **Clear** empties the fields and removes custom rows on screen. Press
  **OK** only if you want to delete all stored keys.
- **Add secret** adds a custom key. Names use uppercase letters, digits and
  `_`, start with a letter, and are at most 48 characters, such as
  `ACME_API_KEY`. Built-in names are reserved. The shared store holds up to
  24 custom secrets. Each row needs a value. Remove a row and press **OK**
  to delete it.
- On Linux, enter the [keychain passphrase](#the-keychain-passphrase-linux)
  to read existing keys. When saving changes, enter the same passphrase to
  keep it or a new one to change it. macOS uses your login Keychain.

On your first visit to a project, **Manage secrets** opens automatically
if the shared store is empty. You can dismiss it and return through
**System > Settings** at any time.

| Field name | Used for |
| --- | --- |
| `ANTHROPIC_API_KEY` | Anthropic models |
| `OPENAI_API_KEY` | Requests to OpenAI's hosted API, and [voice calls](#voice-calls) on GPT-Live |
| `GEMINI_API_KEY` | Gemini models, and [voice calls](#voice-calls) on them |
| `FIREWORKS_API_KEY` | Open-weight models hosted by Fireworks |
| `MISTRAL_API_KEY` | Models hosted by Mistral |
| `PARALLEL_API_KEY` | [WebSearch](#actions-allowed) via Parallel |
| `BRAVE_SEARCH_API_KEY` | WebSearch via Brave |
| `TAVILY_API_KEY` | WebSearch via Tavily |
| `TELEGRAM_BOT_TOKEN` | [Telegram](#telegram) bot |
| `DISCORD_BOT_TOKEN` | [Discord](#discord) bot |
| `SLACK_BOT_TOKEN` | [Slack](#slack) bot token (`xoxb-...`) |
| `SLACK_APP_TOKEN` | Slack app-level token (`xapp-...`) |
| `CHAT_SERVER_TOKEN` | Lets Semagentic connect to an [externally hosted chat server](#external-hosting). Built-in hosting needs no token from you. |

Custom secrets supply [MCP servers](#mcp-servers) and can hold separate bot
tokens. For example, save `TELEGRAM_BOT_TOKEN_WORK` in **Manage secrets**, then
enter that name under **Workflow → Channels → Telegram → Bot token name**. Use
the same naming rule for Discord, Slack and Chat server, including Slack's separate app
token. Channel token selections are set locally in each project. Restart the
server to pick up changes to its channel's token.

### Where secrets are stored

All projects run by the same OS user share one Semagentic credential store.
Project initialization and import leave the shared store in place.

| Platform | Store |
| --- | --- |
| Linux, including WSL2 | `keyrings.cryptfile`: a passphrase-encrypted file, normally `~/.local/share/python_keyring/semagentic.cfg`. It works without a desktop keyring daemon. |
| macOS | The backend selected by `keyring`, normally the login Keychain, under service `semagentic`. |

The store is outside the project folder, so exporting or copying that folder
does not carry credentials. Platform selection is built in; there is no
Semagentic setting or environment variable for changing it.

#### The keychain passphrase (Linux)

When an existing encrypted store is locked, the browser asks for its
passphrase before opening the editor. You get three attempts. An absent or
cleared store needs no startup prompt.

The gateway and relay each unlock their own copy. Their unlocked stores last
while the project is served, across server starts, chats, and browser
reconnects. Restarting `serve` or either credential-reading process requires
another unlock. The browser and root do not retain the passphrase.

Open the editor served by `semagentic serve`, unlock the keychain, and press
**Start server**. Starting the server requires an unlocked keychain. To start
with nobody at the browser, see
[Running with nobody at the editor](#running-with-nobody-at-the-editor).

## The workflow editor

### Start your first chat

Use the built-in Chat viewer to try a workflow on your computer. You
need a [model API key](#api-keys) or a running [local model](#local-models-on-vllm-and-ollama).

1. In an empty project, click **Add task**. Select **Task 1** and open **Agent**.
2. Under **Model**, [choose a text model](#choosing-a-model) for the provider
   you set up. Leave **Interaction** on **Yes — agent chats with visitors**.
   This makes the task the one that receives and answers messages.
3. Enter a **System prompt**, for example, “Answer in one sentence. Use
   `Emit` on `output` to send each answer.” The editor automatically gives
   the task the [`Emit` action](#actions-allowed) to deliver replies.
4. Leave **Workflow > Settings > Channel** on **Chat server** with
   **Built-in** hosting. Press **Start server** in the sidebar, then
   **Open chat**. Access starts as **Local only**.
5. In the Chat viewer, type “What is a leap year?” and press **Enter**.
   If you don't see a reply, check [Troubleshooting](#troubleshooting).

Click **End this chat** to finish just that conversation. **Stop server**
stops the workflow for everyone. To give other people their own chat page,
set up the [built-in chat server](#built-in-hosting).

### Working with tasks

Select a task in the sidebar to see its tabs. **Add task** creates a
background worker if another task already handles chat. Otherwise the new
task is interactive. You can [rename or delete a task](#saving-and-changing-tasks)
from its header.
Wait for any active index build to finish before deleting the task. An empty
workflow starts its task numbering at **Task 1**.

| Tab | Purpose |
| --- | --- |
| **Agent** | Configure what this task does and which model and tools it uses. See [Agent tab](#agent-tab). |
| **Graph** | View the workflow's tasks and how messages travel between them. See [The graph](#the-graph). |
| **Documents** | Upload and preview Markdown and plain-text documents under **Files**. Build [search indexes](#searching-documents) under **Index**. |
| **Code** | Upload and edit Python for [task-specific tools](#tasks-with-functional-code). |
| **Memory** | Set [what to remember](#the-memory-tab) and when to [summarize facts](#compaction). Review saved [visitor profiles](#managing-visitors) under **System > Visitors**. |
| **Schedule** | Set up [background runs](#running-on-a-schedule) and check their status. |
| **Test** | [Try this task](#testing-a-task) on its own. |

### Agent tab

Select a task and open **Agent** to give it a model, a system prompt, and the
tools and connections it needs.

![Agent tab for the Navigator task showing its model, system prompt, dependencies, MCP tools, and response limits](images/mainframe.jpg)

| Control | What it changes |
| --- | --- |
| **Model** | Choose the model that runs this task. For a locally served model, enter its name and server address under **Local model…**. See [Choosing a model](#choosing-a-model). |
| **Thinking** | Turn thinking off where supported. A new task uses the model's default. See [Thinking](#thinking). |
| **Thinking level** | Choose a level for models that offer named levels. The menu is grayed out while thinking is off or when the model has no levels. |
| **Interaction** | Choose **No — agent does not chat** for a background task or **Yes — agent chats with visitors** for the task that replies on the [channel](#channels). With [Chat server](#chat-server), choose **Yes — agent chats and remembers visitors** to enable [memory](#memory) for signed-in visitors. |
| **System prompt** | Give the task its instructions, including what to do with incoming messages and what to send back. |
| **Depends on** | Choose which tasks send messages to this one. See [The graph](#the-graph). |
| **Actions allowed** and **MCP tools** | Grant the built-in actions and external tools this task needs. See [Actions allowed](#actions-allowed) and [MCP servers](#mcp-servers). |
| **Uses files from** and **Listens to** | Read files other tasks publish, or [react when another task finishes a turn](#sending-chat-updates). To publish files, add **Publish files** under **Actions allowed**. See [Publishing files](#publishing-files). |

On wider panes, the output, history, and timeout controls appear beside the
main settings. On narrower panes, click **More options** to open them.

| Control | What it changes |
| --- | --- |
| **Default output tokens** | Set the response budget, including reasoning when the provider counts it. A new task starts at 32,768 tokens. When you change models and the budget matches the previous default, the editor applies the new model's default if available. |
| **History budget (characters)** | Set when to [summarize older messages](#system-settings) in this conversation. This is separate from [visitor memory](#memory). The automatic value follows the model's context window and falls back to 120,000 characters. |
| **Response timeout (seconds)** | Set how long to wait for each part of a streamed response, including the first. The default is 120 seconds. |

**Max output tokens** and **Context window (tokens)** show the model's limits,
in tokens. The editor reads hosted limits from the [known models list](#the-known-models-list), vLLM limits from
`/models`, and Ollama limits from `/api/show`. Unavailable limits show
**Unknown**. For a bare Ollama tag, choose the `ollama` engine to see its limits.

As the **System prompt** fills, the box grows two lines at a time up to twice
its starting height. Use the scrollbar to read or edit longer prompts.

### Starting a workflow

A **channel** is how people send messages to the workflow and receive its
replies. Choose one under **Workflow > Settings > Channel**. The default,
**Chat server**, opens the [Chat viewer](#chat-server) in a separate tab.
For Telegram, Discord, or Slack
setup, see [Channels](#channels).

Before starting, review who can use the workflow and what its tasks can
access. See [Permissions and the workspace](#permissions-and-the-workspace).

Press **Start server**. The editor stays on your current page. The workflow
now accepts messages and runs [scheduled tasks](#running-on-a-schedule)
when they're due.

| Selected channel | How to start a conversation |
| --- | --- |
| **Chat server** with **Built-in** hosting | Click **Open chat** above **Stop server**. For a [voice task](#voice-calls), press **Call** in the Chat viewer. Click **…** to choose [local or remote access](#local-and-remote-access) or create a [visitor sign-in link](#visitor-sign-in). |
| **Chat server** with **External** hosting | Open the page with the chat bubble on [your own server](#external-hosting). |
| **Telegram**, **Discord**, or **Slack** | Send a message to the [configured bot or app](#channels). |

### The graph

Open **Graph** to see the workflow's tasks and the connections between them.
Each arrow points from the task sending a message to the task receiving it.
Click a task in the diagram to select it.

![Graph tab showing a Concierge task sending briefs to three planners and receiving a plan from each](images/graph.jpg)

In this example, **Concierge** sends three separate briefs. **Balanced Planner**
receives `balanced_brief`, **Budget Planner** receives `budget_brief`, and
**Splurge Planner** receives `splurge_brief`. All three send their plans back
on `plan`, so any planner's reply can give **Concierge** a turn.

To connect tasks, open the receiving task's **Agent** tab. Click **+** under
**Depends on**, choose the sending task, name the connection, and press
**Enter**. The editor normalizes names as you type, so `Plan Budget` becomes
`plan-budget`. Click the connection's tag to remove it.

A **port** is a named place where a task sends or receives messages. The
connection name is the sender's output port and the receiver's input port.
In the sender's **System prompt**, tell it to use [`Emit`](#actions-allowed)
with that name. For example, tell **Concierge** to send the budget brief
on `budget_brief`.

- Use the same output name for several destinations to send a copy to each.
- Use different input names when a task needs to wait for every wired input
  before taking a turn.
- Use the same input name when a message from any sender can give the task a
  turn, as in the planners' replies on `plan`. A feedback connection can
  share that port with the initial sender.

An interactive task has open ports named `input` and `output`. Give its task
connections other names to avoid a conflict with those ports. Incoming chat
messages go to the first open input, so use one interactive task as the
workflow's entry point. A [scheduled workflow](#running-on-a-schedule) can share its results
through [Publishing files](#publishing-files).

### Actions allowed

On **Agent**, click **+** under **Actions allowed** to grant a built-in
action. Click its tag to remove it. Grant only what the task needs.
The task can use every selected action without asking first. See
[Tool permissions](#tool-permissions).

The **sandbox** is the task's [isolated container](#files-each-task-can-access).
The [gateway](#gateway-and-egress) runs on the host and handles requests
such as web searches and access to visitor memory.

| Action in the editor | Internal tool name | Runs in |
| --- | --- | --- |
| Run shell commands | `Bash` | Sandbox |
| Read files | `ReadFiles` | Sandbox |
| Write files | `WriteFiles` | Sandbox |
| Change files | `Edit` | Sandbox |
| List files in folder | `ListFiles` | Sandbox |
| Find files | `Glob` | Sandbox |
| Search content in files | `Grep` | Sandbox |
| Keep to-do list | `TodoWrite` | Sandbox |
| [Publish files](#publishing-files) | `PublishFiles` | Sandbox |
| Search web | `WebSearch` | Gateway |
| Fetch web page content | `WebFetch` | Gateway |
| Search memory | `MemorySearch` | Gateway |
| Save to memory | `MemorySave` | Gateway |
| Forget from memory | `MemoryForget` | Gateway |
| Update visitor profile | `MemoryUpdateProfile` | Gateway |

On the **Chat server** channel, set **Interaction** to **Yes — agent chats
and remembers visitors** to enable all four [memory tools](#memory-tools).
They appear together under **Actions allowed**. You can't add or remove
them individually, and the editor leaves them out of `config.allowed_tools`.
They access only the signed-in visitor's memory.

Adding **Publish files** also adds **Read files**, **Write files**, and
**List files in folder**. See [Publishing files](#publishing-files).

Choose tools from [Model Context Protocol (MCP) servers](#mcp-servers) under **MCP tools**. They use names like
`mcp__<server>__<tool>` in the workflow and run through the gateway.

The editor also grants `Emit` for sending outputs, `DocumentSearch` for a task
with an [index](#searching-documents), and `CodeTool` when a task has
[registered Python tools](#tasks-with-functional-code).
`Emit` and `CodeTool__<tool>` run in the sandbox. `DocumentSearch` runs in the
gateway.

In [workflow.yaml](#workflowyaml), `config.allowed_tools` lists the task's
grants. New tasks in the editor start with only `Emit`. If you omit the list
in YAML, the task gets `Emit`, read and search tools, `TodoWrite`, `WebSearch`
and `WebFetch`, plus `DocumentSearch` if it has an index. An empty list (`[]`)
starts with no grants. Include `Emit` for a task with outputs and
`PublishFiles` for a publisher.
Semagentic adds `CodeTool` for registered Python tools. Use `disallowed_tools`
to block all of them or a specific tool such as `CodeTool__prove`.

**Replies must use `Emit`.** To answer the visitor, send
`{"port": "output", "content": "the answer"}`. A worker uses the port named
in [its connection](#the-graph). Plain assistant text appears only in the
transcript. If a task with outputs omits `Emit`, it gets one reminder before
the turn fails. If it runs out of tokens, it fails immediately. In that
case, raise **Default output tokens** on the [Agent tab](#agent-tab).

An emission ends the turn; several emissions in the same model response are
all processed. Wired messages reach downstream tasks, while open outputs are
recorded in the conversation transcript and sent through the selected channel.
The outbox itself lasts only until the next turn.

**Search web** needs at least one [search API key](#api-keys).
With `engine: auto`, `WebSearch` tries Parallel, Brave, then Tavily,
skipping missing keys and trying the next engine after a failure. To use
just one, specify `parallel`, `brave`, or `tavily`. Results include the
engine, titles, URLs, snippets, and publication dates when Parallel supplies them.

**Fetch web page content** (`WebFetch`) retrieves readable text. Check
[Allowed hosts](#gateway-and-egress) if a site is blocked. The tool strips
scripts, styles, markup, and link destinations from HTML. It decodes other
responses as text. `max_bytes` limits the result (default 100 KiB, maximum 2 MiB).

### Choosing a model

Choose a model that matches your [API key](#api-keys) or local server.
A new task defaults to the first OpenAI chat model in the project's
[known models list](#the-known-models-list), falling back to `gpt-5.6-luna`
if there isn't one.

- **Recent** lists the last three model IDs used in this project. Its trash
  button removes an entry from this list.
- **Provider sections** group hosted models by provider.
- **Local model…** lets you choose `vllm`, `ollama`, or no engine prefix.
  Enter the model name and optional [server address](#local-models-on-vllm-and-ollama),
  then press **Enter**.

For a local server, the address box starts at the engine's usual address:
`http://localhost:8000/v1` for vLLM, `http://localhost:11434` for Ollama and for
an id with no engine prefix. The browser remembers the last address you typed
for each engine and offers it next time for that engine only. Each task saves
its own `base_url`, so changing one does not move another. Picking a model under
a different engine replaces the task's address with that engine's, and picking a
hosted model clears it.

**Thinking** follows known model capabilities. Incompatible saved off settings
or numeric budgets show a warning and **Use model defaults**; a model change
does not silently discard them. See [Models and providers](#models-and-providers).
The UI has no numeric thinking-budget or temperature editor.

### Saving and changing tasks

The editor saves changes to [workflow.yaml](#workflowyaml) every five
seconds by default. Change **Autosave interval** in [System settings](#system-settings).
Wait for **saved** in the sidebar before leaving the page. **Start server**
also saves pending edits, including changes on the [Code tab](#tasks-with-functional-code).
Code stays read-only until you press **Stop server**.

Opening a new page loads the saved workflow. Reconnecting the same page keeps
its edits rather than replacing them. If loading failed, autosave is disabled
to avoid overwriting an unread workflow. An agent without a prompt remains a
draft until you write one.

The editor writes the settings it exposes. Keep a version-controlled copy
of any advanced fields you edit directly in `workflow.yaml`. Editor saves
can drop fields outside its controls.

Edit a task's title to rename it. The editor turns the title into a unique
task ID for connections and folder names. For example, **Budget Planner**
becomes `budget-planner`. IDs use up to 64 lowercase letters, digits, hyphens,
or underscores and start with a letter or digit. Two titles that produce
the same ID conflict. Renaming updates references and the document folder.

**The trash button immediately deletes the task, its documents, and their
search indexes.** Wait for any [index build](#building-and-managing-an-index)
to finish first. The task's workspace and [published files](#publishing-files)
remain.

The sidebar's **Errors** row lists workflow validation failures and follows
your edits. **Start server** reports workflow problems that block startup.
A save may retain a draft that cannot run.

### History

**System > History** lists visitor chats, chats from other channels,
and [scheduled runs](#running-on-a-schedule). **Start server** keeps your current page and task tab
open. You can open History at any time, including while the server is
stopped, to read saved transcripts.

![History with a waiting visitor chat and saved chats showing their status, date and time. The Open chat split button sits above Stop server in the sidebar.](images/chat_history.jpg)

For the built-in **Chat server**, click **Open chat** in the sidebar to start
or continue a [visitor conversation](#using-the-chat-viewer) in a separate
tab. Use **History** to inspect what the workflow did during that chat.
On an external channel, start or continue the chat in that service and open its
read-only transcript in the editor.

Running conversations appear first. Suspended and ended chats follow in order
of most recent activity. Each saved row shows the date and time of that
activity in your browser's time zone, including for chats from today.
A chat shows the person or channel name and the latest message. A
microphone marks chats with a call. A scheduled run shows its schedule name.
Click any row to open its transcript. Use **Show only the conversation** to
read the messages, or **Show the full transcript** to see tool calls and any
[thinking](#thinking) the model returned. The copy button follows the
selected view.

#### How a chat runs

A **pass** is the work the workflow does in response to a message. The chat
shows **working** until all tasks finish the work for that pass, then **waiting**
between passes. A message sent while the chat is working waits for the next
pass. A feedback loop can keep a pass running indefinitely. Use **End this
chat** or **Stop server** to interrupt it.

Each conversation has its own workspaces, runtimes, and model history. Every
task in the conversation keeps its own history across messages, even if you
close the browser tab.

#### Suspending and ending chats

To change the chat timeouts or the saved-chat limit, open **Workflow > Settings**
and look for [Timeouts and Max conversations](#workflow-settings).

- **Suspended.** The idle timer starts when a pass finishes and the
  message queue is empty. When it expires, the task containers stop and the
  conversation keeps its history and files. To resume it, send a message on
  the original channel while the server is running. The chat resumes with
  its history and the currently saved workflow. Tasks removed from the
  workflow lose their saved state.
- **Ended.** Use **End this chat** to close a conversation. A suspended chat
  ends when its suspension timeout expires. The transcript stays available.
  The next message starts a conversation with fresh history.
- **Server stopped.** **Stop server** or exiting `serve` suspends running chats,
  cancels work in progress and queued messages, and pauses schedules. Saved
  chats survive a restart. `semagentic serve --start` starts the workflow server
  again if it was running when `serve` shut down.
- **Saved chat limit.** **Max conversations** counts suspended and ended chats
  together. When the limit is exceeded, the least recently active entries are
  removed and their folders are deleted. [Audit mode](#audit-mode) keeps the folders for review.

A new chat starts with a fresh transcript. A signed-in visitor can still
have [saved memory](#memory) from earlier chats.

### Testing a task

Open **Test** and click **Chat** to save the workflow and run just the
selected task with its own prompt and ports. Enter a system prompt first.
For a voice model, see [Testing a voice task](#testing-a-voice-task).

- An interactive task opens a chat.
- A worker with an input port accepts one seed message on its first input,
  then shows the result without a continuing prompt box. A worker with no
  input cannot be seeded this way.
- Emissions on wired ports appear as `[intended message]` notes. The
  interactive `output` is the reply.
- Each task's test has an independent runtime and transcript. Switching
  tasks does not end the earlier test; reopening a Test tab replays it.
- With the managed proxy, **Test** uses the workflow's saved host allowed
  list even before the first workflow run. After editing the list, end the
  existing test and start a new one to pick up the change.
- Tests start without saved model history. **End this test** or **End this
  chat** ends the selected test and clears its history, not the server.

Tests use the same [tool grants](#tool-permissions) as conversations.
After changing the model or configuration, end the test and start a new
one. Use a conversation to view [static image attachments](#static-images).
While the test is available, you can open maps from compatible MCP tools.
The Test tab loads up to 1 MiB of Mapbox viewer HTML in an isolated frame
without editor credentials or tool access. The hosted viewer can use a
browser-visible token and contact `api.mapbox.com` and `events.mapbox.com`
outside the agent's egress proxy. To try the visitor experience, follow
[Interactive maps from MCP servers](#interactive-maps-from-mcp-servers).

### The project file

Wait for **saved** in the editor. Export reads the files on disk. Choose
a ZIP to include [task code](#tasks-with-functional-code) and
[documents](#searching-documents), or use `-l` (`--light`) for configuration
only. An export omits conversations and [visitor memory](#memory).

The first pair of commands exports a ZIP and imports it into a new project.
The second does the same with a light YAML export. Use a **new destination
folder** for each import. Importing into an existing project replaces its
managed files.

```bash
semagentic export ~/bots/first --to first
semagentic init ~/bots/first-copy --from first.zip

semagentic export ~/bots/first --to first-light -l
semagentic init ~/bots/first-light-copy --from first-light.yaml
```

`--to` creates missing parent folders, adds the appropriate extension if
needed, and overwrites an existing export. Relative paths start in the
current directory. The command prints the full path when it finishes.

`init --from` uses the extension to select the ZIP or YAML import. A ZIP
restores the code bundles, tool registrations, and documents.

```text
project.yaml
code/<task>/<relative-path>.py
docs/<task>/<document-folder>/<relative-path>.md
```

`project.yaml` holds the workflow and tool registrations. Each task's
`code.files` lists paths relative to its `code/<task>/` folder in the ZIP.
The archive preserves each document's path relative to its folder. Import
restores the documents under `docs/` and the code bundle in `workflow.yaml`.
After import, [rebuild the indexes](#building-and-managing-an-index) under **Documents > Index**.

The YAML manifest inside the ZIP has this structure:

```yaml
format: semagentic.project
version: 0.2
workflow:
  format: semagentic.workflow
  version: 0.1
  nodes:
    - name: operator
      can_interact: true
      config:
        model: gpt-5.6-luna
        allowed_tools: [Emit]
      prompt: Answer the visitor's message using Emit on output.
  settings:
    input: telegram
channels:
  telegram:
    admission: invited
    rendering: static
mcp_servers:
  acme:
    url: https://mcp.acme.com/mcp
    secret: ACME_API_KEY
    header: X-Api-Key
```

The export contains the workflow, the currently selected external channel's
[admission](#admission-and-invites) and [rendering](#static-images) settings, and configured [MCP servers](#mcp-servers)' URLs and optional
`secret`, `header`, or `query`. For **Chat server** it records `builtin: true`
for built-in hosting or `service_url` for external hosting. It includes
`memory`, the [memory settings](#memory-settings-and-visitors),
when they differ from the defaults. A channel's `max_open_chats` is written only
when it differs from 100. An older file with a value of `0` loads with the
default of 100. Omitted channel rendering defaults to `static`.

Allowed senders, invites, system settings, model lists, MCP approvals,
search indexes, conversation state, and every visitor's memory stay in the
original project.
Credentials stay in the shared OS user's store. If you import under a
different OS account or on another machine, use **Manage secrets** to provide
the required credentials. Review the imported servers and [approve their tools](#what-approval-covers) before use.

Light YAML exports list document folders by name. After importing, upload
the documents under **Documents → Files** and build any required indexes
under **Documents → Index**. Upload the Python files and register their
tools under **Code**. Older YAML exports with embedded code still restore
those bundles and their registrations. A project's own `workflow.yaml` is the
editor's working file. See [Project files on disk](#project-files-on-disk).

An imported channel may declare `admission: anyone`. Check the admission and
MCP destination summaries `init` prints before running a file from someone
else. `init` reports which restored document folders need an index and where
to put any required documents missing from the export. Unknown top-level
keys and unsupported versions are refused.

## Models and providers

In [Agent > Model](#choosing-a-model), choose a hosted model by provider or
[connect a local server](#local-models-on-vllm-and-ollama). Semagentic uses
the model ID's case-sensitive prefix to route text requests. [Voice calls](#voice-calls)
use a separate connection.

| Model id | Provider | Default endpoint |
| --- | --- | --- |
| `claude-*` | Anthropic | `https://api.anthropic.com` |
| `gemini-*` | Google's Gemini API | `https://generativelanguage.googleapis.com/v1` |
| `accounts/...` | Fireworks, through its chat completions API | `https://api.fireworks.ai/inference/v1` |
| `mistral/...` | Mistral, through its chat completions API | `https://api.mistral.ai/v1` |
| `gpt-*`, `o1-*`, `o3*`, `o4-*`, `oai/...` | OpenAI-compatible Responses API | `https://api.openai.com/v1` |
| `vllm/...` | vLLM through the OpenAI-compatible Responses API | `http://localhost:8000/v1` |
| `ollama/...` and every other id | Ollama | `http://localhost:11434` |

Bare local tags such as `qwen3.5` or `codellama:13b` route to Ollama.
`ollama/`, `oai/`, `vllm/` and `mistral/` are stripped before sending the model id.
Tasks using OpenAI-compatible or Ollama models can set `base_url`. Anthropic,
Gemini, Fireworks, and Mistral use their fixed hosted endpoints.

For **Fireworks**, use the full resource name, such as
`accounts/fireworks/models/kimi-k3`. The editor shows the shorter name
`kimi-k3`. Store the key as [`FIREWORKS_API_KEY`](#api-keys).

For **Mistral**, include the prefix, as in `mistral/mistral-large-4`.
The editor shows `mistral-large-4`. A bare name such as `mistral` routes
to Ollama. Store the key as [`MISTRAL_API_KEY`](#api-keys).

To enter an unlisted Fireworks or Mistral model, choose **Local model…**
and enter its full ID without adding an engine prefix. Both providers
receive earlier reasoning with each request, which counts toward input
tokens. Semagentic also sends Mistral images from messages and tools.

Semagentic asks Gemini to skip saving requests for later retrieval by
sending `store: false`. Check the provider's terms for how it handles the
content it receives. See [Google's Gemini API terms](https://ai.google.dev/gemini-api/terms)
and [What is sent to the voice model's provider](#what-is-sent-to-the-voice-models-provider).

The [gateway](#gateway-and-egress) attaches a hosted API key only to
requests for its provider's host or its `www.` equivalent. Setting
`OPENAI_API_KEY` won't authenticate a custom model server.

For **Ollama**, Semagentic requests the full context length reported by
`/api/show`. If the lookup fails, Ollama chooses a length. A short context
can cut off the beginning of a prompt, including instructions and tools.
A long context can make the model slow or prevent it from loading.
Use `ollama ps` to check the loaded model's context and GPU usage.
Ollama also receives earlier reasoning and images from messages and tools.

### Thinking

**Thinking** controls whether a model can spend tokens reasoning before
answering. **Thinking level** controls how much effort it uses. It is
grayed out while thinking is off, or when the model has no named levels.
Choose **Default** to let the provider pick its own level. **Off** is
available where the model has an off setting. Claude Sonnet 5.5 calls this
**Between tools only** because it can still reason after a tool call.

In a task’s [YAML configuration](#workflowyaml), use `thinking_level` for a named level or `thinking_budget`
for a numeric setting. Leave both unset to use the provider's default.
A zero budget asks for off where available. Haiku 4.5 uses a positive budget
for manual extended thinking. The OpenAI and Fireworks adapters map positive
budgets to `low`. Mistral Small 4 uses `none` for minimal reasoning without
a thinking chunk.

The values vary by model. For example, GPT-6.2 Sol accepts `low`, `medium`,
`high`, `xhigh`, and `max`, with thinking always on. Claude Haiku 5.5,
Sonnet 5.5, Opus 5.5, and Fable 5.1 and 5.2 also offer those five levels.
See the model's entry in [the known models list](#the-known-models-list)
for the options Semagentic presents and validates.

When a model accepts neither a saved level nor a saved budget, the editor
keeps the setting and shows a warning. Choose **Use model defaults** to
clear the setting. A manually entered id with unknown capabilities uses
the provider's own validation. Ollama models use the controls reported
by their server, which can include on and off or named levels.

Leave `temperature` unset for Claude models whose catalog entry has
`supports_temperature: false`. The Gemini adapter omits `temperature`
from its requests.

### The known models list

The editor reads hosted models from `<project>/system/known_models.yaml`.
Each project gets a copy at creation. Edit this copy and reload the editor
to see changes. You can add a model under `models` using this format.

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
| `provider` | Picker section, such as OpenAI, Anthropic, Google, Fireworks or Mistral; routing still uses the id prefix. |
| `model` | Model id, as sent to the provider and saved in the task. |
| `label` | Optional. The name the editor and chat show, and that may be typed or written in a task's `model` in place of the id. Defaults to `model`. |
| `context_window` | Request token capacity, used to size automatic history. |
| `max_output_tokens` | Response ceiling used by the editor. |
| `default_output_tokens` | Response budget assigned when choosing this model. |
| `cached_input_price` | Optional. The provider's standard US dollars per million cached input tokens. Sets the entry's cost mark. |
| `cost_band` | Optional. `1`, `2` or `3` for the `$`, `$$` or `$$$` mark, for a model with no cached input price. Ignored when a price is set. |
| `cost_note` | Optional. The price in words, shown when you hover over the mark of a model with no cached input price. |
| `thinking` | Optional. A mapping with `mode` (`adaptive` or `manual`), `can_disable`, `supports_budget`, and optional `levels`, `default_level`, and `off_mode`. Use `null` to mark the controls as unknown. |
| `supports_temperature` | Optional. Whether the Claude Messages API accepts custom temperature for this model. |
| `kind: unlisted` | Holds capabilities for a model entered by id. The picker omits the entry and token limits are optional. |

Hover over a cost mark in the picker to see the price recorded in your
project's list. Use the marks to compare models across providers.

| Mark | Meaning | Dollars per million cached input tokens |
| --- | --- | --- |
| `$` | Cheap | Under 0.05 |
| `$$` | Moderate | 0.05 to under 0.20 |
| `$$$` | Expensive | 0.20 and up |

The marks are estimates. Check the provider's current prices before
budgeting a run. [Voice models](#voice-models) use a manually assigned band
and a note about audio pricing. Models with neither a price nor a band have
no mark. The shipped list sorts each provider's priced models from lowest
to highest cached input price, followed by voice models.

An **embedding model** turns text into numbers so searches can match
meaning as well as keywords. Entries with `kind: embedding` supply the
choices for [document indexes](#building-and-managing-an-index) and
[visitor memory](#memory-settings-and-visitors). They use input prices and
omit chat model limits.

```yaml
  - provider: OpenAI
    model: openai/text-embedding-3-small
    kind: embedding
    label: text-embedding-3-small
    input_price: 0.02
```

| Field | Meaning |
| --- | --- |
| `provider` | Menu section. Semagentic supports OpenAI for embeddings. |
| `model` | The provider in lower case, a slash, and the id sent to the provider. Saved in the document folder's `index.embedding` setting under the task's `sources` field. |
| `kind` | `embedding`. |
| `label` | Optional. The name the **Documents** tab shows. Defaults to `model`. |
| `input_price` | Optional. The provider's standard US dollars per million input tokens. Sets the cost mark, over the same ranges as above. |
| `cost_band`, `cost_note` | Optional. As above, for a model with no input price. |

If the list has no embedding entries, **Keyword and vector search** is
unavailable for new document indexes. Existing indexes can still answer
searches. To restore missing entries, copy them from the
[shipped list](../../semagentic/known_models.yaml).

**Editing and updating the list**

The picker follows file order. It skips invalid entries. If the file
can't be read or parsed, the hosted list is empty. A missing file is
recreated from the shipped list. To start over, **back up your edited
copy** and move it out of `system/` before reloading. [Project reset](#project-reset)
also restores the shipped list and deletes project data.

A listed label takes priority over a bare Ollama tag. For example, use
`ollama/kimi-k3` to select the local model explicitly. Hover over the
model button to see its full ID.

From a [source checkout](#from-a-source-checkout), preview changes against
the models.dev catalog. Without `--file`, the script checks the repository's
shipped list. To check your project's copy, run the first command. Run
the second only after reviewing the report.

```bash
python tools/update_known_models.py --file ~/bots/first/system/known_models.yaml
python tools/update_known_models.py --file ~/bots/first/system/known_models.yaml --write
```

- The report lists price and limit differences, missing entries, and new
  releases. Use `--since YYYY-MM-DD` to set the release cutoff.
- `--write` updates prices and capabilities and sorts the file. It keeps
  existing token limits by default. Check limits against the provider's
  documentation before using `--write-limits`, which also applies catalog
  limits and implies `--write`.
- `--add ID` adds a catalog model and implies `--write`. For an embedding
  model, include the provider, as in `openai/text-embedding-3-large`.
- `--metadata FILE` applies a YAML mapping of model IDs to field overrides
  after catalog values. A partial `thinking` mapping changes only the fields
  you specify. Include `--write` to save the changes.

### Local models on vLLM and Ollama

On the task's **Agent** tab, open **Model > Local model...** and select `vllm`
or `ollama`. Enter the model name as it appears on the server, then press Enter.
The picker starts with the engine's default address and remembers the last
address you entered for each engine.

If [editing YAML](#workflowyaml) directly, set `config.model` using the engine prefix. If the model
server listens at a different address, enter it in the picker or set the
task's `config.base_url`. The [gateway](#gateway-and-egress) makes model requests, so `localhost`
refers to the machine running Semagentic. Loopback requests bypass the proxy.
The Semagentic editor usually runs on port `8080`. See
[the editor's server address](#the-server-and-the-address-it-prints).

**vLLM** uses `http://localhost:8000/v1` by default. The server must support
Responses API streaming and tool calls.

```yaml
config:
  model: vllm/Qwen2.5-Coder-32B-Instruct
```

[sh/serve_qwen3_6_35b.sh](../../sh/serve_qwen3_6_35b.sh) is a worked vLLM
launch example with tool-call and reasoning parsers.

**Ollama** uses `http://localhost:11434` by default.

1. **Start the server.** If the Ollama app or service is already running, use
   that instance. To start it from a terminal, run `ollama serve` and leave
   that terminal open.
2. **Download and run the model.** Open a second terminal and run these commands.

   ```bash
   ollama pull qwen3.5
   ollama run qwen3.5
   ```

   At the `>>>` prompt, type a short message and wait for a reply. This checks
   that Ollama can load the model and generate text. Type `/bye` to exit the
   chat. See the [Ollama CLI reference](https://docs.ollama.com/cli) and the
   [Qwen3.5 model page](https://ollama.com/library/qwen3.5).
3. **Check that the model is loaded.** Run `ollama ps` soon after getting a
   reply and look for `qwen3.5:latest` under **NAME**. **PROCESSOR** shows
   whether the model is in CPU memory or on the GPU, and **UNTIL** shows when
   Ollama expects to unload it. `ollama ls` lists downloaded models, including
   models that have been unloaded. Ollama unloads idle models after five
   minutes by default and loads them again when the next request arrives.
   See the [Ollama FAQ](https://docs.ollama.com/faq#how-can-i-tell-if-my-model-was-loaded-onto-the-gpu).

From the machine that runs Semagentic, query `/api/ps` to check the Ollama
endpoint. Use the task's `base_url` if you configured a custom address.

```bash
curl -fsS http://localhost:11434/api/ps
```

An entry in `models` shows a loaded model. A response of `{"models":[]}` means
the server is reachable and no models are loaded. See the
[Ollama running models API](https://docs.ollama.com/api/ps).

Use the same tag in your task's configuration.

```yaml
config:
  model: ollama/qwen3.5
```

The bare tag `qwen3.5` also routes to Ollama. Using `ollama/` lets the editor
look up the model's limits and selects Ollama when a tag matches a hosted
model label. For a custom `base_url`, use the Ollama server's address, such as
`http://localhost:11435`. Semagentic appends native API paths such as `/api/chat`.
With Ollama running, send a message from **Test → Chat** on the task to verify
the connection. Ollama loads the model on demand.

## Chat server

Choose **Chat server** to let visitors chat with your workflow without
access to the editor. The built-in **Chat viewer** supports text, images,
[voice calls](#voice-calls) and [interactive maps](#interactive-maps-from-mcp-servers)
alongside the conversation. You choose [which tools the task can use](#tool-permissions) in the editor.

- **[Built-in hosting](#built-in-hosting)** runs with Semagentic. Try the
  Chat viewer on your computer or share it temporarily with someone else.
- **[External hosting](#external-hosting)** runs on your website. Use it
  for a chat bubble on your own domain with your site's login.

### Built-in hosting

1. With the server stopped, go to [Workflow settings](#workflow-settings). Set **Channel**
   to **Chat server** and click **Configure**.

   ![Map navigator workflow settings with Chat server selected and Configure beside the channel selector](images/chat_workflow.jpg)

2. In **Workflow > Channels > Chat server**, check that **Hosting** is
   **Built-in**. This is the default for new chat servers. Existing website
   connections keep **External** hosting until you change it.
3. Review **Who can use this bot** and **Max concurrent chats**. By default,
   visitors don't need an invitation. To limit access, choose
   [Invited visitors only](#inviting-visitors).
4. Open the task that replies to visitors. Under **Agent > Interaction**,
   choose **Yes — agent chats with visitors** for anonymous chat or
   **Yes — agent chats and remembers visitors** for
   [per-visitor memory](#turning-memory-on). You can change this setting
   while the server is stopped.
5. To send visitors a link in advance, return to **Workflow > Channels >
   Chat server** and [prepare a remote link](#local-and-remote-access).
6. Press **Start server**. Semagentic starts one
   [chat server container](#docker-containers) for the project and keeps
   your current page open. You can test locally without a website,
   `CHAT_SERVER_TOKEN` or Cloudflare.

![Running built-in Chat server with Address set to Temporary, a 24-hour link lifetime and Start sharing under Remote access](images/chat_server_builtin.jpg)

The green button above **Stop server** has two parts. **Open chat** is
the shortcut. The **…** on its right opens the options from any page in
the editor. Both appear only while the server is running with **Chat
server** selected and **Built-in** hosting.

### Local and remote access

**Local only** and **Remote access** choose how the browser reaches the
same running workflow. [Memory](#memory) determines whether the visitor needs a
personal sign-in link.

You can prepare remote links in **Workflow > Channels > Chat server**
before or after starting the server. Click **Start sharing** or, with
memory on, **Create sign-in link**. Use **Copy link** to send the address
to your visitor. Anyone who opens the link early sees an offline message.
They can reload the same page once you press **Start server**.

![Chat server before startup with a temporary Cloudflare URL, its expiry time, Copy link and Stop sharing](images/chat_server_shared.jpg)

While the server runs, **…** beside **Open chat** offers the same remote
controls. The channel page and dialog share the tunnel and the latest
sign-in link in this editor tab. **Open chat** reuses the existing link.

| What you want to do | Memory off | Memory on |
| --- | --- | --- |
| Try it on this computer | Click **…** and choose **Open chat** beside **Local only**. | Choose **Local only** and create a [visitor sign-in link](#visitor-sign-in). |
| Let someone try it on another device | Set **Address** to **Temporary**, choose a **Link lifetime**, click **Start sharing** and copy the [shared link](#sharing-the-chat-viewer). | Under **Visitor sign-in** on the channel page, create a private link for that visitor. |
| Use the same address after restarting | [Connect your domain](#permanent-chat-address), then click **Start sharing**. | Connect your domain and issue a private sign-in link. Start sharing again to reuse unexpired links. |
| Open it again from the sidebar | **Open chat** uses the shared address while sharing is active and the local preview otherwise. | **Open chat** uses the latest valid link for the selected visitor and connection. If there isn't one, it opens the options. |

**Local only** opens a project-specific `chat-….localhost` address on the
editor port, including a port forwarded through SSH or VS Code Remote.
Open the editor through `127.0.0.1`, `localhost` or `[::1]` for local chat.
The Chat viewer has its own cookies and browser storage. A `localhost`
link opened on a phone points to the phone itself. Use **Remote access**
to test from the phone.

**Remote access** offers **Temporary** for short tests and **Permanent**
for a reusable address on [your own domain](#permanent-chat-address).
Both use Cloudflare Tunnel. Traffic passes through Cloudflare. Only the
Chat viewer and its chat API are shared. Keep the editor address and
token private. Temporary addresses need no Cloudflare account or domain.

**The first time you use remote access**, Semagentic looks for the
`cloudflared` executable on the host's `PATH` or at `~/cloudflared`. If
it's missing, choose **Download and continue** when prompted. Semagentic
downloads the official release for your machine, verifies its checksum
and saves it as `~/.semagentic/bin/cloudflared` for reuse across projects.
The download runs under your account on the machine hosting Semagentic,
without an administrator password. Visitors only need a browser.

![Download cloudflared dialog offering Cancel or Download and continue for the host user](images/chat_client.jpg)

**Cancel** leaves local chat available and stops the requested action
before any download. You can try again later. Automatic download supports
Linux (including WSL 2) and macOS on x86-64 and ARM64. You can also
[install cloudflared manually](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/).

The tunnel opens only when you click **Start sharing** or create a remote
sign-in link. Semagentic reuses it across visitors. Closing the dialog or
choosing **Local only** leaves it running. Click **Stop sharing** to cancel
a prepared link or end sharing for everyone while keeping local chat running.
If a URL fails, see [Troubleshooting visitor links](#troubleshooting-visitor-links).

### Sharing the Chat viewer

With **memory off**, go to **Remote access** on the Chat server page or
in the sidebar's **…** dialog. Set **Address** to **Temporary** and choose
a **Link lifetime** of **24 hours** (default), **48 hours** or **72 hours**.
Click **Start sharing**.
The clock starts when the address is created, even before server startup.

![Open chat dialog with Local only and Remote access options, Address set to Temporary, Link lifetime and Start sharing](images/chat_open.jpg)

When the shared address appears, click **Copy link** to send the full
address to a visitor. Click **Open chat** in the sidebar or beside the
address in the dialog to test it yourself. The drawings shorten addresses
and codes with `…`.

![Open chat dialog with the shared address, Open chat, Copy link, Stop sharing and the expiry time](images/chat_shared.jpg)

Both screens show the expiry in your local time. Opening or copying the
link keeps the same deadline. At expiry, remote access ends for everyone.
Local chat stays available while the server runs. To change the lifetime,
click **Stop sharing** and create a new link. A temporary tunnel can also
close early if the connection drops.

Anyone with this link can reach the page. Each browser has its own chat.
Review [admission and invites](#admission-and-invites) before distributing
the link. Messages can incur model charges. Each chat allows 10 messages
per minute, and each address can open 30 chats per hour.

### Permanent chat address

The admin needs a [Cloudflare account and a domain using
Cloudflare DNS](https://developers.cloudflare.com/tunnel/get-started/).
If you registered your domain elsewhere, you can keep your registrar.
[Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/) is available
on the Free plan. You pay your registrar for the domain and Cloudflare
for any paid services you choose. Semagentic uses your account and
doesn't purchase a subscription. Visitors need only a browser.

1. In **Workflow > Channels > Chat server**, choose **Built-in** hosting.
2. Under **Remote access**, set **Address** to **Permanent**.
3. Enter an unused hostname such as `chat.example.com` and click
   **Connect Cloudflare**. If prompted for `cloudflared`, choose
   **Download and continue**.

   ![Chat server settings with Address set to Permanent, chat.example.com in the Hostname field and the Connect Cloudflare button](images/chat_server_permanent.jpg)

4. Click **Open Cloudflare**, sign in and authorize the matching domain,
   such as `example.com`. Keep the authorization link private. Return to
   the editor within five minutes and click **Finish setup**.

   ![Remote access during authorization with Open Cloudflare, Finish setup and Cancel setup](images/chat_server_authorize.jpg)

5. Semagentic creates a named tunnel and DNS record in your account.
   Existing DNS records are never overwritten. The saved address is still
   offline. Click **Start sharing** to bring it online.

   ![Saved permanent address chat.example.com with Start sharing and Disconnect available while sharing is off](images/chat_server_ready.jpg)

If the workflow is stopped, click **Start server** so visitors can chat.

With **memory off**, visitors can open `https://chat.example.com`. Use
**Copy link** on the channel page to share the full address. You can also
click **…** beside **Open chat** in the sidebar to open or copy the link.

![Open chat dialog with the active chat.example.com address, Open chat, Copy link and Stop sharing, with no expiry time](images/chat_permanent.jpg)

With **memory on**, give each visitor their own [sign-in link](#visitor-sign-in).
Creating a remote sign-in link also starts sharing.

The address has no automatic expiry. **Stop sharing** or **Stop server**
takes it offline. After restarting, click **Start sharing** to bring it
back on the same machine and project. A permanent address keeps the usual
admission rules, sign-in deadlines and session limits. To withdraw an
individual visitor's access, use **Revoke sign-in**.

Setup uses a temporary Cloudflare account certificate. Semagentic keeps
only the tunnel credential and hostname under `~/.cloudflared/semagentic/`
on the host. Keep that folder private. A copied or exported project does
not include the connection. To retire the address, stop sharing and click
**Disconnect**. This removes the local credential. Remove the DNS record
and matching `semagentic-…` tunnel in your Cloudflare dashboard to release
the hostname and revoke any other copies of the credential. The tunnel ID
is the first part of the DNS record's `….cfargotunnel.com` target.

### Visitor sign-in

With **memory on**, both local and remote chats require sign-in. Without a
valid link, **Open chat** opens the same dialog as **…**. You can create a
link before the visitor has any saved memory. If access is restricted,
new visitors also need an [invite](#inviting-visitors).

**Try it locally**

1. Leave **Local only** selected.
2. Under **Visitor sign-in**, enter a stable account ID, such as `alex`.
   Use a different ID for each person. For a returning visitor, enter
   the same ID or select it from the list of saved built-in accounts.
3. Choose a **Link lifetime** of **24 hours** (the default), **48 hours**
   or **72 hours**, then click **Create sign-in link**.

![Open chat dialog with Local only selected, alex in the visitor field and Link lifetime set to 24 hours](images/chat_signin.jpg)

Click **Open chat** beside the generated link. The Chat viewer opens in
a new tab and shows `alex` in the header. **Copy link** gives you the
original link for use on this computer. The next click on the sidebar
shortcut goes straight to this visitor's chat.

![Open chat dialog over the editor with a local sign-in link for alex, a green Open chat button and Copy link](images/chat_signin_local.jpg)

**Give the same visitor remote access**

Go to **Workflow > Channels > Chat server**. If sharing is off, set
**Address** to **Temporary** or choose **Permanent** for a
[connected domain](#permanent-chat-address).

Under **Visitor sign-in**, enter or select the account ID. If the visitor's
link is already there, use **Copy link** to share it again. Otherwise,
choose the **Link lifetime** and click **Create sign-in link**.
Semagentic starts a tunnel if needed
and shows one private link for this visitor. The same account ID accesses the
same memory through either connection. **Creating a new link for `alex`
replaces the previous link for `alex`, even a local one.**

In this example, `chat.example.com` stays the same. The private sign-in link
for `alex` expires after **72 hours**.

![Chat server before startup with chat.example.com active and a 72-hour private sign-in link for alex beside Copy link](images/chat_server_signin.jpg)

Once the server is running, click **…** beside **Open chat** and select
**Remote access** to open or copy the same link.

![Open chat dialog with Remote access selected, chat.example.com active and Open chat and Copy link beside the private sign-in link for alex](images/chat_signin_remote.jpg)

**Verify the recipient before sending the link.** Anyone with it can sign
in as that visitor and access their memory through the workflow. Use
**Copy link** and send it privately. The Chat viewer removes the
`#signin=…` code from the address bar after opening the link. Copying
that address later loses the code.

**How long access lasts**

**Link lifetime** controls how long the visitor can use the link to sign in.
Each sign-in starts a separate **24-hour browser session**. For example,
with a 72-hour link, a visitor can use the same link to sign in again
the next day. Changing the dropdown affects the next link you create.

| Action | Effect |
| --- | --- |
| Close and reopen **…** | The editor tab remembers the latest link for the matching account and connection, including a link created before startup. Reloading the editor clears its copy. Links you've already sent still work. |
| Reuse a sign-in link | The 24, 48 or 72 hours start when you create the link, even if the server is stopped. Signing in again leaves the link's expiry unchanged. |
| Create another link for the same ID | The old link stops accepting sign-ins. Existing sessions continue. Other accounts keep their links. |
| Click **Sign out** in the Chat viewer | Ends that browser's session. The visitor can use the original link again while it is valid. |
| Click **Revoke sign-in** in the editor | Enter or select the account ID and confirm by typing `revoke`. This disables its link and signs it out on all devices. Saved memory remains. |
| Click **Stop sharing** | Remote links through that tunnel stop working immediately, even before their expiry. Temporary sharing gives you a new address next time. Resuming a permanent address allows still-valid links and sessions to work again. |
| Switch to **External** hosting or turn memory on or off before startup | Semagentic closes the prepared tunnel. Create fresh links after changing how visitors sign in. |
| Click **Stop server** | Local and remote access stop. After restarting, resume a permanent address or create a fresh temporary link. |

### Inviting visitors

An **invite** controls who may use the workflow. A **sign-in link**
identifies whose memory to use. With **Invited visitors only** and memory
enabled, a new visitor needs both. The invite admits the current browser
chat. A different browser can need another invite for the same account.
Ending a chat or hanging up keeps admission in the same browser.

1. Open **Workflow > Channels > Chat server** and set **Who can use
   this bot** to **Invited visitors only**.
2. Optionally enter a label and click **Create invite**. Save the command
   before leaving the page. Each code works once and expires after seven
   days.

   ![Built-in Chat server with invitation-only access, the list of allowed visitors, Create invite and a sample invite command](images/chat_invite.jpg)

3. Send the visitor their chat link and the displayed `/invite CODE`
   command privately. With memory enabled, have them open the sign-in
   link first, then send the command in that chat.
4. Use the refresh icon beside **Status** to check **Allowed visitors**.

While sharing is active, the clipboard icon beside the invite copies a
chat address with the invite attached. It carries no visitor sign-in
code. With memory on, use **Copy link** under **Visitor sign-in** for
the personal link and send the invite command separately.

### Using the Chat viewer

The conversation starts centered up to 1,200 pixels wide. The upper left
shows **Chat viewer** for anonymous visitors or the signed-in visitor's account
ID. Replies, images and maps show the interactive
task's name, such as `navigator`. The clipboard icon in the upper right
copies the conversation with those labels.
Signed-in visitors can also click **Sign out** to end their session in
this browser.

While you wait for a reply, you may see **Working…**, **Thinking…** or
the name of an MCP server, such as **Using mapbox…**, above the message
box. The status clears when the agent answers. Saved chats and clipboard
copies omit it. You can review the model's thinking text and tool calls
in the editor's **History**.

Click **Open interactive map** in a reply to see the map on the left.
During a voice call, look for the same button in the written reply.
The agent cannot see whether your browser opened the map.
On a phone in portrait orientation, the map opens above the conversation.
You can [explore the map](#interactive-maps-from-mcp-servers) while you type
or talk. Opening a different map replaces the one on display. Each map
remains available from its original message.

For a [voice task](#voice-calls), press **Call** and allow microphone
access. Opening the viewer alone leaves the microphone off.
You can send an invitation code before calling. Other typed messages
stay in the box until you send them during a call. Once you start a call,
the button changes to **Hang up**. Press it to stop the microphone and
end the conversation.

![Chat viewer with green circles around the account ID alex at the upper left, Sign out and the clipboard icon at the upper right, and End this chat below the message box.](images/chat_visitor.jpg)

By default, **Enter** sends a message and **Shift+Enter** starts a new line.
Use the sliders icon for **Chat settings**. Choose appearance, text size,
spacing and whether **Enter** sends or starts a new line. The up-arrow
button always sends. On interactive channels you can choose map size and
whether new maps open automatically in the visible tab. Reopening a chat
leaves saved maps closed. **Reset settings** restores the defaults.

Preferences stay in this browser for this address, project and account or
guest profile. A different sharing address or local port has its own settings.
Changing them leaves the workflow and other visitors' settings alone.

**End this chat** in a text chat and **Hang up** in a voice call clear
the conversation. The next message or call starts a new one.
The visitor stays signed in and keeps their saved memory.
Closing the tab leaves the chat available in the same browser while its
cookie and the saved records are available.

**Test memory across chats.** Sign in as `alex` and send “Please remember
that I prefer bike lanes on quiet streets.” Check for the saved fact in
[System > Visitors](#managing-visitors). Click **End this chat** and
ask “What kind of bike routes do I prefer?” in the new chat. This tests
recall across conversations. Use [System > History](#history) to inspect
both transcripts. Visitors see the replies and progress messages. The
full workflow transcript stays in the editor.

Each project stores its chat database under
`.semagentic/channels/chat_server/builtin/data/`. Protect this folder.
It contains private messages and account IDs. The server retains messages
for 30 days and limits the main database to 1 GiB. Deleting visitor
memory leaves chat history intact.

### Troubleshooting visitor links

| What you see | What to check |
| --- | --- |
| **Open chat** is missing | Check that **Workflow > Settings > Channel** is **Chat server**, **Hosting** is **Built-in** and **Status** is **Running**. |
| I want a local preview while sharing | Click **…** and choose **Local only**. With memory off, use **Open chat** in that row. With memory on, use a local sign-in link. |
| The visitor sees “Chat is offline” | Start the workflow with **Chat server** selected. The visitor can reload the same link. |
| The remote link won't load | A new address can take a few minutes to work. Keep the server and tunnel running and retry the same link. Check **Workflow > Channels > Chat server** for the current address. If sharing stopped, resume the permanent address or create and send a fresh temporary link. |
| The `cloudflared` download fails | Check that the host can reach GitHub and write to `~/.semagentic/bin/`. Retry the action. If verification fails again or your organization blocks downloads, ask your system administrator to install `cloudflared` on the host's `PATH`, then refresh Chat server settings. |
| Permanent setup fails | Check that the domain uses Cloudflare DNS, authorize that same domain and choose an unused hostname. If setup expired, click **Cancel setup** and connect again. After a failed DNS change, check the Cloudflare dashboard for leftover records or tunnels before retrying. |
| The page asks for a visitor sign-in link | Ask the admin for the full link from **Copy link** on the channel page or in the dialog. A plain tunnel address or a URL copied after sign-in lacks the code. |
| The page says “sender is not allowed” or asks for an invitation | Ask the admin to [create an invite](#inviting-visitors). Send `/invite CODE` with that code in the same visitor tab. After “You're connected,” resend the original message. The server can keep running. |
| The sign-in link is invalid or expired | Check the account and connection. Create a new link for the same ID if the old one expired, was replaced or was revoked. |
| The agent doesn't recall a detail | Check the account ID in the page header and ask the agent to remember the detail. [System > Visitors](#managing-visitors) appears after the first saved fact or profile. Check the entry there, then start a new call or chat with the same account. |

### External hosting

Use **External** when you run the chat server on your own site. Semagentic
connects to the site to collect messages and send replies, so the machine
running the workflow can stay behind a router. Each host has its own queue.
Website accounts and built-in accounts have separate [memories](#memory),
even when their IDs match.

**The versions must match exactly.** Use the website chat server ZIP from
the same release as Semagentic, including any prerelease or build suffix.
Even a patch difference stops the channel.

![Chat server settings with External hosting selected, the token name, and the chat server address](images/chat_server.jpg)

1. [Set up your website](#putting-the-chat-on-your-website) or
   [try the standalone demo](../../chat_serv/README.md#try-it-on-your-own-machine).
   Keep the chat server running.
2. In the editor, press **Stop server** if the workflow is running.
   Store the chat server token in [Manage secrets](#api-keys).
3. Under **Workflow > Settings**, choose **Chat server** and click **Configure**.
   Set **Hosting** to **External**, check the token name, and enter the
   **Chat server address**.
4. Check [who can use the chat](#admission-and-invites), press **Start server**,
   then send a test message from your website or the demo page.

| Value | Where to use it |
| --- | --- |
| Chat server token | Save it as `CHAT_SERVER_TOKEN`. It authenticates Semagentic to the server. Keep it private. |
| API address, e.g. `https://shop.example/chat/api` | Paste this into **Chat server address**. The server prints it when given `--public-url`. |
| Website or demo URL, e.g. `https://shop.example/chat/demo` with `--demo` | Open it in a browser to chat. Visitors never need the server token. |

The token belongs to the chat database. If the demo tunnel changes address,
update the API address in the editor. You can keep the same token as long
as you use the same database and haven't replaced the token.

The [relay connects through the proxy](#gateway-and-egress). It needs a public
HTTPS address on port 443, without a username, query, or fragment. For a
standalone server on the same machine, use the demo tunnel to provide that
address.

**What visitors see**

- Each visitor gets a chat of their own. **×** hides the panel; **End chat**
  clears it and ends the conversation on Semagentic. The next message starts
  a fresh conversation without needing another invite. On larger screens,
  drag the corner grip or focus it and use the arrow keys to resize the panel.
- Any visitor can chat until you choose **Invited visitors only**. Then a
  visitor types `/invite CODE` into the bubble, or opens any page of your
  site with `?chat_invite=CODE` added to its address.
- Replies are sent as text and images. The bubble shows simple Markdown
  formatting, and each image under the text. A map tool's image is sent like
  any other. The external website bubble always uses static rendering.
- An image is PNG, JPEG, WebP or GIF, up to 10 MiB. The website's web server
  must let requests of about 14 MiB through to the chat server; the chat
  server's README says how.
- Messages and end requests sent while the server is stopped wait in the chat
  server. They arrive when the server starts. The first start begins from the
  chat server's latest message, so earlier chats are not handed to the
  workflow.
- The chat server address and the token name cannot change while the server
  runs. A new address or token name starts afresh from the chat server's
  latest message.
- Long replies split at 16,000 characters.
- To remember visitors across chats, enable [Memory](#memory) and have your
  site [identify signed-in visitors](#telling-the-chat-who-is-signed-in).

### Putting the chat on your website

Run the chat server on your website to give each customer a private
conversation with the workflow.

The examples use `shop.example` as the website's address. Use your own
address in its place.

**How it fits together**

```
visitor's browser ──► https://shop.example          your pages, with the chat button
                      https://shop.example/chat/ ──► chat server, on the same server
                                                         ▲
                                  Semagentic install ────┘ collects messages, sends replies
```

Your web server forwards requests under `/chat/` to the chat server. The
chat server keeps each visitor's messages. Semagentic connects to the
same site at `/chat/api` to collect messages and deliver replies.

**Before you start**

- You need a server you can install programs on, with Python 3.10 or later.
- The website must already be served over HTTPS, here by nginx. Another web
  server can forward the same paths. See the
  [website guide](../../chat_serv/README.md) for details.
- You need permission to run a Python service and configure forwarding
  for `/chat/`. If your hosting plan doesn't allow that, use
  [built-in hosting](#built-in-hosting) for testing.

**1. Download the website chat server**

Choose `semagentic-chat-server-<version>.zip` from the matching
[Semagentic release](https://github.com/semagentic/semagentic/releases).
The [website guide](../../chat_serv/README.md#set-it-up) also covers building
the ZIP from source. Transfer that one file to your host and extract it,
using your downloaded filename.

```bash
python3 -m zipfile -e semagentic-chat-server-0.1.0.zip /srv
```

This creates `/srv/chat_serv/`. The service uses Python's standard library
and serves the bubble script itself. Your site can run it without installing
Semagentic, Docker or Cloudflare. Use a dedicated service account, called
`semagentic-chat` here. Give it read access to the code and a private,
writable directory at `/srv/chat-data/`. Keep both outside the web root.
Run the Python commands below as that account.

**2. Start it once, and save the token and the address**

```
cd /srv
python3 -m chat_serv serve --database /srv/chat-data/chats.sqlite3 --port 8080 \
    --public-url https://shop.example --trust-forwarded-for
```

| Part | What it is |
| --- | --- |
| `--database /srv/chat-data/chats.sqlite3` | The file the chats are kept in. It is made on the first start. |
| `--port 8080` | Where the chat server listens. Only the server itself can reach it there; visitors reach it through the website. |
| `--public-url https://shop.example` | The website's address, so it can tell you its own full address. |
| `--trust-forwarded-for` | Count visitors by their own address, which nginx passes along in step 4. Its limit of 30 new chats an hour from one address needs it. |

The first start prints two lines to save:

```
chat server token: k3J9fQ…
Enter https://shop.example/chat/api as the chat server address in Workflow > Channels > Chat server.
```

The token is shown only this once. Copy it somewhere safe. Then press
**Ctrl+C** to stop the chat server.

To make a new token later, such as when the old one is lost, run
`make-token` in `/srv`:

```
python3 -m chat_serv make-token --database /srv/chat-data/chats.sqlite3
```

The new token appears once and replaces the old one immediately. The chat
server keeps running. Update `CHAT_SERVER_TOKEN` in [Manage secrets](#api-keys)
and restart the workflow so it uses the new token.

**3. Keep it running**

So that it keeps running after you log out and after the server restarts,
make it a system service. Save this as
`/etc/systemd/system/semagentic-chat.service`:

```
[Unit]
Description=Semagentic chat server
After=network.target

[Service]
User=semagentic-chat
WorkingDirectory=/srv
ExecStart=/usr/bin/python3 -m chat_serv serve --database /srv/chat-data/chats.sqlite3 --port 8080 --public-url https://shop.example --trust-forwarded-for
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then start it:

```
sudo systemctl enable --now semagentic-chat
```

**4. Send the website's `/chat/` addresses to the chat server**

nginx answers every address of the website. Tell it to hand the ones that
start with `/chat/` to the chat server. In nginx's configuration for the
website, inside its `server { … }` block, add:

```
location /chat/ {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_read_timeout 40s;
    proxy_buffering off;
    client_max_body_size 16m;
}
```

| Line | Why it is there |
| --- | --- |
| `proxy_pass http://127.0.0.1:8080;` | Hands the request to the chat server from step 2. |
| `proxy_set_header X-Forwarded-For $remote_addr;` | Tells the chat server which visitor it is. |
| `proxy_read_timeout 40s;` | Waits up to 40 seconds for the chat server to answer. The chat server may wait up to 25 seconds for a new message before it answers, so this must be longer. |
| `proxy_buffering off;` | Sends each answer on as soon as it is ready. |
| `client_max_body_size 16m;` | Lets the workflow's images through. nginx refuses anything over 1 MB until told otherwise. |

Reload nginx:

```
sudo nginx -s reload
```

To check, open `https://shop.example/chat/semagentic-chat.js` in a browser. It
should show a page of JavaScript. An error page means nginx is not handing
`/chat/` to the chat server.

**5. Add the chat button to your pages**

Add this line to the website's page template, just before `</body>`:

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

Open any page of the website. A round chat button is in the bottom-right
corner. To change it, add any of these to the line:

| Attribute | What it changes | Example |
| --- | --- | --- |
| `data-title` | The title at the top of the chat | `data-title="Ask us"` |
| `data-greeting` | A first line shown in the chat | `data-greeting="Hi! How can we help?"` |
| `data-color` | Custom chat color. Defaults follow the device theme. | `data-color="#1a7f37"` |
| `data-side` | `left` puts the button on the left | `data-side="left"` |
| `data-identity` | Who is signed in, for [memory](#memory). Your server writes it for each page. | See [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in) |

**6. Send the token and the address to the workflow admin**

Send the two lines you saved in step 2 to whoever runs the Semagentic
install. They enter them under [External hosting](#external-hosting). Once their server is running, a message typed
into the chat button gets an answer.

**Trying it on your own computer first**

The chat server can run on your own computer, with a demo page, before it
goes on the website. The install can only reach it at a public HTTPS address,
so the demo gets a temporary one from Cloudflare, which needs no account. The
README's "Try it on your own machine" has the steps.

**Looking after it**

- For an [upgrade](../../chat_serv/README.md#upgrade-the-service), stop the
  service, back up the data directory and replace only `/srv/chat_serv/`
  with the folder from the new ZIP. Restart with the same database path,
  token and API address. Use the ZIP for the exact Semagentic version
  running the workflow.
- The chats are your customers' messages, in `/srv/chat-data/chats.sqlite3`. Decide
  who may read the file. Messages are deleted 30 days after they are sent;
  add `--retention-days` to the command to change that.
- Keep the token secret. If it leaks, make a new one: in `/srv`, run
  `python3 -m chat_serv make-token --database /srv/chat-data/chats.sqlite3`. The old one
  stops working, and the workflow admin needs the new one.
- Where the law asks for it, tell visitors they are talking to an automated
  assistant. `data-greeting` is one place to say so.

## Memory

Memory lets the workflow remember each signed-in visitor
across chats. It works on the **Chat server** channel only. Each visitor who
is signed in has a profile and a set of dated facts. The
interactive task reads and updates them while it chats. Built-in hosting
requires sign-in when memory is on. On an externally hosted website,
anonymous visitors can still chat without memory.

Memory is kept in the project folder. Each fact is a Markdown file, so you can
read and audit it with ordinary tools. See
[Where memory is kept](#where-memory-is-kept).

Try the [Trip Planner playbook](../../playbook/trip_planner_memory/README.md)
to save a budget, resume a trip in a new chat and check what a second
visitor can see.

### Turning memory on

1. Press **Stop server**. Memory cannot be turned on or off while the server
   runs.
2. In **Workflow > Settings**, choose **Chat server** as the input channel.
3. Open the task that talks to visitors. On its **Agent** tab, set
   **Interaction** to **Yes — agent chats and remembers visitors**. To keep chatting
   without memory, select **Yes — agent chats with visitors**. To move
   interaction to a different task, set **Interaction** to **No** on the
   current task first.
4. Review the default **Memory instructions** on that task's **Memory** tab.
   Check the [Compaction schedule](#compaction) and model before starting the server.
5. Press **Start server**. For built-in hosting, use
   [Visitor sign-in](#visitor-sign-in). For external hosting, follow
   [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in).

![Agent tab with visitor memory enabled. The Memory tab appears between Code and Schedule.](images/chat_interaction.jpg)

### The Memory tab

When you choose **Yes — agent chats and remembers visitors**, open **Memory**
after **Code**. The editor fills in **Memory instructions** with a starting
prompt you can use as written or edit.

> Remember the visitor's preferences, goals, and commitments that will help in
> future chats. Keep their profile up to date. Save dates for time-sensitive
> details and remove them when they expire. Never store passwords, payment
> details, or government ID numbers.

Describe what belongs in a visitor's profile, which details to save as dated
facts, and what to leave out. For a scheduling assistant, you might add
“Keep the visitor's time zone and availability current. Save only confirmed
meetings and remove them after their end time.”

Live chat and memory compaction both use these instructions. Keep the
agent's role and tone in **System prompt**. If you clear **Memory instructions**,
select **Use default** or write a new prompt. A pulsing brain on the tab and
beside the task marks a missing prompt. The server requires instructions
when memory is enabled.

The workflow saves the text as `memory_instructions`. When you open a workflow
that uses `memory_schema`, the editor combines its headings, categories,
capture rules and exclusions into one prompt. The next save writes that text.
Custom instructions remain editable when you switch off memory or change
channels. Only the interactive task can use them. Clear them before making
that task noninteractive. The [memory settings](#memory-settings-and-visitors)
appear only when the task uses memory. [Visitors](#managing-visitors) appears
under **System** once the project has a saved fact or a nonempty profile.

### Memory tools

On the **Agent** tab, choosing **Yes — agent chats and remembers visitors** adds four
tools to **Actions allowed**. Changing to either of the other options hides all four.
The tools are managed together and never saved in `allowed_tools`.

| Tool in the editor | Internal tool name | What it does |
| --- | --- | --- |
| Search memory | `MemorySearch` | Finds the saved facts that best match a question. |
| Save to memory | `MemorySave` | Saves one fact, or rewrites a saved one. |
| Forget from memory | `MemoryForget` | Deletes one fact and discards the visitor's search index. |
| Update visitor profile | `MemoryUpdateProfile` | Replaces the visitor's whole profile. |

The tools run in the gateway and can reach only the signed-in visitor’s own
memory. When a visitor asks the assistant to forget something, the assistant
is instructed to remove it from the profile and delete matching facts.
Deleting saved memory cannot retract text already in an open chat, message
history, an audit log or a request sent to a model.

At the start of each signed-in chat or voice call, the task receives the memory
instructions and the visitor's current profile. Reconnecting after a dropped
call also reloads the profile. If the profile is empty, the task also receives
up to five recent facts that have no expiration date and fit within the
profile size limit. This lets it use a saved preference, such as what to
call the visitor, before the first profile update. It can search the other
facts as needed.

When your memory instructions permit it, the agent is asked to save stable
details such as a preferred name as soon as the visitor introduces themselves.
A new chat has access to saved memory. It doesn't receive the transcript of
an ended chat. You can check what the agent saved under **System > Visitors**.
The task treats saved details as data from earlier conversations.
The sign-in account ID and email stay outside the task.

### Telling the chat who is signed in

This part is for your website's developer. The chat server cannot read your
website's login cookie, so your website's server tells it who is signed in,
with a short note it signs.

1. In `/srv`, make the secret the notes are signed with:

   ```
   python3 -m chat_serv make-identity-secret --database /srv/chat-data/chats.sqlite3
   ```

   It prints the secret. Store it on your website's server as you would a
   password. Never put it in a page. Running the command again makes a new
   secret, and notes signed with the old one are refused. The chat server
   does not need a restart.
2. When your server renders a page for a signed-in visitor, it makes a note
   and adds it to the chat button's script tag as `data-identity`:

   ```html
   <script src="/chat/semagentic-chat.js" data-api="/chat/api" data-identity="NOTE" defer></script>
   ```

   A page for a visitor who is not signed in has no `data-identity`.

A note is `<payload>.<signature>`, both base64url. The payload is JSON:

| Field | What it holds |
| --- | --- |
| `sub` | The account's id on your website, at most 256 characters. Use an id that stays the same when the email address changes. |
| `email` | The account's email address, at most 254 characters. It may be empty. |
| `exp` | When the note expires, in Unix seconds. Choose a time longer than a visitor keeps a page open, such as a few hours. |

The signature is HMAC-SHA256 of the payload's base64url text, keyed with the
secret. Any server language can make one. In Python:

```python
import base64, hashlib, hmac, json, time

def chat_identity(secret: str, account_id: str, email: str) -> str:
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
    payload = b64(json.dumps({"sub": account_id, "email": email,
                              "exp": int(time.time()) + 4 * 3600}).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    return payload + "." + b64(signature)
```

The bubble sends the note with every request, and the chat server checks it
each time:

- A note with a wrong signature or a passed `exp` is refused. So is any note
  while the chat server has no secret. The bubble then says
  **Please reload the page to keep chatting.** A refused note is never
  treated as no note.
- A chat keeps the identity it started with. When another account signs in,
  the visitor signs out, or a visitor who was not signed in signs in, the
  chat ends. The next message starts a new chat.

<a name="memory-settings-and-users"></a>

### Memory settings and visitors

The **Memory** tab shows the following settings below the prompt.
The editor saves these settings and the choice to remember visitors
immediately in the project's Chat server configuration. Opening a workflow file alone cannot turn on memory.

![Memory tab showing instructions, profile and fact limits, and the daily compaction schedule](images/memory.jpg)

| Setting | Default | What it changes |
| --- | --- | --- |
| **Embedding model** | **None (keyword search only)** | The model the memory index's vectors come from. Its API key must be stored under **Manage secrets**. |
| **Profile size** | 4,000 characters | The longest profile a visitor may have, from 500 to 20,000 characters. |
| **Facts per visitor** | 200 | The most facts a visitor may have, from 10 to 100,000. A new fact past it is refused until one is deleted or rewritten. |
| **Compaction model** | The Agent tab's model | Pick a separate model from the [model menu](#choosing-a-model). **Use agent model** restores the link, including the agent's local model address and **Default output tokens**. |
| **Compaction schedule** | Every day at 3 AM in your browser's time zone | Choose when [memory compaction](#compaction) runs. The schedule is active whenever memory is on and the Chat server workflow is running. |
| **Compaction instructions (optional)** | Blank | Tell the model which details to merge, keep or remove during compaction. |

Projects with memory enabled and no saved schedule use 3 AM UTC. Memory
compaction runs on schedule even if an older project had it switched off.
The schedule shows the next run and the outcome of the last one. Press
**Run now** to start a pass while the server is running. After three failed
passes in a row, compaction pauses until you press **Resume**.

### Managing visitors

**System > Visitors** appears when the project has at least one saved fact
or a nonempty visitor profile. The row can appear during a call as soon as
the agent saves something. You can review memory even with the server
stopped. To create or revoke a link, use [Visitor sign-in](#visitor-sign-in)
in the sidebar's **Open chat …** dialog.

The list shows their built-in account ID or external email and fact count.
Click a visitor to open their memory files. **Profile** opens first.
The profile summarizes details the agent should know at the start of each
signed-in chat, such as a preferred name or time zone. The agent can update
it during a chat, [memory compaction](#compaction) can rewrite it from saved
facts, and you can edit it here.

Saving a fact doesn't automatically update the profile. When **Empty** appears
beside **Profile** in the file list, the document pane stays blank. The agent
can still start a chat with up to five recent facts without expiration dates
that fit the profile size limit. It can search **Facts** for other details.

![Visitors page with Profile selected above a list of facts and a preview of the visitor's profile.md file](images/users.jpg)

- Select a fact to read it. Hover over its entry in the list to see its
  category, tags and dates. **Filter facts** searches the text, category
  and tags. Drag the divider to resize the list. In a narrow window the
  list appears above the document.
- Toggle **Markdown preview** to see the [file on disk](#where-memory-is-kept)
  as raw text, including a fact's YAML metadata. Use **Refresh visitors** to
  reload the saved files after a chat or compaction.
- Select **Profile**, click **Edit profile**, then press **Save profile**
  after editing. You can open a fact and return to **Profile** without
  losing your draft. If a chat or compaction changed
  the profile while you were editing, the page shows the latest saved profile
  above your draft when you try to save. Merge the changes and save again.
- Facts are read-only in the editor. A signed-in visitor can ask the agent
  to correct or forget a detail in chat.
- To forget a visitor, click the **Forget visitor** trash icon beside their
  fact count and type `forget` to confirm. This ends the visitor's open chats
  and stops any compaction in progress for that visitor. It then deletes
  their memory folder and their entry in the visitor list. A returning visitor
  starts with empty memory. To disable their sign-in link too, use
  [Revoke sign-in](#visitor-sign-in).

Deleting or rewriting a fact discards that visitor's search index immediately.
Keyword search continues over the remaining facts. Vector search resumes
after a successful rebuild.

### Compaction

Memory compaction keeps each visitor's saved facts and profile up to date
across chats. For example, if a visitor reschedules a meeting, compaction
can remove the old date and update their profile with the new one. It also
merges duplicates, removes expired facts, groups related facts under
consistent categories and rebuilds the visitor's search index.

- Each scheduled pass checks for changed facts, a missing index or a change
  to the embedding model. If the facts are already up to date, Semagentic
  can retry a failed build or switch embedding models without running the
  compaction model again.
- An open chat takes priority. Semagentic skips that visitor or stops
  compaction if the chat opens mid-run. The next pass checks again.
- Semagentic processes one visitor at a time. Each compaction task runs for
  up to 30 minutes in its own sandbox with access only to that visitor's
  memory tools. These tools run without approval. The task has no web,
  shell, MCP or publishing tools.
- If compaction fails for any visitor, the pass counts as failed.
- Look for **Memory compaction** in **History** alongside other
  scheduled runs. Each call to the compaction model uses tokens, so costs
  can rise with the number of active visitors.

Search works before the first compaction pass. Semagentic searches new and
changed facts by keyword. With no index, it searches all facts by keyword.
Choosing **None** stops new searches from using embeddings, including in
open chats. If you switch embedding models, searches use keywords until
compaction rebuilds the visitor's index with the new model.

### Where memory is kept

```text
<project>/.semagentic/memory/
  users.json                  each account id, its user id, email, and chats
  <user id>/
    profile.md                the visitor's profile
    facts/<fact id>.md        one fact per file
    facts.rev                 a revision that changes on each fact edit
    consolidated.sha256       a fingerprint of the last tidied facts
    index.sqlite              the search index built during compaction
```

A fact file has YAML front matter, then the fact:

```markdown
---
category: Meeting
tags: [dana, work]
occurred_at: '2026-12-14T09:00:00+01:00'
valid_until: '2027-03-31'
created_at: '2026-12-10T14:02:11Z'
updated_at: '2026-12-10T14:02:11Z'
source_conv: c_9f2k4m
---
Weekly sync with Dana, every Monday at 09:00.
```

- Memory is never mounted in a task's sandbox. The gateway reads and writes
  it for the one task it is granted to.
- [Project reset](#project-reset) deletes every visitor's memory.
- An [export](#the-project-file) carries the memory settings and the Memory
  tab, but no visitor's memory.

## Voice calls

A task on a [voice model](#voice-models) takes calls in the built-in
Chat viewer. It keeps its prompt, conversation history and connections to
other tasks. You can also [test a voice task](#testing-a-voice-task) in the editor.

![Agent tab with a microphone beside gpt-live-1 and Interaction set to Yes](images/voice_models.jpg)

To set one up:

1. Under **Workflow > Settings > Channel**, select **Chat server** with
   [Built-in hosting](#built-in-hosting).
   Add the voice model's key under **Manage secrets**.
2. On the task's **Agent** tab, choose a voice model under **Model** and write
   a **System prompt**. Voice models have a microphone beside their name.
   **Interaction** changes to **Yes**. For visitors, make this the only
   interactive task and choose whether it [remembers visitors](#turning-memory-on).
3. Press **Start server**, choose **Open chat** and press **Call** in the
   Chat viewer. Allow microphone access when the browser asks.

Both local and shared links support calls. Use the
visitor sign-in link when memory is on. If the chat requires an invitation,
send `/invite CODE` in the message box first. The page shows both sides of
the conversation. **Hang up** releases the microphone, ends the chat and
clears the page. If the server can't confirm the end of the chat, press
**Retry ending chat**. The microphone stays off. Press **Call** again to
start a new conversation.

Open **System > History** in the editor to read the transcript.

In `workflow.yaml`, choose a voice model in the task's `config.model`.
Use the optional `voice` block to choose its voice and add speaking instructions.

```yaml
format: semagentic.workflow
version: 0.1
nodes:
  - name: concierge
    kind: agent
    can_interact: true
    config:
      model: gemini-3.8-live
    prompt: Greet callers and answer their questions about the visitor center.
    voice:
      voice_name: Puck
      prompt: Keep answers to a sentence or two. Spell out numbers.
```

| Key | Meaning |
| --- | --- |
| `voice_name` | One of the voices that model offers. Unset leaves the choice to the model. |
| `prompt` | Added to the task's prompt during a call only, for what only speech needs. |

### Voice models

| Model names | Key | Audio goes to | Host allowed through the egress proxy |
| --- | --- | --- | --- |
| `gemini-3.8-live`, and names starting with it | `GEMINI_API_KEY` | Google's Gemini API | `generativelanguage.googleapis.com` |
| `gpt-live-1`, and names starting with `gpt-live-` | `OPENAI_API_KEY` | OpenAI's API | `api.openai.com` |

The two differ in what the task can do on a call:

| | Gemini | GPT-Live |
| --- | --- | --- |
| The task's own tools, such as `WebSearch` | Yes | Yes |
| Who decides on a tool call | The voice model | `gpt-6-luna`, which the voice model hands the work to. Its tokens are billed on the same `OPENAI_API_KEY`. |
| Asks a connected task for work | Calls `Emit`, and says what it wants | The same |
| Shows text in the chat | Yes, with `Emit` on `output` | The same |
| Talking over it | Stops it, and clears what is queued to play | Both can talk at once |
| A dropped connection | Carries on over a new one | Ends the call |
| A long reply from a connected task | Read as one message | Sent in pieces of at most 500 bytes |

GPT-Live does not say when a turn ends, so a turn ends after 1.5 seconds with nobody talking.

A workflow with a task on one of these models allows that model's host, whatever its
`egress_allowlist` says. See [Gateway and egress](#gateway-and-egress).

The model picker offers the ones in the project's `system/known_models.yaml`. A project
created before a voice model was added to the shipped list does not have its entry. Add
the entry to that file, or type the name under **Local model…**.

### What happens during a call

![Chat viewer showing a visitor asking the concierge about a tour. Green circles highlight the on a call status at the lower left and the Hang up button at the lower right.](images/voice_call.png)

- **The chat shows the conversation.** Speech appears as text after the
  exchange ends. On Gemini, speaking over the model interrupts its reply.
- **The task can use its tools on a call.** The task carries on talking while a tool runs, and
  tells you what it found once it has finished what it was saying. Tools run one at a time, and
  each appears in the editor. Visitors see the conversation and the task's replies.
- **Calls use the same tool grants as typed chats.** Choose the actions a task
  can take before starting the server.
- **Anything else goes to a connected task**, which does it with its own tools. The voice
  task carries on talking meanwhile.
- **With no tools and no connection, the task cannot look anything up.** It is told to say so.
- **Text can appear in the chat.** `Emit` on its `output` port shows text, such as a
  link, without reading it aloud. Nobody replies to that text.
- **A voice task sends to one worker.** It can have one outgoing connection. If it needs
  several workers, connect it to one that passes the work on to the others.
- **To hear back, connect an edge back.** As with any interactive task, an answer is a
  message arriving on one of its input ports, so wire one from the worker to the voice
  task. The task then tells you what it says. With no edge back, nothing comes back.
  Images in a message are not passed on to the call.
- **Typing works during a call.** A message you type goes into the call. It does not queue.
- **A call is one pass.** Wait for any results you need before pressing
  **Hang up**. Ending the chat stops work in progress. If the call drops,
  connected tasks can finish the pass. If any task fails during the call,
  nothing is published, as with any pass.
- **A call started while the chat is working waits** for that work to finish.

Only one call can be open per chat and per browser page. Calls go to
the workflow's single interactive task.

Closing or reloading the page disconnects the call. A call also disconnects
if it gets no audio for 30 seconds or the provider closes it. After a
disconnect, the chat stays open. Press **Call** to continue.

### Testing a voice task

The task's **Test** tab has a **Call** button, which calls that task alone. The workflow does not
have to be running. It works like a typed test: the conversation is not kept, what the task emits on
`output` is shown in the chat, and a message it sends on a connection is shown too, marked as the
message it intended to send. No other task runs, so nothing replies to that message. **Hang up** ends the test.

### Outside a call

A voice task works only during a call, because a voice model cannot take a typed
turn. So:

- Visitors can enter invitation codes before a call and type messages during it.
- If a call drops, a message that reaches the task before you reconnect
  waits and goes into the next call in that chat. The model keeps the
  transcript, not the audio.
- Workflow calls require **Chat server** with **Built-in** hosting.
  A voice task cannot have a schedule.

### What is sent to the voice model's provider

During a call, your audio, the task's prompt, its conversation history and the
results of its tools go to the provider of its voice model. When visitor memory
is enabled, the prompt includes the visitor's profile and the task's memory
instructions. On GPT-Live, the task's prompt, its
tools' descriptions and their results also go to the `gpt-6-luna` model at OpenAI.

Check your provider's data-use terms before putting private information in
a call. Google's Gemini API terms describe how billing and region affect
its use of content. See [Google's Gemini API terms](https://ai.google.dev/gemini-api/terms).

Audio is not written to the logs or to the conversation's record. The built-in
server saves transcripts alongside typed messages in the chat database.
The admin can read transcripts in **History**. Before sharing a visitor link,
review [who can call](#inviting-visitors), the task's tools and the concurrent
chat limit. Each call uses the admin's model credit.

## Searching documents

A task's documents live in folders under `docs/<task-name>/` on the host.
Build an index for a folder so the task can retrieve passages from its
documents through `DocumentSearch`.

### Retrieval-augmented generation (RAG)

Retrieval-augmented generation (RAG) pairs a search system with a language
model. A typical setup splits documents into passages and indexes them ahead
of time. When a question arrives, the search system retrieves relevant
passages and gives them to the model as context for its answer.

If a customer asks how long they have to return a purchase, the search can
find the store's refund policy. The model can answer with the deadline in
the policy and cite the passage so the customer can verify it.

### Building and managing an index

A task's **Documents** tab opens on **Files**. Expand a folder and select a
document to read it. The viewer fills the available pane and shows raw
text by default. Use the Markdown
icon at the top right of a `.md` or `.markdown` file to switch between formatted
preview and raw text. `.txt` files open as plain text. Drag the divider to
widen the file tree, or focus it and use the left and right arrow keys.

![Documents tab with a folder expanded and a plain-text essay selected in the file viewer](images/paulg_rag.jpg)

- **Add document folder** selects a folder and preserves its relative paths.
  **Add document files** selects multiple files and puts them at the top level
  of the destination folder. Both accept Markdown and plain text (`.md`,
  `.markdown`, `.txt`) up to 4 MiB per file and skip hidden files and folders.
  The upload card suggests a name based on the selected folder, or `documents`
  for individual files. You can change the name before uploading. Folder
  names follow the same rules as task names. Uploading lists the document
  folder on the task in `workflow.yaml`. Uploading to an existing folder adds
  documents and replaces files with the same path.
- The trash button at the upper right of **Files** deletes a document folder
  and its index. If several folders can be deleted, choose one before confirming.

Open **Index** to make a folder's documents searchable and see its index status.

- **Build index** pulses green when an uploaded folder is ready for its first
  build. Choose **Keyword search** or **Keyword
  and vector search** in the list beside it. Vector search also finds a
  passage that means what the query means without sharing its words. For a
  folder's first index, the editor defaults to vector search with the first
  embedding model in the list when available. Vector search shows the embedding
  model and **Manage secrets** below the search controls. The model menu is
  grouped by provider, with the same cost marks as the **Agent** tab's model menu.
  The build runs in the background, and you can keep working in the editor.
  The index card shows **Building…** until it is done, then **Index complete**.
  The sidebar shows a pulsing database icon when a document folder needs an
  index or a build is in progress. The **Documents** and **Index** tab icons pulse too.
  Opening another task's **Documents** tab stops polling the first task's build.
- **Remove index** deletes the index and keeps the files.

For vector search, **Build index** and **Rebuild index** choose a strategy
automatically from the number of passages and the embedding dimensions. Small
and medium indexes use exact vector search. Large indexes use HNSW, which speeds
up retrieval and can miss some passages that an exact vector search would return.
The gateway loads medium and large vector indexes into memory on the first search.
Previously built indexes continue to work and pick up automatic selection on the
next rebuild.

The **Documents** tab also lists folders you copy into `docs/<task-name>/`
that follow the naming rules.

**Vector search needs the embedding model's API key.** The models offered are
the embedding entries in the project's [known models list](#the-known-models-list).
The shipped list has OpenAI `text-embedding-3-small` and `text-embedding-3-large`,
which use `OPENAI_API_KEY`. If the key is missing, the index card shows a
message and disables **Build index**. Store the key with **Manage secrets**
beside the model. Building sends the documents' text to that provider.

**Nothing rebuilds on its own.** An index is shown as **Index out of date**
when a document was added to the folder, changed, or removed after the build,
or when you chose a different search for it. Press **Rebuild index** to index
every file again.

**A build that fails leaves the last index in use.** The index card shows what
went wrong, and **Rebuild index** tries again. The editor disables deleting
the document folder and removing its index while a build is in progress.
If you quit `semagentic serve` during a build, reopen the editor and start
the build again.

**The workflow lists each document folder by name.** In hand-authored YAML,
use the task's `sources` field to list the names of folders directly under
`docs/<task-name>/`.

```yaml
sources:
  - name: docs
    index:
      embedding: openai/text-embedding-3-small   # vector search
  - name: faq
    index: {}                                    # keyword search
```

**The server needs the workflow's documents and required indexes.** A listed
folder with no documents or a missing required index blocks **Start server**.
The task is marked in the sidebar, and its **Documents** tab's icon turns
green. Click the mark to open **Documents**, then use **Upload files** under
**Files** to restore missing documents or **Build index** under **Index** to
make them searchable. The server can start with an out-of-date index.

After `init --from` a [project ZIP](#the-project-file), the restored files are
ready to index. Upload any missing documents under **Documents → Files** or
copy them into the required folder under `docs/<task-name>/` before running.

Indexes are kept in `.semagentic/index/`. They are not versioned with the
project, and a reset deletes them. Build them again in a project you cloned.

### How DocumentSearch uses the index

When **Index complete** appears, the folder's passages are ready to search.
The editor automatically grants `DocumentSearch` to a task with an index. A
chat or test that was already running when the task's first index was built
gets the tool the next time it starts. In hand-authored YAML, include
`DocumentSearch` if you set `allowed_tools` for that task and keep it out of
`disallowed_tools`.

1. **The task asks for passages.** It sends a `query` with words or a question
   to look up. It can name one indexed `folder` or omit that field to
   search all its indexed folders.
2. **The gateway searches the completed index.** A keyword index matches
   terms from the query. For a keyword-and-vector index, the gateway also
   sends the query to the embedding model used during the build. It compares
   the resulting query vector with the stored passage vectors and combines
   those matches with the keyword results. If the embedding request fails, the
   tool still searches that folder by keyword and reports the failure.
3. **The model gets the passages as additional context.** Semagentic adds the
   `DocumentSearch` result to the conversation. The next request to the model
   includes the returned passages alongside the original question and the
   search query. Each passage includes its text, relative file path, and line
   range, such as `docs/guide.md lines 12-40`. The model can use that text to
   answer the question, cite the document, or search again for missing details.
   The tool returns up to five passages by default. The model can request up
   to ten with `max_results`.

The documents and index files are stored on the machine running
`semagentic serve`, outside the task's isolated workspace. The gateway runs
`DocumentSearch` outside the task's container and searches the index on the
task's behalf. The agent inside the container accesses the indexed documents
only through the passages and citation details the tool returns, which it
passes to the model as context.

Searches continue to use the last completed index while a rebuild is running.
Edits to the documents show up in searches once the rebuild completes.

To guide the task, add a line to its prompt such as “For questions about
returns, search the `docs` folder with `DocumentSearch` and cite the file and
line numbers in your answer.”

## Tasks with functional code

Use **Code** to give an agent a Python function it can call. Semagentic runs the
function inside that task's sandbox and exposes it as a tool such as
`CodeTool__prove`. The task receives the grant when you register the function.

### Upload Python files

Open **Code → Files** on an authored task. **Add code files** opens a file picker
where you can select multiple `.py` files. They go at the top level of the
task's code and replace any files there with matching names. **Add code folder**
imports Python files and preserves their relative paths. Folder names that start
with a dot are excluded. Upload Markdown and plain-text documents under
**Documents → Files**. Editing Python in an older code bundle preserves any
Markdown stored there.

Choose **Upload** on the selection card to read the files, or **Cancel** to
discard the selection. The Code tab icon pulses while files are read. The task's
code can contain up to 128 files and 512 KiB of UTF-8 text. Select a file in the
tree to edit it with Python syntax highlighting. Drag the divider to widen
the file tree, or focus it and use the left and right arrow keys.

![Code Files view with the prove function open in prove_tool.py and the Tool registration tab beside Files](images/provetool.jpg)

### Register and test a tool

For a small tool you can try, save the following as `math_tools.py` and upload
it under **Code → Files**.

```python
def add_numbers(a: int, b: int) -> dict[str, int]:
    return {"sum": a + b}
```

1. Open **Tool registration** and choose `math_tools.py` in **Python file**.
2. Enter `add_numbers` as the **Function name** and
   `Calculate the sum of two integers.` as the **Tool description**.
3. Leave **Call style** on **Named arguments**. Use **Add input** to add
   `a` and `b`, both with **Type** set to **Integer** and **Required** checked.
4. On an interactive task with a system prompt, open **Test → Chat** and
   ask it to add 2 and 3 using the registered tool. The trace shows `CodeTool__add_numbers`
   returning `{"sum": 5}`.

Use the Python parameter names for **Named arguments**. Leave **Required**
unchecked when a parameter has a default. For a function such as
`def check(arguments):` that reads its inputs from a single dictionary, choose
**One arguments dictionary** and register the dictionary keys as inputs.
Functions return text or JSON data, and Python modules in the folder can import
one another. Use **Add tool** to expose another function from the selected file.

The **Code** icon pulses alongside the sidebar and **Tool registration** wrenches
when a task has a Python file and its tool registration is missing or incomplete.
Click the sidebar wrench to open **Tool registration**.

### Save, run, and remove tools

Code files and registrations autosave with the workflow. Saves check the
registration and show Python syntax errors with the file, line, and column in
**Errors**. The editor keeps your draft when a save fails. A new **Test** session
uses the latest saved code. **Start server** saves pending edits and prepares
the registered task's code in the project's `code/<task>/` folder. Each sandbox
mounts its task's code at `/code` as read-only. Use **Stop server** to edit the
bundle or to rename or delete a task that has code.

In `workflow.yaml`, the task's `code` block holds the `folder` name, the `files`
map of relative paths to file contents, the selected Python file as `entrypoint`,
and the `tools` list. Each tool carries its `function`, `description`, `callStyle`
(`keywords` or `dictionary`), and `inputs`.

The trash icon on a tool card removes that registration and keeps the Python
files. The trash icon inside **Files** clears the code files and all registrations
on the next save. **Tool registration** returns when you upload Python code again.

## Channels

Set up a chat service under **Workflow > Channels** and store its credentials
with **Manage secrets**. Select the service under **Workflow > Settings > Channel**,
then press **Start server**. The built-in [chat server](#chat-server) needs no credentials.
Other channels are unavailable until their required
tokens are stored. **Configure** next to the channel selector opens the selected
service's settings.

See [Workflow settings](#workflow-settings) for the channel selector and **Configure** button.

The relay makes outbound connections, so no public inbound port, webhook URL,
or TLS certificate is required.

### Admission and invites

**Who can use this bot** is stored per project/channel, separately from the
workflow. Changes affect subsequent messages without a restart.

| Choice | Effect | Default |
| --- | --- | --- |
| **Invited visitors only** | Only allowed senders can use the server; others are refused. | Telegram |
| **Anyone who can message it** | No invite required; invite controls are hidden. | Discord, Slack, Chat server |

An admitted message can start containers and make requests using your model
and tool credentials. The **Max conversations** setting limits saved chats.
**Max concurrent chats** limits how many conversations can run at the same
time on a channel. Each channel defaults to **100**. Enter a whole number
from 1 to 1,000 to change it. When the channel reaches its limit, anyone
opening another chat is asked to try again later. Existing chats continue
and stop counting once they go idle.

Choose **Anyone who can message it** when the service's membership and access
controls match who you want using the workflow.
For Discord, turning **Public Bot** off restricts who may add the bot to a
server. Slack access includes shared Slack Connect channels containing the app.

For invited access, optionally label an invite, press **Create invite**, and
share its `/start CODE` (`/invite CODE` on Chat server) privately with the bot/app address. Codes are shown
once, expire after seven days, and allow one redemption. Leaving the channel
page clears the displayed code. A label does not constrain who may redeem it:
the code is a bearer grant. Redemption records the sender's platform ID; no
phone number is needed. **Refresh channel and allowed visitors** shows who joined.
Invites can be created before starting the server.

On Discord, redeem by direct message. On Slack, put a space before
`/start CODE`, since Slack intercepts leading `/` as a slash command.

### Telegram

Create a bot with BotFather and store its `TELEGRAM_BOT_TOKEN`. Keep the bot
username to share with visitors. Select Telegram and start the server.

![Telegram channel settings showing Bot token name, invitation-only access and the Create invite button](images/telegram.jpg)

Each Telegram chat, including a group, has one conversation. The bot
acknowledges admitted work and queued messages, and reports a pass that
finishes without an outward reply. Interactive tasks must send substantive
answers through `Emit` on `output`.

Replies use Telegram formatting for Markdown and split at 4096 characters.
Telegram can deliver messages retained while the server was stopped
(normally up to about a day). **Plugin running** means transport started,
not that Telegram has verified the token; credential and connection failures
are reported when it runs.

### Discord

Create an application and bot in the Discord Developer Portal, copy its token
to `DISCORD_BOT_TOKEN`, and add it to a server your visitors share. No
privileged intents are required.

![Discord channel settings showing Bot token name, Who can use this bot, and Rendering mode](images/discord.jpg)

- The bot answers direct messages, or server messages mentioning the bot
  itself or replying to one of its messages. A mention of the bot's role is
  not a bot mention.
- A direct-message channel is one conversation; a server channel is another,
  shared by everyone who addresses the bot there. Server replies are public
  to that channel. Use DMs for private data.
- The bot posts without being asked only in chats where it has accepted a
  message. A task that listens to an event takes a turn in each of
  those DMs and server channels. To have updates posted in a server
  channel, @mention the bot there once.
- An invite grants the sender access in DMs and every server containing the
  bot, not just the place it was redeemed.
- **Running** means Discord accepted the token. A rejected token keeps the
  channel stopped until you correct the token and restart the server; disconnected
  transports retry and report the reason.
- Messages sent while disconnected/stopped are not retained for later polling.
- Markdown tables become aligned code blocks. Replies split at 2000
  characters, preserving code fences, and cannot trigger user/role/everyone
  mentions.

### Slack

Create an app at [api.slack.com/apps](https://api.slack.com/apps):

1. Enable **Socket Mode** and create an app-level token with
   `connections:write`; store it as `SLACK_APP_TOKEN` (`xapp-...`).
2. Under **Event Subscriptions**, subscribe to bot events `message.im` and
   `app_mention`; no request URL is needed.
3. Under **App Home**, enable the **Messages Tab** and allow workspace members to send
   messages from it.
4. Under **OAuth & Permissions**, give the bot `chat:write`, `files:write`,
   `im:history`, and `app_mentions:read`. Add `users:read` and `channels:read`
   for conversation names, and `groups:read` for private-channel names.
   Install the app to your workspace and store its Bot User OAuth Token as
   `SLACK_BOT_TOKEN` (`xoxb-...`).

![Slack channel settings showing separate Bot token name and App token name fields](images/slack.jpg)

Add the app to a channel before mentioning it there. It answers DMs and
`@` mentions; channel answers go to the originating thread. A channel is one
shared conversation, including all its threads.

**Running** means both tokens were accepted and Socket Mode connected.
Rejected tokens or disabled Socket Mode stop the channel until you fix the problem and restart the
server. Slack renders Markdown, including tables; replies split
at 12,000 characters and suppress notifications to people, groups, and
channel-wide mentions. Images upload after text into the same thread.

### Relay destinations

An organisation's proxy must allow these hosts. The managed proxy gives each
relay channel its own destination grant; selecting a channel does not grant
these hosts to agent shell commands.

| Channel | Hosts |
| --- | --- |
| Telegram | `api.telegram.org` |
| Discord | `discord.com`, `gateway.discord.gg`, `*.discord.gg` |
| Slack | `slack.com`, `*.slack.com` |
| [Chat server](#chat-server) | The website host for external hosting. Built-in hosting uses a private socket. |

## Running on a schedule

A schedule starts its task and every task connected to it, in either
direction, as one **background run**. Other tasks serve conversations. To
share background results with them, publish files rather than connecting
the two parts with an edge.

1. Add a non-interactive task with a prompt describing the whole job and no
   incoming connections. Connect any other tasks belonging to that job.
2. Grant each task only the tools it needs to run unattended.
3. Open its **Schedule** tab and press **Add schedule**. Choose the repeat,
   time, and time zone; optionally expand **Message** for run instructions.
   Adding a schedule locks **Interaction** at **No**. A task on
   a [voice model](#voice-models) has no **Schedule** tab, and choosing a voice model
   for a task deletes its schedule.
4. Add **Publish files** under **Actions allowed** on tasks producing shared
   results. Configure readers/listeners as described under
   [Publishing files](#publishing-files).
5. Press **Start server**. **Start now** runs the job immediately, including
   publishing. It keeps the next automatic run at the same time and also works
   for a paused schedule while the server is running.

**Enabled / Paused** controls automatic runs without deleting the schedule.
Each card shows its next run, last outcome, and any error. Runs appear in
**History** with a clock and schedule name, and take no chat replies.

![Schedule tab showing an enabled daily run at 7 AM in the America/Los_Angeles time zone and the optional message field](images/cron.jpg)

### Schedule fields

```yaml
schedules:
  - name: morning
    repeat: day
    at: "07:00"
    timezone: America/Los_Angeles
    message: Refresh the report.
    enabled: true
```

Write this under the task, not under workflow `settings`.

| Field | Meaning |
| --- | --- |
| `name` | Schedule name, unique within the workflow. Follow the task naming rules. |
| `repeat` | `quarter-hour`, `hour`, `day`, `weekday`, `week`, or `month`. Quarter-hour runs on each quarter hour; an ordinary hourly schedule runs on the hour. |
| `timezone` | Required IANA name, such as `America/Los_Angeles`. New editor schedules use the browser's zone. |
| `at` | Quoted 24-hour `"HH:MM"` for day/weekday/week/month, or the first run for an hourly schedule with `every > 1`. |
| `on` | Weekday such as `monday` for `week`; day 1-28 for `month`. Not used by other repeats. |
| `every` | Default `1`; 1-10. Values above 1 are supported for hour/day/week/month only. |
| `starting` | ISO date required when `every > 1`, anchoring the count. |
| `message` | Optional text after the line identifying the schedule and start time. |
| `enabled` | Default `true`; `false` pauses automatic runs. |

An **Every 3 hours** schedule counts from `at` on `starting`. Weekly counts
start with the Monday of the starting week, without running before the
starting date. Time-zone picker offsets are standard-time labels; actual
runs follow daylight saving. A skipped local time does not run, a
repeated time runs once, and hourly intervals can be an hour longer/shorter
across a clock change.

### Scheduling limits

- At most one schedule per task, and one scheduled task per connected
  background run. Schedule names are unique across the workflow.
- No incoming edge to the scheduled task; no interactive task anywhere in
  its background run. Hand-authored violations are refused.
- Runs of one background job never overlap, including publishing. A run
  due while it is busy is **skipped**; different background jobs can overlap.
- A run exceeding 60 minutes stops and publishes nothing.
- After three consecutive failed/timed-out runs, automatic runs stop.
  Its card offers **Resume**.
- When the server restarts, a previously armed schedule catches
  up once if a run was due in the last hour. Older runs are **missed**. A newly
  created or re-enabled schedule starts counting from when the server started.

Schedules run only while the server is running. Each run
starts with fresh workspaces and model history; only `/publish` carries
results from earlier runs.

## Publishing files

Any task can publish files across conversations, whether scheduled or
chat-driven. Reading files and receiving an event are separate choices:

| Task | Publish files | Uses files from | Listens to |
| --- | --- | --- | --- |
| Gatherer, scheduled | Yes | none | none |
| Announcer, interactive | No | Gatherer | **Gatherer: finish turn** |
| Question-answering worker | No | Gatherer | none |

To publish, add **Publish files** under **Actions allowed**. The editor also
adds **Read files**, **Write files**, and **List files in folder**. The task
writes a file in its workspace, then calls `PublishFiles` with the file's path.
The file is published under its own name, and replaces a published file of
that name. The task finds what it published in `/publish`. File tools can read
that folder but not change it.

Under a reader's **Uses files from**, select the publisher. Its files appear
read-only at `/published/<task>/current/`; each turn identifies when they last
changed. Selecting a publisher adds `ReadFiles` and `ListFiles`. Reading alone wakes no
task.

Under **Listens to**, select **<task>: finish turn** to give the listener a
turn after that task finishes one. The workflow file stores it as
`listens_to: [<task>:finish_turn]`, where `<task>` is the other task's name.
Any task can be listened to, whether or not it publishes. Listening does not
let the listener read the task's files. To read them, also select the task
under **Uses files from**. File and event selections cannot name the task
itself or another task in its own background run. Invalid or stale references block startup. Click their tags to remove
them. The graph draws event subscriptions as dashed lines with a bolt.

### Versions and failures

A **pass** is the work started by one chat message, scheduled run, or event.
Before a pass, each publishing task's `/publish` is filled from the latest
version. Afterward:

- If all tasks succeeded and files changed, root publishes the changed
  staging folders as new versions.
- If files did not change, no new version or file timestamp is created.
- If any task failed, nothing is published, staging folders revert to the
  latest versions, and no event is raised.
- Each task that took a turn in a successful pass raises `finish_turn`
  once, after publishing, **even when files did not change**. A pass
  started by an event raises no events. No separate `raises` field is
  required.

Each conversation stages its own files. Overlapping updates to the same
publisher replace versions rather than merge them, so a later conversation
can overwrite another's changes. Use a non-overlapping background job for
shared accumulation. Readers see the latest version through the `current`
link, including in already running sandboxes.

### Sending chat updates

In the example above, **Announcer** listens for **Gatherer: finish turn**.
After Gatherer's scheduled run succeeds, the event gives Announcer a turn and
tells it which task finished and when. Announcer can read the latest
report in `/published/gatherer/current/` and use `Emit` to send a summary.
The summary appears as a regular message in the chat, where people can
reply to it.

Announcer takes a separate turn in each chat that the selected channel
has admitted. The scheduled task runs once, even if there are many chats.

- On **Chat server**, each visitor who has started a chat can see the
  announcement on their page without sending another message. Opening
  the page alone does not start a chat. If a visitor clicks **End this chat** or **Hang up**,
  delivery stops for that chat until they start another one.
- On **Telegram**, **Discord** and **Slack**, the bot or app must have
  accepted a message in the chat first. If the conversation ended or was
  deleted, the announcement starts a fresh conversation in the same chat.

With no admitted chats, the scheduled task can still publish files.
There is no announcement to deliver. Use a text task for Announcer.
A voice task needs a call and cannot take an event-triggered turn.

A task that serves conversations raises `finish_turn` after each pass of
every conversation it takes part in. Its listeners then take a turn in every
chat, not only in the chat where it ran.

The question-answering worker in the example has only **Uses files from**,
so it reads the report during its usual turns. Scheduled tasks read
published files when their own schedules run, even if they have a
**Listens to** subscription.

An event-triggered turn can publish its own files. Events come only from
successful passes started by chat messages or schedules, which prevents
listeners from repeatedly triggering each other.

## MCP servers

Configure external tool servers under **Workflow > MCP servers**. Supported
transport is Streamable HTTP; local stdio programs, the older two-endpoint
HTTP transport, and OAuth sign-in are unsupported.

### Adding a server

1. Enter the URL and name. Use HTTPS; HTTP is accepted only for `localhost`
   or literal loopback addresses. Names use lowercase letters, digits and
   `-`, start with a letter/digit, and are at most 24 characters. The editor
   suggests a name from the URL. Press **Add MCP server**.
2. If authentication is needed, add its key under **Custom** in **Manage
   secrets** and enter that name on the server page. **Secret header** sends
   the value whole in the named header; **Secret parameter** sends it in a
   named URL query parameter instead. Leave both fields blank to send the
   value as a bearer token in the `Authorization` header. Choose at most one
   of these fields.
   Keep the credential value out of the saved URL; a URL already carrying
   the selected secret parameter is refused. Built-in model/channel secrets
   cannot be assigned to an MCP server.
3. Allow the host under **Workflow > Allowed hosts**. **Allowed
   hosts** on the server page opens that page. Hosts are not added
   automatically; loopback servers need no entry.
4. Press **Review tools**, read the names, schemas, and descriptions, then
   **Approve**. Review saves pending settings first. Tool descriptions are
   instructions your model will read, so inspect them before approving.
5. Under a task's **MCP tools**, select the server and tick individual tools
   or **All tools**. Its tag shows the granted count; clicking the tag removes
   all that server's tools from the task.

An unreviewed server is listed as a link to its page; the sidebar marks
pending reviews. A server page preserves an unapproved review and unsaved
fields when you navigate away.

![Mapbox MCP server marked Needs review, with the custom secret name, Review tools button, and offered tool descriptions visible](images/mapbox_mcpserver.jpg)

**Remove** deletes a server and its approval and withdraws its tools from
tasks. Re-adding the same name does not restore those grants.

### What approval covers

Approval binds the server's URL, secret configuration (name and header/query),
and approved tool definitions, including supported UI metadata.

![Mapbox tool review showing tool names, parameters, descriptions, and the approval button](images/mcp_approval.jpg)

- Changing server configuration withdraws approval.
- Before a session's first call, the live tool list must match the approved
  one. If it changed, calls are refused until you review again and start a
  new session.
- Models see only the tool definitions you approved.
- Exports carry server configuration, never approval. Approve again in an
  imported project.

![Approved tools on the hangingcontext MCP server, with the approved count and descriptions of the tools available to tasks](images/mcpservers.jpg)

Tasks are offered only their granted MCP tools, named
`mcp__<server>__<tool>`. In hand-authored YAML, list each one in
`allowed_tools`. Approving more tools on the server never adds them to a
task automatically.
Untick tools that book, pay, or delete from tasks that should not do that.

Results retain text (up to 100 KiB per text block) and supported images.
Audio and unsupported resource/link blocks become omission notes. Compatible
mapping results can also display [interactive maps](#interactive-maps-from-mcp-servers).

**Tool arguments are sent to that server.** Give a task only necessary MCP
tools and private input: an injected task can pass along anything it can read.

### Interactive maps from MCP servers

The [map navigator playbook](../../playbook/map_nav/map_nav.yaml) lets visitors
ask for driving directions and explore the route on the
[built-in chat server](#built-in-hosting). The `navigator` task replies
with the distance and estimated driving time, followed by a map that
opens in the conversation.

**Set up the playbook**

1. [Import the playbook](#the-project-file) into a new project and choose
   a model for `navigator`. Save your Mapbox key as `MAPBOX_API_KEY` under
   **Manage secrets > Custom**.
2. Open **Workflow > MCP servers > mapbox**. [Review and approve the tools](#adding-a-server),
   including `render_map_tool` and its viewer metadata. The playbook already
   grants the task its tools and allows `mcp.mapbox.com`.
3. Under **Workflow > Channels > Chat server**, check that **Hosting** is
   **Built-in**, **Rendering mode** is **Interactive** and **Who can use
   this bot** is **Anyone who can message it**.
4. Click **Start server**, then **Open chat**. You can ask for directions
   immediately. Access starts as **Local only**. Before sharing the page,
   you can [require invitations](#inviting-visitors) to limit who can use
   your model and Mapbox account.

**Try a route in the Chat viewer**

Send this message in the Chat viewer.

> Show me the driving route from the Ferry Building to the Palace of Fine Arts in San Francisco.

The [approved Mapbox tools](#tool-permissions) run without another prompt.
Look for **Interactive Mapbox map** below the route summary from **navigator**.

![Chat viewer with Open interactive map circled below the route summary from navigator](images/map_navigator_prompt.jpg)

Click **Open interactive map**. The map opens beside the chat. Drag to pan, zoom in to inspect a street,
or click a marker to identify a stop. Click the route line to see its
distance and driving time. **Fit map** brings the whole route back into view.

![Chat viewer with a map of the route from the Ferry Building to the Palace of Fine Arts on the left and a follow-up question in the chat on the right](images/map_navigator_chat.jpg)

*Illustrative route. Your directions and driving time may vary.*
Map data © [Mapbox](https://www.mapbox.com/about/maps) and © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). [Improve this map](https://apps.mapbox.com/feedback/).

Use the **Streets** menu to switch to **Satellite** or **Dark**. Drag the
divider to resize the map, or focus the divider with **Tab** and use the
arrow keys. **Expand** gives the map more room when space allows.
**Fullscreen** fills the screen on supported browsers.

Click **×** in the map toolbar or **Close interactive map** in the message
to return to chat alone. Your draft and any voice call stay active.

![Chat viewer on a phone with the map above the conversation and a horizontal divider for resizing](images/map_navigator_mobile.jpg)

To open new maps automatically, click the sliders icon for
[Chat settings](#using-the-chat-viewer) and set **Interactive maps** to
**Open automatically**. Choose **Standard** or **Large** under **Map size**.
These preferences stay in your browser. Saved maps start closed
when you return to a chat.

**Map access and costs**

The Chat viewer uses an isolated map renderer installed with Semagentic. It
displays routes, GeoJSON layers, locations and search results from the
[hosted Mapbox MCP server](https://docs.mapbox.com/location-ai/mcp-servers/mcp-server/).
The gateway keeps `MAPBOX_API_KEY` private. Both local and remote visitors
receive map data and images through the chat server.

Opening a route fetches fresh directions for the saved waypoints. Traffic
can change the route or the time estimate. Panning, zooming and switching
styles can fetch more [map tiles](https://docs.mapbox.com/api/maps/static-tiles/).
Mapbox bills these requests to the account that owns the key.

- If Mapbox denies access, check the key's permissions, including the
  [`styles:tiles` scope](https://docs.mapbox.com/accounts/guides/tokens/)
  for tiles. An outbound proxy must allow the gateway to reach
  `mcp.mapbox.com` and `api.mapbox.com`. Reopen the map after fixing access.
- If the approval predates the viewer metadata, review the tools again.
  After a configuration or approval change, ask for a new route.
- Semagentic saves up to 16 resources and 4 MiB per map with the conversation.
  If a map expires or a layer is unsupported, ask for a new route or a
  [static image](#static-images).

### Static images

**Rendering mode** defaults to **Static** on new Chat server configurations.
Stop the server to select **Interactive** for built-in hosting. Switching
to external hosting restores **Static**. The runtime adds this choice to
task instructions at startup. Restart existing chats to apply a change.

An MCP tool's image is saved in the task's `media/` folder, and the model gets
its path rather than the pixels. It can inspect the file with `ReadFiles`. To send
an image, the task must include its path in `Emit`'s `attachments` and refer
to it in the message:

```json
{
  "port": "output",
  "content": "The route: ![Day 1](media/day1.png)",
  "attachments": ["media/day1.png"]
}
```

Images are PNG, JPEG, WebP, or GIF, up to 10 MiB each and ten attachments per
emission. SVG is not displayed. A message's image is stored once per
conversation and forwarded between tasks by reference. It goes when the
conversation is deleted, subject to audit retention.

The browser displays attached images; remote/unlisted Markdown image URLs
become links, not automatic downloads. Channels send attachments after the
text (Telegram sends GIFs as animations). Single-task Test does not display
static attachments.

### When a call fails

| Problem | Action |
| --- | --- |
| The tool lacks a grant for this task (`gateway.worker.tool_not_granted`) | Grant the tool under the task's **MCP tools**. |
| `the secret ... is not stored` | Add the named custom secret. |
| `refused the request (HTTP 401)` | Check the key and required header/query configuration. |
| `proxy refused its host` / `not in the workflow's host allowed list` | Allow its host, or check your organisation's proxy. |
| `answered with a redirect` | Enter the final server URL; redirects are not followed. |
| `no longer offers the tools that were approved` | Review again and restart the affected session. |
| `has changed since it was reviewed` | Repeat review before approving. |
| `speaks protocol version ...` | Use a server compatible with this client's supported protocol. |

## Permissions and the workspace

As the admin, decide who can use the workflow and what each task
can access on their behalf. A message the workflow accepts can start tasks
that read files, change data, or call services using your credentials. Review
these permissions before starting the server and whenever you give a task new
tools or data.

### Who can use the workflow

Keep the editor's tokenized URL private. For Telegram, Discord, Slack and
Chat server, set **Who can use this bot** in the channel's settings. Choose **Invited
visitors only** for a workflow you want to share with specific people. Choose
**Anyone who can message it** when the chat service's access controls match
your intended audience. See [Admission and invites](#admission-and-invites).

### Tool permissions

Give each task the built-in actions it needs under **Agent > Actions allowed**.
Review Python code before registering it as a tool. For an MCP server,
review the tool definitions and select the specific tools the task needs
under **MCP tools**. See [Actions allowed](#actions-allowed),
[Tasks with functional code](#tasks-with-functional-code), and
[What approval covers](#what-approval-covers).

Store API keys and channel tokens through **Manage secrets**. Limit the
permissions of the accounts or tokens behind external tools to what the
workflow needs. See [Secrets](#secrets).

Granting a tool authorizes the task to use it in tests, typed chats, voice
calls and scheduled runs. The editor doesn't need to stay open. A visitor can
influence what the agent does with any tool you select.

The admin completes tool reviews in the editor before starting
the server. Visitors never approve tools. Stop the server to grant Bash or
MCP tools or to review an MCP server. Startup lists any task that still needs
an MCP tool approved. Unused MCP servers can stay unapproved.

**Run shell commands** lets the task run arbitrary commands inside its
container. Read the warning and type `Bash` to confirm. Cancel leaves the
task's actions unchanged. When you open a workflow that already grants Bash,
**Start server** asks you to confirm the listed tasks. An unattended restart
with `--start` can reuse the previous start's confirmation for those tasks.
Leave Bash off when a narrower action such as **Read files** meets the
task's needs.

### Files each task can access

Use **Documents** to make the relevant indexed passages available to the
task. Under **Uses files from**, select the tasks whose published files it
needs. A task can send retrieved passages
to its model provider and quote them in replies. Give it data appropriate
for the provider and the people who can receive its output. See
[Searching documents](#searching-documents) and [Publishing files](#publishing-files).

Each task has its own container with these workspace paths.

| Sandbox path | What the task can access |
| --- | --- |
| `/workspace` | Its working files, with read and write access. File tools reject writes to the reserved `spec/` directory. |
| `/code` | Its registered code bundle, mounted read-only. |
| `/published/<task>` | Published files from each task selected under **Uses files from**, mounted read-only. |
| `/publish` | What it has published, available when it has **Publish files**. File tools can read it but not change it; `PublishFiles` puts files there. |

File tools enforce the workspace and publishing paths. **Run shell commands**
(`Bash`) gives a task a shell with access to its container's mounts and
network. The container has a read-only root filesystem and writable scratch
space at `/tmp`. Back up important files so you can restore them yourself
if a workspace edit goes wrong.

### Gateway and egress

Under **Workflow > Allowed hosts**, add the specific hosts the workflow needs
for web requests, shell traffic, or remote MCP tools. The list is saved as
`egress_allowlist` and applies across the project, including task tests. New
runs apply the workflow's current policy.

The gateway makes model and credentialed tool requests on the task's behalf
and keeps those credentials outside the task container. With the managed
proxy, each task run has an isolated network and its outbound connections
pass through the proxy. The proxy allows or refuses destinations and records
the result. See [Proxy access log](#proxy-access-log).

The managed proxy allows these hosts even when **Allowed hosts** is empty.

```text
api.anthropic.com
api.openai.com
api.parallel.ai
api.search.brave.com
api.tavily.com
```

The workflow's non-loopback model endpoints, including voice model
endpoints, are added automatically as needed. Additional entries match
hostnames as follows.

- Matching ignores case. `*` and `?` are wildcards, and `*` on its own matches
  every hostname.
- `example.com` matches the bare domain and `www.example.com`.
- `*.example.com` matches subdomains. Add `example.com` to include the bare
  domain too.
- The editor takes the host from an entered URL and drops its path and port.
  Invalid patterns are marked and prevent saving.

The managed proxy blocks direct access to services through Docker host
aliases such as `host.docker.internal`. It reserves the gateway host address
for the gateway listener. To use a service on the machine running Docker,
grant a gateway tool that can reach it. Gateway requests to `localhost` and
literal loopback addresses bypass the proxy.

Set **Proxy server URL** under **System > Settings** to use an external
proxy. Set destination rules and network isolation in that external
setup. **Allowed hosts** and the per-task networks apply to the managed
proxy. Restart `semagentic serve` after changing the proxy setting.

### Checking the running workflow

Use **Test** to exercise tasks with typical inputs and inspect their tool
calls. For a workflow already serving chats, check **History** and the
proxy access log. If a grant is too broad, use **Stop server**, narrow it,
and test again before restarting.
See [Testing a task](#testing-a-task) and [Audit mode and logs](#audit-mode-and-logs).

## Settings

### Workflow settings

Open **Workflow > Settings** in the sidebar to configure the whole workflow.
The editor saves these choices in `workflow.yaml`. See [workflow.yaml](#workflowyaml).

![Workflow settings for Morning report with Discord selected, a limit of 64 conversations, suspension after 5 minutes and ending after 90 minutes](images/workflow_settings.jpg)

| Setting | Default | What it changes |
| --- | --- | --- |
| **Name** | **Untitled workflow** | Name shown for the workflow. |
| **Channel** | **Chat server** | Where people send messages and receive replies. Use **Configure** beside the channel to open its options. See [Channels](#channels). |
| **Max conversations** | 64 | Keep 1–256 suspended and ended conversations. Above the limit, the least recently active conversation drops off the list first. |
| **Timeouts** | Suspend after 5 minutes, end after 90 minutes | Set how long a quiet chat can sit before suspension (1–60 minutes), and how long it can stay suspended before ending (60–300 minutes). See [History](#history). |

To control which hosts the workflow can reach, use **Workflow > Allowed
hosts**. See [Gateway and egress](#gateway-and-egress).

### System settings

System settings are project options outside the workflow. The editor saves
project options to `<project>/system/settings.yaml`, independently of
`workflow.yaml`, and stores **Theme** in the browser. On the next workflow
save, including during autosave, the editor copies **History policy** into
each task's configuration in `workflow.yaml`.

![Example System settings panel showing theme, history policy, proxy, logging, autosave, and Danger zone controls](images/system_settings.jpg)

| Setting | Default | What it changes |
| --- | --- | --- |
| **Theme** | **System** | Follow the device's appearance or choose **Light** or **Dark**. Your browser remembers the choice. |
| **History policy** | **Compact** | Choose **Compact** to summarize older messages when the history reaches its budget. Choose **None** to skip compaction. |
| **Proxy server URL** | Blank | Leave blank to use the built-in proxy. To use an external proxy, enter its URL and restart `semagentic serve`. See [Gateway and egress](#gateway-and-egress). |
| **Log path** | `logs/` | Choose the folder for audit logs. Relative paths start in the project's `.semagentic/` folder. The managed proxy has its own [access log](#proxy-access-log). See [Find audit logs](#find-audit-logs). |
| **Autosave interval** | 5 seconds | Set how often the editor checks for workflow changes to save. Enter a positive whole number of seconds. |
| **Audit mode** | Off | Turn on to write an audit log for each conversation and keep its files and logs after it leaves the saved list. See [Audit mode](#audit-mode). |

**Project** shows the folder the editor is connected to. Under **Danger zone**,
use **Manage secrets** to store API keys and channel tokens. See [Secrets](#secrets).

#### Project reset

The editor's **Project reset** clears Semagentic-managed paths in the project
folder. A top-level `.git/`, `README.md`, or other file outside those paths
survives the reset.

Press **Stop server** and end any task tests. Open **System > Settings >
Danger zone > Project reset** and type `yes` to confirm. The reset is permanent.

The reset deletes `workflow.yaml`, the `docs/` and `system/` directories,
prepared task folders under `code/`, and runtime data under `.semagentic/`.
That runtime data includes conversations, generated files, channel state,
every visitor's [memory](#memory), approvals, and logs within `.semagentic/`. Audit logs stored outside the
paths being reset stay on disk.

Semagentic then creates an empty workflow and documents folder and restores
the shipped model list and default settings. The project keeps its runtime
ID and remembered port and continues to use the shared OS keychain. The
built-in proxy restarts with fresh configuration and logs. An external proxy
already in use stays active until `semagentic serve` restarts.

**`semagentic init DIR` without `--from` clears the entire contents of an
existing Semagentic project directory**, including unrelated files. This
command requires the `semagentic serve` process for that project to be stopped.

## Project files on disk

The editor saves the workflow as `workflow.yaml` in the project folder.
Each run uses a snapshot of the workflow. Conversation state and other
runtime files live under `.semagentic/`.

```text
<project>/
  workflow.yaml               authored workflow
  docs/<name>/                 host documents for indexing
  code/<name>/                 prepared Python bundle for a task with registered tools
  system/
    settings.yaml             project server settings
    known_models.yaml         hosted model picker entries
    last_models.json          recently used model ids
  .semagentic/                 runtime state; git-ignored
    instance.json             project identity and remembered port
    channels/<channel>/       channel config, admission, invites, state
    memory/                   each signed-in visitor's memory; see Where memory is kept
    mcp/                      configured servers and approved tools
    mount/<name>/             single-task test workspaces
    conv/<id>/
      workflow.yaml           execution snapshot
      mount/<name>/           task workspaces for this conversation
      queue/<name>/<port>/     pending graph messages
      media/                  conversation images
      conversation.json       conversation status
      transcript.jsonl        conversation events
      publishing/<task>/      this execution's publish staging folders
    published/<task>/         published versions and current link
    index/<name>/<document-folder>.sqlite  document search indexes
    schedules.json            schedule outcomes and timing state
    logs/                     audit logs and proxy logs
    proxy/                    managed proxy configuration and session state
```

### workflow.yaml

The editor saves workflow settings, task settings, and connections in this
file. Here's an example you can use to read or edit it by hand.

```yaml
format: semagentic.workflow
version: 0.1
defaults:
  max_tokens: 32768
settings:
  name: Research desk
  input: chat_server
nodes:
  - name: operator
    kind: agent
    description: Chat
    can_interact: true
    config:
      model: gpt-5.6-luna
      allowed_tools: [Emit]
    prompt: |-
      Send the visitor's research request to brief. When draft returns,
      answer the visitor using Emit on output.
  - name: researcher
    kind: agent
    description: Research
    config:
      model: gpt-5.6-luna
      allowed_tools: [Emit, WebSearch, WebFetch]
    prompt: |-
      Research the request arriving on brief. Cite sources and send
      your findings using Emit on draft.
edges:
  - {name: brief, from: operator, to: researcher}
  - {name: draft, from: researcher, to: operator}
```

`format` and `version` are required. `defaults` supplies settings for every
task. Each task's `config` can override those defaults. Workflow settings
apply across the execution.

| Workflow setting | Default | Meaning |
| --- | --- | --- |
| `name` | blank | Display name; blank appears as **Untitled workflow**. |
| `max_parallel` | `4` | Tasks running concurrently within one execution, not a project-wide conversation limit. |
| `input` | `chat_server` | Choose `chat_server`, `telegram`, `discord` or `slack`. |
| `idle_timeout_minutes` | `5` | Whole minutes before a quiet chat is suspended; 1-60. |
| `suspended_timeout_minutes` | `90` | Whole minutes from suspension before a chat ends; 60-300. |
| `max_saved_conversations` | `64` | Suspended and ended conversations retained together; whole number, 1-256. The least recently active is removed first. |
| `egress_allowlist` | `[]` | Additional permitted hosts beyond the managed proxy's provider/search baseline; see [Gateway and egress](#gateway-and-egress). |

| Field in a `nodes` entry | Meaning |
| --- | --- |
| `name` | Identity used in edges and folder names. |
| `kind` | `agent` (the default). |
| `description` | Display label/description. |
| `config` | Settings for this task. See [Agent tab](#agent-tab). |
| `prompt` | Required, non-blank system objective for an agent. |
| `can_interact` | `false` by default; `true` opens `input` and `output` to the outside. |
| `schedules` | At most one [schedule](#running-on-a-schedule), written under the task it starts. |
| `voice` | Optional voice name and speaking instructions for [calls](#voice-calls). Choose the voice model in `config.model` and set `can_interact: true`. |
| `uses_files_from` | Publishing tasks, those granted `PublishFiles`, whose files this task may read; defaults to none. |
| `sources` | The [document folders](#searching-documents) this task needs, each listed by `name`. Add `index` to make the folder searchable. Defaults to none. |
| `code` | Optional [Python bundle and tool registrations](#tasks-with-functional-code) for an agent task. |
| `memory_instructions` | The prompt for what to remember about each visitor. Required when memory is enabled. See [The Memory tab](#the-memory-tab). |
| `listens_to` | Event references such as `researcher:finish_turn`; defaults to none. |

Task, edge, and schedule names use lowercase letters, digits, `-` and `_`,
start with a letter or digit, and are at most 64 characters. Schedule names
must be unique across the workflow.

Each entry in `edges` names its sending task, receiving task, and the port at
both ends. The editor derives `inputs` and `outputs` from those entries and
`can_interact`. See [The graph](#the-graph).

### Inside a task's workspace

```text
mount/<name>/
  spec/          task settings and prompt copied in by the supervisor
  inbox/<port>/  messages delivered for this turn
  outbox/<port>/ messages produced by this turn
  scratch/       task's private notes, such as its todo list
  ...            other working files
```

Mailboxes are cleared before each turn. Other files and model history
survive within the conversation, including suspension and resumption, but
not into a new conversation. Scheduled runs start fresh.

Inside the sandbox, the task sees its working folder at `/workspace` and a
copy of its settings and prompt in `spec/`. The authored workflow and other
tasks' workspaces stay outside that sandbox.

## Audit mode and logs

Open **System > Settings** and look under **Logging and saving**. Turn on
**Audit mode** to record audit logs and use **Log path** to choose where
they are saved. See [System settings](#system-settings).

### Audit mode

Turn on **Audit mode** before starting the conversation or scheduled run
you want to inspect. Changes to **Audit mode** and **Log path** apply when
a conversation starts, when a suspended conversation resumes, or when a
scheduled run begins. Audit logs record activity such as model requests
and tool calls.

**History** keeps transcripts for saved chats in either mode. When
**Max conversations** removes a chat from the list, the current **Audit mode**
setting determines whether to keep its workspace, transcript, and any audit
log on disk. See [Workflow settings](#workflow-settings).

Audit logs mask credential fields. Review prompts, tool arguments, and
replies for private data before sharing a log.

### Find audit logs

With the default **Log path**, look in `<project>/.semagentic/logs/`.
A relative path is resolved under `<project>/.semagentic/`. You can also
enter an absolute path or a path starting with `~/`.

Each audit log is a JSON Lines file named `<conversation-id>_log.jsonl`.
Its filename starts with the matching conversation folder name under
`<project>/.semagentic/conv/`.

### Proxy access log

The built-in proxy records allowed and denied connections at
`<project>/.semagentic/logs/proxy/access.log` in either audit mode. Entries
identify the task or channel. If a host is refused, look for
`TCP_DENIED/403` and check **Workflow > Allowed hosts**.
See [Gateway and egress](#gateway-and-egress).

## Troubleshooting

| Symptom/message | What to check |
| --- | --- |
| `Server error: ... (code: ...)` | Include the code when reporting the failure; it identifies the server location that raised it. |
| `the workflow's channel ... is not one this version has` | The workflow names a channel this version does not have, such as one saved before the channel was renamed. Choose its channel under **Workflow > Settings > Channel**. |
| `graph.task_code.invalid_registration` | In **Code → Tool registration**, check the selected Python file, function names, descriptions, and input names and types. |
| `graph.task_code.python_syntax` | Open **Errors** for the file, line, and column. Fix the Python file in **Code → Files**, then let it autosave. |
| `keyring is not installed for /path/to/python` | Install dependencies into the interpreter named in the error, not another virtual environment. |
| Encrypted-keyring backend unavailable | Install the declared Linux dependency with the interpreter running Semagentic. |
| `the keychain did not open with that passphrase` / `keychain access failed` | Retry the passphrase. A corrupt file can look like a wrong passphrase. If it is lost, back up the encrypted `semagentic.cfg` file, remove it, and re-enter the keys shared by your projects. |
| No startup passphrase prompt | Normal for an absent/cleared store or one already unlocked. The prompt belongs to the browser, not server stdin. |
| `voice calls on this model need ...` | Add the named key under **Manage secrets**, then call again. |
| `... closed the connection: ...` | The rest of the message is the provider's reason, such as a key it refuses or a model it does not offer. |
| `no task in this workflow takes voice calls` | Choose a voice model under **Model** on a task, save, and restart the server. |
| `this task works only on a call` | The task is on a voice model. Press **Call** to talk to it. |
| `'voice' has unknown keys: model` | A task's voice model is now its own `model`. Move the name to `config.model` and take it out of the `voice` block. |
| Call button does not appear | Choose a voice model on the interactive task, save and restart the server. Use **Chat server** with **Built-in** hosting. Reopen the Chat viewer after changing models. |
| The visitor call disconnected or failed | Check microphone access and the connection to the Chat viewer. The admin can check **History** for provider errors. Only one tab can call from the same chat at a time. |
| `the microphone was not allowed` | The call did not start. Press **Call** to try again. The page asks the browser each time, but the browser may repeat a saved answer without asking you. If so, allow the microphone for this page in its site settings, or open the page in another browser. If the message ends `Permission denied by system`, the browser was allowed and the operating system refused it, so change the microphone setting there for the browser or for VS Code. Browsers allow it on `127.0.0.1` and through an SSH tunnel, but not on a plain `http://` address on another machine. |
| A call ends by itself | The page stopped sending audio for 30 seconds, the connection ended, or the visitor's sign-in expired or was revoked. |
| Browser cannot connect after restart | Open the newly printed URL; the old token is stale. Check the server and any forwarded port. |
| `--passphrase-file ...: other users may read or change this file` (also `--token-file`) | Run `chmod 600` on the file. |
| `--passphrase-file ...: the keychain did not open with that passphrase` | The file does not hold the passphrase for the shared store. The server did not start. |
| `not starting the server: ...` at startup | `--start` found the store locked or the workflow unable to run. Open the editor, fix what it names, and press **Start server**. |
| Editor refuses to connect through a front end | Name the page's origin with `--allow-origin`, and check that the URL carries the token. |
| `semagentic: command not found` | Open a new terminal after installing uv and Semagentic. In a source checkout, activate the environment with `source .venv/bin/activate`. |
| `Cannot connect to the Docker daemon` | Docker is not running. On macOS, open **Docker** from Applications and wait until it says it is running. On Linux, run `sudo systemctl start docker`. |
| `permission denied` on the Docker socket (Linux) | Run `sudo usermod -aG docker "$USER"`, then log out and back in. |
| `docker could not download ...` | Check that Docker is running and this machine can reach `ghcr.io`, then run `semagentic serve` again. |
| Runtime/proxy image `is not on this machine` | The image was removed while the server ran. Run `semagentic serve` again to download it. |
| Runtime/proxy image is not built | In a source checkout, run the image's `docker build` command from the checkout. |
| `'docker' is not installed` | Install a supported runtime providing the `docker` command, and ensure its daemon is accessible. On macOS, start Docker Desktop once, then open a new Terminal: the command is in `~/.docker/bin`. |
| `mounts denied`, or a path that `is not shared` (macOS) | Keep the project in your home folder, or add its folder under Docker Desktop's **Settings > Resources > File sharing**. |
| `the egress proxy cannot reach the tool gateway` | The proxy container could not connect to this machine. On Linux, check that a firewall such as `ufw` allows connections from Docker's networks. On macOS, quit Docker Desktop, open it again, and check that it is up to date. |
| Local vLLM model cannot connect | Check that vLLM is listening on `http://localhost:8000/v1`, or set the task's `base_url` to the address it uses. |
| Local model times out before its first token | Raise **Response timeout (seconds)**; this is a per-chunk limit, including prompt processing before the first chunk. |
| Task finishes without answering | Inspect the full transcript. Grant `Emit`, use a real output port, and raise **Default output tokens** if reasoning exhausted the limit. |
| WebSearch has no configured key | Store at least one Parallel, Brave, or Tavily key; a specifically chosen engine needs its own key. |
| Schedule did not run | Unlock and **Start server** after a restart. Check Enabled/Paused and the card's missed/skipped/failure status; **Resume** follows three consecutive failures. |
| Published files look old | Every task in the pass must succeed. Check `/publish`, the `WriteFiles` grant, and whether the schedule says **Last run published nothing new**. |
| An event reached no chat | Select the event under **Listens to** on a conversation task, and start the server on the selected channel. External chats must first send an admitted message. A failed pass raises no event, and neither does a pass an event started. |
| `Memory is on, so ... needs memory instructions` | Write instructions or select **Use default** on the interactive task's [Memory tab](#the-memory-tab), or turn memory off. |
| `... has memory instructions, but only the interactive task remembers visitors` | Set the task's **Interaction** to **Yes**, or clear its **Memory** tab. |
| `stop the server before turning memory on or off` | Press **Stop server**, change **Interaction** on the **Agent** tab, and start the server again. |
| The chat bubble says `Please reload the page to keep chatting.` | The page's sign-in note was refused or has expired, or the chat server has no identity secret. See [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in). |
| Host is refused | Add it to **Workflow > Allowed hosts** and inspect proxy access logs. For an external proxy, check that proxy's policy instead. |
| All gateway traffic fails with a proxy error | Gateway restarts normally re-point the managed proxy. If stale, stop this project's server, remove only `semagentic-proxy-<instance-id>` with `docker rm -f`, and restart the server. |

For MCP-specific messages, see [When a call fails](#when-a-call-fails).
