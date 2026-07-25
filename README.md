# Semagentic

A multi-agent harness where every agent runs inside a trusted boundary with its own workspace, access, and granted capabilities — deployable locally or on a host you control.

Each user runs many agents (a researcher, a code reviewer, a bookkeeper…), each scoped to a declared set of folders, tools, and credentials. The sandbox keeps an agent inside its workspace; a tool gateway controls which capabilities it can invoke; an egress proxy controls what can leave. No agent can reach another agent's files, secrets, or session. Credentials live outside every agent process and are never visible to model-authored code.

The adversary is not another customer — it is the agent itself, behaving badly on its owner's machine with its owner's credentials, through prompt injection in a page it fetched or a repo it cloned. The design bounds that damage, makes every write reviewable and revertible, and stops data leaving the workspace without approval.

## Requirements

Python 3.9+. No third-party packages — the engine uses only the standard library (`urllib` for HTTP streaming).

## Install

```bash
cd semagentic
pip install -e .        # provides a `semagentic` command
```

Or run without installing:

```bash
python -m semagentic
```

## Usage

Interactive REPL:

```bash
python -m semagentic --model qwen3.5
```

One-shot (run a single turn and exit):

```bash
python -m semagentic -m qwen3.5 -p "list the python files here and summarize agent.py"
```

One-shot with web search intent (the model may call the WebSearch tool):

```bash
python -m semagentic -m qwen3.5 -p "search recent Python 3.13 release highlights and summarize in 5 bullets"
```

Models are routed to a backend by name prefix:

- `claude-*` → Anthropic (reads `ANTHROPIC_API_KEY`)
- `gpt-*`, `o1-*`, `o3-*`, `o4-*`, `oai/…`, `vllm/…` → OpenAI-compatible API (reads `OPENAI_API_KEY`)
- `qwen*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*`, `ollama/…`, or any bare Ollama tag (e.g. `codellama:13b`) → local Ollama at `http://localhost:11434`

API keys are read from the environment only, never from config files.

To use Qwen via vLLM, point the OpenAI-compatible provider at your vLLM server and use a `vllm/` model prefix, for example:

```bash
export OPENAI_BASE_URL=http://localhost:8000/v1
export OPENAI_API_KEY=dummy
python -m semagentic -m vllm/Qwen2.5-Coder-32B-Instruct
```

## REPL commands

```
/help                 show help
/model [id]           show or switch model (re-routes the backend)
/provider             show active provider + credential status
/models               list models the active provider offers
/tools                list registered tools
/permissions [mode]   ask (approve mutations) / auto / plan (read-only)
/history  /clear      inspect or reset conversation
/quit                 exit
! <command>           run a shell command directly (no model round-trip)
```

## Code structure

```
semagentic/
  types.py            message/content types (Message, ContentBlock, ToolResult, ToolDef, Usage)
  providers/
    __init__.py       Provider base, ProviderEvent, StreamRequest, and prefix-based routing
    anthropic.py      Anthropic /v1/messages SSE streaming (+ extended thinking)
    openai.py         OpenAI /v1/chat/completions streaming with tool-call reassembly
    ollama.py         local models via Ollama /api/chat NDJSON streaming
    _http.py          urllib helpers for streaming and JSON requests
  tools/
    __init__.py       Tool base class and ToolRegistry
    read.py write.py edit.py ls.py glob.py grep.py search.py bash.py todo.py
  agent.py            the agent loop: assemble events, dispatch tools, iterate
  config.py           AppConfig and layered settings resolution
  prompts.py          system prompt assembly + AGENTS.md walk-up
  sandbox.py          working-directory file sandbox
  cli.py              REPL and one-shot entrypoints
  default_prompts/
    system.md         base system prompt
tests/
  test_agent_loop.py  offline end-to-end loop test
```

### How the pieces fit

`types.py` defines the canonical in-memory message shape. Every provider adapts its own wire format to and from these types, so the rest of the engine never sees backend-specific structures.

Each provider in `providers/` exposes a `stream(StreamRequest)` method that yields a common set of `ProviderEvent`s (text deltas, thinking deltas, tool-call start/delta, message stop with usage). `kind_from_model` selects the provider from the model name, and `build_provider` constructs it.

`tools/` holds a `Tool` base class and a `ToolRegistry`. Each tool declares a name, a description, and a JSON-Schema input; read-only tools are marked parallelizable and mutating tools require approval. The registry dispatches a model's tool call by name.

`WebSearch` supports `engine=auto` fallback across Tavily (`TAVILY_API_KEY`), Brave (`BRAVE_SEARCH_API_KEY`), SerpAPI (`SERPAPI_API_KEY`), and keyless DuckDuckGo HTML as a floor.

Typical WebSearch tool result format:

```text
Source: DuckDuckGo (web search)

1. Title (https://example.com)
  Snippet text...

2. Another Title (https://example.org)
  Snippet text...
```

`agent.py` is the loop. It builds a `StreamRequest` from the conversation history plus the registered tool definitions, consumes the provider's event stream into a single assistant message, and — if that message contains tool calls — executes them, appends the results as a new user message, and loops. It stops when the model returns no tool calls, when it repeats an identical call, or when it hits `max_iterations`.

`config.py`, `prompts.py`, and `sandbox.py` supply the surrounding context: settings resolution, the system prompt (with any `AGENTS.md` files found by walking up from the working directory), and a filesystem sandbox that confines file tools to the working directory.

`cli.py` wires these together into an interactive REPL and a one-shot mode.

## Permissions and sandboxing

File tools are confined to the working directory (`--cwd` sets the root); paths that resolve outside it are rejected. Mutating tools (Write, Edit, Bash) require approval under the default `ask` permission mode, with destructive shell commands flagged. `--permissions auto` approves automatically; `plan` refuses mutations entirely.

## Context management

The agent now compacts old conversation history automatically when it grows too large for model context windows, and retries once a provider reports context overflow.

You can tune this in `.semagentic/settings.json` (or user settings):

```json
{
  "context_management": "auto",
  "max_history_messages": 80,
  "max_history_chars": 120000,
  "context_overflow_retries": 2
}
```

Set `context_management` to `off` to disable automatic compaction.

## Tests

```bash
python tests/test_agent_loop.py      # or: python -m pytest tests
```

The test drives the full loop with a scripted provider (no network, no API key): it checks that a Write→Read→answer tool cycle runs end to end, that denied mutations are reported back to the model, and that the sandbox blocks path escapes.
