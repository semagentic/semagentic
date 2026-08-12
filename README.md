# Semagentic

A multi-agent harness where every agent runs inside a secure sandbox with its own workspace, access, and granted capabilities — deployable locally or on a host you control.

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

- `claude-*` → Anthropic (reads the `anthropic_api_key` keychain entry)
- `gpt-*`, `o1-*`, `o3-*`, `o4-*`, `oai/…`, `vllm/…` → OpenAI-compatible API (reads the `openai_api_key` keychain entry)
- `qwen*`, `llama*`, `gemma*`, `deepseek-*`, `mistral*`, `phi*`, `ollama/…`, or any bare Ollama tag (e.g. `codellama:13b`) → local Ollama at `http://localhost:11434`

API keys are read from the OS keychain, not from config files or env vars.

Local startup settings are loaded from `.env.local` in the project root before the CLI imports the rest of the application. See [Environment variables](#environment-variables) for the full list of what the code reads.

To populate the keychain directly from `.secrets.local`:

```bash
python tools/import_secrets_to_os_keychain.py --file .secrets.local
```

Preview without writing:

```bash
python tools/import_secrets_to_os_keychain.py --file .secrets.local --dry-run
```

### Secret backends

`semagentic.secrets` selects a backend by platform at import time. Every backend implements the same `Secret` contract (`get` / `set` / `delete` / `has`), so nothing outside `secrets.py` changes between platforms:

| Platform | Backend class | Store |
| --- | --- | --- |
| Windows | `WindowsKeyringSecret` | Windows Credential Manager (pinned `WinVaultKeyring`) |
| Linux, macOS, other | `KeyringSecret` | whichever backend `keyring` auto-selects |

Tests and embedders can substitute any implementation with `configure_secret_backend(...)`.

Note that `PYTHON_KEYRING_BACKEND` only affects `KeyringSecret`. On Windows the Credential Manager backend is pinned deliberately, so a misconfigured environment raises a `SecretStoreError` instead of quietly writing API keys to a different store.

### Windows keychain setup

On Windows, secrets go into Credential Manager under the `semagentic` service. `pywin32-ctypes` provides the Win32 bindings and installs automatically with the project dependencies.

The `PYTHON_KEYRING_BACKEND` line in `.env.local` is a Linux-only setting. `WindowsKeyringSecret` pins Credential Manager and ignores it, so you can leave it in place while working on both platforms.

To check the environment and rebuild `.venv` from scratch, run the bootstrap script. It diagnoses by default and changes nothing until you pass `-Build`:

```powershell
.\tools\setup_windows_venv.ps1          # report only
.\tools\setup_windows_venv.ps1 -Build   # rebuild .venv and install deps
```

Or do it by hand:

1. Install dependencies (from PowerShell or Command Prompt):

```powershell
pip install -r requirements.txt
```

2. Confirm the Credential Manager backend is available:

```powershell
python -c "from keyring.backends import Windows; print(Windows.WinVaultKeyring.viable)"
```

Expected output is `True`. If it prints `False`, run `pip install pywin32-ctypes`.

3. Preview the import first:

```powershell
python tools\import_secrets_to_os_keychain.py --dry-run
```

4. Run the real import:

```powershell
python tools\import_secrets_to_os_keychain.py
```

Unlike Secret Service on Linux, Credential Manager needs no unlock prompt — it is unlocked with the interactive user session. There is no headless story: the account must be logged in.

To inspect or remove entries by hand, open **Control Panel → Credential Manager → Windows Credentials** and look for targets named `semagentic:<secret_name>`, for example `semagentic:anthropic_api_key`.

Credential Manager caps a credential blob at 2560 bytes. `WindowsKeyringSecret` checks this before writing and raises a `SecretStoreError` naming the secret, rather than surfacing an opaque Win32 error.

### Linux keychain setup

On Linux, `keyring` needs a working secret backend. The simplest supported path today is a local user session with `gnome-keyring`.

1. Install the Linux keyring packages:

```bash
sudo apt install gnome-keyring libsecret-1-0
```

2. Log into the machine locally as the same user who will run Semagentic.
3. Open a terminal in that graphical session instead of an SSH-only shell.
4. Confirm Python is using the Secret Service backend:

```bash
python - <<'PY'
import keyring
print(keyring.get_keyring())
PY
```

Expected output includes `keyring.backends.SecretService.Keyring`.

5. Preview the import first:

```bash
python tools/import_secrets_to_os_keychain.py --dry-run
```

6. Run the real import and accept the keyring prompt to create or unlock the collection:

```bash
python tools/import_secrets_to_os_keychain.py
```

If the command is run from SSH or from a shell without access to the active graphical session, the Secret Service prompt may fail or be dismissed. Commands like `seahorse` will also fail with `cannot open display` in that case. If Linux keychain setup is not available on that machine, use the `keyrings.cryptfile` backend described below; no component reads API keys from a file or the environment, so the keychain is the only place they can come from.

### Headless Linux (keyrings.cryptfile)

If you run Semagentic on headless Linux or over SSH, use `keyrings.cryptfile` instead of Secret Service.

1. Install the backend in the same Python environment as Semagentic:

```bash
pip install keyrings.cryptfile
```

2. Verify the backend selection:

```bash
PYTHON_KEYRING_BACKEND=keyrings.cryptfile.cryptfile.CryptFileKeyring python - <<'PY'
import keyring
print(keyring.get_keyring())
PY
```

Expected output includes `CryptFileKeyring`.

3. Put `PYTHON_KEYRING_BACKEND=keyrings.cryptfile.cryptfile.CryptFileKeyring` in `.env.local` at the project root so the CLI and import script load it automatically.

4. Import API keys from `.secrets.local` into the encrypted keyring file:

```bash
python tools/import_secrets_to_os_keychain.py
```

5. Run Semagentic; it will read `.env.local` first so runtime reads use the same secret store:

```bash
python -m semagentic --model vllm/nvidia/Qwen3.6-35B-A3B-NVFP4
```

The keyring file is encrypted with the passphrase you set during the import, so something has to supply it. The CLI asks for it once at startup, before the first session, and forwards it to the gateway — the process that reads the keychain. The CLI does the asking because it is the only one of the three with a terminal; the gateway runs on a pipe.

```
Keychain passphrase:
```

You get three attempts. With no terminal attached — a piped one-shot, or a run under a service manager — the prompt is skipped rather than failing the run, because a session may never reach a secret at all; one that does reach a locked store fails there with the store's own error.

To use Qwen via vLLM, point the OpenAI-compatible provider at your vLLM server and use a `vllm/` model prefix, for example:

```bash
export OPENAI_BASE_URL=http://localhost:8000/v1
python tools/import_secrets_to_os_keychain.py --file .secrets.local
python -m semagentic -m vllm/Qwen2.5-Coder-32B-Instruct --runtime-backend subprocess
```

The first command imports any API keys from `.secrets.local` into the OS keychain once; after that, remove the source values.
If `OPENAI_BASE_URL` is unset, `vllm/` models default to `http://localhost:8000/v1`, which is why a server on that port needs no export at all.

`OPENAI_BASE_URL` is read in the agent runtime process, and the container backend starts that process with a scrubbed environment, so an exported value reaches it only under `--runtime-backend subprocess` or `local`. A vLLM server on the default port works under every backend, because the URL then comes from the built-in default rather than the environment. Either way the request itself is made by the gateway on this machine, so `localhost` means this machine and not the container.

## Environment variables

This is every variable the code reads. Anything not listed here has no effect.

Values come from the process environment, and from `.env.local` in the directory the command is run from — the CLI and the import script load that file before importing the rest of the application, and a value already in the environment wins over the file. Each variable below names the process that reads it: the client CLI starts the supervisor, which starts the gateway and the agent runtime, and all three inherit the environment the CLI was given. The exception is the container backend, which passes none of it on (see the notes).

### Where the runtime runs

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `AGENT_RUNTIME_BACKEND` | `container`, `subprocess`, `local` | `container` | Where the agent runtime runs: its own container, its own process on this machine, or inside the supervisor's process for debugging. `--runtime-backend` overrides it — the CLI writes the flag back into this variable. Any other value is rejected when the supervisor starts. |
| `AGENT_RUNTIME_IMAGE` | a container image reference | `semagentic/runtime:dev` | The image the `container` backend runs. It must already exist locally: the supervisor inspects it first and reports the `build` command to run, rather than letting `docker` write pull progress into the stream the runtime protocol uses. |
| `CONTAINER_CLI` | executable name or path of a Docker-compatible CLI | `docker` | The command used for `run`, `stop`, `image inspect` and `network inspect`, e.g. `podman`. |
| `AGENT_RUNTIME_SOURCE` | a path to a `semagentic` package directory | unset | Development override: bind-mounts that directory read-only over the runtime source baked into the image, so a runtime edit is testable without a rebuild. Ignored by the other backends. |

### Gateway

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `GATEWAY_BIND_HOST` | an IP address this machine holds | `127.0.0.1` | The address the tool gateway listens on. The supervisor sets it for the gateway process it starts — `127.0.0.1` for the `local` and `subprocess` backends, this machine's Docker bridge address for `container`, because a container's own `127.0.0.1` is the container. Setting it yourself therefore only affects a `semagentic.gateway.worker` started by hand. |
| `GATEWAY_EGRESS_ALLOWLIST` | comma-separated host patterns; `*` and `?` glob, matching is case-insensitive | empty, which allows every host | The hosts the gateway will make outbound requests to. Every HTTP request the runtime makes goes through the gateway, provider API calls included, so a non-empty list must also name the provider hosts (`api.anthropic.com`, `api.openai.com`, a vLLM host) or the model becomes unreachable. Blank entries are ignored. |

### Providers

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `OPENAI_BASE_URL` | base URL of an OpenAI-compatible API, including any `/v1` suffix | `https://api.openai.com/v1`, or `http://localhost:8000/v1` for `vllm/…` models | Where `gpt-*`, `o1-*`, `o3-*`, `o4-*`, `oai/…` and `vllm/…` requests are sent. A trailing slash is stripped. Read in the agent runtime process. |
| `ANTHROPIC_BASE_URL` | base URL of an Anthropic-compatible API | `https://api.anthropic.com` | Where `claude-*` requests are sent. A trailing slash is stripped. Read in the agent runtime process. |

Ollama's address is not an environment variable: it is `ollama_base_url` in settings, defaulting to `http://localhost:11434`.

### Logging and settings

| Variable | Allowed values | Default | Meaning |
| --- | --- | --- | --- |
| `LOG_OUTPUT_TYPE` | `file`, `none` | `file` | Whether the supervisor writes the log file. `none` does not stop entries being made or carried — children still stream theirs to the supervisor — it only stops anything being written. An unrecognized value falls back to `file`, so a typo here cannot be the reason a session fails to start. The gateway and runtime processes force streaming to their parent and ignore this. |
| `LOG_PATH` | path to a JSONL file | `logs/log.jsonl` under the writing process's working directory | Where that log file goes. Missing parent directories are created. |
| `XDG_CONFIG_HOME` | a directory path | `~/.config` | User settings are read from `<dir>/semagentic/settings.json`, under project `.semagentic/settings.json` files in precedence. |
| `PYTHON_KEYRING_BACKEND` | dotted class path of a `keyring` backend, e.g. `keyrings.cryptfile.cryptfile.CryptFileKeyring` | unset, so `keyring` auto-selects | Read by the `keyring` library rather than by this code, which is why it must be set before the process starts. It affects `KeyringSecret` only; `WindowsKeyringSecret` pins Credential Manager and ignores it. |

### Notes

The container backend passes none of the host environment to the runtime. The only variables set inside the container are `PYTHONUNBUFFERED=1` and `PYTHONDONTWRITEBYTECODE=1`, and neither is read by this code — they are Python's own, for a process whose stdout the supervisor reads a line at a time and whose root filesystem is read-only. The session token is not there either; it arrives in the `start_session` frame, so it stays out of `docker inspect` and out of anything `Bash` could read from `env`. This is what makes the provider base URLs above a `subprocess`/`local` setting in practice.

API keys are not environment variables. The names in `.secrets.local` — `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `TAVILY_API_KEY`, `BRAVE_SEARCH_API_KEY`, `SERPAPI_API_KEY` — are read from that file by `tools/import_secrets_to_os_keychain.py` and stored in the OS keychain under the `semagentic` service. Nothing reads them from the environment at run time, and only the gateway process reads them from the keychain.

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
    read.py write.py edit.py ls.py glob.py grep.py search.py web.py bash.py todo.py
    gateway/
      __init__.py     credentialed tool registry
      search.py       WebSearch backed by keychain-stored API keys
      web.py          WebFetch
  agent.py            the agent loop: assemble events, dispatch tools, iterate
  config.py           AppConfig and layered settings resolution
  prompts.py          system prompt assembly + AGENTS.md walk-up
  workspace_path.py   working-directory file sandbox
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

`WebSearch` supports `engine=auto` fallback across Tavily, Brave, SerpAPI, and keyless DuckDuckGo HTML as a floor. The web-search credentials live in the OS keychain.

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
