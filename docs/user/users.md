# Semagentic user's guide

Semagentic lets you build and run AI agentic workflows on your computer. Each
**project** is a folder containing one **workflow**. A workflow can have
one [task](#working-with-tasks) or several that work together. Each task
gives an AI agent a job. You choose its [model](#choosing-a-model),
write its instructions, and decide [which tools it can use](#actions-allowed).

As the **admin**, you build the
workflow in the [editor](#the-workflow-editor) and decide who can use it.
**Visitors** chat with the running workflow through a
[channel](#starting-a-workflow), such as the built-in Chat server or
Telegram. When you open the [Chat viewer](#using-the-chat-viewer) to try
your own workflow, you're using it as a visitor.

Suppose a visitor asks, “How long do I have to return a purchase?” The
[interactive task](#start-your-first-chat) receives the question and sends the reply.
It might [search the store's return policy](#searching-documents) itself or
[ask another task](#the-graph) to look up the deadline.

In some illustrations, chat and memory settings refer to visitors as *users*.

- **New here?** [Install Semagentic](#install), [connect a model](#api-keys),
  then [start your first chat](#start-your-first-chat).
- **Looking for an example?** [Choose a playbook](../../playbook/README.md)
  and [import it into a new project](#the-project-file).
- **Returning to a project?** [Reopen it](#running) with `semagentic serve`.
- **Sharing a workflow?** Set up the [Chat viewer](#chat-server) or connect
  a [messaging app](#channels).
- **Automating work?** [Run a task on a schedule](#running-on-a-schedule)
  and [publish its files](#publishing-files).

For implementation details, see the [design guide](../design/designs.md).
The [architecture](../design/semagentic-architecture.md) also covers planned features.

## Requirements

| Requirement | Supported setup |
| --- | --- |
| Python | 3.10 or newer. The installation steps use uv to install Python and Semagentic's dependencies. |
| Container runtime | A Docker-compatible runtime for [task, proxy, and chat server containers](#docker-containers). On Windows, make Docker available inside WSL 2. |
| Operating system | [macOS](#macos) on Apple silicon, [Linux](#linux) on arm64 or x86-64, or [Windows](#windows) through WSL 2. |
| Model | Use a [hosted provider](#models-and-providers) with its [API key](#api-keys), or run a [local model with vLLM or Ollama](#local-models-on-vllm-and-ollama). |

## Install

Follow the steps for your operating system to install a published release
and start the editor. The command `semagentic serve` downloads the
[Docker images](#docker-containers) it needs. You'll start the workflow
from the editor when you're ready to [try your first chat](#start-your-first-chat).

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

The terminal shows startup progress and any Docker image downloads.
When the editor is ready, the terminal prints its address.

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

Leave Terminal open. Closing it stops the editor and any running workflow.

**6. Open the editor.** Copy the full [editor address](#editor-address)
after `open`, including the token, into your browser. Keep this URL private.

**7. Connect a model.** For a hosted model, enter the provider's
[API key](#api-keys) in **Manage secrets** and press **OK**. If the dialog
doesn't open, use **System > Settings > Danger zone > Manage secrets**.
If macOS asks for [Keychain access](#where-secrets-are-stored), enter your login password and choose
**Always Allow**. For a [local model](#local-models-on-vllm-and-ollama),
dismiss the dialog.

You're ready to [start your first chat](#start-your-first-chat).
Next time, start Docker Desktop and follow [Running](#running).

Other Docker-compatible runtimes may work if they support user-defined and
`--internal` networks, DNS aliases and loopback port publishing, and forward
`host.docker.internal` to the Mac's own loopback address. These steps use Docker
Desktop.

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

The terminal shows startup progress and any Docker image downloads.
When the editor is ready, the terminal prints its address.

```text
semagentic.root listening on 127.0.0.1:8080
  open http://127.0.0.1:8080/?token=...
  press q to stop, or Ctrl-C
```

Leave the terminal open. Closing it stops the editor and any running workflow.

**6. Open the editor.** Copy the full address after `open`, including the
token, into your browser. Keep this URL private. If you're connecting
from another machine, [forward the editor port](#editor-address) first.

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

### Updating

**Before upgrading a project with numeric YAML versions**, stop `serve`
and back up the project. Semagentic now requires the full release string.
For files created by a development build, replace the numeric `version`
in `workflow.yaml` with the version of the build that wrote the file,
for example `version: "0.1.0rc2"`. Check saved conversation snapshots
under `.semagentic/conv/<id>/workflow.yaml` too. For old exports, update
both `version` and `workflow.version` in the YAML or the ZIP's
`project.yaml`. The old numbers `0.1` and `0.2` identified file formats.
Neither tells you which release wrote the file.

```bash
uv tool upgrade semagentic
```

The next `semagentic serve` downloads the new release's images. Start fresh
chats and [task tests](#testing-a-task) to use them. Existing containers
keep their original image.

For [external hosting](#external-hosting), Semagentic and the website chat
service must have the same major version. During 0.x development, check
the release notes for breaking changes. Starting with v1.0.0, you can
upgrade Semagentic independently within a major version. For a major
upgrade, coordinate the [website service upgrade](../../chat_serv/README.md#upgrade-the-service)
and any custom chat client with the workflow upgrade.

## Running

`semagentic serve` starts the editor. **Start server** runs your workflow.

### Start the editor

Make sure Docker is running. In a terminal, run the following command,
replacing `~/bots/first` with your project folder.

```bash
semagentic serve ~/bots/first
```

Leave the terminal open. Copy the full [editor address](#editor-address)
printed after `open`, including `?token=...`, into your browser. Unlock
the [keychain](#where-secrets-are-stored) if prompted.

By default, the workflow stays stopped while you edit it. If your project
is empty, follow [Start your first chat](#start-your-first-chat) to build
a simple workflow.

### Run the workflow

Click **Start server** in the sidebar. This starts an instance of the
workflow you built in the editor. The workflow can now respond to messages
on the [channel you selected](#starting-a-workflow) and run
[scheduled tasks](#running-on-a-schedule) when they're due.

With the default [built-in Chat server](#built-in-hosting), click
**Open chat** to try the workflow in a separate tab. If you chose a
[messaging app](#channels), send a message to your bot or app there.

### Stop the workflow or the editor

- **Stop server** stops the workflow for everyone. It cancels work in
  progress, [suspends chats](#suspending-and-ending-chats), and pauses
  schedules. The editor stays open.
- To stop both the workflow and the editor, press **q** or **Ctrl+C**
  in the terminal.

Closing the editor tab leaves both running. Use the address in the
terminal to reopen the editor and check [History](#history).

### Editor address

The terminal prints an address like `http://127.0.0.1:8080/?token=...`.
Keep it private. Anyone with that address who can reach the editor can
change your workflow. To invite someone to chat, share a
[visitor link](#local-and-remote-access).

By default, each launch generates a new token. The editor tries port
`8080` on the first launch and reuses the project's last port after that.
If the port is busy, Semagentic picks a free one and remembers it.

To open the editor from another computer, forward its port over SSH.
For port `8080`, run this command on the computer with your browser.
Replace `you@server` with your SSH login and host.

```bash
ssh -N -L 8080:127.0.0.1:8080 you@server
```

Open the full editor address in your local browser. If VS Code Remote
forwards to a different local port, change the port in the address and
keep the token. WSL 2 on the same Windows machine needs no tunnel.

### Command reference

These tables summarize all `semagentic` commands and the options you can
use when starting the editor. `DIR` is the project folder. Square brackets
mark optional arguments. If you omit `[DIR]`, Semagentic uses the current
folder.

| Command | What it does |
| --- | --- |
| `semagentic serve [DIR]` | Start the editor for an existing project and print its address. |
| `semagentic init DIR` | Create an empty project. **If `DIR` is already a project, this deletes everything in it without confirmation.** |
| `semagentic init DIR --from FILE` | Import a [project ZIP or YAML file](#the-project-file). This replaces existing project data and keeps unrelated files. |
| `semagentic export [DIR] --to FILE` | Save the project, including code and documents, as a ZIP. This replaces `FILE` if it exists. |
| `semagentic export [DIR] --to FILE --light` | Save only the YAML configuration. You can shorten `--light` to `-l`. |

Stop the editor before using `init` on an existing project. Back up the
folder first. You can export a project while the editor is running.

Add these options to `semagentic serve [DIR]` when you start the editor.

| Option | What it does |
| --- | --- |
| `--start` | Also start the workflow if it was running when you last stopped the editor. |
| `--listen ADDRESS` | Set the editor's local address and port, such as `127.0.0.1:8081`. Only loopback addresses work. |
| `--allow-origin ORIGIN` | Allow an editor page served from another origin, such as `https://app.example.com`, to connect. Repeat for each origin. |
| `--token-file FILE` | Reuse the editor access token in `FILE` across launches. |
| `--passphrase-file FILE` | Unlock the keychain with the passphrase in `FILE` on Linux or WSL 2. |
| `--status-file FILE` | Write the workflow's status to a JSON file every five seconds. The editor removes the file when it exits. |

Token and passphrase files must each contain one line and be accessible
only to their owner (`chmod 600`). An editor token must have at least
32 characters using letters, digits, or `. _ ~ -`.

For help, run `semagentic --help` or add `--help` to a command, such as
`semagentic serve --help`.

### Running multiple projects

Run `semagentic serve` once per project, each in its own terminal. Each
editor has its own address. Give each workflow its own [bot or app](#channels)
to avoid missed or duplicate messages. Projects under the same operating
system account share a [credential store](#where-secrets-are-stored).

## Docker containers

A Docker image packages the software needed to run a service or task.
A container is a running copy of that image. Semagentic starts and stops
containers for you. It uses one image for the proxy and another for both
the chat server and tasks.

| Container | What it does | When it runs |
| --- | --- | --- |
| [Managed proxy](#gateway-and-egress) | Controls which sites tasks can reach. | One per project by default, while `semagentic serve` runs. |
| [Built-in chat server](#built-in-hosting) | Hosts the Chat viewer and handles visitor messages. | One shared by all visitors while the workflow runs with **Built-in** hosting. |
| Task | Runs a task in its own [workspace](#files-each-task-can-access). | One per task per conversation, from the first time the task runs until the conversation ends or is [suspended](#suspending-and-ending-chats). |

Here's how the container count changes for a single task with the
default proxy and built-in chat, assuming no other work is running.

1. Start the editor. **One container** runs the proxy.
2. Click **Start server**. The chat server brings the total to **two**.
3. Send a message. The task starts in a **third container**. Each new
   conversation that uses the task adds another container.
4. Click **Stop server**. The chat server and task containers stop.
   The proxy keeps running until you quit the editor in the terminal.

[Task tests](#testing-a-task), [scheduled runs](#running-on-a-schedule),
and [memory compaction](#compaction) can also start task containers.
Creating or revoking a [visitor sign-in link](#visitor-sign-in) while the
workflow is stopped briefly starts a chat server container.

Use `docker ps` to list running Semagentic containers across all projects.

```bash
docker ps --filter label=semagentic.instance
```

## Secrets

Secrets are credentials such as model API keys and messaging app tokens.
For a hosted model, save the provider's key once, then
[choose a model](#choosing-a-model) for each task that will use it.

### API keys

[Local models](#local-models-on-vllm-and-ollama) need no hosted model key.
For a hosted model, open **System > Settings > Danger zone > Manage secrets**.
The dialog opens automatically on your first visit to a project if the
shared store is empty. You can dismiss it and return at any time.

**Projects under the same operating system account share these secrets.**
Changing or removing a key here affects every project using it.

Under **Models**, paste the key for your [provider](#models-and-providers)
and press **OK**. You can leave the other fields blank when setting up
your first project.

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

Custom secrets can supply keys to external tools on
[Model Context Protocol (MCP) servers](#mcp-servers) or hold separate bot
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

The [gateway](#gateway-and-egress) uses your model and tool keys. The
[relay](#channels) uses tokens to exchange messages with chat services.
Each unlocks its own copy of the store. Both stay unlocked when you
stop and start the workflow or reopen the editor tab. If you restart
`semagentic serve`, the gateway or the relay, unlock the store again.
The browser and the editor server don't keep the passphrase.

The keychain must be unlocked before you can [run the workflow](#run-the-workflow).
If your project is empty, [create your first task](#start-your-first-chat)
before pressing **Start server**.

## The workflow editor

### Start your first chat

Start with one task that answers visitors directly. If the editor isn't
open, [start it with your project](#start-the-editor). You'll need a
[model API key](#api-keys) or a running [local model](#local-models-on-vllm-and-ollama).

1. In an empty project, click **Add task**. Select **Task 1** and open **Agent**.
2. Under **Model**, [choose a text model](#choosing-a-model) for the provider
   you set up. Leave **Interaction** on **Yes — agent chats with visitors**.
   This makes it the **interactive task**. It receives each visitor
   message on `input` and sends its reply on `output`.
3. The editor gives the task a tool called [`Emit`](#actions-allowed)
   to send messages. In **System prompt**, tell the agent how to reply.
   For example, “Answer in one sentence. Use `Emit` on `output` to send
   each answer.”
4. Leave **Workflow > Settings > Channel** on **Chat server** with
   [built-in hosting](#built-in-hosting). Press **Start server** in the
   sidebar, then **Open chat**. Access starts as [Local only](#local-only).
5. In the Chat viewer, type “What is a leap year?” and press **Enter**.
   If you don't see a reply, check [Troubleshooting](#troubleshooting).

Click **End this chat** to finish just that conversation. **Stop server**
stops the workflow for everyone. To let someone try the workflow on
another device, set up [remote access](#remote-access).

### Working with tasks

Select a task in the sidebar to see its tabs. **Add task** creates an
interactive task if no other task handles chat. In an empty workflow,
this is **Task 1**. If a task already handles chat, the new task starts
as a **worker**. Workers can receive messages from [other tasks](#the-graph)
or run [on a schedule](#running-on-a-schedule).

You can [rename or delete a task](#saving-and-changing-tasks) from its
header. If you're [building a document index](#building-and-managing-an-index),
wait for the build to finish before deleting the task.

| Tab | Purpose |
| --- | --- |
| **Agent** | Configure what this task does and which model and tools it uses. See [Agent tab](#agent-tab). |
| **Graph** | View the workflow's tasks and how messages travel between them. See [The graph](#the-graph). |
| **Documents** | Upload and preview Markdown and plain-text documents under **Files**. Build [search indexes](#searching-documents) under **Index**. |
| **Code** | Upload and edit Python for [task-specific tools](#tasks-with-functional-code). |
| **Memory** | When the agent [remembers visitors](#turning-memory-on), set [what to remember](#the-memory-tab) and when to [summarize facts](#compaction). Review saved [visitor profiles](#managing-visitors) under **System > Visitors**. |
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
| **Uses files from** and **Listens to** | Read files other tasks publish, or [react when another task finishes](#sending-chat-updates). To publish files, add **Publish files** under **Actions allowed**. See [Publishing files](#publishing-files). |

The remaining controls set limits on the model's responses and the
conversation history it receives. A **token** is a unit the model uses
to measure text, often a word or part of one. The **context window** is
how much information the model can work with at once.

On wider panes, the output, history, and timeout controls appear beside
the main settings. On narrower panes, click **More options** to open them.

| Control | What it changes |
| --- | --- |
| **Default output tokens** | Set the response budget, including reasoning when the provider counts it. A new task starts at 32,768 tokens. When you change models and the budget matches the previous default, the editor applies the new model's default if available. |
| **History budget (characters)** | Set when to [summarize older messages](#system-settings) in this conversation. This is separate from [visitor memory](#memory). The automatic value follows the model's context window and falls back to 120,000 characters. |
| **Response timeout (seconds)** | Set how long to wait for each part of a streamed response, including the first. The default is 120 seconds. |

**Max output tokens** and **Context window (tokens)** show the model's
limits. The editor reads hosted limits from the [known models list](#the-known-models-list).
For [local models](#local-models-on-vllm-and-ollama), it reads vLLM limits
from `/models` and Ollama limits from `/api/show`. Unavailable limits show
**Unknown**. For a bare Ollama tag, choose the `ollama` engine to see its limits.

As the **System prompt** fills, the box grows two lines at a time up to twice
its starting height. Use the scrollbar to read or edit longer prompts.

### Starting a workflow

A **channel** is how visitors send messages to the workflow and receive
its replies. Choose one under [Workflow > Settings > Channel](#workflow-settings).
The default is [Chat server](#chat-server) with built-in hosting. For
Telegram, Discord, or Slack setup, see [Channels](#channels).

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

Open **Graph** to see how tasks exchange messages. Each arrow is a
connection (an **edge**) from the task sending a message to the task
receiving it. Click a task to select it.

A **turn** is one task's work on its input. A single visitor message can
give several tasks a turn. Together, all the work triggered by that
message makes up one **pass**.

![Graph tab showing a Concierge task sending briefs to three planners and receiving a plan from each](images/graph.jpg)

In this example, **Concierge** sends three separate briefs. **Balanced Planner**
receives `balanced_brief`, **Budget Planner** receives `budget_brief`, and
**Splurge Planner** receives `splurge_brief`. All three send their plans back
on `plan`, so any planner's reply can give **Concierge** a turn.

To connect tasks, open the receiving task's **Agent** tab. Click **+** under
**Depends on**, choose the sending task, name the connection, and press
**Enter**. The editor normalizes names as you type, so `Plan Budget` becomes
`plan-budget`. Click the connection's tag to remove it.

A **port** is a named place where a task sends or receives messages.
The connection name is the sender's output port and the receiver's input
port. In the sender's **System prompt**, tell it to use [`Emit`](#actions-allowed)
with that name. For example, tell **Concierge** to send the budget brief
on `budget_brief`. To get a reply, connect the planner back to **Concierge**
and tell the planner to send its answer on `plan`.

- Use the same output name for several destinations to send a copy to each.
- Use different input names when a task needs to wait for every wired input
  before taking a turn.
- Use the same input name when a message from any sender can give the task a
  turn, as in the planners' replies on `plan`. A feedback connection can
  share that port with the initial sender.

The interactive task's `input` and `output` ports connect it to the
visitor. Leave those ports open by giving connections between tasks
other names. A chat message goes to the first open input, so use one
interactive task as the workflow's entry point.

Keep [scheduled tasks](#running-on-a-schedule) separate from the tasks
that handle chats. They can share results by [publishing files](#publishing-files).

### Actions allowed

A tool lets the agent take an action, such as reading a file or
searching the web. On **Agent**, click **+** under **Actions allowed**
to grant a built-in action. Click its tag to remove it. Grant only what
the task needs. It can use every selected action without asking first.
See [Tool permissions](#tool-permissions).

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
them individually. They access only the signed-in visitor's memory.
The editor leaves them out of the tool list (`config.allowed_tools`) in
[workflow.yaml](#workflowyaml), the file where it saves your workflow.

Adding **Publish files** also adds **Read files**, **Write files**, and
**List files in folder**. See [Publishing files](#publishing-files).

Choose tools from [Model Context Protocol (MCP) servers](#mcp-servers) under **MCP tools**. They use names like
`mcp__<server>__<tool>` in the workflow and run through the gateway.

The editor also grants `Emit` for sending outputs, `DocumentSearch` for a task
with an [index](#searching-documents), and `CodeTool` when a task has
[registered Python tools](#tasks-with-functional-code).
`Emit` and `CodeTool__<tool>` run in the sandbox. `DocumentSearch` runs in the
gateway.

In `workflow.yaml`, `config.allowed_tools` lists the task's grants.
New tasks in the editor start with only `Emit`. If you omit the list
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

When the task calls `Emit`, its turn ends. Semagentic delivers all the
messages in that model response. Messages on connected ports go to
other tasks. Messages on open ports, such as `output`, appear in the
[transcript](#history) and go to the visitor through the selected channel.
The task's [outbox](#inside-a-tasks-workspace) is cleared before its next turn.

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

#### Suspending and ending chats

To change the chat timeouts or the saved-chat limit, open **Workflow > Settings**
and look for [Timeouts and Max conversations](#workflow-settings).

- **Suspended.** The idle timer starts when a [pass](#the-graph) finishes and the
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
- With the managed proxy, **Test** uses the workflow's saved
  [Allowed hosts](#gateway-and-egress) list even before the first
  workflow run. After editing the list, end the existing test and start
  a new one to pick up the change.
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

A **project file** is an export you can import into another project.
The editor saves your working copy in [workflow.yaml](#workflowyaml).
Wait for **saved** before exporting because the export reads files on disk.

Choose a ZIP to include [task code](#tasks-with-functional-code) and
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

`init --from` uses the extension to select the ZIP or YAML import. Both
formats record the full Semagentic release in the project and its
embedded workflow. Each must match the running major version. A ZIP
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

In this example of the ZIP's `project.yaml` file, `nodes` lists the tasks.
The workflow uses
[Telegram](#telegram) with [invitation-only access](#admission-and-invites)
and includes an [MCP server](#mcp-servers) named `acme`.

```yaml
format: semagentic.project
version: "0.1.0"
workflow:
  format: semagentic.workflow
  version: "0.1.0"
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

A **provider** runs a model and accepts requests from Semagentic. To
use a hosted model, [save the provider's API key](#api-keys) and choose
the model under [Agent > Model](#choosing-a-model). You can also
[run a model locally](#local-models-on-vllm-and-ollama).

The **model ID** is the name Semagentic saves in the task's configuration.
Its case-sensitive prefix determines where Semagentic sends text requests.
[Voice calls](#voice-calls) use a separate connection.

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
unavailable for new [document indexes](#building-and-managing-an-index). Existing indexes can still answer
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

From a source checkout, preview changes against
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

Start the model server on a machine Semagentic can reach. If you haven't
run a local model before, the Ollama example below walks through
downloading one and checking that it responds.

Once the model is available, open **Agent > Model > Local model...** on
the task. Select `vllm` or `ollama`, enter the model name as it appears
on the server and press Enter. The picker starts with the engine's
default address and remembers the last address you entered for each engine.

If [editing YAML](#workflowyaml) directly, set `config.model` using the engine prefix. If the model
server listens at a different address, enter it in the picker or set the
task's `config.base_url`. The [gateway](#gateway-and-egress) makes model requests, so `localhost`
refers to the machine running Semagentic. Loopback requests bypass the proxy.
The Semagentic editor usually runs on port `8080`. See
[Editor address](#editor-address).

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
With Ollama running, [test the task](#testing-a-task) under **Test > Chat**
to verify the connection. Ollama loads the model on demand.

## Chat server

You can host the chat server on the same machine as the Semagentic server
or run it separately on your website. In both cases, visitors can chat
with your workflow without access to the editor.

- **[Built-in hosting](#built-in-hosting)** is the default. Semagentic
  starts the chat server for you. Visitors open the Chat viewer locally
  or follow a [remote link](#remote-access) you send them. You can use
  your own domain for that link.
- **[External hosting](#external-hosting)** lets you embed a chat bubble
  on your website. You install a separate chat service on the web server
  and connect Semagentic to it.

### Built-in hosting

The Chat viewer supports text, images, [voice calls](#voice-calls)
and [interactive maps](#interactive-maps-from-mcp-servers). Access starts
as **Local only**. You can enable [remote access](#remote-access) at any time.

1. If the workflow is running, click **Stop server**. In
   [Workflow > Settings](#workflow-settings), set **Channel** to
   **Chat server** and click **Configure**.

   ![Workflow settings with Chat server selected and Configure beside the channel selector](images/chat_workflow.jpg)

2. In **Workflow > Channels > Chat server**, set **Hosting** to **Built-in**.
   Review [Max concurrent chats](#admission-and-invites) and **Who can use
   this bot**. To require an invitation, choose
   [Invited visitors only](#inviting-visitors).
3. Open the task that replies to visitors. Under **Agent > Interaction**,
   choose whether the agent should remember each visitor across chats.

   - **Yes — agent chats with visitors** keeps memory off. Visitors can
     chat without signing in.
   - **Yes — agent chats and remembers visitors** turns on
     [per-visitor memory](#turning-memory-on). Review the instructions on
     the task's [Memory tab](#the-memory-tab). Each visitor needs a
     [personal sign-in link](#visitor-sign-in) so the agent can find that
     person's saved information.

4. Click **Start server**. Semagentic runs the workflow and starts one
   [chat server container](#docker-containers) for the project. **Open chat**
   and the **…** button appear above **Stop server** in the sidebar.

#### Local and remote access

Local and remote visitors connect to the same workflow. The setting you
choose under **Agent > Interaction** determines whether visitors need to
sign in, wherever they connect.

If the agent doesn't remember visitors across chats, you can open the
local preview directly and send the same remote link to everyone.

If the agent remembers visitors, each person needs a private sign-in
link, even for a local preview. The link identifies the visitor so the
agent can use that person's saved memory.

| Where the visitor is | Memory off | Memory on |
| --- | --- | --- |
| [Local only](#local-only) on the computer where you opened the editor | Click **Open chat**. | Create a local sign-in link and open it on this computer. |
| [Remote access](#remote-access) on another computer or phone | Click **Start sharing** and send the same link to each visitor. | Click **Create sign-in link** for each visitor and send each link privately. |

#### Local only

Click **…** beside **Open chat** in the sidebar.

- **With memory off**, click **Open chat** beside **Local only**. If
  you haven't enabled remote access, the sidebar's **Open chat** button
  goes straight to this preview.
- **With memory on**, select **Local only**. Under **Visitor sign-in**,
  enter an account ID such as `alex`, choose a **Link lifetime** and click
  **Create sign-in link**. Click **Open chat** beside the
  [generated link](images/chat_signin_local.jpg). Check that the Chat
  viewer shows `alex` in the header. Use a separate test ID if you've
  already sent someone a remote link. Creating a local link for the
  same ID replaces their remote link.

![Local only selected with memory on, alex as the account ID and a 24-hour link lifetime](images/chat_signin.jpg)

A local preview needs no website, Cloudflare account or chat server token.
It opens at a project-specific `chat-….localhost` address on the editor
port. Use `127.0.0.1`, `localhost` or `[::1]` to open the editor, including
when you [forward the port](#editor-address) through SSH or VS Code Remote.
A local link opened on a phone points to the phone itself.

<a name="sharing-the-chat-viewer"></a>

#### Remote access

Open **Workflow > Channels > Chat server** and find **Remote access**.
While the workflow is running, you can also click **…** beside
**Open chat** and use the same controls in the [dialog](images/chat_open.jpg).

For a first test, set **Address** to **Temporary**. When you create a
link, Semagentic opens an HTTPS address through [Cloudflare Tunnel](#how-remote-access-works).
You don't need a domain or Cloudflare account. To reuse an address on
your own domain, set up a [permanent chat address](#permanent-chat-address).

Check [who can use the workflow](#inviting-visitors) before sending a link.
If you see **Visitor sign-in**, memory is on and each visitor needs a
private link. Otherwise you can share one link with everyone.

#### Memory off — one shared link

1. For a temporary address, choose a **Link lifetime** of **24 hours**
   (default), **48 hours** or **72 hours**.
2. Click **Start sharing**. If prompted, choose **Download and continue**
   to install [Cloudflare Tunnel](#how-remote-access-works).
3. Click **Copy link** and send the link to your visitors. Each browser
   gets its own conversation. To try the shared address yourself, click
   **Open chat** in the sidebar.

![Built-in Chat server with memory off, a temporary address, Link lifetime and Start sharing](images/chat_server_builtin.jpg)

For a temporary address, the [channel page](images/chat_server_shared.jpg)
and the [Open chat dialog](images/chat_shared.jpg) show the expiry in
your local time. The clock starts when you create the address. At expiry,
remote access ends for everyone. To change the lifetime, click **Stop
sharing** and create a new link.

Anyone with the link can reach the page. Messages can incur model
charges. Each chat allows 10 messages per minute, and each IP address
can open 30 chats per hour.

#### Memory on — a private link for each visitor

1. If you're using the **…** dialog, select **Remote access**.
   Under **Visitor sign-in**, enter a unique account ID such as `alex`.
   For a returning visitor, use the same ID to access their saved memory.
2. Choose a **Link lifetime** of **24 hours** (default), **48 hours** or
   **72 hours**. Click **Create sign-in link**. This starts remote access
   automatically if needed. If prompted, choose **Download and continue**.
3. Verify the recipient, then click **Copy link** and send it privately.
   Anyone with the link can sign in as that visitor and access their
   memory through the workflow.
4. Repeat for each visitor. Everyone uses the same chat server, but each
   sign-in link expires independently.

The same steps work with a temporary or permanent address. In this
example, `chat.example.com` is permanent, but Alex's link expires in
72 hours. The domain alone won't sign Alex in.

![Visitor sign-in for alex with a 72-hour link on a permanent address and Copy link beside it](images/chat_server_signin.jpg)

If you already have a valid link for this visitor, use **Copy link** to
resend it. **Creating a new link replaces the previous link for that
account, including a local one.** See [Visitor sign-in](#visitor-sign-in)
to manage sessions or revoke access.

#### How remote access works

Both address types send visitor traffic through Cloudflare. The tunnel
exposes only the Chat viewer and its chat API. Keep the editor address
and token private.

- **First use.** Semagentic looks for `cloudflared` on the host's `PATH`
  or at `~/cloudflared`. If needed, [Download and continue](images/chat_client.jpg)
  downloads and verifies the official release and saves it as
  `~/.semagentic/bin/cloudflared` under your account. **Cancel** leaves
  local chat available. Automatic downloads support Linux (including
  WSL 2) and macOS on x86-64 and ARM64. You can also
  [install cloudflared manually](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/).
- **Preparing a link in advance.** You can use the channel page before
  clicking **Start server**. The link lifetime starts immediately. A visitor
  who sees “Chat is offline” can reload the same page once the workflow runs.
- **Stopping access.** Closing the dialog or choosing **Local only** leaves
  remote access active. **Stop sharing** ends remote access for everyone
  and keeps local chat available. **Stop server** stops both. Changing
  hosting or switching memory on or off closes a prepared tunnel.
- **Restarting access.** A new temporary tunnel gets a new address.
  After a restart or a dropped tunnel, send new links. You can reuse a
  permanent address. See [Troubleshooting visitor links](#troubleshooting-visitor-links)
  if a link doesn't open.

#### Permanent chat address

Temporary shared links expire after 24, 48 or 72 hours. When you start
sharing again, you get a new URL and need to send it to your visitors.

To give visitors a stable Chat viewer URL such as `https://chat.example.com`,
choose **Permanent** under **Remote access > Address** and connect your
domain. The URL stays the same across restarts. If the agent remembers
visitors, their private sign-in links still expire.

The chat server still runs on the Semagentic machine. You'll need a
[Cloudflare account and a domain using Cloudflare DNS](https://developers.cloudflare.com/tunnel/get-started/).
You can keep your existing registrar. You pay for the domain and any paid
Cloudflare services you choose.

1. In **Workflow > Channels > Chat server**, click **Stop sharing** if
   sharing is active. Under **Remote access**, set **Address** to **Permanent**.
2. Enter an unused hostname such as `chat.example.com` and click
   **Connect Cloudflare**. If prompted, choose **Download and continue**.

   ![Permanent address selected with chat.example.com in the Hostname field and Connect Cloudflare available](images/chat_server_permanent.jpg)

3. Click **Open Cloudflare**, sign in and authorize the matching domain,
   such as `example.com`. Keep the authorization link private. Return
   within five minutes and click **Finish setup**.

   ![Domain authorization with Open Cloudflare, Finish setup and Cancel setup](images/chat_server_authorize.jpg)

4. Semagentic creates a named tunnel and DNS record, leaving existing
   records intact. The [saved address](images/chat_server_ready.jpg) stays
   offline until you start sharing.

With **memory off**, click **Start sharing** and copy the
[permanent link](images/chat_permanent.jpg). With **memory on**, create
a private sign-in link for each visitor. After restarting, click
**Start sharing** to let visitors reuse unexpired links and sessions on
the same project and machine. The address has no automatic expiry.

Semagentic uses a temporary Cloudflare account certificate during setup.
It stores only the tunnel credential and hostname under
`~/.cloudflared/semagentic/` on the host. Keep that folder private.
Project exports omit the connection.

To retire the address, stop sharing and click **Disconnect**. This removes
the local credential. In Cloudflare, remove the DNS record and matching
`semagentic-…` tunnel to release the hostname and revoke other copies of
the credential. The first part of the DNS record's `….cfargotunnel.com`
target is the tunnel ID.

#### Visitor sign-in

When memory is on, use the same account ID for a visitor's [local](#local-only)
and [remote](#remote-access) chats. Both connections use the same saved
memory. A local link works only locally, and a remote link works only
through the shared address.

To open or copy a link again, click **…** beside **Open chat** and choose
the [matching connection](images/chat_signin_remote.jpg). The editor tab
keeps the latest link for the selected account and connection. **Open chat**
uses it if it's valid and opens the options otherwise. Reloading the editor
clears its copy. Links you've already sent still work.

Always use **Copy link**. The Chat viewer removes the `#signin=…` code
from the browser address bar after sign-in.

| Action | What happens |
| --- | --- |
| Sign in | The visitor can reuse the link until it expires. Each sign-in starts a separate 24-hour browser session. |
| Create a replacement link | The old link stops accepting sign-ins for that account. Existing sessions continue. |
| Click **Sign out** in the Chat viewer | The session ends in that browser. The visitor can sign in again with a valid link. |
| Click **Revoke sign-in** in the editor | Enter or select the account ID and confirm by typing `revoke`. This disables the link and signs the visitor out on all devices. Saved memory remains. |

#### Inviting visitors

By default, visitors need no invitation. An **invite** controls who may
use the workflow when you restrict access. A **sign-in link**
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

#### Using the Chat viewer

The conversation starts centered up to 1,200 pixels wide. The upper left
shows **Chat viewer** for anonymous visitors or the signed-in visitor's account
ID. Replies, images and maps show the interactive
task's name, such as `navigator`. The clipboard icon in the upper right
copies the conversation with those labels.
Signed-in visitors can also click **Sign out** to end their session in
this browser.

While you wait for a reply, you may see **Working…**, **Thinking…** or
the name of an [MCP server](#mcp-servers), such as **Using mapbox…**,
above the message box. The status clears when the agent answers. Saved
chats and clipboard copies omit it. You can review the model's thinking
text and tool calls in the editor's [History](#history).

By default, new interactive maps open on the left while the chat tab is
visible. To reopen a map, click **Open interactive map** in the written
reply, including during a voice call.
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

![Chat viewer. Green circles highlight alex at the upper left and End this chat below the message box. The upper-right circle contains Sign out, the clipboard icon, and the sliders icon for Chat settings.](images/chat_visitor.jpg)

Click the sliders icon in the upper right to open **Chat settings**.
Choose the appearance, text size, spacing and what **Enter** does.
The **About** section shows the version of the Semagentic server hosting
the chat.

![Chat settings open in the Chat viewer. The sliders icon is circled in green. The dialog shows the chat and map controls and the Semagentic server version under About.](images/chat_settings.jpg)

By default, **Enter** sends a message and **Shift+Enter** starts a new line.
The up-arrow button always sends. To choose when to load each map, set
**Interactive maps** to **Open on click**. Saved maps stay closed when
you reopen a chat.
**Reset settings** restores the defaults.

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

#### Troubleshooting visitor links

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

Choose **External** if visitors will chat through a bubble on your website.
The website runs the chat service and stores messages. Semagentic connects
to it over HTTPS to collect messages and send replies.

Ask your website administrator to [set up the chat service](../../chat_serv/README.md#set-it-up)
using the same major version as Semagentic. You'll need the public HTTPS
**API address** on port 443 and the private **chat server token**.

#### Connect Semagentic to the website

1. Click **Stop server** if the workflow is running. Leave the website's
   chat service running.
2. Under **Workflow > Settings**, set **Channel** to **Chat server** and
   click **Configure**. Set **Hosting** to **External**.
3. In [Manage secrets](#api-keys), save the token as `CHAT_SERVER_TOKEN`.
   Enter `CHAT_SERVER_TOKEN` in **Token name**. Paste the full API address,
   such as `https://shop.example/chat/api`, into **Chat server address**.

   ![External hosting with the token name and chat server API address in the editor](images/chat_server.jpg)

4. Review **Who can use this bot** and **Max concurrent chats**. If you
   choose **Invited visitors only**, give each visitor a separate
   [invite](#admission-and-invites) to enter in the bubble.
5. On the task that answers visitors, set **Agent > Interaction** to
   **Yes — agent chats with visitors** or [turn on memory](#turning-memory-on)
   for visitors who sign in on the website.
6. Click **Start server** and wait for **Status** to show **Running**.
   Send a test message from the website. Semagentic skips messages sent
   before the first connection.

On later restarts, Semagentic picks up messages that arrived while the
workflow was stopped. Changing the API address or token name resets that
position to the latest message.

**Visitor memory.** The website uses its own login to
[identify signed-in visitors](#telling-the-chat-who-is-signed-in).
Guests can still chat without memory. Built-in and website accounts have
separate memories, even when their IDs match.

## Voice calls

A task using a [voice model](#voice-models) can talk with visitors in
the [built-in Chat viewer](#built-in-hosting). It keeps its prompt,
conversation history and [connections to other tasks](#the-graph).
You can also [test a voice task](#testing-a-voice-task) in the editor.

![Agent tab with a microphone beside gpt-live-1 and Interaction set to Yes](images/voice_models.jpg)

To let visitors call your workflow, follow these steps.

1. Under **Workflow > Settings > Channel**, select **Chat server** with
   [Built-in hosting](#built-in-hosting).
   Add the voice model's API key under [Manage secrets](#api-keys).
2. On the task's **Agent** tab, choose a voice model under **Model** and write
   a **System prompt**. Voice models have a microphone beside their name.
   **Interaction** changes to **Yes**. For visitors, make this the only
   interactive task and choose whether it [remembers visitors](#turning-memory-on).
3. Press **Start server**. With memory on, create and open a
   [visitor sign-in link](#visitor-sign-in). With memory off, click
   **Open chat**. Calls work with [local and remote access](#local-and-remote-access).
4. In the Chat viewer, send `/invite CODE` first if the workflow
   [requires an invitation](#inviting-visitors). Press **Call** and allow
   microphone access when the browser asks.

The page shows both sides of the conversation. **Hang up** releases the
microphone, ends the chat and clears the page. If the server can't confirm
the end of the chat, press **Retry ending chat**. The microphone stays off.
Press **Call** again to start a new conversation.

Open **System > History** in the editor to read the transcript.

If you edit [workflow.yaml](#workflowyaml) directly, choose a voice model
in the task's `config.model`. Use the optional `voice` block to choose
its voice and add speaking instructions.

```yaml
format: semagentic.workflow
version: "0.1.0"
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
- **Give the worker a way to reply.** In [the graph](#the-graph), connect
  the worker back to the voice task. The voice task can then tell the
  visitor what the worker found.
  Images in a message are not passed on to the call.
- **Typing works during a call.** A message you type goes into the call. It does not queue.
- **A call counts as one pass.** Wait for any results you need before
  pressing **Hang up**. Ending the chat stops work in progress. If the
  call drops, connected tasks can finish the pass. If any task fails,
  the workflow [publishes no files](#versions-and-failures) for that call.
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
results of its tools go to the provider of its voice model. When
[visitor memory](#memory) is enabled, the prompt includes the visitor's
profile and the task's [memory instructions](#the-memory-tab). On GPT-Live,
the task's prompt, its tools' descriptions and their results also go to
the `gpt-6-luna` model at OpenAI.

Check your provider's data-use terms before putting private information in
a call. Google's Gemini API terms describe how billing and region affect
its use of content. See [Google's Gemini API terms](https://ai.google.dev/gemini-api/terms).

Audio is not written to the logs or to the conversation's record. The built-in
server saves transcripts alongside typed messages in the chat database.
The admin can read transcripts in **History**. Before sharing a visitor link,
review [who can call](#inviting-visitors), the task's tools and the concurrent
chat limit. Each call uses the admin's model credit.

## Memory

A conversation's [history](#history) belongs to that chat. **Memory**
lets the workflow remember a signed-in visitor across chats. It works
only on the [Chat server](#chat-server) channel.

The interactive task keeps a **profile** for each visitor and saves
individual **facts** with dates. For example, the profile might include
a preferred name, while a fact records an upcoming appointment.
[Compaction](#compaction) periodically updates the profile and organizes
the facts.

[Built-in hosting](#visitor-sign-in) requires sign-in when memory is on.
On an [externally hosted website](#telling-the-chat-who-is-signed-in),
guests can still chat without memory.

Before the first chat, the assistant asks signed-in visitors **May the
assistant remember your preferences across chats?** Visitors choose
**Yes, continue** or **No**. Either choice applies to future chats and
voice calls with this workflow, even on another device. Visitors who
decline can still chat. The agent can follow the current conversation
without reading or saving details across chats.

The **Chat settings** link opens settings without answering the request.
Visitors can change their choice there later. Changing it ends
their open chats with this assistant. Turning memory off also pauses
[compaction](#compaction) for that visitor. They can optionally delete
their saved profile and facts. Otherwise these stay available if they
turn memory back on.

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
4. Review the **Memory consent message** and **Memory instructions**
   on that task's **Memory** tab.
   Check the [Compaction schedule](#compaction) and model before starting the server.
5. Press **Start server**. For built-in hosting, use
   [Visitor sign-in](#visitor-sign-in). For external hosting, follow
   [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in).

![Agent tab with visitor memory enabled. The Memory tab appears between Code and Schedule.](images/chat_interaction.jpg)

### The Memory tab

When you choose **Yes — agent chats and remembers visitors**, open **Memory**
after **Code**. The **Memory consent message** is prefilled. Visitors see
it after signing in. To customize it, stop the server and enter up to
2,000 characters. Include the words **Chat settings** to link to the
visitor's settings. Clear the field or select **Use default** to restore
the original wording. Changing the message asks returning visitors to
choose again.

**Memory instructions** tell the agent which details to keep once the
visitor allows memory. You can use this starting prompt as written or edit it.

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

The tools run in the [gateway](#gateway-and-egress) and can reach only
the signed-in visitor's memory. When a visitor asks the assistant to
forget something, the assistant is instructed to remove it from the
profile and delete matching facts. Deleting saved memory cannot retract
text already in an open chat, message history, an [audit log](#audit-mode)
or a request sent to a model.

With the visitor's consent, each chat or voice call starts with the memory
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

With [external hosting](#external-hosting), visitors sign in on your
website. Ask your website administrator to [connect the site's login to
the chat service](../../chat_serv/README.md#signed-in-shoppers). The site
provides a stable account ID so the agent can recognize a returning
visitor. You don't need to issue individual sign-in links.

When a visitor signs in, signs out or switches accounts, the current
chat ends. The next message starts a new chat under the new identity.

<a name="memory-settings-and-users"></a>

### Memory settings and visitors

The **Memory** tab shows the following settings below the prompt.
The editor saves these settings and the choice to remember visitors
immediately in the project's Chat server configuration. Opening a workflow file alone cannot turn on memory.

![Memory tab showing instructions, profile and fact limits, and the daily compaction schedule](images/memory.jpg)

| Setting | Default | What it changes |
| --- | --- | --- |
| **Embedding model** | **None (keyword search only)** | Choose an [embedding model](#the-known-models-list) to find saved facts by meaning as well as keywords. Store its API key in [Manage secrets](#api-keys). |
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
The profile summarizes details the agent should know when the visitor allows
memory, such as a preferred name or time zone. The agent can update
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
Keyword search continues over the remaining facts. Search by meaning
(vector search) resumes after [compaction](#compaction) rebuilds the index.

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
  tab, including a custom consent message. Visitor choices and saved details
  stay out of the export.

## Channels

A workflow uses one channel at a time. The [built-in Chat server](#built-in-hosting)
needs no channel credentials. To use a messaging app, first set up
[Telegram](#telegram), [Discord](#discord) or [Slack](#slack) and store
the required tokens in [Manage secrets](#api-keys). The channel becomes
available once you've saved its tokens.

Under **Workflow > Settings > Channel**, select the channel and click
**Configure** to open its page under **Workflow > Channels**. Review
[who can use the workflow](#admission-and-invites) before pressing
**Start server**.

The **relay** carries messages between Semagentic and the chat service.
It opens an outbound connection to the [service](#relay-destinations).
You don't need a public inbound port, webhook URL or TLS certificate.

### Admission and invites

**Who can use this bot** is stored per project/channel, separately from the
workflow. Changes affect subsequent messages without a restart.

| Choice | Effect | Default |
| --- | --- | --- |
| **Invited visitors only** | Only allowed senders can use the server; others are refused. | Telegram |
| **Anyone who can message it** | No invite required; invite controls are hidden. | Discord, Slack, Chat server |

An admitted message can start containers and make requests using your model
and tool credentials. [Max conversations](#workflow-settings) limits the
number of saved chats. **Max concurrent chats** limits how many chats
can run at the same time on a channel. Each channel defaults to **100**.
Enter a whole number from 1 to 1,000 to change it. When the channel
reaches its limit, anyone opening another chat is asked to try again later.
Existing chats continue and stop counting once they go idle.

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
username to share with visitors. Review [invitations](#admission-and-invites)
before starting the workflow. By default, Telegram requires an invite.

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
- A task [set up to send updates](#sending-chat-updates) takes a turn
  in each DM and server channel where the bot has accepted a message.
  To receive updates in a server channel, @mention the bot there once.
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

If your organisation uses a proxy, it must allow the hosts below.
The [managed proxy](#gateway-and-egress) lets each channel reach its own
hosts. Tasks need separate permission to reach them from shell commands.

| Channel | Hosts |
| --- | --- |
| Telegram | `api.telegram.org` |
| Discord | `discord.com`, `gateway.discord.gg`, `*.discord.gg` |
| Slack | `slack.com`, `*.slack.com` |
| [Chat server](#chat-server) | The website host for external hosting. Built-in hosting uses a private socket. |

## Tasks with functional code

Use **Code** to give an agent a Python function it can call as a tool.
When you register a function, Semagentic grants the task access to it
under a name such as `CodeTool__prove`. The function runs inside the
[task's sandbox](#files-each-task-can-access).

### Upload Python files

If the workflow is running, press **Stop server** before editing code.
Open the task's **Code → Files** tab and click **Add code files**.
Select one or more `.py` files. They go at the top level of the
task's code and replace any files there with matching names. **Add code folder**
imports Python files and preserves their relative paths. Folder names that start
with a dot are excluded. Upload Markdown and plain-text documents under
[Documents → Files](#building-and-managing-an-index). Editing Python
in an older code bundle preserves any Markdown stored there.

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
4. On an interactive task with a system prompt, open [Test → Chat](#testing-a-task) and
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

In [workflow.yaml](#workflowyaml), the task's `code` block holds the `folder` name, the `files`
map of relative paths to file contents, the selected Python file as `entrypoint`,
and the `tools` list. Each tool carries its `function`, `description`, `callStyle`
(`keywords` or `dictionary`), and `inputs`.

The trash icon on a tool card removes that registration and keeps the Python
files. The trash icon inside **Files** clears the code files and all registrations
on the next save. **Tool registration** returns when you upload Python code again.

## Running on a schedule

Use a schedule to start work at a set time, such as preparing a report
every morning. The scheduled task and every task connected to it in
[the graph](#the-graph), in either direction, form one **background run**.
Keep that group separate from tasks that handle chats. To make the report
available in chats, [publish it as a file](#publishing-files).

1. Add a non-interactive task with no incoming connections. Write a prompt
   describing the job and connect any other tasks that help complete it.
2. Grant each task only the [tools](#tool-permissions) it needs to run unattended.
3. On the task that starts the job, open **Schedule** and press **Add schedule**.
   Choose the repeat interval, time and time zone. Expand **Message** if
   you want to include instructions for each run.
   Adding a schedule locks **Interaction** at **No**. A task on
   a [voice model](#voice-models) has no **Schedule** tab, and choosing a voice model
   for a task deletes its schedule.
4. To share results, add **Publish files** under **Actions allowed** on
   the task that creates them. Other tasks can [read the files](#publishing-files)
   or [send a chat update](#sending-chat-updates) when the job finishes.
5. Press **Start server**. **Start now** runs the job immediately, including
   publishing. It keeps the next automatic run at the same time and also works
   for a paused schedule while the server is running.

**Enabled / Paused** controls automatic runs without deleting the schedule.
Each card shows its next run, last outcome, and any error. Runs appear in
**History** with a clock and schedule name, and take no chat replies.

![Schedule tab showing an enabled daily run at 7 AM in the America/Los_Angeles time zone and the optional message field](images/cron.jpg)

### Schedule fields

If you edit [workflow.yaml](#workflowyaml) directly, put `schedules` under
the task that starts the run.

```yaml
schedules:
  - name: morning
    repeat: day
    at: "07:00"
    timezone: America/Los_Angeles
    message: Refresh the report.
    enabled: true
```

| Field | Meaning |
| --- | --- |
| `name` | Schedule name, unique within the workflow. Follow the [task naming rules](#saving-and-changing-tasks). |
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

Schedules run only while the workflow is running. Each run starts with
fresh workspaces and model history. Only [published files](#publishing-files)
in `/publish` carry results over from earlier runs.

## Searching documents

To let a task answer questions from your documents, upload them to a
folder and [build an index](#building-and-managing-an-index). The index
organizes passages from the files so the task can find relevant text
with the [DocumentSearch tool](#how-documentsearch-uses-the-index).
Semagentic stores the folders under `docs/<task-name>/` in your project.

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
  for individual files. You can change the name before uploading. Use the
  same [naming rules as task IDs](#saving-and-changing-tasks). Uploading
  adds the folder to the task in `workflow.yaml`. Uploading to an existing
  folder adds documents and replaces files with the same path.
- The trash button at the upper right of **Files** deletes a document folder
  and its index. If several folders can be deleted, choose one before confirming.

Open **Index** to check a folder's status. Choose how the task should
search the folder using the menu beside **Build index**.

- **Keyword search** finds passages that contain words from the query.
- **Keyword and vector search** also finds passages with similar meanings.
  An **embedding model** converts text into lists of numbers called
  vectors so Semagentic can compare meanings. Building the index sends
  the documents' text to the model provider. [Searching the index](#how-documentsearch-uses-the-index)
  also sends the query to that provider.

If an embedding model is available, the editor defaults to keyword and
vector search for a folder's first index. It selects the first model in
the menu below the search controls. The menu groups models from the project's
[known models list](#the-known-models-list) by provider and uses the same
cost marks as the **Agent** tab.

**Vector search needs the embedding model's API key.** The included
OpenAI models, `text-embedding-3-small` and `text-embedding-3-large`, use
`OPENAI_API_KEY`. If the key is missing, the index card explains why
**Build index** is disabled. Save the key in [Manage secrets](#api-keys)
beside the model.

- Click **Build index**. It pulses green when a folder is ready for its first build.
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

Semagentic keeps indexes in `.semagentic/index/`. A [project reset](#project-reset)
deletes them. Indexes aren't versioned with the project, so build them
again after cloning it.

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

## Publishing files

Any task can publish files for other tasks to read across conversations.
For example, a [scheduled task](#running-on-a-schedule) called **Gatherer**
could publish a report every morning.

Choose who can read the report and who should act when it's ready.
**Uses files from** gives a task access to the report. **Listens to**
gives it a turn when Gatherer finishes. That notification is an **event**.
In this example, **Announcer** needs both settings to
[send a summary to each chat](#sending-chat-updates). A worker that answers
questions about the report only needs read access.

| Task | Publish files | Uses files from | Listens to |
| --- | --- | --- | --- |
| Gatherer, scheduled | Yes | none | none |
| Announcer, interactive | No | Gatherer | **Gatherer: finish turn** |
| Question-answering worker | No | Gatherer | none |

To publish, add **Publish files** under **Actions allowed**. The editor also
adds **Read files**, **Write files**, and **List files in folder**. The task
writes a file in its workspace, then calls `PublishFiles` with the file's path.
This puts a copy in `/publish` under the file's own name. File tools can
read that folder but can't change it. When the [whole pass succeeds](#versions-and-failures),
the new file replaces any published file with the same name.

Under a reader's **Uses files from**, select the publisher. Its files appear
read-only at `/published/<task>/current/`; each turn identifies when they last
changed. Selecting a publisher adds `ReadFiles` and `ListFiles`. Reading alone wakes no
task.

Under **Listens to**, select **Gatherer: finish turn** to give Announcer
a turn after Gatherer finishes. In [workflow.yaml](#workflowyaml), this
appears as `listens_to: [gatherer:finish_turn]`. You can listen to any
task, even one that publishes nothing. To read its files too, select it
under **Uses files from**.

Neither setting can name the task itself or another task in its own
background run. Invalid or stale references block startup. Click their
tags to remove them. [The graph](#the-graph) shows event subscriptions
as dashed lines with a bolt.

### Versions and failures

A [pass](#the-graph) includes all the work started by one chat message,
scheduled run or event. Before each pass, Semagentic copies the latest
version of each publisher's files into its `/publish` folder. This is
where the task stages changes until the pass ends.

- If all tasks succeeded and files changed, Semagentic publishes the
  changed folders as new versions.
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

A Model Context Protocol (MCP) server lets tasks use tools provided by
another service. For example, a task can use a mapping service to
[show a route in the chat](#interactive-maps-from-mcp-servers). You
review the server's tools before choosing which ones each task can use.

**The server receives the arguments of each tool call.** A malicious
instruction could cause an agent to send anything it can read. Limit
each task's access to the tools and private data it needs.

Open **Workflow > MCP servers**. The server must support Streamable HTTP.
Semagentic doesn't support local stdio programs, the older two-endpoint
HTTP transport or OAuth sign-in.

### Adding a server

1. Enter the URL and name. Use HTTPS; HTTP is accepted only for `localhost`
   or literal loopback addresses. Names use lowercase letters, digits and
   `-`, start with a letter/digit, and are at most 24 characters. The editor
   suggests a name from the URL. Press **Add MCP server**.
2. If the server requires a key, save it under **Custom** in
   [Manage secrets](#api-keys). Enter the secret's name on the server
   page. **Secret header** sends the full value in the named header.
   **Secret parameter** sends it in a named URL query parameter.
   Leave both fields blank to send the value as a bearer token in the
   `Authorization` header. Choose at most one of these fields.
   Keep the credential value out of the saved URL; a URL already carrying
   the selected secret parameter is refused. Built-in model/channel secrets
   cannot be assigned to an MCP server.
3. Add the server's host under [Workflow > Allowed hosts](#gateway-and-egress).
   Click **Allowed hosts** on the server page to open the list. Semagentic
   doesn't add hosts automatically. Loopback servers need no entry.
4. Press **Review tools**. The editor saves pending settings first.
   Read the tool names, schemas and descriptions before you
   [approve the tools](#what-approval-covers). The model reads the
   descriptions as instructions. Click **Approve** to continue.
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
The map opens beside the chat by default. If it’s closed, click
**Open interactive map** below the route summary from **navigator**.

![Chat viewer with Open interactive map circled below the route summary from navigator](images/map_navigator_prompt.jpg)

Drag to pan, zoom in to inspect a street,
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

In [Chat settings](#using-the-chat-viewer), **Interactive maps** defaults
to **Open automatically**. Choose **Open on click** to wait until you select
a map. Choose **Standard** or **Large** under **Map size**.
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
conversation is deleted, subject to [audit retention](#audit-mode).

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

Each task runs in its own container. Its [workspace](#inside-a-tasks-workspace)
holds its working files and messages. The table shows the paths the task
sees inside the container.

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

The **gateway** makes model requests and calls tools that need credentials
on the task's behalf. This keeps those credentials outside the task's
container. **Egress** means outbound network traffic. With the managed
proxy, each task run has an isolated network. The proxy checks outbound
connections and records its decisions in the [proxy access log](#proxy-access-log).

Under **Workflow > Allowed hosts**, add the hosts the workflow needs for
web requests, shell commands and [remote MCP tools](#mcp-servers).
Semagentic saves the list as `egress_allowlist` in [workflow.yaml](#workflowyaml).
It applies across the project, including task tests. New runs use the
current list.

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

Use [workflow settings](#workflow-settings) for choices that apply to
the whole workflow, such as its channel. Use [system settings](#system-settings)
for project preferences such as logging. To change one task's model,
prompt or tools, open its [Agent tab](#agent-tab).

### Workflow settings

Open **Workflow > Settings** in the sidebar to configure the whole workflow.
The editor saves these choices in [workflow.yaml](#workflowyaml).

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

![System settings with Project and Semagentic version above Theme and History policy, followed by proxy, logging, autosave, and Danger zone controls](images/system_settings.jpg)

| Setting | Default | What it changes |
| --- | --- | --- |
| **Theme** | **System** | Follow the device's appearance or choose **Light** or **Dark**. Your browser remembers the choice. |
| **History policy** | **Compact** | Choose **Compact** to summarize older messages when the conversation reaches its [history budget](#agent-tab). Choose **None** to skip this step. [Visitor memory](#compaction) has its own settings. |
| **Proxy server URL** | Blank | Leave blank to use the built-in proxy. To use an external proxy, enter its URL and restart `semagentic serve`. See [Gateway and egress](#gateway-and-egress). |
| **Log path** | `logs/` | Choose the folder for audit logs. Relative paths start in the project's `.semagentic/` folder. The managed proxy has its own [access log](#proxy-access-log). See [Find audit logs](#find-audit-logs). |
| **Autosave interval** | 5 seconds | Set how often the editor checks for workflow changes to save. Enter a positive whole number of seconds. |
| **Audit mode** | Off | Turn on to write an audit log for each conversation and keep its files and logs after it leaves the saved list. See [Audit mode](#audit-mode). |

In **System > Settings**, **Project** shows the folder the editor is connected
to. **Semagentic version** shows the version running on the server, even
when the workflow is stopped.

Under **Danger zone**, use **Manage secrets** to store API keys and channel
tokens. See [Secrets](#secrets).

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

The editor saves your tasks and their connections in [workflow.yaml](#workflowyaml)
in the project folder. Each run uses a copy of the workflow as it was
when the run started. Semagentic keeps conversation state, [task workspaces](#inside-a-tasks-workspace)
and other runtime files under `.semagentic/`.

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

This file stores the workflow settings and [graph](#the-graph). Each
save writes the running Semagentic version, including any prerelease or
build suffix. When editing by hand, use the full version without a leading
`v`. Semagentic accepts files with the same major version. In the example
below, `nodes` lists the tasks and their settings. Each entry in `edges`
describes a connection between two tasks.

```yaml
format: semagentic.workflow
version: "0.1.0"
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
| `uses_files_from` | Tasks whose [published files](#publishing-files) this task may read. Each publisher needs `PublishFiles`. Defaults to none. |
| `sources` | The [document folders](#searching-documents) this task needs, each listed by `name`. Add `index` to make the folder searchable. Defaults to none. |
| `code` | Optional [Python bundle and tool registrations](#tasks-with-functional-code) for an agent task. |
| `memory_instructions` | The prompt for what to remember about each visitor. Required when memory is enabled. See [The Memory tab](#the-memory-tab). |
| `listens_to` | [Events that give this task a turn](#sending-chat-updates), such as `researcher:finish_turn`. Defaults to none. |

Task, edge, and schedule names use lowercase letters, digits, `-` and `_`,
start with a letter or digit, and are at most 64 characters. Schedule names
must be unique across the workflow.

Each entry in `edges` names its sending task, receiving task, and the port at
both ends. The editor derives `inputs` and `outputs` from those entries and
`can_interact`. See [The graph](#the-graph).

### Inside a task's workspace

For each conversation, Semagentic gives each task its own working
folder. The supervisor, which coordinates the tasks, puts a copy of the
task's settings and prompt in `spec/`.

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

Inside its [sandbox](#files-each-task-can-access), the task sees this folder
at `/workspace`. The authored workflow and other tasks' workspaces stay
outside that sandbox.

## Audit mode and logs

Use [History](#history) to read a conversation. For a record of model
requests and tool calls, turn on **Audit mode** before the chat or
scheduled run starts. Open [System > Settings](#system-settings) and
look under **Logging and saving**. Choose where to save the logs under
**Log path**.

### Audit mode

Changes to **Audit mode** and **Log path** apply when a conversation
starts, when a suspended conversation resumes, or when a scheduled run
begins.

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
| `the workflow's channel ... is not one this version has` | The workflow names a channel this version does not have, such as one saved before the channel was renamed. Choose its channel under [Workflow > Settings > Channel](#workflow-settings). |
| `graph.task_code.invalid_registration` | In [Code → Tool registration](#register-and-test-a-tool), check the selected Python file, function names, descriptions, and input names and types. |
| `graph.task_code.python_syntax` | Open **Errors** for the file, line, and column. Fix the Python file in **Code → Files**, then let it autosave. |
| `keyring is not installed for /path/to/python` | Install dependencies into the interpreter named in the error, not another virtual environment. |
| Encrypted-keyring backend unavailable | Install the declared Linux dependency with the interpreter running Semagentic. |
| `the keychain did not open with that passphrase` / `keychain access failed` | Retry the [keychain passphrase](#the-keychain-passphrase-linux). A corrupt file can look like a wrong passphrase. If it is lost, back up the encrypted `semagentic.cfg` file, remove it, and re-enter the keys shared by your projects. |
| No startup passphrase prompt | Normal for an absent/cleared store or one already unlocked. The prompt belongs to the browser, not server stdin. |
| `voice calls on this model need ...` | Add the named key under [Manage secrets](#api-keys), then call again. |
| `... closed the connection: ...` | The rest of the message is the provider's reason, such as a key it refuses or a model it does not offer. |
| `no task in this workflow takes voice calls` | Choose a [voice model](#voice-models) under **Model** on a task, save, and restart the server. |
| `this task works only on a call` | The task is on a voice model. Press **Call** to talk to it. |
| `'voice' has unknown keys: model` | A task's voice model is now its own `model`. Move the name to `config.model` and take it out of the `voice` block. |
| Call button does not appear | Choose a voice model on the interactive task, save and restart the server. Use [Chat server with built-in hosting](#built-in-hosting). Reopen the Chat viewer after changing models. |
| The visitor call disconnected or failed | Check microphone access and the connection to the Chat viewer. The admin can check **History** for provider errors. Only one tab can call from the same chat at a time. |
| `the microphone was not allowed` | The call did not start. Press **Call** to try again. The page asks the browser each time, but the browser may repeat a saved answer without asking you. If so, allow the microphone for this page in its site settings, or open the page in another browser. If the message ends `Permission denied by system`, the browser was allowed and the operating system refused it, so change the microphone setting there for the browser or for VS Code. Browsers allow it on `127.0.0.1` and through an SSH tunnel, but not on a plain `http://` address on another machine. |
| A call ends by itself | The page stopped sending audio for 30 seconds, the connection ended, or the visitor's sign-in expired or was revoked. |
| Browser cannot connect after restart | Open the newly printed [editor address](#editor-address). The old token has expired. Check the server and any forwarded port. |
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
| Local vLLM model cannot connect | Check that [vLLM](#local-models-on-vllm-and-ollama) is listening on `http://localhost:8000/v1`, or set the task's `base_url` to the address it uses. |
| Local model times out before its first token | Raise [Response timeout (seconds)](#agent-tab); this is a per-chunk limit, including prompt processing before the first chunk. |
| Task finishes without answering | Check the transcript in [History](#history). Make sure the task can use [`Emit`](#actions-allowed) and its prompt tells it to send replies on `output` for visitors or the [connected port](#the-graph) for another task. Raise **Default output tokens** if reasoning exhausted the limit. |
| WebSearch has no configured key | Store at least one [search API key](#api-keys) for Parallel, Brave or Tavily. If you choose a specific engine, it needs its own key. |
| Schedule did not run | Unlock and **Start server** after a restart. Check Enabled/Paused and the card's [missed, skipped or failed runs](#scheduling-limits); **Resume** follows three consecutive failures. |
| Published files look old | [Every task in the pass must succeed](#versions-and-failures). Check `/publish`, the `WriteFiles` grant, and whether the schedule says **Last run published nothing new**. |
| An event reached no chat | Select the event under [Listens to](#sending-chat-updates) on a conversation task, and start the server on the selected channel. External chats must first send an admitted message. A failed pass raises no event, and neither does a pass an event started. |
| `Memory is on, so ... needs memory instructions` | Write instructions or select **Use default** on the interactive task's [Memory tab](#the-memory-tab), or turn memory off. |
| `... has memory instructions, but only the interactive task remembers visitors` | Set the task's **Interaction** to **Yes**, or clear its **Memory** tab. |
| `stop the server before turning memory on or off` | Press **Stop server**, change **Interaction** on the **Agent** tab, and start the server again. |
| `Update the website chat server to support memory consent.` | Upgrade the external [chat service](../../chat_serv/README.md) and serve its matching chat script. |
| The chat bubble says `Please reload the page to keep chatting.` | The page's sign-in note was refused or has expired, or the chat server has no identity secret. See [Telling the chat who is signed in](#telling-the-chat-who-is-signed-in). |
| Host is refused | Add it to [Workflow > Allowed hosts](#gateway-and-egress) and inspect the [proxy access log](#proxy-access-log). For an external proxy, check that proxy's policy instead. |
| All gateway traffic fails with a proxy error | Gateway restarts normally re-point the managed proxy. If stale, stop this project's server, remove only `semagentic-proxy-<instance-id>` with `docker rm -f`, and restart the server. |

For MCP-specific messages, see [When a call fails](#when-a-call-fails).
