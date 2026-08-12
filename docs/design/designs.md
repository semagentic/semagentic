# Semagentic design guide

How the harness is put together as built: the processes, the boundaries between
them, and the mechanisms that keep those boundaries from eroding.

[semagentic-architecture.md](semagentic-architecture.md) is the design itself —
the reasoning, the target topology, and the staged plan, with section numbers this
document refers to. This one is the shorter map of what exists in the tree today.
Anything a user configures belongs in [the user guide](../user/users.md) instead.

- [Four processes](#four-processes)
- [Secrets](#secrets)
- [Tools, split across the boundary](#tools-split-across-the-boundary)
- [Providers](#providers)
- [Egress](#egress)
- [Where the runtime runs](#where-the-runtime-runs)
- [Logging](#logging)
- [Boundaries that are tested, not just documented](#boundaries-that-are-tested-not-just-documented)
- [Package layout](#package-layout)

## Four processes

| Process | Package | Holds |
| --- | --- | --- |
| Client | `semagentic.client` | The terminal. Renders events, collects approvals and the keychain passphrase. Reads no long-lived credential. |
| Supervisor | `semagentic.supervisor` | Session lifecycle. Starts the gateway and the agent runtime, mints session identities, writes the log. |
| Gateway | `semagentic.gateway` | The user's secrets and the credentialed tools. The only process that reads the keychain, and the only one that makes an outbound request. |
| Agent runtime | `semagentic.runtime` | The agent loop, the provider adapters, and the workspace tools. The process the model's output gets to act inside. |

The adversary in this design is the agent itself, so the runtime is the process
everything else is arranged around. It holds no secret, has no import path to the
code that reads one, and reaches the outside world only by asking the gateway.

Two things make that structural rather than a matter of discipline:

**The runtime imports nothing from outside its own package.** `semagentic.runtime`
depends on the standard library, `semagentic.config`, `semagentic.logger` and
`semagentic.prompts` — nothing else. That is what lets the container image be
Python plus a handful of files with no `pip install` step, and it is why
`semagentic/secrets.py` is not in the image at all.

**Channel, not claim, says who is calling.** The gateway worker answers two
callers over two routes: the supervisor over the stdin/stdout pipe it was started
on, and an agent runtime over a listening socket. Lifecycle methods
(`register_session`, `unlock`, `stop`) are dispatched only from the pipe; tool
methods (`describe`, `invoke`, `proxy_http`) only from the socket. A sandbox has
no frame it could send that would register itself a session, and no frame carries
a sender name that could be forged — the route already answers it.

## Secrets

`semagentic/secrets.py` is the whole of it. Everything else calls the module-level
helpers (`get_secret`, `set_secret`, `has_secret`, `delete_secret`), which delegate
to one active backend.

### The contract

`Secret` is an ABC with `get` / `set` / `delete` / `has`, and everything platform-
specific lives behind it. `configure_secret_backend(...)` swaps the active
implementation, which is how tests substitute an in-memory store and how an
embedder could substitute its own.

Secrets are stored under the service name `semagentic`, keyed by the names in
`SECRET_NAMES` — `anthropic_api_key`, `openai_api_key`, `tavily_api_key`,
`brave_search_api_key`, `serpapi_api_key`. `secret_name_from_env` and
`env_name_from_secret` map between those and the environment-style names used in
`.secrets.local`, which exists only as input to the import script.

### How the store is recognized

`default_secret_backend()` picks by platform, at import, and the choice is in code
rather than in the user's environment:

| Platform | Backend class | Store | Pinned? |
| --- | --- | --- | --- |
| Windows | `WindowsKeyringSecret` | Credential Manager (`WinVaultKeyring`) | Yes, unconditionally |
| Linux | `CryptFileKeyringSecret` | `keyrings.cryptfile` encrypted file | Yes, unless `PYTHON_KEYRING_BACKEND` is set |
| macOS, other | `KeyringSecret` | whatever `keyring` selects, which is the login Keychain | No |

Pinning matters for a reason that is not obvious from a working machine: `keyring`
auto-selects by scanning backend priorities, so the store a process ends up using
is a property of what happens to be installed and reachable at that moment. A
session that writes a key into one store and later reads from another does not
fail loudly — it reports a missing credential. Naming the store in code removes
that failure mode, and `WindowsKeyringSecret` raises a `SecretStoreError` naming
the missing `pywin32-ctypes` rather than falling back to something else.

Linux is pinned to the encrypted file rather than Secret Service because Secret
Service needs a D-Bus session and a running keyring daemon. An SSH login, a
scheduled job, and a shared GPU box have none of those, and that is where this
harness is expected to run. The file has no such requirement, so one store covers
desktop and headless alike.

`PYTHON_KEYRING_BACKEND` is `keyring`'s own variable, read by that library at
import time; this code never sets it. It is only checked, and only to step aside:
when the user has named a backend, `KeyringSecret` is used so `keyring`'s selection
stands. Windows ignores it, because writing API keys into an unexpected store is
exactly what the pin is there to prevent.

Both pinned backends resolve lazily. `default_secret_backend()` runs at import in
every process that imports the module, and resolving there would open — or create
— the user's store as a side effect of an import that may never read a secret.

`WindowsKeyringSecret` also overrides `_check_value`, because Credential Manager
caps a credential blob at 2560 bytes and keyring stores the password as UTF-16-LE.
Checking first turns an opaque Win32 error into a message naming the secret.

### Unlocking a passphrase-locked store

The encrypted file is locked with a passphrase, and the process that reads the
keychain — the gateway — runs on a pipe with no terminal to ask on. So the ask
happens at the only end that has one:

1. The client asks the supervisor `needs_unlock` before the first session.
2. The supervisor forwards it to the gateway, which calls
   `secret_store_needs_passphrase()`.
3. If the answer is yes, the client prompts with `getpass`, up to three attempts,
   and sends `unlock`.
4. The gateway calls `unlock_secret_store(passphrase)`. Neither the client nor the
   supervisor keeps a copy.

Two details in `secrets.py` carry the weight here:

`_encrypted_file_keyring()` inspects the **active backend's** store, via
`Secret.keyring_backend()`, not whichever backend `keyring` would select on its
own. Those differ whenever a backend is pinned, and unlocking anything other than
the store the session reads leaves the real one locked.

It also inspects only the *class*. `keyring_key` is a property whose getter unlocks
the store, prompting for the passphrase on the way — reading it off the instance
would be the very prompt this exists to avoid. `hasattr(type(backend),
"keyring_key")` asks the question without asking the object.

`secret_store_needs_passphrase()` returns `False` when the file does not exist yet.
Supplying a passphrase then would create a new empty keyring rather than open one,
so a first-run typo would silently produce a second store. Creating the store is
the import script's job.

A wrong passphrase and a corrupt file are indistinguishable — both are a decryption
that did not verify — so `unlock_secret_store` says so in plain words and keeps the
backend's own message for the case where it was not a typo.

One gap is worth naming rather than discovering: this flow is the *only* safe way
into a locked store, but it is not the only way in. `keyrings.cryptfile` prompts
with `getpass` from inside its own read path, so a gateway that reaches a locked
store without having been unlocked first will ask a question no one can answer —
`getpass` finds no controlling terminal there and falls back to reading `stdin`,
which is the supervisor's protocol pipe. The client's prompt covers every
interactive run; a piped one-shot or a service-manager run that needs a key does
not have one.

## Tools, split across the boundary

Workspace tools (`Ls`, `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`,
`TodoWrite`) live in `semagentic.runtime.tools` and are registered by
`ToolRegistry.default()`. Credentialed tools (`WebSearch`, `WebFetch`) live in
`semagentic.gateway` and are registered by `semagentic.gateway.default()`.

`ToolRegistry` deliberately offers no way to build the credentialed registry.
Constructing one of those tools inside the runtime would put the code that reads
the user's keychain in the runtime's process, which is the boundary the whole
design draws (§1.2, §4.2).

What the runtime holds instead is
`GatewayToolCatalog` — `GatewayToolDescriptor` records of name, description, JSON
schema, and the `requires_approval` / `parallelizable` flags. A descriptor has no
`call` to reach by accident. The runtime advertises those tools to the model and
gates them under `ask` mode exactly like its own, but an invocation travels to the
gateway over the same JSON-lines protocol as everything else, carrying the session
token.

Every tool declares its schema, whether it mutates (`requires_approval`), and
whether it is safe to fan out (`parallelizable`). The registry dispatches by name;
unknown names raise `ToolError`, which the loop turns into an `is_error` tool
result the model can recover from.

## Providers

`kind_from_model()` routes a model id to `ProviderKind` by prefix, and
`build_provider()` constructs the adapter. Each provider implements
`stream(StreamRequest) -> Iterator[ProviderEvent]`, translating its own wire format
into one canonical event set — `MessageStart`, `TextDelta`, `ThinkingDelta`,
`ToolUseStart`, `ToolUseDelta`, `ContentBlockStop`, `MessageStop` with `Usage`.

The agent loop never sees a backend-specific shape. `types.py` holds the canonical
message types; a provider's job is to adapt to and from them and nothing else.

`openai_base_url_for_model()` is the one place base-URL precedence lives: an
explicit `OPENAI_BASE_URL`, then the vLLM local default for `vllm/` ids, then the
provider's own default. Anything unrecognized routes to Ollama, which is what makes
a bare `ollama pull` tag work without a prefix.

## Egress

`GatewayProxy` enforces a host allowlist on every outbound request the gateway
makes on the runtime's behalf. An empty allowlist allows everything, which is the
default; a non-empty one matches case-insensitively with `*` and `?` globs.

Because provider calls also travel through the gateway, an allowlist that names
only tool hosts makes the model itself unreachable. That is a property worth
knowing rather than a bug: one list governs everything that leaves.

## Where the runtime runs

Three `Launcher`s, selected by `AGENT_RUNTIME_BACKEND` or `--runtime-backend`, all
returning the same three pipes so the code driving the runtime is identical:

- `ContainerLauncher` — `docker run -i --rm --read-only --cap-drop ALL
  --security-opt no-new-privileges`, one bind mount at `/workspace`, a tmpfs at
  `/tmp`, running as the invoking uid so files the agent writes stay owned by the
  user. Never `-t`: a TTY rewrites the byte stream and corrupts JSONL framing.
- `LocalProcessLauncher` — the runtime in its own process on this machine. A real
  process boundary with no container isolation.
- The `local` backend — in the supervisor's process, for debugging and parity
  tests.

The container invariants worth stating explicitly:

**No secret crosses the boundary in the environment.** The only variables set
inside the container are `PYTHONUNBUFFERED` and `PYTHONDONTWRITEBYTECODE`, neither
read by this code. The session token arrives in the `start_session` frame over
stdin, so it appears neither in `docker inspect` nor in what `Bash` reads from
`env`.

**The gateway binds an address the container can reach.** A container's own
`127.0.0.1` is the container, so for the container backend the supervisor binds the
Docker bridge address, asked of the daemon rather than assumed — a daemon with a
custom `bip` uses another range, and binding an address the machine does not hold
fails inside the gateway with "Cannot assign requested address", a long way from
the cause. The runtime reaches it through an `--add-host` alias.

**The image is checked before it is run.** `docker run` on a missing image writes
pull progress to the same stdout the JSONL protocol uses, so `_require_image()`
inspects first and reports the `build` command as a plain startup failure.

**Stopping means stopping the container.** `docker run` is only a client; killing
it leaves the container running with nothing reading its output, so `stop()` stops
it by name first. Each container carries a `semagentic.session=<id>` label so a
supervisor that crashed can find and remove what it orphaned (§3.6).

## Logging

One JSONL file, written by the supervisor alone. The gateway and the runtime call
`force_stream_output()` in their `__main__` guards and emit entries as JSON lines
on stderr, which the supervisor drains; the client queues its entries and forwards
them over the control channel at moments the supervisor is reading — forwarding
during a streaming turn would fill the pipe while the supervisor blocked writing
the next event to a client that had stopped reading, wedging both.

Entries are keyed by `rid`, the turn id, which is what lets `tools/log_to_csv.py`
fold a request and its response into one row with the latency between them.

`_redact()` masks any field whose key names a credential — `token`,
`session_token`, `api_key`, `authorization`, `x-api-key`, `passphrase`, `password`
and the rest of `_SECRET_KEYS` — before an entry is written. It matches on the key
rather than the shape of the value, because a secret is identified by what it is
for. A diagnostics bundle that leaks a session token would be worse than no bundle
at all (§6.5).

## Boundaries that are tested, not just documented

The claims above are about processes, so they are tested as such rather than
asserted in prose:

| Test file | What it holds down |
| --- | --- |
| `tests/test_secret_process_boundary.py` | Only `gateway/search.py` and `gateway/worker.py` may reach the secret store — checked statically, by import graph in live client/supervisor/runtime processes, and behaviourally by driving a real credentialed tool call and proving the keychain was untouched in the runtime. A positive control asserts the gateway *does* load it, so the suite cannot pass by the capability having disappeared. |
| `tests/test_process_boundaries.py` | The runtime package imports nothing from outside itself, never names the gateway implementation, and cannot construct a gateway of its own; the gateway outlives the session and is closed even on a fatal one; every session gets its own identity, registered before the runtime starts. |
| `tests/test_secrets.py` | The per-platform store selection, the env escape hatch, lazy resolution, and the passphrase flow — including that nothing reads `keyring_key`. |
| `tests/test_container_launcher.py` | The `docker run` argv, and the errors for a missing image or a missing container runtime. |
| `tests/test_process_logging.py` | That a passphrase and a session token never reach the log. |

Adding a module to `ALLOWED_SECRET_READERS` is a security decision, not a refactor:
it widens a secret's blast radius by one process.

## Package layout

```
semagentic/
  client/           the terminal: REPL, one-shot, approvals, passphrase prompt
  supervisor/       session lifecycle, launchers, gateway process, log writing
  gateway/          credentialed tools, egress proxy, the only keychain reader
  runtime/          the agent loop, providers, workspace tools — the sandboxed half
    providers/      anthropic, openai, ollama adapters over a common event set
    tools/          read, write, edit, ls, glob, grep, bash, todo
  secrets.py        the Secret contract and the per-platform stores
  config.py         AppConfig and layered settings resolution
  prompts.py        system prompt assembly + AGENTS.md walk-up
  logger.py         JSONL entries, redaction, per-process output mode
  startup_env.py    .env.local loading, standard library only
docs/
  design/           this file, the architecture doc, its diagrams and PDF build
  user/             the user guide
tools/              keychain import, log-to-CSV
tests/
```
