# Semagentic design guide

How the harness is put together as built: the processes, the boundaries between
them, and the mechanisms that keep those boundaries from eroding.

[semagentic-architecture.md](semagentic-architecture.md) is the design itself —
the reasoning, the target topology, and the staged plan, with section numbers this
document refers to. This one is the shorter map of what exists in the tree today.
Anything a user configures belongs in [the user guide](../user/users.md) instead.

- [Four processes](#four-processes)
- [The client seam](#the-client-seam)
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

## The client seam

The client and the supervisor speak one JSON-lines protocol, and
`supervisor/transport.py` holds the two ways that conversation is carried. They
differ in where the supervisor is, and in nothing else:

| | Client side | Supervisor side | The supervisor is |
| --- | --- | --- | --- |
| Local | `ClientSideLocalTransport` starts `semagentic.supervisor --stdio` and writes that child's pipes | `ServerSideLocalTransport`, over stdin/stdout | a child of the client, living exactly as long |
| Remote | `ClientSideRemoteTransport` connects to an address | `ServerSideRemoteTransport`, over one accepted connection | already running, and outliving the client |
| Browser | page JavaScript opening a WebSocket | `ServerSideWebSocketTransport`, over the same connection after an upgrade | the same server, reached the only way a page can reach anything |

`Supervisor.serve()` cannot tell which it is holding, and neither can
`SupervisorClient`. That is what the seam is for: a session behaves the same
whether the two ends share a machine or a tunnel.

**Why a third one exists at all.** A browser cannot open a socket — page
JavaScript reaches a server over HTTP or WebSocket and nothing else — so the
line protocol that serves a terminal client is unreachable from the client the
project is heading towards. `supervisor/websocket.py` is that wire and only
that: the handshake, and a text-frame codec with the control frames a browser
actually sends. It is written against the standard library because the
supervisor has no third-party dependency, and the whole protocol is a SHA-1 of
one header plus a length-prefixed frame with a four-byte mask.

**One port, and the first byte decides.** `SupervisorListener` peeks at a new
connection: `G` begins the `GET` of an HTTP request and the connection is
upgraded, anything else is taken as the line protocol. The peek is bounded by
`SNIFF_TIMEOUT` because it happens on the accept loop — every client here
speaks first, so a connection that says nothing is either broken or not a
client, and waiting on it would hold up everyone behind it in the backlog.

**A browser needs a token, and that is not the tunnel's fault.** Loopback and an
SSH tunnel answer *which machines* can reach the supervisor, and they still do.
They say nothing about *which programs on this machine* may connect — and a
browser runs code from every page the user has open, any of which can call
`new WebSocket("ws://127.0.0.1:8080")`. WebSocket has no preflight, so the
connection is made and the server is the only thing that can refuse it. Hence
two checks at the handshake: the **token** the listener minted and printed in
its URL, which a page that was not opened from there cannot know, and the
**origin**, which browsers send and do not let a page forge. This is §5.1's
token, arriving earlier than planned because a browser client is what makes it
load-bearing.

**A malformed frame ends the connection**, where a malformed JSON line does not.
A line is delimited from outside itself, so a reader can skip one and carry on —
`TransportError` is recoverable for exactly that reason. A frame is delimited by
a length *inside* the part that was not understood, so there is nothing to skip
to; `receive` reports the end of the input and keeps the reason for
`disconnect_reason`, rather than raising into a loop that would answer the error
and read forever.

**The gateway outlives the sessions too, and is the server's.** `serve_clients`
starts one `GatewayProcess` before it accepts anything and stops it when the
loop is done; each `Supervisor` it builds is handed that gateway with
`owns_gateway=False` and therefore does not stop it on the way out. A supervisor
that *is* the whole of its process — the `--stdio` one a CLI starts — keeps the
default and owns its own, because there the install and the session end
together. The flag decides who clears the log for the same reason: the log
covers the run of the process that writes it, which on a server is the server's
run rather than one client's session.

This is what the gateway was always documented to be (§3.4, and
`GatewayProcess`'s own docstring), and it buys three things a per-client gateway
cannot. **The keychain is unlocked once per server run**, because the passphrase
opens the store inside the gateway process and that process now outlives the
client who supplied it. **A broken install reports itself at startup**, before
the server says it is listening, rather than once per client at their first tool
call. And **ending a session costs only the session**, not the egress proxy and
the secret store with it. A gateway that dies under a client is restarted by the
next `accept`, since `start` is idempotent — that client is then asked for the
passphrase again, which is the truthful answer for a store that really is locked
once more.

**The listening socket outlives the sessions on it.** `SupervisorListener` binds
once and is install-lifetime like the gateway (§3.4); each connection it accepts
becomes one `ServerSideRemoteTransport`, one `Supervisor` and one session, in
`server.serve_clients`. A fresh `Supervisor` per client is deliberate — the agent
it resolved, the session identity it minted and the overrides it accumulated
belong to the client that asked for them, and inheriting them would hand the next
client the previous one's session.

**One client at a time.** The gateway registers a single session (§1.5 defers
concurrent per-agent grants), so a second client served in parallel would be a
second session it would correctly refuse. Waiting its turn is the better
failure — and the dashboard says so, rather than leaving a connect that has not
opened after a couple of seconds looking like a hang.

**One client's failure is not the server's.** A client that vanishes mid-turn
leaves the supervisor writing to a socket nobody holds, which surfaces as a
`PeerGoneError` out of `serve()` — after that method's `finally` has stopped the
runtime, revoked the grant and stopped the gateway. `serve_clients` reports it
and goes back to accepting, because the next client is a different session and
this one said nothing about the process's own health. Every *other* error stops
the server, and that distinction is the reason `PeerGoneError` is its own type:
a gateway that will not start is a broken install, and serving the next client
would turn one loud failure into one failure per client.

### The dashboard, and why this port serves it

`web/` is the whole of the dashboard: the page the listener serves at `/`, and
`web/dashboard.py`, the route table deciding which of its files a request
names. They sit in one folder because that table is a list of exactly those
files. Serving the page *here* rather than from any other web server is what
makes the two handshake checks above work at all: the page is opened from the
URL the listener printed, so it has the token, and it is served by the
listener, so its origin is the one origin the listener recognises. A dashboard
hosted anywhere else would fail both checks, and could not be made to pass
either without giving up what they buy.

The files are static and are served from a **table of routes**, not by joining
a request path onto a directory. That is the whole of the traversal defence: a
request names a route or it names nothing, and there is no path arithmetic for
`..` to take part in. No token is checked for the files themselves — they carry
no authority, and the token is what admits a *session*.

**A session's life is the connection's life.** The supervisor answers
`shutdown` and stops serving that client, so the page's Stop is `shutdown`
followed by closing the socket, and starting the next session opens a new one —
which is exactly what the listener is waiting to accept. The page holds no
session state across that, because there is none to hold: the agent, the
workspace and the model all come back from `start_session`.

**The page has no shell escape**, and that is a boundary rather than an
omission. The CLI's `!` runs a command on the machine the *client* is on; for a
page that machine is the browser, and the same key here could only mean running
commands on the supervisor's host, outside the sandbox that exists to contain
exactly that. Everything else the REPL offers — `/model`, `/models`,
`/provider`, `/tools`, `/permissions`, `/history`, `/clear` — is the same verb
over the same seam and is offered.

**The page reports its own half of the log.** The supervisor is the only
process that writes the log, so every other process has to say what it saw:
the runtime and the gateway stream their entries over their pipes, and both
clients forward theirs as `log` frames. Without it the `cli -> super` hop is
the one hop in the system recorded from a single side, and
`tools/log_to_csv.py` — which folds a send and its receive into one row — has
nothing to fold, so every streamed event reads as a message nobody received.
`Connection._record` therefore files an entry for each frame in either
direction, before sending the frame it describes, so the writer sees the two
in the order they happened. A `log` frame is never itself recorded: recording
one would produce another, without end.

The timestamp has to be `logger._now_utc`'s format exactly — UTC, microsecond
places, no suffix. The CSV tool declines to subtract a timezone-aware
timestamp from a naive one, so a trailing `Z` would pair the rows and then
report no latency for any of them. It also has to be *as fine* as that format,
not merely shaped like it: `Date.now()` is whole milliseconds and rounds down,
which is enough to stamp a sub-millisecond hop as having arrived before it was
sent, and the tool then reads the two halves as two exchanges that never met.
`performance.timeOrigin + performance.now()` is the same instant at the
precision the log is written in. Browsers coarsen these deliberately, so the
tool tolerates a small backwards skew as well — the two ends of this one hop
are the only two in the system that never share a clock. One entry still cannot pair, for both
clients and by design: this end's record of *receiving* the `shutdown` result
is made after the supervisor has ended its own read, so there is nobody left
to file it with.

**An answer is rendered as Markdown, and never as HTML.** `web/markdown.js`
returns DOM nodes and has no serializer: every piece of author text arrives
through `textContent`, and the only attribute taken from the document is a
link's `href`, checked against a scheme allowlist first. That is the whole
defence, and it is structural rather than a matter of escaping — model output
is untrusted, since it can carry whatever was on a page the agent fetched, and
a renderer that never builds markup from a string cannot be injected by one.
The subset is what answers are written in; anything unrecognised stays the
literal text it was, because an answer is readable prose before it is Markdown.

Rendering re-runs over the whole answer on each chunk rather than appending to
it, because Markdown is not decidable a chunk at a time — whether a line is a
list item, a table row, or still inside a fence depends on text that has not
arrived. The re-render is coalesced to one an animation frame, so the cost is
per frame rather than per token. Thinking output is not rendered: it is a
stream of reasoning rather than a document, and it is the one place where
appending is right.

**Model and provider are the supervisor's answer, never the page's guess.** The
front page chooses between a hosted OpenAI model and a local one, but that
choice is only a default model id: routing is by prefix in the supervisor, and
the page displays the `provider_kind` that came back from `start_session` or
`set_config` rather than deciding for itself what an id meant.

**Answering the door is not serving a session.** A session lasts as long as
somebody is chatting; the page's files are four small requests that must be
answered whenever they are asked for. Both were once done by the same loop, and
`serve_clients` only returns to `accept` *between* sessions — so a reload
during a session left the browser waiting on its own stylesheet, tab spinning,
while the chat on its already-open socket carried on working.

So a **doorman thread** runs for the listener's life and answers everything
that is not a session: the dashboard's files, a path that is not one of them, a
handshake with no token or a foreign origin. A connection that *is* a session
it puts on a bounded queue, unanswered, and `accept` takes one at a time. The
queue is where "one session at a time" now lives; it used to be the kernel's
backlog.

**The handshake stays with `accept`.** Completing it in the doorman would tell
a second browser it was connected and then leave it in silence; withholding it
keeps that tab reporting *connecting* until the supervisor is genuinely ready.
Refusals go the other way and are answered in the doorman, because a tab whose
token is stale is never going to be given a session and queueing it says
nothing true. Past the queue's bound a waiting client is told `503` rather than
held on a socket nobody will answer, so a page reloading in a loop cannot pile
them up. `accept` drops a queued connection whose browser has since gone, which
would otherwise become a session that starts and ends in the same breath.

**One page load is several connections.** A browser fetches the document, the
stylesheet and the script separately, and may open a connection it never writes
to. So the doorman waits on the accepted connections *together* with the
listening socket rather than reading each in turn: a connection is read once it
has something to say, and `SNIFF_TIMEOUT` is a deadline for silence rather than
a blocking read. The difference is between dropping one silent connection and
stalling every request behind it for as long as that one lasts.

### Stopping the loop

A client that has been told goodbye is not waited on: after answering
`shutdown`, the supervisor ends its own read before returning. The teardown's
log drain reads to the end of the input, and a browser tab is under no
obligation to close its socket — without this, a page that asked to stop and
then sat there would hold the session open in the one place a signal cannot
reach, since the supervisor is past its request loop by then. For the local
pipe this changes nothing: `interrupt` is a no-op there, and the client closes
its own end as it always did.

The teardown sequence in `Supervisor.serve`'s `finally` predates the accept
loop, and it stays the only teardown. Nothing about stopping duplicates it,
shortcuts it, or reaches around it — a stop is expressed entirely as the exit
conditions the two layers already have.

SIGINT and SIGTERM are handled (`_StopSignals`) because Python's default for
SIGTERM ends the process where it stands. The handler performs no teardown. It
raises nothing either, since a raise surfaces at whatever line the signal
interrupted. It does exactly two things:

- closes the **listener**, which is how the accept loop learns there are no
  more clients — the same ending as a caller closing it;
- calls **`Supervisor.request_stop()`**, which is how a session learns it is
  the last one. The loop does not know whether a turn is running and does not
  need to; what a stop costs is the supervisor's business.

`request_stop` sets a flag and, *only if the supervisor is idle between
requests*, asks its transport to interrupt the waiting read. Then:

| When the stop arrives | What happens |
|---|---|
| Waiting for a request | The read ends as end-of-input, the loop leaves, and the teardown runs. |
| Inside a turn | The turn finishes. Its events and result reach the client unchanged; the flag is read at the top of the loop, so the stop is the next thing after that result. |

The read is deliberately left alone during a turn: an approval round-trip asks
the client and waits for the answer on that same connection, and a read cut
short there is not a stop but a silent refusal of whatever the model asked to
do. The interrupt happens after the loop instead, where it also tells
`_drain_client_logs` that no more entries are coming — on a connection this end
is closing, there is no end-of-input arriving on its own.

Before that, the client is sent `{"type": "shutdown"}`. This is why
`Transport.interrupt` shuts down the **read** side only: a session that has been
asked to stop can still say why, and the alternative is a dashboard whose socket
went quiet for no stated reason.

`interrupt` being a syscall rather than a close is also load-bearing. It is
reached from a signal handler running on the thread already blocked in that
connection's `readline`, and closing the reader from inside its own read raises
`RuntimeError: reentrant call inside <_io.BufferedReader>`, which then unwinds
from wherever the signal landed.

A second signal restores the default disposition, so a third ends the process
the way an unhandled interrupt always would. What a stop cannot do yet is
shorten a turn: nothing in the runtime is listening while it works, so
cancellation is its own feature rather than a shutdown detail.

**The children are not in the terminal's process group.** A terminal delivers
Ctrl-C to every process in its foreground group, so the gateway and the runtime
would take that SIGINT themselves and die of it before their parent reached
them — the shutdown above would then be writing into pipes whose readers had
already gone, and the log would record the session ending as two
`KeyboardInterrupt` tracebacks rather than a handshake. Both are spawned with
`start_new_session=True`, which is `setsid` and gives them a session of their
own, so the signal is the supervisor's to act on and they are stopped by the
process that started them. This holds for the CLI's supervisor too, which starts
the same two children. Windows ignores the keyword, which is the right no-op —
it has no such job control, and the supervisor runs under WSL2 there anyway.

Nothing about killing them changes: the stop path still escalates to SIGTERM and
SIGKILL, and both still exit when the pipe from their parent reaches
end-of-file. What does change is that a `SIGKILL`ed supervisor no longer takes
them down with it — they exit on that end-of-file, but a container then depends
on `docker stop` never having run, which is what the session label and
reconcile-on-start in §3.6 are for.

**Loopback only, and refused otherwise.** The protocol carries no authentication.
`SupervisorListener` raises rather than binding a routable address, because doing
so would offer a session with the user's agents and credentials to anything that
can route to the host. The machine boundary is crossed by an SSH tunnel, which
supplies the authentication and the encryption that §5.1 will eventually get from
TLS and a configured token. This is also how a Windows install is reached: the
server side runs inside a WSL2 distribution, since the container backend needs a
Linux container runtime.

**What the end of the input means is the transport's to say.** A client learns
its supervisor is gone by reading end-of-file, and `disconnect_reason()` is what
turns that into words: a child process has an exit code, and a server has an
address that stopped answering. Without it the client would be inspecting the
transport for a process handle that a socket does not have.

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

The Windows row is reached only by a process running on Windows itself, which a
deployed install is not: the default backend starts a container, and that needs a
Linux container runtime, so a Windows install lives inside a WSL2 distribution
and lands on the Linux row. What keeps `WindowsKeyringSecret` in the tree is the
debugging arrangement — a native-Windows run under
`DEBUG_AGENT_RUNTIME_BACKEND=subprocess` or `local`, which has no containerized
agent in it. The user guide documents the WSL2 path only, because that is the one
a user deploys.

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

## The supervisor's memory, and the agent's workspace

One folder holds everything this install keeps: `~/.semagentic`, moved by
`SEMAGENTIC_HOME`. The supervisor's file is `memory/supervisor.json`; each agent's
workspace is `workspace/<agent_id>`. The file is created on the first run, holding
the one thing that has to be remembered:

```json
{
  "agent_zero": "3f9a1c4e08b7452d9c6f10a2e7b34d85"
}
```

**The workspace.** An agent works in its own folder, and that folder is the only
host path its sandbox is given. The supervisor owns the choice:
`Supervisor._cfg_from_payload` overwrites `working_dir` on every config it builds,
so neither the directory the user ran the command in nor a value in a client
payload can move an agent. A client that could name the folder could name any
folder, which would make the mount a suggestion.
`prepare_agent_workspace` creates it before the runtime starts, because Docker
creates a missing bind-mount source as root and would leave the agent a workspace
it cannot write in.

**Which agent.** Ids are minted, and none is special, so nothing on disk says
which agent a new supervisor should attach to — listing the workspaces and taking
one would be a guess, and one that changed as soon as another agent was created.
So it is remembered instead: `agent_zero` in `supervisor.json` names it, written
the first time an agent is minted, and written *before* the agent is used, because
an id nothing recorded is a folder nothing can find again. `Supervisor.agent_id()`
is where the two cases meet, and it resolves once per process.

**Memory versus configuration.** The same file carries the settings the supervisor
and its children read, and the two are resolved differently on purpose.
`agent_zero` is read from the file only — an environment variable that could
re-aim a session at another agent's files would be a scope control a shell can
turn off. Every setting in `memory.SETTINGS` is resolved through the environment
instead: `apply_to_environment` fills in the variables nothing has already set, at
the client and supervisor entry points. That is one rule with two consequences —
an explicit variable still wins over the file, and a setting reaches a reader in
another process by being inherited, so neither the gateway nor the runtime has to
know the file exists.

Written, and also unwritten. `apply_to_environment` composes each recognized
variable from the two files that may declare one — this file, and `.env.local`
in the directory the command was run from, which fills in what this one leaves
unset — and **removes** any it finds no declaration for. Removing is the half
that matters: a variable left standing is one the shell set, and the reader
cannot tell the difference. Clearing it puts the reader on a compiled default,
which is a value this project chose. `DEBUG_AGENT_RUNTIME_BACKEND` is the reason
to care — inherited from a shell, it takes a session off the container tier
without anything having asked for that.

`.env.local` loses to this file deliberately. It is a file in whatever directory
the command was run from, and a directory must not be able to overrule the
machine's own settings; what it is good for is declaring what the install file
does not mention.

`SEMAGENTIC_HOME` is the one variable outside the scheme, and has to be: it
locates the files, so clearing it would saw off the branch. It is why
`RECOGNIZED` lists the settings and the three `DEBUG_` variables and nothing
else.

The settings, and the variable each one fills in:

| Key | Variable |
| --- | --- |
| `workspace_root` | `AGENT_WORKSPACE_ROOT` |
| `runtime_image` | `AGENT_RUNTIME_IMAGE` |
| `container_cli` | `CONTAINER_CLI` |
| `egress_allowlist` | `GATEWAY_EGRESS_ALLOWLIST` |
| `openai_base_url` | `OPENAI_BASE_URL` |
| `anthropic_base_url` | `ANTHROPIC_BASE_URL` |
| `ollama_base_url` | `OLLAMA_BASE_URL` |
| `keyring_backend` | `PYTHON_KEYRING_BACKEND` |
| `log_output_type` | `LOG_OUTPUT_TYPE` |
| `log_path` | `LOG_PATH` |

`~/.semagentic/agents/defaults.json` and `agents/<agent_id>.json` are the agent
side of the same install, and are read by `AgentConfig`, not by this layer.

An empty value counts as unset, and keys this version does not recognize survive
being rewritten — a `save()` keeps the whole dict, because an unknown key is one
a later version wrote.

`load()` treats an unreadable or malformed file as absent rather than fatal. It
carries defaults and one id, and refusing to start over a stray character would
make every session depend on a file nobody may have opened — the cost is a
re-minted agent, and a session that starts.

**The debug variables.** A `DEBUG_` prefix marks a variable outside that
surface: it takes the system off its normal path while the code is being worked
on rather than configuring it. None is a setting — a key in the settings file
for one would say the opposite of what the prefix says — and none appears in the
user guide, which documents what a user configures. They are here instead, and
this is the whole list:

| Variable | Read by | What it bypasses |
| --- | --- | --- |
| `DEBUG_AGENT_RUNTIME_BACKEND` | `backends.BACKEND_ENV`, in the client and the supervisor | The container tier. `container` is the isolation the design is for; `subprocess` and `local` exist to be debugged against. `--runtime-backend` writes this variable, and the client refuses a name that is not one of the three before starting anything. Setting it to `subprocess` or `local` is also the only way a session runs on Windows itself rather than inside WSL2, which is what keeps the Credential Manager backend reachable. |
| `DEBUG_AGENT_RUNTIME_SOURCE` | `ContainerLauncher` | The image as the artifact. Bind-mounts a working tree read-only over `/app/semagentic`, so a runtime edit is testable without a rebuild. |
| `DEBUG_GATEWAY_BIND_HOST` | `gateway.bind.GATEWAY_BIND_ENV` | The address the supervisor chose. It is the supervisor's channel for telling a gateway what to bind, overwritten on every gateway it starts, so a value set by hand reaches only a worker started by hand. |

`tests/test_supervisor_memory.py` holds the rule rather than leaving it to
care: no `DEBUG_`-prefixed variable may appear in `memory.SETTINGS`.

**What the client is told.** The host path is never given to the runtime — inside
the container the agent sees `/workspace` and nothing else — so the runtime cannot
report where it is working. The supervisor adds `agent_id` and `workspace` to the
status replies it sends the client, which is where the REPL banner gets them.

**Whose config, resolved where.** An agent's own settings live beside its
workspace, at `agents/<agent_id>.json` — beside rather than in it, because an
agent can write in its workspace and a config it can rewrite is one it can
widen. The chain is CLI flags → that file → `~/.config/semagentic/settings.json`
→ defaults, and all of it is resolved in the supervisor, in
`_cfg_from_payload`. That is not tidiness: the middle layer is keyed on the
agent id, and the supervisor is the process that knows it.

Which is why the client sends only what a run named explicitly — a flag, or a
`/model` — rather than a resolved `AgentConfig`. A full config from that end
would overwrite the agent's own file with the client's guess at it, since every
field would be present in the payload. The supervisor accumulates those explicit
values across the session in `_overrides`, because a config is rebuilt from the
files on every `set_config` and a model chosen earlier would otherwise be undone
by a later change of permissions.

Nothing about the directory the command ran in survives: with the agent working
in a folder of its own, a settings file walked up from the user's cwd would
configure an agent that cannot see it — and would be read from every parent of
wherever they happened to be, including `~/.semagentic` itself.

## Where the runtime runs

Three `Launcher`s, selected by `--runtime-backend` or `DEBUG_AGENT_RUNTIME_BACKEND`, all
returning the same three pipes so the code driving the runtime is identical:

- `ContainerLauncher` — `docker run -i --rm --read-only --cap-drop ALL
  --security-opt no-new-privileges`, one bind mount at `/workspace`, a tmpfs at
  `/tmp`, running as the invoking uid so files the agent writes stay owned by the
  user. Never `-t`: a TTY rewrites the byte stream and corrupts JSONL framing.
- `LocalProcessLauncher` — the runtime in its own process on this machine. A real
  process boundary with no container isolation.
- The `local` backend — in the supervisor's process, for debugging and parity
  tests.

Which one to reach for, and what each costs:

| Backend | What it is | Reach for it when |
| --- | --- | --- |
| `container` (default) | The runtime in its own container: read-only root filesystem, all capabilities dropped, one bind mount at `/workspace`, running as the invoking uid. | Always, unless something below applies. It is the isolation the design targets, and the only tier that enforces the workspace scoping rather than relying on the path guard inside the runtime. |
| `subprocess` | The runtime in its own process on this machine. A real process boundary, no container isolation. | No container runtime installed, or the runtime needs host state — the provider base URLs reach it by inheritance here and not at all under `container`. |
| `local` | The runtime inside the supervisor's own process. | Debugging, and the parity tests that hold one transcript to both backends. |

The choice is per run and there is nowhere to record it: `--runtime-backend`, or
the debug variable it writes. A machine with no container runtime passes the flag
each time, and installing Docker is the way back to the default.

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
| `tests/test_process_boundaries.py` | The runtime package imports nothing from outside itself, never names the gateway implementation, and cannot construct a gateway of its own; the gateway outlives the session and is closed even on a fatal one; every session gets its own identity, registered before the runtime starts; and a terminal's interrupt is the supervisor's to act on — three real processes and one real group signal, asserting the shutdown handshake completed and nothing died of the signal itself. |
| `tests/test_secrets.py` | The per-platform store selection, the env escape hatch, lazy resolution, and the passphrase flow — including that nothing reads `keyring_key`. |
| `tests/test_container_launcher.py` | The `docker run` argv, and the errors for a missing image or a missing container runtime. |
| `tests/test_agent_workspace.py` | That an agent works in its own folder rather than the user's directory, that no config payload can move it, that the folder exists before the runtime starts, and that a later supervisor runs the agent it remembers rather than one it guessed. |
| `tests/test_supervisor_memory.py` | That a setting in `supervisor.json` reaches the code reading its variable, that the environment still wins over it, that unknown keys survive a rewrite, and that `agent_zero` is not settable from the environment. |
| `tests/test_process_logging.py` | That a passphrase and a session token never reach the log. |
| `tests/test_websocket_transport.py` | The wire a browser will use, spoken as a browser speaks it: a real handshake checked against RFC 6455's own example, masked client frames, a fragmented message reassembled, a ping answered mid-message, and the refusals — no token, wrong origin, unmasked frame, a length larger than this end will assemble. Also that a line client is still served on the same port, and that a client which says goodbye and then lingers does not hold the session open. For the dashboard: that the page and its assets are served from this port with the right content types, that a path it does not have says so, and that the route table admits no traversal and no method but `GET`. For the doorman: that the page and a refusal are both answered *while a session is running*, that a second client waits unanswered and is handshaken when its turn comes, and that past the queue's bound a client is told rather than held. |
| `tests/test_supervisor_transport.py` | That one session contract holds over both transports — the same client and supervisor, on a socket instead of a pipe — that a listening supervisor serves clients one after another with a fresh supervisor each, and that it refuses to bind anything but loopback. For stopping: that `request_stop` ends a session through its own teardown and not around it, that a stop arriving mid-turn waits for the whole turn and loses no event, that a client dying mid-turn ends its session and not the server, and that a failure which is *not* the client's does stop the server. |

Adding a module to `ALLOWED_SECRET_READERS` is a security decision, not a refactor:
it widens a secret's blast radius by one process.

## Package layout

```
semagentic/
  client/           the terminal: REPL, one-shot, approvals, passphrase prompt
  supervisor/       session lifecycle, launchers, gateway process, log writing
    server.py       the session protocol, the accept loop, and stopping it
    backends.py     where a runtime runs: the three names, and the classes they build
    memory.py       supervisor.json: the agent it remembers, the settings it applies
    workspace.py    the per-agent folders under ~/.semagentic/workspace
    transport.py    the client seam: a child's pipes, a socket, or a WebSocket
    websocket.py    the handshake and frame codec a browser client needs
  web/              the browser dashboard, served on the supervisor's client port
    dashboard.py    the route table: which file a request path names
    markdown.js     answers rendered to DOM nodes, never to HTML text
    index.html      the page, its stylesheet and its script — no build step
  gateway/          credentialed tools, egress proxy, the only keychain reader
  runtime/          the agent loop, providers, workspace tools — the sandboxed half
    providers/      anthropic, openai, ollama adapters over a common event set
    tools/          read, write, edit, ls, glob, grep, bash, todo
  secrets.py        the Secret contract and the per-platform stores
  config.py         AgentConfig and layered settings resolution
  prompts.py        system prompt assembly + AGENTS.md walk-up
  logger.py         JSONL entries, redaction, per-process output mode
  startup_env.py    .env.local loading, standard library only
docs/
  design/           this file, the architecture doc, its diagrams and PDF build
  user/             the user guide
tools/              keychain import, log-to-CSV
tests/
```
