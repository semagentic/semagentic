# Semagentic

Semagentic is a browser-based editor for building and running AI workflows
on your own machine or a server you control. Start with a single chat agent
or connect several tasks so they can delegate work and share results.

Choose a model, instructions, tools and documents for each task. You can
serve a workflow through the built-in web chat, connect it to Telegram,
Slack or Discord, or schedule it to run on its own.

Read the [Quick start](https://docs.semagentic.dev/quickstart/) or
explore the [Semagentic documentation](https://docs.semagentic.dev/).

## How tasks run

Each agent task runs in a separate container with its own workspace.
A gateway outside the containers uses model and tool credentials from
your OS keychain. The managed egress proxy limits which external hosts
tasks can reach.

## Requirements

- Linux, macOS on Apple silicon, or Windows through WSL 2.
- Python 3.10 or later and a running Docker-compatible container engine.
- A hosted model API key or a local model server such as Ollama or vLLM.

## Install

With [uv](https://docs.astral.sh/uv/) installed, run the following in a
terminal. On Windows, use a WSL 2 terminal.

```bash
uv tool install --python 3.12 semagentic
```

## Start your first chat

Choose a new project folder. **Running `init` on an existing Semagentic
project clears its contents.**

```bash
semagentic init ~/bots/gameday
semagentic serve ~/bots/gameday
```

On first use, `serve` downloads the runtime and proxy images. Leave it
running and open the full URL printed in the terminal, including the token.

1. Click **Add task** and choose a **Model** on the **Agent** tab.
2. For a hosted model, save its API key under **System > Settings > Danger
   Zone > Manage secrets**. For a local model, choose **Local model…** and
   enter the model name and server address.
3. Give the task a **System prompt**, such as “Help me plan a game-day
   menu. Ask about the guest count and budget before suggesting dishes.”
4. Keep the default built-in chat server. Click **Start server**, then
   **Open chat**. Try asking “What can I serve six people for $50?”

Chat starts with local access only. Press Ctrl-C in the terminal to stop
the editor and its services. To reopen the project, run
`semagentic serve ~/bots/gameday` again.
