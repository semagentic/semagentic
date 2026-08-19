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
| Client | `semagentic.client` + `semagentic.web` | The protocol, and the browser page that speaks it. Renders events, collects approvals and the keychain passphrase. Reads no long-lived credential. |
| Supervisor | `semagentic.supervisor` | Session lifecycle. Starts the gateway and the agent runtime, mints session identities, writes the log. |
| Gateway | `semagentic.gateway` | The user's secrets and the credentialed tools. The only process that reads the keychain, and the only one that makes an outbound request. |
| Agent runtime | `semagentic.runtime` | The agent loop, the provider adapters, and the workspace tools. The process the model's output gets to act inside. |

The adversary in this design is the agent itself, so the runtime is the process
everything else is arranged around. It holds no secret, has no import path to the
code that reads one, and reaches the outside world only by asking the gateway.

Two things make that structural rather than a matter of discipline:

**The runtime imports nothing from outside its own package.** `semagentic.runtime`
depends on the standard library, `semagentic.config`, `semagentic.logger` and
`semagentic.graph` — nothing else. That is what lets the container image be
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
once and is install-lifetime like the gateway (§3.4). Each connection it accepts
becomes one `ServerSideRemoteTransport` and one *attachment* to the session
`server.serve_clients` is holding — not a session of its own. The agent that
session resolved, the identity it minted and the overrides it accumulated are
the session's, and every client that attaches sees the same one.

**One session, several views in turn.** The server holds one session and
attaches clients to it, so no client waits for another. The limit is the shape
of the server, not the gateway: that registry is keyed by session id and holds
many at once, which is what a graph run's parallel nodes depend on. What §1.5
defers is per-agent *grants* — which tools each caller may use, as opposed to
which caller it is. See
[A session outlives the clients watching it](#a-session-outlives-the-clients-watching-it)
for what an attachment is and what happens when one goes.

**One client's failure is not the server's, or the session's.** A connection
that dies leaves the supervisor writing to a socket nobody holds; `_send`
detaches on that failure rather than raising through the work, and `_attach`
catches what does escape so one attachment's thread can end without taking
anything with it. The session is untouched — it said nothing about the
process's health, or about work the next client will want. Errors that are
*not* a client's stop the server: a gateway that will not start is a broken
install, and carrying on would turn one loud failure into one per client.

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
session state across that, because there is none to hold: the node, the
workspace and the model all come back from `start_session`.

**Starting a session with no node named runs a graph of one.** The page is a
chat with a single agent, and that agent is a node like any other — its own
workspace, its own prompt, its own sandbox — constructed for the session rather
than taken out of the user's graph, where no node is the one a supervisor would
otherwise pick. `?node=<name>` attaches the chat to a node of a real graph
instead.

**The page has no shell escape**, and that is a boundary rather than an
omission. A key like that would run a command on the machine the *client* is on;
for a page that machine is the browser, and the same key here could only mean
running commands on the supervisor's host, outside the sandbox that exists to contain
exactly that. The session verbs — `/model`, `/models`, `/provider`, `/tools`,
`/permissions`, `/history`, `/clear` — are the same verbs over the same seam and
are offered.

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
precision the log is written in.

**Precision is not the same problem as agreement.** The two ends of this hop
are the only two in the system that never share a clock: the runtime and the
gateway are children on the supervisor's host, but a page runs on a machine of
its own, and two machines agree only as well as whatever disciplines them. A desktop that has not reached a time
server in days sitting a second or two from a server that has is ordinary, and
a second is thousands of times the hop being measured — every streamed event
is then recorded as arriving before it left, and the tool reads each one as
two halves that never met.

So the supervisor dates its replies. `Session._dated` puts its own reading
under `now` on every `result` frame — beside `rid` and `type`, as transport
metadata rather than inside any verb's answer, so no verb's contract mentions
it. The page pairs that reading with the moment it sent the request being
answered and keeps `now - (sent + received) / 2`, then stamps its later
entries with the difference. Nothing is added to the protocol and no frame is
sent that would not have been sent anyway. Four properties make it hold:

* **On replies, not on everything.** A reading is usable only beside a moment
  this page already has, and a reply has one: the request it answers. Events
  arrive unprompted, so a reading on one could not be paired with anything.
* **The narrowest round trip wins.** `Connection._observeClock` keeps a
  reading only if its trip is the tightest this connection has seen. A reply
  that waited behind a running turn, or landed on a garbage collection,
  carries a true clock and a useless pairing; the rule discards those without
  having to recognise them. It is also why measuring continuously costs
  nothing: a page open for hours keeps refining rather than trusting a reading
  taken when it opened.
* **Read before the frame carrying it is recorded.** `Connection._dispatch`
  takes the reading first, so this end's record of that very frame is already
  on the supervisor's timeline. What is left unadjusted is one entry per
  connection: the page's record of *sending* its first request, made before
  any reply could arrive.
* **Nothing outside the rid sequence.** `log_to_csv.assign_sessions` reads a
  `cli -> super` frame carrying rid 1 as the mark of a client's first request,
  and so of where one session ends and the next begins. A probe of its own
  would have to spend a rid or sit outside the sequence; riding the replies
  spends none.

What is left is the error in the estimate, which assumes the trip took the
same time each way: at most half a round trip, milliseconds against the
seconds it removes. Below that the offset is not applied at all — two clocks
agreeing that closely are indistinguishable at this precision, which is the
ordinary case for a page served from the supervisor's own host, and correcting
by the noise would put that seam further out than leaving it alone. What
remains is what `log_to_csv`'s skew tolerance already absorbs.

One entry still cannot pair, for both clients and by design: this end's record
of *receiving* the `shutdown` result is made after the supervisor has ended
its own read, so there is nobody left to file it with.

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
it puts on a bounded queue, unanswered, and `accept` takes them from there. The
queue bounds how many connections may be waiting to be *read*; it is not a
queue for a session, because no connection waits for one — see
[A session outlives the clients watching it](#a-session-outlives-the-clients-watching-it).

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
process that started them. This holds for a supervisor started over `--stdio`
too, which starts the same two children. Windows ignores the keyword, which is the right no-op —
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

### A session outlives the clients watching it

A session belongs to the supervisor, not to the socket it is being watched
over. Closing a tab detaches a view and does nothing else: the runtime keeps
its history, a turn in flight runs to its end, and the next page attaches to
the same session and carries on. This is §5.2's "disconnect-tolerance becomes a
feature, not a failure", built here rather than retrofitted in Stage 7.

The alternative — a session that is the connection — cannot be made to work.
Whether a client is still there is not reliably knowable: a closed tab, a
dropped tunnel and a sleeping laptop are indistinguishable from a quiet user,
and a server that tears down on a wrong guess destroys work nobody asked it to.
Not caring is what removes the question.

Three things follow, and each is a piece of `Supervisor`:

- **The record is the session's.** `_send` appends every frame to `_log`
  *before* it tries to write it, and a write that fails detaches rather than
  failing the session. A client attaching later asks `attach {after: N}` and is
  given everything after *N*. `_record` puts a frame in that log without
  sending it, which is how a prompt reaches a transcript that a later page
  reads: the prompt was a *request*, so nothing would otherwise record it, and
  answers with nothing they answer are not a transcript.
- **The work is on its own thread.** `_work` runs requests one at a time off a
  queue, so the thread doing a turn is never the thread reading the connection
  that asked for it. Without this a turn would end when its client's socket
  did, which is the whole thing being avoided.
- **Accepting never waits on a connection.** `serve_clients` hands each
  accepted connection to `_attach` on a thread and goes straight back to
  `accept`. Reading a connection lasts as long as that client stays, so doing
  it in the loop would put every later client behind this one — which is what
  made a tab that never closed hold the next one out of a session it could
  simply have attached to.

**One attachment at a time, and the newest wins.** `_bind` displaces the
previous one, telling it `{"type": "detached"}` first so a page that has been
taken over says so instead of going quiet. One view means an approval has
exactly one place to go, which two would make ambiguous.

**An approval with nobody attached is refused.** `_ask_approval` waits on a
mailbox the reading thread fills, in `APPROVAL_POLL` steps rather than
indefinitely, and gives up as soon as there is no attachment. A mutation gated
on a person is not assumed when there is no person: the turn carries on with
the call denied, exactly as it would had they said no. Permissions set to
`auto` never reach here — the runtime does not ask — so an unattended session
runs as freely as its permissions already said it could.

**Ending is asked for.** Since leaving no longer ends a session, `shutdown`
does, and it is the only thing that does apart from the server stopping.
`serve_clients` collects an ended session on its next `accept`, and its
`finally` ends a live one — nothing else would, and leaving one behind leaves a
runtime and its grant with it. There is deliberately no idle timeout: a session
ends when someone says so.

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

## The graph

A node has a scope and an objective, consumes inputs on named ports and produces
outputs on named ports. An edge carries what one node produced on an output port
to another node's input port. `semagentic/graph/` holds the vocabulary both
halves of the system share — `spec.py` (what a node and a graph are and what
makes one runnable), `envelope.py` (what travels), `mailbox.py` (an inbox and an
outbox), `layout.py` (where those sit in a workspace).

It is the one package both sides may import, which constrains it: the runtime
ships inside the sandbox image, so nothing in it may import the supervisor, the
gateway, the secret store or the client. It also does not know where the install
keeps its files — every loader is handed a path, because deciding what a node
can reach is the supervisor's job and never the sandbox's.

**A node is not always an agent.** `NodeKind` is `agent` or `function`, and the
two differ only in what runs (`runtime/nodes.py`): the agent loop, or a python
function from the node's own workspace. Everything else about them is identical —
one workspace, one inbox and outbox, one session, and the same `ToolCallEvent` /
`ToolResultEvent` / `TurnDone` stream, so one renderer and one golden transcript
serve both. Both run inside the sandbox, because a function node's code is as
steerable by a model as an agent's next tool call — a model may well have
written it.

**Calling a tool is not a kind of node.** It is what an agent does inside its
turn, so it is reached through the agent loop and the node's `allowed_tools`,
not through a graph edge. A node that made one fixed call would be a second,
weaker way to reach the same tools.

**A node's name is its identity.** It names the spec file, the workspace folder,
and both ends of every edge. Nothing is minted and nothing is remembered: the
user declaring a node is what makes it findable, which is what removed the last
privileged node from the system.

### An edge is a copy between two workspaces

Two nodes are two sandboxes that must not reach each other (§1.5, §1.6 rule 4),
so nothing in this path opens a connection. A producer writes into its own
outbox; the supervisor reads that outbox and writes a copy into the consumer's
inbox; the consumer reads its own inbox. The supervisor is the only process that
ever holds two workspaces, which is the same shape as delegation through the
gateway: data crosses, authority does not.

Delivery **copies** rather than moves, so the producer keeps its record of what
it produced and each consumer gets a copy of its own. That is also what makes
fan-out ordinary rather than special — two edges out of one port is two copies,
and nothing a consumer does can affect what its siblings read.

Envelopes are written temp-then-rename. A reader listing a directory mid-write
would otherwise pick up a truncated JSON file and treat a delivery as corrupt.

**Producing output has two routes on purpose.** `Emit` is the structured one: it
validates the port against the node's spec, so a wrong port name is a tool error
the model reads and corrects rather than a message that goes nowhere. Anything
else left in `outbox/<port>/` — a file written by `Write`, or by a shell command
— is harvested into an envelope, because that is a node producing something too
and refusing to carry it would make a node's real output depend on which tool it
happened to use.

### Scheduling

`supervisor/runner.py` starts a run, schedules each node once everything upstream
of it has finished, and collects the outcome. There is no queue order to tune and
no priority: the edges are the schedule. Ready nodes run on a bounded thread pool.

Every workspace is prepared *before* any node runs. Preparing clears the two
mailboxes — they describe one run, so a re-run must not read the last run's
inputs — which is why it cannot happen later: a producer delivers into a
consumer's inbox the moment it finishes, and preparing that consumer afterwards
would throw the delivery away.

**Every node run is its own session**, with its own id, token and grant,
registered before the sandbox starts and revoked after it stops — the ordering a
single session already kept (§3.5), now kept several times over.

**A failed node fails its descendants, not the run.** Nodes on other branches
keep going; the ones waiting on its output are reported as skipped, because there
is nothing for them to read. A node whose required input received nothing is not
started at all: producing nothing on a port is a different thing from failing,
and the consumer has to be told which it was. An error nobody declared is
deliberately not caught there — it happened in the supervisor rather than in a
sandbox, so it goes to the fatal boundary like any other unknown.

The run's outcome is every output port no edge carries away, read out of those
nodes' outboxes and returned to whoever asked for the run. Nothing is filed: the
result answers a request, and the outbox is already the producing node's record
of it until that node runs again. An archive would be a staler second copy of
both, growing without bound.

### Several grants at once

The gateway's session registry is keyed on the session id, and holds as many as
are live. A run schedules independent nodes at the same time, so holding one
grant would mean the second node to start invalidated the first one's token — and
the first would meet that mid-turn. Keying the grant on the session is also what
§1.5 asks for: a token proves *which* session is calling, so two nodes are two
callers the gateway can tell apart. Tokens are compared with
`hmac.compare_digest`.

`GatewayProcess` serializes its control pipe under a lock. One pipe now has
several threads with a session to register or revoke, and a reply is identified
by arriving next — two writers interleaving would leave each thread reading the
other's answer.

## A node's prompt

A node's own prompt is the whole of its system prompt. There is no shared base
text underneath it, because a base prompt describes one agent and this system
runs several with different scopes: a bookkeeping node told it is a coding
assistant is being told something false, and every node would carry instructions
about work that is not theirs. `build_system_prompt` adds context rather than instruction
— the date, and the tools this node actually has — both facts about the run that
a node cannot look up.

**A prompt is a file, at both ends.** It is authored as `prompts/<name>.md`,
paired with `nodes/<name>.json` by name alone — no key points either way, so
there is one place a prompt lives and nothing to keep in step. `NodeSpec.prompt`
is therefore the one field no spec file carries; `load_node` fills it from the
file beside the spec, and a `prompt` key written into the JSON is refused with a
message naming the file to write instead, since ignoring it would leave a prompt
the user wrote and nothing applied.

The same split survives into the workspace: `spec/node.json` is the structure and
`spec/prompt.md` is the prose. The supervisor writes both before the sandbox
starts and the runtime reads both, so no frame carries any node's prompt past a
sandbox that should only know its own. `AgentConfig` has no prompt field for the
same reason: it is not a setting a client may send.

What a node is working on *this run* is a different question with a different
answer every time, so the inbox is described in the turn instead — which keeps
the system prompt exactly the text the user authored.

## The install's files, and a node's workspace

One folder holds everything this install keeps: `~/.semagentic`, moved by
`SEMAGENTIC_HOME`. All of it belongs to the supervisor, which is not sandboxed
and reads and writes it directly. Exactly one subtree of it is ever handed to a
sandbox — `workspace/<name>/`, bind-mounted into that node's container at
`/workspace`, one node at a time.

**The tree itself is not repeated here.** It is written out once, with what
lives in each folder, in the docstring of `semagentic/graph/layout.py`; that is
the canonical listing and the place to change it. Three things follow from the
mount line, and they are the whole of the scoping:

**A node sees one directory of the install.** Not `nodes/`, not `graph.json`,
not another node's workspace — a node cannot name the other nodes, let alone
read their prompts or their work. The container is told nothing about where its
workspace sits on the host either; inside, it is `/workspace`.

**The authored files stay outside every mount.** `nodes/<name>.json` is where a
node's spec really lives, and it is deliberately not the thing mounted: a node
can write in its workspace, so a spec it could rewrite is a scope it could
widen. What goes into the mount is a copy, rewritten from the authored file
before every run.

**The supervisor has no workspace of its own**, because it is not confined to
one. It is the process outside the boundary — it holds the whole tree, which is
what lets it read one node's outbox and write another's inbox. That copy is the
only path an edge has (see [The graph](#the-graph)), and it exists precisely
because neither sandbox can reach the other.

`supervisor/workspace.py` is the only module that turns any of this into paths.
`semagentic.graph` is handed them, never `~/.semagentic` itself, so nothing in
the sandboxed half can work out where anything else is.

**The workspace.** A node works in its own folder, and that folder is the only
host path its sandbox is given. The supervisor owns the choice: `working_dir` is
overwritten on every config it builds, so neither the directory the user ran the
command in nor a value in a client payload can move a node. A client that could
name the folder could name any folder, which would make the mount a suggestion.
`prepare_node_workspace` creates it before the runtime starts, because Docker
creates a missing bind-mount source as root and would leave the node a workspace
it cannot write in.

**Inside it**, four things, split by who writes them: `.semagentic/` holds what
the node *is* — its spec and its prompt, written by the supervisor into the one
directory `WorkspacePath` already refuses file-tool writes into; `inbox/<port>/`
and `outbox/<port>/` are the two mailboxes; `state/` is whatever the node keeps
between runs, which exists because a node may be stateful and needs somewhere
that is not wiped when the next run delivers new inputs.

The spec inside the workspace is a **copy**. A node can write in its workspace,
so a spec it could rewrite is a scope it could widen: the authored file stays
outside, and the copy is rewritten from it before every run.

This is a layout rather than a boundary in one respect worth stating plainly:
with a single bind mount, `inbox/` is writable by the node it belongs to. A node
cannot reach another node's inbox — that is the mount, and it is real — but it
can write its own. Making inputs read-only means a second, read-only mount, and
belongs with the container work.

**Which node runs.** The caller says. `Supervisor._node` looks the name up in the
graph and refuses one that is not there, naming what it could have named. Naming
*nothing* is a different question — a session with no graph behind it, which is
the interactive case — and that is answered by constructing a graph of one node
(`interactive_node`, called `session`). It is not a node in anybody's graph and
has no standing in one; if the user has written `nodes/session.json` it is read
like any other spec, and absent, it runs with no prompt, because inventing one
would be the global prompt this design removed under another name.

**Whose config, resolved where.** The chain is CLI flags → the node's own
`config` → `~/.semagentic/defaults.json` → compiled defaults, all resolved in the
supervisor, in `_cfg_for`. That is not tidiness: the middle layer is keyed on the
node, and the supervisor is the process that reads the graph. Which is why the
client sends only what a run named explicitly rather than a resolved
`AgentConfig` — a full config from that end would overwrite the node's own with
the client's guess at it, since every field would be present in the payload.

**Settings versus the graph.** `memory/supervisor.json` carries what the
*install* runs with, and there is nothing in it to remember: which node runs is
the user's graph to say, per run. Every setting in `memory.SETTINGS` is resolved
through the environment: `apply_to_environment` fills in the variables nothing has
already set, at the client and supervisor entry points. That is one rule with two
consequences — an explicit variable still wins over the file, and a setting
reaches a reader in another process by being inherited, so neither the gateway
nor the runtime has to know the file exists.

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
| `log_file` | `LOG_FILE` |

An empty value counts as unset, and keys this version does not recognize survive
being rewritten — a `save()` keeps the whole dict, because an unknown key is one
a later version wrote.

`load()` treats an unreadable or malformed file as absent rather than fatal. It
carries defaults, and refusing to start over a stray character would make every
run depend on a file nobody may have opened.

**The debug variables.** A `DEBUG_` prefix marks a variable outside that
surface: it takes the system off its normal path while the code is being worked
on rather than configuring it. None is a setting — a key in the settings file
for one would say the opposite of what the prefix says — and none appears in the
user guide, which documents what a user configures. They are here instead, and
this is the whole list:

| Variable | Read by | What it bypasses |
| --- | --- | --- |
| `DEBUG_AGENT_RUNTIME_BACKEND` | `backends.BACKEND_ENV`, in the client and the supervisor | The container tier. `container` is the isolation the design is for; `subprocess` and `local` exist to be debugged against. The supervisor's `--backend` is the same choice made per run, and its parser refuses a name that is not one of the three before anything starts. Setting it to `subprocess` or `local` is also the only way a session runs on Windows itself rather than inside WSL2, which is what keeps the Credential Manager backend reachable. |
| `DEBUG_AGENT_RUNTIME_SOURCE` | `ContainerLauncher` | The image as the artifact. Bind-mounts a working tree read-only over `/app/semagentic`, so a runtime edit is testable without a rebuild. |
| `DEBUG_GATEWAY_BIND_HOST` | `gateway.bind.GATEWAY_BIND_ENV` | The address the supervisor chose. It is the supervisor's channel for telling a gateway what to bind, overwritten on every gateway it starts, so a value set by hand reaches only a worker started by hand. |

`tests/test_supervisor_memory.py` holds the rule rather than leaving it to
care: no `DEBUG_`-prefixed variable may appear in `memory.SETTINGS`.

**What the client is told.** The host path is never given to the runtime — inside
the container the node sees `/workspace` and nothing else — so the runtime cannot
report where it is working. The supervisor adds `workspace` to the status replies
it sends the client.

## Where the runtime runs

Three `Launcher`s, selected by `--backend` or `DEBUG_AGENT_RUNTIME_BACKEND`, all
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

The choice is per supervisor and there is nowhere to record it: `--backend`, or
the debug variable. A machine with no container runtime passes the flag each
time, and installing Docker is the way back to the default.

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

One JSONL file, at `~/.semagentic/logs/log.jsonl` — inside the install rather
than beside whatever directory the supervisor was launched from, which under a
service manager is nowhere in particular. `LOG_PATH` is the directory and
`LOG_FILE` the name in it, split so that moving the log and renaming it are
separate decisions; `logger.process_log_path` treats `LOG_FILE` as a bare name,
since a path there would silently overrule the other variable.

It is written by the supervisor alone. The gateway and the runtime call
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

**Which frames are logged at all is decided above the logger**, by
`transport.is_unlogged()` — the logger writes what it is given and knows nothing
about the protocol. Two kinds are withheld. A **log frame** would produce another
entry, without end. A **replay** — the result of `attach` — is a copy of the log
itself: every frame in it was recorded when it was first sent, so recording it
again writes the session's history in a second time, and again on each later
attach, making the log grow with how often a session is reattached to rather
than with what happened in it. Both are asked on the way out and on the way in,
so neither end records what the other declined to; the browser client applies
the same rule in `isUnlogged()` before it forwards an entry.

`tools/log_to_csv.py` asks the install where the log is, through the same
`apply_settings_to_environment()` and `process_log_path()` the supervisor uses.
A tool that assumed a path instead would read whatever sat there — an old log
from a differently configured run converts perfectly well, and says nothing
about being the wrong one.

## Boundaries that are tested, not just documented

The claims above are about processes, so they are tested as such rather than
asserted in prose:

| Test file | What it holds down |
| --- | --- |
| `tests/test_secret_process_boundary.py` | Only `gateway/search.py` and `gateway/worker.py` may reach the secret store — checked statically, by import graph in live client/supervisor/runtime processes, and behaviourally by driving a real credentialed tool call and proving the keychain was untouched in the runtime. A positive control asserts the gateway *does* load it, so the suite cannot pass by the capability having disappeared. |
| `tests/test_process_boundaries.py` | The runtime package imports nothing from outside itself, never names the gateway implementation, and cannot construct a gateway of its own; the gateway outlives the session and is closed even on a fatal one; every session gets its own identity, registered before the runtime starts; and a terminal's interrupt is the supervisor's to act on — three real processes and one real group signal, asserting the shutdown handshake completed and nothing died of the signal itself. |
| `tests/test_secrets.py` | The per-platform store selection, the env escape hatch, lazy resolution, and the passphrase flow — including that nothing reads `keyring_key`. |
| `tests/test_container_launcher.py` | The `docker run` argv, and the errors for a missing image or a missing container runtime. |
| `tests/test_agent_workspace.py` | That a node works in its own folder rather than the user's directory, that no config payload can move it, that the folder exists before the runtime starts, that a node is told what it is inside its own workspace and finds no other node's prompt there, and that the spec it can rewrite is a copy. |
| `tests/test_supervisor_memory.py` | That a setting in `supervisor.json` reaches the code reading its variable, that the environment still wins over it, that unknown keys survive a rewrite, and that nothing in the file says which node runs. |
| `tests/test_graph_spec.py` | Every refusal the validator owes the user, one per rule: a bad name, an edge to a port no node has, a cycle, a duplicate edge, an agent node with no prompt, a function node with no callable — plus the topology a run depends on. |
| `tests/test_mailbox.py` | That delivery copies rather than moves, that fan-out gives each consumer its own, that nothing half-written is ever visible, that a payload name cannot climb out of the mailbox, and that a file left in an outbox counts as output. |
| `tests/test_graph_runner.py` | That the edges are the schedule, that independent nodes really do run at once, that every node run holds its own session and token, that a failed node fails its descendants and not the run, and that the outcome is the sink outputs. |
| `tests/test_node_kinds.py` | That a function node runs its own code, cannot load any from outside its workspace, and is handed its inputs as plain data; and that `Emit` refuses a port the node does not have. |
| `tests/test_process_logging.py` | That a passphrase and a session token never reach the log. |
| `tests/test_websocket_transport.py` | The wire a browser will use, spoken as a browser speaks it: a real handshake checked against RFC 6455's own example, masked client frames, a fragmented message reassembled, a ping answered mid-message, and the refusals — no token, wrong origin, unmasked frame, a length larger than this end will assemble. Also that a line client is still served on the same port, and that a client which says goodbye and then lingers does not hold the session open. For the dashboard: that the page and its assets are served from this port with the right content types, that a path it does not have says so, and that the route table admits no traversal and no method but `GET`. For the doorman: that the page and a refusal are both answered *while a session is running*, that a second client waits unanswered and is handshaken when its turn comes, and that past the queue's bound a client is told rather than held. |
| `tests/test_supervisor_transport.py` | That one session contract holds over both transports — the same client and supervisor, on a socket instead of a pipe — and that a listening supervisor refuses to bind anything but loopback. For stopping: that `request_stop` ends a session through its own teardown and not around it, that a stop arriving mid-turn waits for the whole turn and loses no event, that a client dying mid-turn leaves its session running for the next client to attach to, and that a failure which is *not* the client's stops the server. |
| `tests/test_session_lifetime.py` | That a session belongs to the server and not to the page watching it: that closing a tab leaves it running and tears nothing down, that the next tab is served without waiting and is caught up on the turns and prompts it missed, that it continues the same runtime rather than a fresh one, that a second tab displaces the first and says so, and that ending a session is something a client has to ask for. |

Adding a module to `ALLOWED_SECRET_READERS` is a security decision, not a refactor:
it widens a secret's blast radius by one process.

## Package layout

```
semagentic/
  client/           talking to a supervisor
    client.py       SupervisorClient: the protocol, over whichever transport
  supervisor/       session lifecycle, launchers, gateway process, log writing
    server.py       the process: the accept loop, the gateway it owns, stopping
    session.py      one node's session: its runtime, transcript, and attachment
    backends.py     where a runtime runs: the three names, and the classes they build
    runner.py       scheduling a graph, and carrying data along its edges
    memory.py       supervisor.json: the settings this install runs with
    workspace.py    the install's files, and the per-node workspaces
    transport.py    the client seam: a child's pipes, a socket, or a WebSocket
    websocket.py    the handshake and frame codec a browser client needs
  web/              the browser dashboard, served on the supervisor's client port
    dashboard.py    the route table: which file a request path names
    markdown.js     answers rendered to DOM nodes, never to HTML text
    index.html      the page, its stylesheet and its script — no build step
  gateway/          credentialed tools, egress proxy, the only keychain reader
  graph/            what a node is, what travels an edge, where it sits
    spec.py         Node, Port, Edge, Graph — and what makes one runnable
    envelope.py     one message on one port, written whole or not at all
    mailbox.py      an inbox, an outbox, and the copy that crosses an edge
    layout.py       what is inside a node's workspace
  runtime/          the agent loop, providers, workspace tools — the sandboxed half
    server.py       one node's session, its verbs, and its system prompt
    nodes.py        what runs when a node is scheduled: agent, function or tool
    providers/      anthropic, openai, ollama adapters over a common event set
    tools/          read, write, edit, ls, glob, grep, bash, todo, emit
  secrets.py        the Secret contract and the per-platform stores
  config.py         AgentConfig and layered settings resolution
  logger.py         JSONL entries, redaction, per-process output mode
  startup_env.py    .env.local loading, standard library only
docs/
  design/           this file, the architecture doc, its diagrams and PDF build
  user/             the user guide
tools/              keychain import, log-to-CSV
tests/
```
