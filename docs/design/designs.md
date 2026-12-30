# Semagentic design guide

How the harness is put together as built: the processes, the boundaries between
them, and the mechanisms that keep those boundaries from eroding.

[semagentic-architecture.md](semagentic-architecture.md) is the design itself —
the reasoning, the boundaries, and what is designed but not yet built, with
section numbers this document refers to. This one is the shorter map of what exists in the tree today.
The **admin** (the **workflow author**) configures the workflow in the
editor. **Visitors** interact with it through a channel while it runs.
For configuration instructions, see [the user guide](../user/users.md).

- [Processes and containers](#processes-and-containers)
- [The client seam](#the-client-seam)
- [Secrets](#secrets)
- [Tools, split across the boundary](#tools-split-across-the-boundary)
- [Providers](#providers)
- [Egress](#egress)
- [Where the runtime runs](#where-the-runtime-runs)
- [Logging](#logging)
- [Boundaries that are tested, not just documented](#boundaries-that-are-tested-not-just-documented)
- [Package layout](#package-layout)

## Processes and containers

| Role | Where it runs | Responsibilities |
| --- | --- | --- |
| Editor | Browser, `semagentic.web` | Authors the workflow, renders events, handles MCP reviews and collects the keychain passphrase. |
| Root | Host, `semagentic.root` | Serves the editor, manages the project, starts and stops the workflow and admits senders. |
| Supervisor | Host, `semagentic.supervisor` | Runs one conversation or scheduled execution, starts task containers, mints session identities and writes the log. |
| Gateway | Host, `semagentic.gateway` | Reads model and tool-provider keys from the keychain and runs credentialed tools. |
| Relay | Host, `semagentic.relay` | Holds channel credentials, decodes incoming messages and delivers replies. |
| Managed egress proxy | Proxy image, Squid | Enforces outbound access rules for the project. |
| Built-in chat server | Runtime image, `chat_serv.builtin` | Serves the Chat viewer and stores chat sessions in the project's SQLite database. |
| Agent runtime | Runtime image, `semagentic.runtime` | Runs the agent loop, provider adapters and workspace tools for one task in one conversation. |

The three container roles use two images. Root starts the managed proxy
with the project and the [built-in chat server](chat-server.md#built-in-hosting)
with a workflow configured for that hosting mode. All visitors share that
server. Each supervisor starts a separate runtime container on each task's
first turn. The chat server has its own mounts and no agent workspace.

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
methods (`describe`, `invoke`, `proxy_http`, `proxy_http_stream`) only from the socket. A sandbox has
no frame it could send that would register itself a session, and no frame carries
a sender name that could be forged — the route already answers it.

## The client seam

The client and the supervisor speak one JSON-lines protocol, and
`supervisor/transport.py` holds the two ways that conversation is carried. The
supervisor is a server either way; they differ in what the client is:

| | Client side | Supervisor side |
| --- | --- | --- |
| Line | `ClientSideRemoteTransport` connects to an address | `ServerSideRemoteTransport`, over one accepted connection |
| Browser | page JavaScript opening a WebSocket | `ServerSideWebSocketTransport`, over the same connection after an upgrade |

`Supervisor.serve()` cannot tell which it is holding. That is what the seam is
for: a session behaves the same whether the two ends share a machine or a
tunnel.

The line half has no client in the package. The one this project serves is the
page, which speaks the protocol in JavaScript, so the Python end of the seam
lives in `tests/supervisor_client.py` — where it drives a real supervisor for
the tests that are easiest to write over a socket, and where a server-side CLI
would start if one is wanted again.

**Why a third one exists at all.** A browser cannot open a socket — page
JavaScript reaches a server over HTTP or WebSocket and nothing else — so the
line protocol that serves a terminal client is unreachable from the client the
project is heading towards. `supervisor/httprequest.py` is the server's half of
the handshake. `semagentic/websocket.py` is the frame codec: text frames, and
the control frames a peer actually sends. The codec is outside the supervisor
package because the relay uses it too, as the client of a chat service, and the
relay may not import the supervisor. A connection is told which end it is,
because a client masks every frame it sends and a server masks none. It is
written against the standard library because the supervisor has no third-party
dependency, and the whole protocol is a SHA-1 of one header plus a
length-prefixed frame with a four-byte mask.

**One port, and the first byte decides.** `SupervisorListener` peeks at a new
connection: `G` begins the `GET` of an HTTP request and the connection is
upgraded, anything else is taken as the line protocol. The peek is bounded by
`SNIFF_TIMEOUT` because it happens on the accept loop — every client here
speaks first, so a connection that says nothing is either broken or not a
client, and waiting on it would hold up everyone behind it in the backlog.

**A browser needs a token, and that is not the tunnel's fault.** Loopback and an
SSH tunnel answer *which machines* can reach the supervisor, and they still do.
They say nothing about *which programs on this machine* may connect — and a
browser runs code from every page the admin has open, any of which can call
`new WebSocket("ws://127.0.0.1:8080")`. WebSocket has no preflight, so the
connection is made and the server is the only thing that can refuse it. Hence
two checks at the handshake: the **token** the listener minted and printed in
its URL, which a page that was not opened from there cannot know, and the
**origin**, which browsers send and do not let a page forge. This is §5.1's
token, arriving earlier than planned because a browser client is what makes it
load-bearing.

**A front end can carry the page, and the listener stays on loopback.** A
hosting platform or a reverse proxy that adds HTTPS forwards the editor from
its own origin to the loopback address. `serve --allow-origin` names that
origin, and `SupervisorListener` admits it beside the local pages it always
admits. `parse_origin` compares scheme, host and port, with each scheme's
default port filled in, because a browser omits it. The token check is
unchanged, and `serve --token-file` lets whoever starts the server know the
token in advance instead of reading it from the printed URL. A token kept in a
file outlives the run, which the minted one is designed not to, so it is an
option and `read_token_file` holds it to the minted token's length and to the
characters a URL carries unescaped.

**Local chat uses the editor port.** The browser resolves the built-in
chat launch path against its current origin so a single SSH forward works
even if the client port changes. A redirect to a project-specific
`*.localhost` hostname gives the Chat viewer its own origin. The
listener rejects editor assets and upgrades there and serves `/chat/` requests on
bounded worker threads so a visitor's long poll cannot hold up the editor.
[Chat preview](chat-server.md#built-in-hosting) serves the packaged page
and script, and forwards visitor data to a dedicated socket. Public sharing
uses a separate listener with no editor or relay routes.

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
that *is* the whole of its process keeps the default and owns its own, because
there the install and the session end together — `Supervisor.serve` is that
shape, and `tests/serve_one_client.py` is what still starts one. The flag
decides who clears the log for the same reason: the log
covers the run of the process that writes it, which on a server is the server's
run rather than one client's session.

This is what the gateway was always documented to be (§3.4, and
`GatewayProcess`'s own docstring), and it buys three things a per-client gateway
cannot. **The keychain is unlocked once per server run**, because the passphrase
opens the store inside the gateway process and that process now outlives the
client who supplied it. The relay is started alongside it and kept for the same
reason: the one passphrase opens its copy of the store too. **A broken install reports itself at startup**, before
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

### The editor, and why this port serves it

The [UI style guide](../ui/style-guide.md) maps editor surfaces to shared
components. Task properties and settings rows share control styles in
`web/app.css`. Container queries use the space available in the detail
panel, so a change in sidebar width also changes when controls wrap.

`web/` is the whole of the client: the page the listener serves at `/`, and
`web/dashboard.py`, the route table deciding which of its files a request
names. They sit in one folder because that table is a list of exactly those
files. Serving the page *here* rather than from any other web server is what
makes the two handshake checks above work at all: the page is opened from the
URL the listener printed, so it has the token, and it is served by the
listener, so its origin is the one origin the listener recognises. A page
hosted anywhere else would fail both checks, and could not be made to pass
either without giving up what they buy.

The files are static and are served from a **table of routes**, not by joining
a request path onto a directory. That is the whole of the traversal defence: a
request names a route or it names nothing, and there is no path arithmetic for
`..` to take part in. No token is checked for the files themselves — they carry
no authority, and the token is what admits a *session*.

**Nothing is fetched from anywhere else.** The two faces the page is drawn in
and its icon sprite are served from this port alongside the scripts. A page
served from loopback that pulls its own typeface off a CDN cannot finish
drawing itself without the internet, and tells that CDN's operator every time
the tool is opened — which is a poor trade for a font, and a worse one for a
client whose whole point is that credentials stay on this host.

### What a client's requests are actually about

`Dispatcher` is this end of the seam and `Session` is one node's session, and the
split is not tidiness — it is the observation that **most of what a client
sends is not about a session at all**:

| Verb | Belongs to | Reaches `Session`? |
| --- | --- | --- |
| `needs_unlock`, `unlock`, `secrets_status`, `get_secrets`, `set_secrets` | the gateway's keychain | No — answered before any session exists |
| `check_graph`, `load_graph`, `save_graph`, `delete_node`, `rename_node` | the authored files | No — they outlive every session that runs them |
| `reset_project` | the project itself | No — but it is refused while a session is running |
| `list_mcp_servers`, `save_mcp_server`, `remove_mcp_server`, `review_mcp_server`, `approve_mcp_server` | the project's MCP servers | No — root keeps the configuration, and the gateway makes the one fetch a review needs |
| `list_known_models` | the project's known models list | No — read from `system/known_models.yaml` |
| `local_model_info` | what the server of a model on this machine reports | No — root asks, and the gateway makes the one fetch |
| `recent_models`, `forget_model` | what the install has noticed | No — a client fills in a picker before it starts anything |
| `run_graph` | a run of the whole graph | Only for a backend factory and the config chain; it has no single node to be the session of |
| `attach` | this connection's catching-up | No — the record is the seam's |
| `log` | the process's log | No |
| `start_session`, `end_session`, `run_turn`, `set_config`, `status`, `models`, `clear_history`, `shutdown` | one node's session | Yes |

Routing all of them is `Dispatcher`'s job because that is where a client's
requests are read. Answering them is the job of whichever thing they are about,
which for most of the table is a free function or the gateway.

What that leaves in `Session` is what a session *is*: the backend its node runs
in, the identity it is registered at the gateway under, the config chain that
decides what it runs with, and starting and ending it. **Nothing in it writes
to a client** — it produces events and returns status, and who is watching is
not its business. That is what lets a turn outlive the tab that started it, and
why `run_graph` takes a `send` callback.

`GraphRunner` uses that `send` callback for the same stream as a node's runtime
events: it reports `agent_started`, forwards the node's own events, reports
`agent_finished`, announces every `work_transitioned` edge, and finishes with
`pass_complete`. The dispatcher adds the source node before recording and
forwarding each frame, so a client has one ordered transcript for the whole
pass (one complete graph traversal) rather than a separate channel per sandbox.

**Workflow settings.** `WorkflowSettings` groups settings that apply to the
whole run, such as scheduling, input channel and the egress allowlist. It is owned by the `GraphSpec` for that run, so concurrent graphs
cannot read one another's settings. Before any sandbox starts, the supervisor
writes its settings into that node's `spec/workflow.json`; the runtime reads its
own copy rather than reaching back across the process boundary. New workflow
settings therefore gain one authored source and one sandbox-local transport.

A workflow's `input` names its channel and defaults to `chat_server`.
Channel setup and admission remain install-owned. The built-in channels are the keys of
`DEFAULT_SECRET_KEYS` in `relay/spec.py`: Telegram, Discord, Slack and the web
chat. That table names each channel's keychain secret, and
`DEFAULT_PROVIDER_HOSTS` beside it names the hosts its proxy identity may
reach. The chat server channel has no entry there: its one host is the host of its chat
server's address (see below). A channel that spends more than
one secret lists the others in `EXTRA_SECRET_KEYS`. Slack opens its connection
with an app-level token and posts with its bot token, so `SLACK_APP_TOKEN` is
there and `SLACK_BOT_TOKEN` is the spec's `secret_key`. The stored spec keeps
one `secret_key`. The others come from the table, not from the store.
`Relay.configure` reads them into `ChannelContext.secrets` and refuses to start
a channel that is missing any. `get_channel` reports `token_present` only when
every one of `channel_secret_keys()` is set. The editor's requests name the channel they
are about (`get_channel`, `create_channel_invite`, `set_channel_admission`,
`set_channel_rendering`, `set_channel_service_url`,
`set_channel_max_open_chats`), and root refuses a name that is not in the table. The
editor puts each channel's configuration under **Workflow > Channels**.
The **Configure** button beside the workflow's channel picker opens those
settings. Root creates the channel
spec when the first invite is issued or a workflow bound to that channel starts, and
keeps hashed invites and allowed senders in the channel store. Only the selected channel receives
messages when the workflow starts. Other channels keep their settings.

**Who a channel admits is the admin's choice, stored with the channel.**
`ChannelSpec.admission` is `invited` or `anyone`. With `invited`, `admit()`
refuses a sender who is not in `allow_from`, so an empty list admits no
ordinary messages. With `anyone` it skips that one check; the duplicate, length
and workflow-binding checks still apply. `DEFAULT_ADMISSION` gives each
built-in channel its starting value, and a stored config with no `admission`
key takes it: `invited` for Telegram, which anyone who learns the bot's
username can message, `anyone` for Discord, where the bot's owner decides
in Discord who may add it to a server, `anyone` for Slack, which is reached
only from the workspace the app is installed in, and `anyone` for the chat server channel,
a bubble on the owner's own site, where the site decides who sees it. The setting is in the channel's config
and not in `workflow.yaml`, because a workflow file is shared and opening one
must not open the bot. `ChannelDriver` reads the stored spec for each message
of a channel it is armed for, so a change applies to the next message without
reconfiguring the relay, which would drop a held connection. How many
conversations may run at once is a channel setting of its own, described with
the chat server channel below.

**How a conversation shows visuals is a channel setting, and it reaches the model
through the system prompt.** Some tools return the same map or chart two ways:
an interactive HTML view, or a static image. `ChannelSpec.rendering` is
`html` or `static`, and starts at
`static`. Built-in Chat server can also render interactive maps.
`rendering_for_input()` in `supervisor/channel_store.py` answers for
a workflow's input. Both node start paths, `GraphRunner._start_runtime` and the
interactive session, put that answer in `AgentConfig.rendering`, which is
supervisor-owned like `working_dir`. The runtime turns it into a *Showing
visuals* section in both typed and live voice prompts. When the admin grants
both image and interactive tools, this section tells the model which one
the channel can show. Only the browser knows whether a visitor opened a
view, so the model must avoid claiming that a map is visible. The supervisor
and runtime share the mode names in `graph/rendering.py`.

It is in the system prompt rather than added to each message by the relay. A
conversation's channel does not change, so the section is fixed for the
session: it keeps the prompt-cache prefix stable, it reaches every node rather
than only the one reading the chat, and the relay stays a decoder of channel
bytes that writes nothing a model reads as instruction. The cost is that a
change reaches a node only when it next starts; a node already running keeps
the mode it started with.

This steers the model only. What `static` asks for is shown: a tool's image
reaches the visitor as in [Images travel by reference](#images-travel-by-reference).
With `html`, the browser offers a lazily mounted Mapbox MCP Apps panel beside
the tool result. `mcp/spec.py` retains `_meta.ui` in the approved tool fingerprint;
a UI declaration that changes requires review just like a tool's description.
The gateway snapshots the result's `mapbox://` resources through its original
authenticated MCP session, before temporary references can expire. Only MCP
resource reads are followed, never HTTP URLs. The snapshot is bounded to
16 resources and 4 MiB including the result. Errors are explicit app errors,
not successful empty maps.

**The sandbox carries an id, not the snapshot.** The map data drives script in
the browser, and a runtime's events are written inside its sandbox. So the
gateway keeps each snapshot under a random id, for the session whose call made
it, and the `invoke` reply carries only `{"id": …}`. The id rides the tool-result
event as an app sidecar, not as provider content. The runtime removes the
sidecar from model history after emitting the event.

The supervisor reads only the id from the event's `app`. Workflow runs
and single-task tests pass both typed and voice tool results through
`with_gateway_app()` in `supervisor/runner.py`. It takes the snapshot with
`take_mcp_app` over the gateway's control pipe, using the session ID of
the node that started the turn or call. The supervisor forwards the gateway
copy before the turn's output can publish a map. A child supervisor makes
that call through root. The method is on the pipe, not the socket, because the
sandbox holds the id. The call does no network work, so it does not hold up the
pipe. An `app` with no id, or on any event that is not a successful tool result,
is dropped. A take that fails becomes an app error. Each id is taken once. The
gateway holds at most four untaken apps per session and drops them when the
session ends.

The conversation transcript stores the gateway's copy: map data and the
producing tool's name, approval fingerprint and server-configuration digest,
not executable HTML. It sits beside `mount/`, out of every sandbox's reach.
The existing image attachment and relay pipelines remain separate.

`get_mcp_app` names a conversation, node and tool-call id. Root looks up that
recorded app result, checks the current server approval, and fetches only the
tool's approved `ui://mapbox/map-app/index.html` resource through an ephemeral
gateway grant. The gateway verifies the live tool fingerprint. This works
after the producing node has ended. HTML responses are at most 1 MiB and are
unlogged on both gateway and browser transports, because the HTML can contain
a Mapbox public browser token. No app HTML is stored in workspaces or on disk.
The editor caches up to eight app documents for five minutes, keyed by
tool and server/approval context, and clears them when redrawing the conversation.

The [built-in Chat viewer](chat-server.md#built-in-hosting) loads each
published map afresh by opaque ID through the private relay. Only the
hosted `https://mcp.mapbox.com/mcp` server's `render_map_tool` can supply
that viewer. Root and the gateway both check this restriction. A visitor
task's grant cannot fetch app documents. Root registers a separate
short-lived viewer grant over the control pipe. This grant cannot call tools.
Only the gateway reads the configured MCP secret. It checks tool results,
resources and map responses for credentials. At open it verifies the live
tool fingerprint and resolves the saved `mapboxRender` payload, including
deferred GeoJSON and route or search inputs. Only root can supply the
snapshot. The gateway builds each Directions or Search request itself.
The installed map renderer draws the returned data using Leaflet 1.9.4.

The Chat viewer keeps the conversation mounted while `viewer.js` shows
one selected reply in a separate pane. `maps.js` leaves the launch button
in the transcript and puts controls, attribution and the sandboxed map
frame in the pane. Switching replies aborts the outstanding requests,
closes the private message port and removes the previous frame. The host
accepts a map ID and draws it using installed code. Replies cannot supply
HTML or a frame URL.

The temporary viewer proxy session permits the approved MCP host and
`api.mapbox.com`. Tile sessions permit only `api.mapbox.com`. These
provider grants leave the workflow's task allowlist unchanged. Each tile
uses the same publication and approval checks as the open, without an
MCP resource fetch. The gateway accepts a fixed style and bounded tile
coordinates, rejects redirects and returns only a bounded PNG or JPEG
as an image data URL. Map requests and replies omit private payloads
from logs. Upstream URLs, headers and errors stay inside the gateway.

Root binds interactive visitor grants to the built-in chat ID. The
gateway counts MCP calls across these grants in a sliding minute, with
limits of 40 calls per chat, eight render or static image calls per chat,
and 240 total per project. Replacing a sandbox preserves the counts.
The gateway process owns this state. The built-in server applies separate
[map and tile limits](chat-server.md#built-in-hosting).

The direct editor app lives in an opaque-origin iframe with `sandbox="allow-scripts"`, no
same-origin privilege, and a host-supplied CSP allowing only Mapbox's API and
events origins, inline application code/styles and blob workers. It gets no
editor token. The bridge accepts messages only from that iframe, supports
MCP Apps initialization, tool-result delivery, bounded resizing, user-activated
fullscreen requests and reads
of the saved resource snapshot. Tool calls, navigation and other requests are
refused. Closing a panel or leaving the conversation removes its frame and
message listener. Browser tile/API traffic is outside the container's egress
proxy; custom API origins and arbitrary MCP apps are not supported. Uncaptured
place-photo reads fail explicitly. The app document is fetched again after
cache expiry or reload; saved map data does not depend on temporary MCP refs.

The browser delivery boundary omits an exactly empty `exclude` string from
directions `selfFetch` parameters: the directions tool accepts that value as
no exclusions, while the app validator requires the field to be absent.
This normalization applies to both inline `mapboxRender` data and JSON resource
responses, including saved conversations, without modifying stored snapshots.
Nonempty exclusions and other tools' parameters are preserved.

The sidebar's **Open chat …** dialog and the Chat server channel page
share the controls for remote access and visitor sign-in. The editor receives invite codes
and built-in chat launch and sign-in links
without transcript or transport logging. For `chat_signin`, the supervisor
accepts only 24, 48 or 72 as integer `link_hours` values and defaults to 24.
The container stores the code's hash and expiry at issuance. Each redemption
starts a separate 24-hour session. A new code replaces the previous one for that account.
`revoke_chat_signin` removes the code and all sessions for that account over
the container's control pipe, independently of saved memory.
Each control command waits for a complete `ready` line. Docker can split
the acknowledgement across reads, which share one 15-second deadline.

**Remote chat providers.** `BuiltinChat` owns the visitor listener, the
choice to publish, and the lifetime of each grant. Its `SharingProvider`
accepts only the listener's loopback port and a hostname chosen from
configured state. The provider supplies an HTTPS origin. Local preview,
the chat container, sign-in and the relay work independently of the
provider. A permanent request must match the configured hostname and the
returned origin. Provider failure closes the listener without switching
to another address.

**Installing a sharing client.** When a supported client is missing, the
provider advertises its name and pinned `install_version`. The editor
requests `install_chat_client` only after the admin confirms the download.
Root checks that the client and version still match the offer. Installation
doesn't grant remote access. The editor resumes the requested action after
installation succeeds. Status checks, local chat, workflow settings and
visitor requests cannot trigger a download.

The Cloudflare provider prefers `cloudflared` on `PATH` or at `~/cloudflared`.
For managed installs it selects an official GitHub release asset for the
host OS and CPU. The wheel pins SHA-256 digests for the executable and
the macOS archive in `chat_serv/sharing/cloudflared.py`. Only a verified
binary replaces `~/.semagentic/bin/cloudflared`, atomically, with mode
`0700`. The provider verifies the cached file again after a change or a
restart. A missing or mismatched binary requires fresh consent. The cache
belongs to the host user across projects. No system service is registered.

Cloudflare handles anonymous quick tunnels and locally managed named
tunnels. `configure_chat` starts browser authorization in a private CLI
home. Only the initiating editor receives the unlogged link and setup ID.
`finish_chat_setup` creates a tunnel and requests a DNS route without
overwrite. The account certificate is discarded on success, failure,
cancel, timeout or shutdown. Only the hostname and individual tunnel
credential persist, under `~/.cloudflared/semagentic/` keyed by resolved
project path and instance ID. The run configuration maps one hostname to
the visitor port and rejects other hosts. Stopping preserves this binding.
`disconnect_chat` removes the local binding while stopped. The admin
retains control of remote DNS and tunnel deletion. No account credentials
reach the editor, workflow, container or export.

The channel page can prepare either tunnel while the workflow is stopped.
The listener holds the port and answers with HTTP 503 until the chat
container has accepted the public origin. Starting the workflow connects
that listener to the public visitor socket. While stopped, issuing or revoking
a sign-in uses the same container image for a single command on stdin,
without mounting sockets or starting the visitor service.

With memory on, the built-in server requires a signed-in session. The editor
keeps the connection choice, selected visitor and latest sign-in URL in tab
memory across workflow startup. **Open chat** uses a valid link for that
account and connection or opens the options dialog. The dialog passes
`local` or `remote` to `chat_signin`. The channel page requests only
`remote` links. Creating a remote link starts a tunnel with `publish_chat`
only when the server has no shared address. The editor waits for that
address before requesting the sign-in link. **Copy link** on either surface
uses the same URL. The two forms share the lifetime selection for the next
link. Each cached link keeps its original expiry. The channel page never offers a bare tunnel address
when sign-in is required.

For a temporary anonymous address, **Start sharing** sends the selected
`link_hours` (24 by default, 48 or 72) to `publish_chat`. The supervisor
sets `expires_at` once when the public URL becomes available. Reusing the
tunnel preserves that deadline. The listener rejects new connections at
expiry and triggers tunnel shutdown even before startup or with the editor
closed. Permanent addresses have no shared deadline. With memory on, only
sign-in codes carry this lifetime so one visitor's expiry leaves other
visitors connected.

For anonymous chat, the sidebar shortcut uses the shared address if available, otherwise the
local preview. **Open chat** beside **Local only** always opens that preview.
Before opening an existing link the editor checks `get_channel` for the
current server and tunnel. Opening a link never issues a new sign-in code
or starts a tunnel. Ending sharing invalidates the cached remote link and
leaves local links intact.

For channels that require stored credentials, the admin enters them
through the keychain secret dialog.
Root asks the gateway whether a known secret is stored (`secret_present`).
The workflow input picker receives a boolean, which says nothing about
whether a provider accepts the token. Built-in hosting needs no stored
channel token.

The server is the running instance of the authored workflow. The root process
serves the editor and owns the server lifecycle. Root starts the relay process
with the project, like the gateway, and calls its idempotent `start` again on
every accept. `start_server` configures the relay to use the channel selected
in the workflow. On `stop_server`, root sends an empty
channel configuration and revokes the relay's per-channel proxy grants. The
relay process and its unlocked store stay up while root serves the project. The relay's first frame is
`{"type": "keychain", "locked": ...}`, and `RelayProcess.start` reads it before
returning, so root knows the lock state of a relay it just started without
opening the store itself. The relay refuses to read a locked encrypted keyring
instead of invoking an interactive prompt on its protocol stdin, and
`start_server` refuses while either store is locked.
Stopping the server or shutting down root suspends every running conversation,
including those with passes in flight. Root suspends the conversations before
disconnecting the relay. `ConversationSupervisors` also freezes any conversation
that has waited the workflow's `idle_timeout_minutes` for its visitor. The
timeout is read from the
workflow snapshot the conversation's child runs, when the child starts, so a
workflow edited during a conversation changes neither the graph it runs nor
how long it waits. The setting is whole minutes from 1 to 60, and
`WorkflowSettings` refuses a fraction or a number outside that rather than
rounding or clamping it. The timer starts
only where a pass ends with nothing queued, so a running or queued pass is
never cut off. A new message and the expiring timer both take `_idle_lock`: the
message either reaches the old child or thaws the conversation once it has
frozen, never meets one half frozen.

**A frozen conversation is ended once it has stayed frozen too long.** A
visitor may leave without ending the chat. Without a timeout, the next
message could carry an indefinitely growing history into the model. Freezing
arms a second timer, for the workflow's
`suspended_timeout_minutes`, read from the same snapshot as the idle timeout
and held to whole minutes from 60 to 300 the same way.
When it expires, the conversation is ended as *End this chat* ends one: its
folder is kept, and a visitor's next message starts a new conversation in
a new folder. History offers *End this chat* for each open conversation.
It sends `end_workflow` with
the job id, and `ConversationSupervisors.end_job` looks up the channel and chat
that id names, since a channel job is named after its folder rather than its
chat. A message that thaws the conversation first
cancels it, under `_idle_lock` like the idle timer. The countdown runs from when
the conversation froze, which `conversation.json` records as `suspended`, so a
server restart re-arms it with only the time left, and ends at once a
conversation that is already past it. The countdown is cancelled while the
server is stopped and counts the stopped time when it restarts.

**A saved conversation is its whole folder.** A conversation with no child is
*saved*, either `frozen` (it carries on when its visitor next writes) or `ended`
(a closed conversation that takes no more messages). The page
and the user guide call `frozen` *suspended*. Both are stored the same way:
freezing and ending each stop the child and keep `conv/<id>/` whole, because a
conversation is everything its nodes made, files included, not only what was
said. The cutoff acts only with nothing running or queued, so the folder then
holds everything the conversation has: each node's workspace, with its
`history.json` written after every turn. No runtime keeps anything in its
process between calls (`bash` starts a process per call). Root always sends the
child `stop` with `forget: false`, which skips the `Session.forget()` an
ordinary stop runs; only `_trim` deletes what a conversation remembers. Root
writes two files of its own beside `mount/`, out of every sandbox's reach:
`conversation.json`, naming the channel, the chat and whether it is frozen or
ended, and `transcript.jsonl`, the events the History panel shows. A chat
id lives in the record, never in a path, because the platform chooses it. Root
reads the records back at start (`ConversationSupervisors.restore`), so every
saved conversation survives a restart. A folder with no readable record, such
as a run kept for audit, is not taken up.

**Thawing starts a child in the same folder.** `submit` finds the folder by the
conversation's job, waits for the freezing child to finish stopping so two
children never share a folder, copies in the authored workflow as it is now,
and deletes the mount of any node no longer in it. Each runtime reads its
node's `history.json` back when its session starts. A thawed conversation keeps
its job id, so it is one entry in History for as long as it is kept. A
child that died is restarted in its own folder the same way.

**Saved conversations are capped per workflow.** `max_saved_conversations` in
`WorkflowSettings`, default 64 and at most 256, counts every conversation with no child, frozen
and ended together. `_trim` runs after every freeze and end, and at `restore`,
and deletes the least recently active past the cap, folder and all, after its
last child has stopped. With audit mode on the folder is kept and only
`conversation.json` goes, so it is never listed or thawed again. A reset of the
project deletes every folder, so it waits for teardowns in flight first, and
root drops its saved records afterwards (`drop_saved`).

**Stopping a child is a handshake.** Root sends `stop`, and the child first
cancels the pass it is running, then tears its session down, keeping its nodes'
conversation history when the frame says `forget: false`. That teardown asks root to end the gateway grant and release the
proxy network, so it needs root's answers. The child runs it on its own thread,
and its stdin loop keeps delivering `root_response` frames meanwhile. Root keeps
its writer up until the child replies `stopped`, then closes the child's stdin,
and the child exits on that end of input. A child still running
`_STOP_TIMEOUT` (30 seconds) after `stop` is terminated.

**A stop cancels the running pass rather than waiting for it.** A conversation
is stopped because its visitor, or the workflow, wants it stopped, and a pass may
be a model reasoning for minutes. Without the cancel, the teardown waits for the
worker to finish the pass and root's timeout kills the child first. The runtime
cannot be asked to stop mid-turn, because it reads its input only between turns,
so `GraphRunner.cancel` kills the container of each node that is in a turn
(`SandboxBackend.cancel`, then `ContainerLauncher.kill`). It is `docker kill`, not
`docker stop`: the runtime is the container's first process and ignores SIGTERM,
so a stop always waits out its five seconds and then kills anyway. The worker reading that turn sees the runtime's output
end, the node fails with "the run was stopped", no node takes another turn, and
the pass ends. The cut-short turn is not remembered: a runtime writes its
conversation history when a turn ends. Earlier turns are already on disk. The cancel is sticky. A
session cancelled before its pass has made a runner cancels the runner when it
is made, so a pass queued behind the stop never starts.

**Root takes back what a child did not.** Every grant a child gets comes through
root's services: a gateway session, a proxy session, a proxy network.
`SupervisorProcess` records each one by session id, and drops it when the child
gives it back. When the child is gone, by `close()` or by dying on its own (a
conversation's next message closes a dead child before starting another),
root revokes whatever is still recorded. A child torn down in order leaves
nothing. One that was terminated or crashed would otherwise leave a live gateway
session, and the gateway would keep relaying a model stream that nobody reads.

**Schedules are run by root.** Choosing what runs next is policy, so it stays
outside every sandbox (architecture §1). `root/scheduler.py` holds one thread
that waits until the next schedule comes due, reads the wall clock again, and calls
`Scheduler.tick`. The thread never waits longer than a minute, because a
sleeping machine stops the monotonic clock a wait is measured on. `tick` makes
every decision from a time it is handed, so the tests drive it directly.
`root/recurrence.py` works out the next due time in the schedule's time zone
with `zoneinfo`. It lives in root rather than in `graph/`, because `graph/` is
copied into the sandbox image and nothing there starts a schedule. A schedule is
authored under the task it starts, in `NodeSpec.schedules`, as named fields:
`repeat`, `every`, `on`, `at` and `starting`.
Their shape is checked in `Schedule.from_data`, and each field is refused for a
repeat that does not use it, so a file says only what applies.
`GraphSpec.schedules()` lists them all, each naming its task. Root checks the
time zone when it arms a schedule, at **Start server**, and when the editor asks
for a preview, which sends the schedule as the editor holds it.

**Counting needs a start.** "Every 2 weeks" is not a set of matching dates the
way "every Monday" is: which Mondays count depends on where counting began. So a
schedule whose `every` is more than one carries `starting`, the first date that
may come due. Weeks are counted from the Monday of that date's week, and months
from its month. Hours are counted from `at` on that date, in wall-clock hours,
so an hourly schedule keeps the times of day the admin selected even when
a daylight-saving change shortens or lengthens one interval. A monthly schedule's day stops at the 28th, which every month
has, so a count never lands on a month that skips it.

**Time-zone labels show standard UTC offsets.** The browser supplies searchable
IANA names, and root's `time_zone_offsets` request returns their standard offsets
from the same `zoneinfo` database used to schedule runs: `utcoffset - dst`, in
minutes. The editor caches this metadata and prefixes labels with `UTC±HH:MM`;
it never stores the prefix in the workflow or treats it as a fixed scheduling
offset. Unknown zones and metadata request failures remain visible. Label
updates do not replace the input or move focus.

**A schedule starts a task's chain, apart from every conversation.**
`GraphSpec.chain(task)` is the scheduled task and every task joined to it by
edges, followed in either direction. `conversation_tasks()` is everything
outside every chain. The two parts share no edge by construction: an edge
between them would join them into one chain. That is what makes a chain's run
one each time it comes due rather than one per conversation, since no conversation's task
waits on a message from it or sends it one. `GraphSpec.problems` keeps a chain
able to run with nobody there. A scheduled task has no edge into it, because a
run hands it nothing but the schedule's text. No task in a chain is
`can_interact`, because a chain has no counterpart. A chain holds one scheduled
task, because each run starts fresh: a task joining two scheduled tasks
would wait in every run for the one whose schedule did not come due. A task holds
one schedule: a second would start the same chain, and a run that comes due
while the chain runs is skipped, so it would add only skipped runs. Schedule
names are unique across the workflow, because the scheduler's record is keyed by
name. The check that a workflow has an interactive task applies only to its
conversation part, so a workflow that is nothing but a chain is valid.

**Task grants apply to every run.** The supervisor resolves the same tool list
for a scheduled chain, a voice call, a typed conversation and a task test. Each
recipient of a scheduled event runs with its own grants. No turn waits for
the editor to approve a tool call.

**What the scheduler remembers is root's own file.** `.semagentic/schedules.json`
holds, per schedule, the time up to which its due times have been dealt with, its
last outcome, and its failures in a row. **Start server** arms the schedules,
**Stop server** and shutdown disarm them, and a save while the server is running
arms them again. Arming starts from the remembered time, so a run that came
due while nothing was armed is found by the next tick. If one came due within
`CATCH_UP_SECONDS` (an hour), the schedule runs once; otherwise it is recorded
as missed. A schedule switched off and back on starts from now. Three failed or
timed-out runs in a row stop a schedule until the page sends `resume_schedule`.

**A scheduled run is a conversation that ends with its pass.**
`ConversationSupervisors.run_scheduled` starts it on the `schedule` channel, in a
new folder under `conv/`. That channel records where the conversation came
from; it is never a workflow's input. So the transcript, the record, the images and the
trimming are the same as any conversation's. `_is_chat` keeps the relay out of
it: a `schedule` run is sent no notices and no replies. The pass names the
chain's scheduled task as `chain`, and the child's `Session.run_graph` hands the
runner that chain's tasks only. A conversation's pass names none, and its runner
gets `conversation_tasks()`. Without that split, the rule that a task with no
inputs takes one turn at the start would run the scheduled task in every
conversation. The scheduled task's first turn is the schedule's text, passed as
`opening`, because it has no input port to deliver it on. When the pass ends,
`_finish_scheduled` ends the conversation and works out the outcome from the
node results: `failed` when any task did not finish. When every task finished,
`_close_scheduled` publishes, and records `published` if a new version went
out and `unchanged` if no publishing folder differed from its current version.
A run still going after an hour is stopped as timed out. **Stop server** ends
a running scheduled run rather than freezing it, because the next run starts
afresh anyway.

**Each run starts empty, apart from what its chain published.** A run's tasks
start with empty workspaces and no conversation history, like any new conversation's. Runs are
as isolated from each other as two people's chats, except through the published
folders, which are what a chain chose to keep. `run_scheduled` refuses to start
a run of a chain while that chain's last run is going or still being published,
and the scheduler records that run as skipped. Runs of two chains may
overlap: they publish into different folders. A server that dies during a run
leaves that run's record frozen, and `restore` marks it ended.

**Root publishes, while no sandbox of the pass is working.** `root/published.py`
does all of it, and no supervisor does, because what is published serves every
conversation and a supervisor works for one. A task publishes when
`NodeSpec.publishes` is true: it is an agent whose `allowed_tools` names
`PublishFiles` (`PUBLISH_TOOL`). Publishing requires an explicit grant because the published files
are available across conversations.
Root stages `publishing/<task>/` in the
folder of each conversation or scheduled run that runs the task, in
`ConversationSupervisors._start`, before the child starts. It is mounted
read-write at `/publish`, and starts as a copy of the current version, so a task
can keep what it found from one pass to the next. Each conversation has its own,
because several conversations may run the same task at once.
`published/<task>/` holds the versions readers see.

The runtime registers `PublishFilesTool` (`runtime/tools/publish.py`) only when
the supervisor gave the node a `publish_dir`. The tool copies one file the node
can read into `/publish` under the file's own name. `WorkspacePath` lets the
file tools read `/publish` and refuses their writes there, so the tool is the
one way a model puts a file in it. `Bash` can still write the folder, since the
path check is a guardrail and not the boundary (architecture §2.2). Six constraints shape publishing.

- A reader never sees a half-written file, so the task writes in a folder
  readers cannot see, and a version goes out whole. `publish` copies the folder
  under a dot name and renames it into place.
- A pass publishes all of its tasks or none of them. A pass is the work one
  message starts. When any task in it fails, nothing is published and `refresh`
  puts each folder back to the current version. A folder that matches the
  current version publishes nothing, and `publish` returns only the tasks
  that put out a new version. Events are raised apart from this (see below).
- A sandbox already running must see a new version. A reader mounts the whole
  `published/<task>/` folder. A version is a folder in it, named by its UTC
  publish time, and `current` is a relative link to the newest. Replacing the
  link with `os.replace` is atomic, and the change shows through the existing
  mount. Replacing the mounted folder would not work: a bind mount keeps the
  folder it was made with. The version before the newest is kept for a reader
  partway through reading it. The same holds for `/publish` itself, whose
  sandbox keeps running between a conversation's passes: it is copied from and
  refilled in place, never moved.
- No sandbox may still be writing a folder when it is copied. A conversation
  publishes in `_finish_pass` when its child reports `pass_complete`, before
  `_run` starts its next pass, when every node's turn has ended.
  `_close_scheduled` publishes a scheduled run after `_stop_child` has stopped
  the chain's containers. The outcome reaches the scheduler only after that,
  and the chain counts as running until then.
- Conversations that publish one task take turns. `publish` and `refresh` take
  one lock, so versions go out one at a time, and the later replaces the
  earlier. `_refresh_publishers` brings a conversation's folders up to the
  current version before each pass, so it builds on the latest it could have
  seen. Two passes that overlap still lose the earlier one's changes; that is
  the cost of a task many chats write, and a background task, which never
  overlaps itself, does not pay it.
- Root follows no link a task left. Copies keep links as links, and removal
  does not follow links. A `current` that names anything but a version folder
  beside it counts as no version.

A scheduled run's folders are dropped with `discard` once it has published,
and a conversation's are staged afresh whenever its child starts, so nothing
left by a server that stopped is ever published.

**Every task raises every event, and nothing declares it.** `graph/events.py`
holds the events there are, in `EVENTS`. There is one: `finish_turn`, raised for
each task that took a turn in a pass that succeeded. A task that took several
turns in one pass raises it once, when the pass is over, because that is when
what the pass wrote is published. Declaring it would add nothing: who is woken
is decided by the listener's opt-in, and a declaration on the source could only
make a listener that is never woken.

**Using a task's files and listening to its events are separate grants.**
The shared artifact is primary: a conversation uses what a scheduled run
published whenever its own work calls for it, and an event only says that a new
version is there. `NodeSpec.uses_files_from` names the tasks whose files a task
reads. Each must be a task that publishes, and not the task itself.
The runner gives a reader `AgentConfig.published_dirs` from that list, and the
launcher mounts each at `/published/<task>`, read-only. Reading wakes nothing.
The published folder is written by model output, so it is hostile input for
every task that reads it (architecture §1.6), and granting it per task keeps
that visible the way an edge does. Each turn of a reader says when each folder
was last published, read from the `current` link's target, so the node can
tell whether what it read earlier is still the latest.

`NodeSpec.listens_to` holds the events a task listens to, as `EventRef`s
written `<task>:<event>`. Each must name an event there is, of a task there is,
and not the task's own. Listening grants nothing to read, and a listener that
reads the source's files names it in `uses_files_from` as well. A task in a
chain may neither use nor listen to a task in its own chain, because it would
read the last run's version while the run that replaces it is going; work
within a chain travels on its edges.

**Raising and delivering are apart.** `ConversationSupervisors` raises an
`Event` (source, name, time) for each task that ran in a pass, taken from the
pass result's node list (`_ran`): `finish_turn`, after a conversation's pass in
`_finish_pass`, or after a scheduled run in `_close_scheduled`, once what the
pass wrote is published. Publishing comes first, so a listener woken by a
publisher's `finish_turn` reads the version that pass put out. A failed pass
raises nothing, and nor does one whose files could not be published. It hands
the events to `on_events` on a thread of its own. `root/events.py`'s
`EventDelivery` decides who hears it, the same way for every event: an event
whose source is no longer in the authored workflow at delivery reaches nobody.
`GraphSpec.listeners(task, event)` gives the conversation tasks listening to
it; a background task that listens is not woken, because it runs only on its
schedule. Root's `event_targets` reads the active channel's
`channels/<channel>/chats.json`. `ChannelDriver` records each chat on
admission, including each built-in visitor chat. This list survives
conversation trimming. A visitor pressing **End this chat** or **Hang up** removes
that chat from delivery until it is admitted again. An empty list means
no listener runs. Delivery submits `event_message` with `wake` once for
each chat. The pass sends no seeds. It names the tasks in `wake`, and the runner
gives each a turn of its own (`openings`) whatever waits on its ports. The
turn's text names the event, its source and its time, and says what the event
means. Submitting thaws a frozen conversation and starts one for a chat that
has none, the same as a message would. A woken pass sends the chat none of the
notices meant for a person. It publishes like any pass but raises no events,
so two tasks that listen to each other cannot keep waking each other.

The Telegram plugin sends a reply's formatting as message entities, not as
MarkdownV2. `telegram_chunks` has `telegramify-markdown` convert the model's
Markdown to plain text plus entities, and split it to Telegram's 4096-unit
limit, which is counted in UTF-16 code units. With the formatting beside the
text rather than in it, nothing needs escaping, so no character the model wrote
can make Telegram refuse the message. The conversion is in the plugin because
it is Telegram's format; root and the rest of the relay pass Markdown through
unchanged.

**A channel that pushes holds a socket open.** Telegram is polled, so each
request is checked by the proxy. Discord and Slack push messages over a
WebSocket the relay dials. `relay/channel_ws.py` opens it: a `CONNECT` through the channel's
proxy URL with that channel's credentials, then TLS, then the upgrade request.
A plugin reaches it as `ChannelContext.websocket`, beside `http`. The proxy
checks the destination once, when the tunnel opens. Ending the channel's proxy
session afterwards does not cut a socket that is already open. What closes it is
the plugin's `stop`, which `Relay.configure` calls on every plugin before it
starts the new set. Root sends that `configure` before it ends the proxy grants.

**The Discord plugin takes direct messages, and server messages that mention
the bot.** Its gateway intents are `DIRECT_MESSAGES` and `GUILD_MESSAGES`, and
neither is privileged. Without the privileged `MESSAGE_CONTENT` intent Discord
sends the text of exactly those two kinds of message. With `GUILD_MESSAGES` the
bot is sent every message in every channel it can read, so `discord_message`
drops a server message unless the bot's own id is among its `mentions`. That
drop is in the plugin, before admission, so root does not send a refusal for
each message an uninvited member writes. A reply to the bot's message counts,
because Discord lists the author replied to among the mentions. The bot's
mention is taken out of the text, in a direct message as well as in a server.
`discord_message` also drops anything a bot wrote. Discord sends the bot its
own messages, and a refusal answered with a refusal would not end.

**A Discord conversation is a channel.** The conversation id is Discord's
channel id, for a direct message channel and a server channel alike. A direct
message channel holds one person. A server channel is one conversation shared
by everyone admitted who mentions the bot there. Admission is still by sender.
A server message carries its own id as `reply_to`, and `send` puts it on the
first chunk as a `message_reference`, so the answer is shown as a reply to the
message that asked.

**A plugin names its own conversations.** `InboundMessage.conversation_label`
is what the plugin calls the conversation a message is in. Root and the page
show it and never work a name out from the channel type, so a plugin chooses
what suits its provider without regard to any other. Each built-in plugin names
a one-person chat after the person, which is also the message's `sender_label`.
Telegram names a group by the `title` in the message's `chat`. Discord names a
server channel `#` and the channel's name. A `MESSAGE_CREATE` carries only the
channel id, so `DiscordChannel._channel_name` asks `GET /channels/{id}` and
remembers the answer for as long as the plugin runs. The gateway thread makes
that request, and it is also the thread that reads heartbeat acknowledgements,
so the request's timeout is kept well under the heartbeat interval. A name
Discord does not give is not remembered, and that message goes out with an
empty label. Root keeps the label a job already has when a message brings none.
The page shows the latest sender for a job that has never had one. `jobLabel`
in `app.js` writes the row: the name, then the latest message, with the sender
in front of the message when the name is not the sender's.

**Discord's session is kept in memory, not in a cursor.** The plugin keeps the
session id, the last sequence number and the resume URL Discord named. A
dropped connection resumes with them, and Discord replays what was missed. The
resume URL comes out of a payload and is then dialled, so `_resume_url` holds
it to `*.discord.gg`, as the channel's allowlist does. Nothing is checkpointed.
A message sent while the server is stopped is lost, where Telegram would hold
it for the next poll.

**A plugin can report its own connection state.** `ChannelContext.report`
sends a `channel_state` event. A plugin that sets `reports_state` starts as
`connecting`. Root saves each state and forwards it to the attached editor
so the channel list and detail page can update without a manual refresh.
Built-in chat checks its saved cursor with `wait=0` before long polling.
A successful reply establishes readiness even when no visitors have written.
A plugin without its own state reports is connected on startup. The Discord
plugin reports `connected` when Discord accepts the session, `degraded` while it
retries, and `failed` when Discord closes with a code that retrying cannot fix:
a rejected token, or intents the bot was not granted. It then stops. Discord
resets a bot's token after a thousand identifies in a day, so the retry delay
doubles to two minutes, which stays under that.

**Sending to Discord.** Discord renders Markdown, but not tables. So
`discord_markdown` first rewrites each table outside a code block as a code
block, with its columns padded to line up in a monospace font. It strips `**`,
`__` and backticks from the cells, because a code block does not render them,
and keeps a single `*`, which is as often a footnote mark. Then
`discord_chunks` sends the text as written, split to 2000 characters at line
breaks. A fenced code block
that crosses a split is closed in one message and reopened in the next. Every
message is sent with `allowed_mentions` empty, so nothing the model wrote can
ping a person, a role or everyone. `ChannelHttp` raises `ProviderStatusError`
for an HTTP error status, which carries the status and the `Retry-After`
seconds. The plugin waits out a rate limit of ten seconds or less once, and
fails the send otherwise, because the wait holds the relay's command loop.

**The Slack plugin speaks Socket Mode.** Each connection starts with
`auth.test` on the bot token, which also gives the bot's user id, then
`apps.connections.open` on the app-level token, which names a one-time `wss`
URL. The URL comes out of a payload and is then dialled, so `_socket_url` holds
it to `*.slack.com`, as the channel's allowlist does. Every envelope that
carries an `envelope_id` is acknowledged before it is acted on, whatever its
type, or Slack sends it again. A `disconnect` ends the connection and the plugin
opens a new one. Slack does this to every connection every few hours. A
`disconnect` with reason `link_disabled` means Socket Mode was turned off for
the app, and the plugin reports `failed` and stops. So does a token error from
either call, such as `invalid_auth` or `not_allowed_token_type`, which
retrying cannot fix. Nothing is checkpointed.

**Slack sends no heartbeat, so the plugin pings.** Discord's protocol has its
own heartbeat and acknowledgement. Slack's has none, so a connection that died
without a close would leave the reader blocked. `WebSocketConnection` records
`last_frame_at` for every frame it reads, control frames included, and has
`send_ping`. `ChannelSocket` exposes them as `ping()` and `quiet_seconds`. The
Slack plugin pings every 20 seconds and closes a connection that has sent
nothing for 60. Name lookups run on the reading thread with a 10-second timeout,
so a burst of them can close a live connection. That costs a reconnect and no
messages, because each envelope was acknowledged before the lookup.

**The Slack plugin takes direct messages, and channel messages that mention
the app.** The app subscribes to `message.im` and `app_mention`. `slack_message`
takes a `message` event only when its `channel_type` is `im`, so an admin who
also subscribes to channel messages does not get each mention twice. It drops
anything with a `subtype` (edits, deletions, joins) or a `bot_id`, and anything
the bot's own user wrote. It takes the bot's `<@U…>` mention out of the text and
undoes Slack's `&amp;`, `&lt;` and `&gt;` escapes. The conversation id is the
Slack channel id, for a direct message and a channel alike. The message id is
the message's `ts`. `reply_to` is a thread's `ts`: for a mention, the thread it
was written in or a new thread under it; for a direct message, its thread if it
has one. `send` puts every chunk and every image in that thread. Names come
from `users.info` and `conversations.info`, remembered as Discord's are, and
missing when the app lacks the scope to ask.

**Sending to Slack.** Each chunk goes to `chat.postMessage` as a `markdown`
block, which renders standard Markdown, tables included, so nothing is
rewritten. The same text goes in `text` for notifications. `slack_chunks` splits
at Slack's 12,000-character limit for markdown blocks with `discord_chunks`, so
a code block crossing a split is closed and reopened the same way. Slack has no
`allowed_mentions`. `slack_markdown` instead puts a zero-width space after the
`<` of `<@U…>`, `<!here>`, `<!channel>`, `<!everyone>` and `<!subteam^…>`, so
nothing the model wrote can notify anyone. The pattern is that narrow so
`<!DOCTYPE` and other code are left as written.

**The chat server can run with the project or on the owner's site.**
[Built-in hosting](chat-server.md#built-in-hosting) starts a restricted
container with the workflow. **Open chat** launches the Chat viewer.
The relay polls either host through `ChannelContext.http`.
A built-in server receives HTTP over a project-private Unix socket with no
egress grant. The external server receives HTTPS through the channel proxy.
`relay/plugins/chat_server.py` validates both responses. The built-in chat
IDs and memory accounts have separate prefixes outside the external
protocol's accepted alphabet. Separate directories hold each host's cursor,
pending invitations and event subscribers. The relay starts at zero for
a new built-in queue. The relay asks `relay/messages` for visitors' messages
from every chat after its cursor, and posts each reply to `relay/replies` under
the chat id its question came with. The chat id is both `conversation` and
`sender`, so root keeps one active conversation per visitor's chat and admits by it.

**A web visitor can end their own conversation without losing admission.** The
chat server uses the visitor's cookie to find the chat and writes an end
marker into the ordered message stream. The relay passes it on as `chat_end`,
not as model input. Root ends the conversation and removes the chat from event
delivery until it next admits a message there. Root checks that list again
before waking listeners, in case the chat ended after an event picked its
targets. The cookie and chat id stay the same, so the next conversation starts
fresh without requiring another invite.

**External chat hosting grants the relay one host.** `ChannelSpec.service_url` is the
chat server's base address. The relay reaches the chat server through its proxy
identity, as every channel reaches its provider. So `check_service_url` takes
HTTPS on port 443 only, because the managed proxy's `CONNECT` reaches no other
port, and refuses `localhost` and loopback addresses, because the proxy runs in
a container where they are the container's own. It also refuses a user name,
query or fragment, because the endpoints' paths are added to the address and
the token travels in a header. `ChannelSpec.from_dict` derives
`provider_hosts` from the address and ignores any list stored beside it, so the
proxy grant always names exactly the chat server the relay talks to. A chat server channel is
stored before its address is set, by `ensure_channel`, so an empty host list is
possible, and an empty list lets a proxy session reach any host
(`host_allowed`). Three things keep that from mattering: `channel_problems`
refuses to start an external chat server channel with no address,
`_relay_proxies` registers no grant at all for a spec with no hosts, and the
plugin's `start` refuses without an address. The address is refused while the
server runs, as a credential change is, because it decides the grant.

**Both hosting modes require a [matching major version](chat-server.md#versions).**
In `semagentic/__init__.py`, `CHAT_PROTOCOL_VERSION` takes its value from
`__version__`. The relay sends the full version in the `Semagentic-Chat-Server`
header. The server fills in the browser script's header when it serves the
script. A missing or malformed header on a shared JSON route returns HTTP
400 with `version`. A different major number returns HTTP 400 with
`incompatible_version`. The shared routes include the server's full
`version` in JSON responses, even on errors. Before accepting a poll or
reply acknowledgment, the relay rejects a missing or malformed version
(`plugins.chat_server.no_version`) or a different major number
(`plugins.chat_server.incompatible_version`).

**The chat server channel's cursor is a message id of one chat server.** The first external request
carries no `after`, and the chat server answers with `latest` alone, so a new
install is not handed the store's old chats. After that the plugin checkpoints
each message's id as it hands it on, and root stores it as for Telegram.
Changing the address or the token name clears the channel's state, cursor
included, because another chat server's ids would skip its messages.
A `latest` lower than the cursor means the chat server's ids went back, which its
rules forbid. The plugin reports `failed` with `ProviderRefused` rather than
starting over, because it cannot tell a new database, whose every message is
unread, from a restored backup, whose messages were answered once already. So
do a refused token, an address with nothing at it, a 400, an unknown protocol
version and an answer whose shape is wrong. Anything else is retried as
`degraded`, waiting from one second, doubling to thirty, or for the chat server's
`Retry-After` up to a minute. An answer that arrives after the plugin was
stopped is not handed on; the next start asks again from the stored cursor.

**The chat server is code nobody has reviewed, so its answers are
bounded.** `ChannelHttp.request` takes `max_bytes`, and the plugin passes a
mebibyte: a longer answer is read no further. The plugin uses at most 100
messages of an answer, and asks again at once when it got that many. A message
id is digits, a chat id is 1 to 128 letters, digits, `_`, `:` or `-`, and a
message that breaks either is dropped and logged; its id is still read past.
A name is cut to 120 characters with control characters removed. The text is
passed on whole, for root to refuse past `channel_message_max_chars`, because a
shortened question can mean something else. A reply is sent in pieces of at
most 16,000 characters, each under its own `reply_id`, and a piece sent again
after no answer keeps its id, so the chat server writes it once. A reply's images
follow its text, each posted as a reply of its own with its own `reply_id`, so
one request carries at most one image of root's ten-MiB limit. The plugin
sends only the types in `IMAGE_EXTENSIONS`, checked again because the chat server
serves the image under the type it is told, and cuts `alt` to 1,000
characters. `check_channel_rendering` restricts external Chat server
hosting to `static`. Built-in hosting can also deliver typed Mapbox
references when the admin selects interactive rendering.

For built-in hosting, root uses the same single open input as
`ChannelDriver` to identify the interactive task at startup. The Chat viewer
gets the task name from its session and labels replies as it renders
them. The message store and relay keep the `agent` role.

Root maps the interactive task's events to a [temporary status](chat-server.md#built-in-hosting)
for the active visitor request or call. The viewer receives only a short
label, which can include the MCP server name. History keeps the full
workflow events, including thinking text, tool arguments and results.

**Max concurrent chats** sets `ChannelSpec.max_open_chats` to a whole number
from 1 to 1,000. All relay channels share `DEFAULT_MAX_OPEN_CHATS` (100).
Channel configs and project files omit the default. An omitted limit or a
legacy integer zero loads as 100.

`ChannelDriver` checks the limit after admission and before submitting.
`_over_cap` lets messages through to existing chats so nobody is cut off
mid-conversation. For a new chat it compares the limit with
`ConversationSupervisors.open_chats(channel)`, the number of conversations on
that channel with a child running. A frozen conversation has no child,
so a chat stops counting when it goes idle. The check runs on the relay's event
thread, and an event woken in a chat meanwhile is not admitted through it, so
the count can pass the cap by the chats an event started.

**The two hosting modes share a protocol and a store.** The wheel includes
`chat_serv/`. Its package initializer imports only the protocol version
from `semagentic`. The relay uses the HTTP protocol and never
imports the server. Both hosting modes run the same `core/` API and serve
`shared/semagentic-chat.js` at the same path under their respective prefixes.

Root owns one built-in service per served project. `root/chat/hosting.py`
manages its container, visitor listener and private relay connection,
and `root/chat/preview.py` handles the editor preview. `root/chat/sharing.py`
chooses a `SharingProvider` and scopes its credentials by project path and
instance ID outside the project. The provider manages the hostname and
tunnel. It receives only the visitor port. A conversation ending leaves
the service available to other visitors.

The [website ZIP](../../chat_serv/README.md) is built from an explicit
file list in `sh/build/chat_server.py`. The builder writes the protocol
version directly into the ZIP's `chat_serv/__init__.py` so the website
needs only Python with SQLite. The ZIP includes the external service,
protocol, store, browser script, demo and quick tunnel helper. The managed
server, viewer, permanent sharing provider and project code stay on the
Semagentic side. The website owner can replace the extracted folder while
keeping the database and the relay's position.

The store preserves message IDs through SQLite. `AUTOINCREMENT` never
reuses an id, `latest` comes from `sqlite_sequence` so it survives deletion,
and every write takes the database's write lock first (`BEGIN IMMEDIATE`), so
no row becomes visible after a higher id was returned, across processes too.
A visitor's cookie is stored hashed and maps to a chat id that is a different
random value, so a chat id seen in the install's records opens nothing. The
chat server is told its public HTTPS address (`--public-url`), checked by the
install's own rule, and reports the chat server address made from it.
`serve --demo` without one starts a Cloudflare quick tunnel (`chat_serv/sharing/tunnel.py`)
and uses its address, so a copy on a developer's machine is reached through
the egress proxy at a public address, as a real site is. The
chat page builds every element itself and never parses the workflow's text as
HTML. An image reply's bytes are kept in its row, and listing a chat never
reads them. The chat server takes PNG, JPEG, WebP and GIF only, never SVG, and
refuses bytes that are not the type named, because it serves them under that
type with `nosniff`. `visitor/images/<id>` is the one endpoint without the
version header, because an `<img>` cannot send one. It only reads, and only
an image in the cookie's own chat, and the cookie is `SameSite=Lax`, so
another site's page cannot load it as the visitor.

**Root maintains History for every channel and scheduled run.**
`ConversationSupervisors` keeps one record per conversation, called a job in
the code and the protocol, with its transcript, status, times and
`last_active`. History lists a chat by its latest message, the sender
and the name the plugin gave the conversation. Every
change is sent as a `job` frame through `Dispatcher.send_job_event`, with a
per-job `seq` the client uses to drop anything older than what it has, and a
list-wide `revision` it compares against a `list_jobs` snapshot. Updates leave
under `_jobs_lock`, so a job's frames go out in the order they were made. A
job's id names it for its whole life. Root names each channel job
`<channel>:<folder>` after the folder it keeps
through every freeze and thaw. Its audit log is named after the same folder.
Ending a conversation marks its job `ended`; freezing one marks it `frozen`.
Either stays as a saved conversation until `_trim` removes it, which is sent as
a `removed` frame, and either comes back from its folder after a restart.

**The page keeps no copy.** Root is the one record of every conversation, so
each attached editor sees the same list. On connect the editor asks for
`list_jobs`, and `restoreJobs` takes it up. The page retains updates that arrived after
the snapshot was taken. `seq` and `revision` number root's
updates since it started, and a restarted root counts again from zero, so the
page clears what it knew of them on every connect. It also removes the
localStorage key `semagentic.workflowJobs`, which it does not write: whatever a
browser holds there is a copy of conversations root keeps itself.

The editor receives transcript updates through job frames, including
`pass_complete`. The served editor refuses direct `run_graph` requests
so that workflow input goes through the configured channel's admission
checks. The standalone supervisor still accepts graph passes. The editor
can run a single task in **Test** independently of the workflow server.

Root acknowledges admitted channel input
or queueing immediately and sends a no-reply notice only when a pass completes
without an outward `output`; those transport messages are not model-authored
content. The node's authored prompt still decides how it should answer and
whether to use tools. No wall-time limit is enforced by these messages:
canceling a timed-out child supervisor would require a separate deadline and
termination policy for an in-flight graph pass.

The **transcript** is the seam's, not the session's, and the reason is the same
one: it is a record of frames sent to clients, in the shape a client reads them
back. It survives connections because `Dispatcher` is process-lifetime, not
per-connection — `attach` is called once per connection and none of them owns
anything there.

**The page is an authoring tool, so the graph is something a client writes.**
`workflow.js` holds the workflow being edited and every panel that draws it;
its fields are `NodeSpec`'s fields, so writing one out is a rename rather than
a translation. `app.js` holds the connection and the one tab that uses it.

**The unit a client authors is the graph, so it is the unit it saves.** A graph
of one node is still a graph, and a change to one node of twenty is still a
changed graph — so `load_graph` and `save_graph` carry all of it, and
`check_graph` says what is wrong with what is on disk. Each is one line of `Dispatcher._dispatch` — routing is what belongs
there, because that is where a client's requests are read; the same reason
`unlock` is routed there without the keychain belonging to a session either. A
node-level pair beside them would be a second way to write the same files, and
the two could disagree: `save_node` would have to add the name to the graph
file, which is the graph file making a claim nobody asked it to make.

**The editor's check is the server's.** `save_graph` returns `problems`, the
`GraphSpec.problems` of the graph it wrote, and the editor saves every few
seconds after an edit, so what **Start server** would refuse shows up while the
admin makes it. The editor asks `check_graph` when it loads the workflow
and after changes to sources or the Chat server's memory permission. These
can affect validation without changing the workflow file. None of the rules is copied into `workflow.js`:
a second copy could disagree with the one that decides whether the workflow
runs. Its count is on the sidebar's **Errors** row, which opens the list.

**A problem is a sentence and a code.** `GraphSpec.problems` returns
`graph/problems.py`'s `Problem`, a `str` whose value is the sentence written for
the command line and the files, with a `code` naming its kind and `params`
holding the values in it. Being a `str` is what lets every caller that joins,
logs or compares problems keep doing so. `check_graph`, `save_graph` and a
refused `start_server` send `problem_details` beside `problems`, and the
editor's `web/messages.js` says each in the editor's terms by its code, naming
tasks by their display names, with the sentence in its tooltip. The editor never
reads the sentence to find out what kind of problem it is, so the server's
wording can change freely. A new check needs a code and an entry in
`PROBLEM_MESSAGES`; `tests/test_messages_ui.js` reads the codes out of
`spec.py` and fails on one without a message.

**Every error names where it was raised.** `EigenError` takes a `code`, such
as `secrets.keychain_locked`, and every raise in the package passes one except
a tool's: `ToolError` and `SandboxError` go back to the model as tool results
and never reach a person. An error reply carries `code` beside `error`, and an
error rebuilt from a reply takes the reply's code with `reply_code`, as one that
wraps another takes its code with `error_code`. That is what keeps the code
intact across the runtime, the gateway, the supervisor and root, each of which
only sees the others' text. A task that fails during a turn reports its code on
`agent_finished`. `tests/test_error_codes.py` reads every raise in the package
and fails on one with no code, or with a code that is neither a literal nor
passed on. It also fails on an error reply written out without `code`, and on a
call to `send_error`, `_fatal` or `_emit_fatal` that does not name one, which
all three require. `tests/test_messages_ui.js` fails on a page script that shows
an error's message without `errorText`.

On the page, `ProtocolError.fromReply` is the one place a server's reply
becomes an error, marked as the server's and keeping its code. A
`ProtocolError` the page makes itself, for a connection it could not open or
lost, is not marked. `errorText` is how every place that shows an error says it. A code with an entry in
`ERROR_MESSAGES` is said that way. Any other is the server's sentence prefixed
`Server error:` and followed by its code, so a person can report it and it can
be given a message later. An error the page raised itself is not the server's
and is shown as its sentence, given a capital letter and a full stop by
`friendlyError`.

**A prompt is why these verbs carry one at all.** A node's prompt is not a
setting a client may send: it lives in a file the node's workspace is built
from, so a client that could only send a config could test a model but never the
*agent* on screen. The Test tab therefore saves the graph — writing
`nodes/<name>.json` and `prompts/<name>.md` for every node in it — and then
calls `start_session` on the task being tested. Every node is checked first with
the same `problems()` every other reader applies, which is why an agent node
with no prompt is refused there rather than at the far end of a start that half
happened.

**A graph is authored; a session is run.** The two are different lifetimes, and
the write is split along that line rather than kept wherever the verb happens to
arrive. `graph.spec.write_graph` is the other half of `load_graph` and sits
beside it, and `write_node` — the two files of one node, paired by name, the
prompt carried on the spec because that is where `load_node` puts it — is what
it writes each node with. All of them are handed their paths, like everything
else in that module, because where the install keeps its files is the
supervisor's to know and never the sandbox's. `write_node` refuses a spec that
has `problems()` *before* joining a name onto a path, which is the whole
traversal defence: a name is a filename and a folder name here, so one that is
not a node name never reaches the filesystem.

**What a client is handed back is what it may send again.** `NodeSpec` and
`GraphSpec` each carry a `from_authored`/`to_authored` pair beside the
`from_dict`/`to_dict` that reads and writes a spec *file*, and `load_graph`
answers in exactly the shape `save_graph` takes. An editor that opens the graph,
changes one field and saves it therefore writes back the graph it opened, and
the round trip is what the tests assert rather than the two ends agreeing
separately. It is not `GraphSpec.describe`, which is what `check_graph` reports:
that says what is in the graph and whether it will run, for a client that wants
to know; the authored form is every node whole, for one that is about to change
them.

**Everything about what a graph is stays in `graph/`, including the shape one
arrives in.** A graph is a graph however it arrived, and a second place that
knows a prompt is not a key of a spec is a second place to keep in step — so the
package that owns `load_graph` owns `write_graph`, and the refusals a client
meets are the ones every other reader of these files meets.
`supervisor.workspace` adds only what the graph package cannot know — where
the project is — resolved for reading and writing by the same `graph_paths`,
so a save and a read cannot disagree about the folders.

**Removing a node is an explicit operation.** `delete_node` removes the node's
definition, edges, and task references from `workflow.yaml`. Root checks for
active index builds, then moves the task's sources and index directory aside.
If the workflow save fails, both folders are restored. A successful save clears
both folders so new tasks with the same name start with empty sources.

Its **workspace is reported and left**. `mount/<name>/` is what the node did
rather than what it was, and removing a definition is not a reason to throw away
a repository it cloned. There is no matching `add_node`: a node that does not
exist yet appears in the next `save_graph`, so adding one is already expressed,
and a second verb that wrote a node would be a second place that knows what a
node's two files are.

**Renaming one is the other edit a save cannot express.** A node's name is its
identity, and two things are keyed by it: the entry in `workflow.yaml` that both
ends of every edge name, and `mount/<name>/`, which holds whatever the node kept
between runs. A save can express the first — a client can send the graph with the
node renamed and the edges rewritten — and cannot express the second, so a save
alone would leave a renamed node running against an empty workspace beside its
own. `rename_node` moves both.

Everything that can refuse it is checked before anything is written, because
there is no one operation that moves a document and a directory together: a name
the graph already uses, or a mount folder already standing where this one is
going, stops the rename rather than half-completing it. The second is a real
case rather than a defensive one — `delete_node` leaves a workspace behind — so a
name free in the graph is not on its own proof the folder is free too, and
renaming into it would hand the node another node's state.

**Resetting the project is the opposite act, and is not an edit to a
graph.** `reset_project` deletes everything semagentic keeps in the project
folder. Under `<project>/.semagentic` that is each node's workspace and what it
wrote there, the conversation directories, the logs and channel state. At the
top of the project it is `workflow.yaml`, `docs/`, prepared task folders
under `code/`, and `system/` with the project's settings and model ids. It then
writes an empty `workflow.yaml` and recreates `docs/` and the default model list.

Three things in the state folder survive it: `instance.json`, `serve.lock` and
the `.gitignore`. The instance id scopes the Docker resources of the server
doing the reset. The state folder itself survives because runtime paths
resolve against it. Credentials live in the OS user's shared store.

A file semagentic did not create also survives. `init` accepts a folder that
already holds a git repository or the admin's own files, so the reset deletes by
name — the entries above — and never walks the project folder.

The state folder is emptied before the authored files. A reset that stops on a
file it cannot delete has then not yet taken the workflow. The settings file is
one of the things deleted, so `reset_project` also drops the settings the
process holds, and the next reader loads the defaults.

Two folders come back at once: `proxy/` and `logs/proxy/`. The managed egress
proxy is server-lifetime and bind-mounts both, so `Root.reset_project` stops
it before the delete and starts it again after. Left running, it would write
its access log into a folder no directory entry points at. The restart writes a
fresh `squid.conf` and an empty session file, and the container opens a new
access log and cache log. Nothing from before the reset is in them.

It is **refused while a session is running**: that node's workspace is
bind-mounted into a live sandbox, and taking the files out from under it leaves
a container writing into a folder nothing will read. Ending the session is the
admin's to do, so the refusal says so rather than doing it for them. It is
**refused while the server is running** for the same kind of reason: the
relay's channels are armed against the workflow the reset would delete.

The page reloads what it holds once the reset answers: the graph, the system
settings and the remembered models. It holds the autosave off from the request
until that reload, because the tasks still on screen are a changed graph to the
autosave, and a save landing after the delete would write them back.

The client asks the admin to **type the word**, in **a dialog the page draws
itself**. A browser is free to suppress its own `confirm` and `prompt` — a page
in a sandboxed frame gets none at all, and one that has been told to stop making
dialogs gets none after the first — and a suppressed prompt answers "no"
silently, which from the admin's side is a button that does nothing. The button
that acts stays disabled until the field says the word, so nothing irreversible
is one stray press away.

**Saving writes the nodes first, then the file that names them, and checks every
node before writing any of it.** `load_graph` refuses a graph naming a node with
no spec beside it, so the order is what keeps the graph readable, and the
all-at-once check is what keeps half a graph off the disk when one node is
unwritable. What is wrong *between* nodes — an edge to a port no node has, a
cycle — is not refused: that is `problems()`'s to report, and an editor that
could not save until the graph was finished would be no editor. What the saved
graph names is what is in play, so a spec on disk the graph leaves out is out of
it.

**The page loads the graph at the door and saves it whole.** `load_graph` runs
on connect, before anything is drawn from it, because everything below is about
a node of it: a session found running is a view of one, and `?node=` names one.
`workflow.js` holds the two-way map — `graphIntoWorkflow` and
`workflowIntoGraph` — so the mapping lives with the model rather than with the
connection, and a task is a `NodeSpec` renamed rather than translated.

**Loaded once per page, not once per connection.** A reconnect runs the same
path, and a load that replaced the tasks on screen would throw away whatever was
typed since: a connection dropping is not a reason to lose an unsaved edit. What
a save then writes may be older than disk — but the alternative loses work the
admin can see, and this one loses nothing.

**A page that never read the graph may not replace it.** `save_graph` writes the
graph it is given, so `workflow.loaded` gates saving. **Start server** waits for
any outstanding autosave, then saves the current graph and pending Code edits
before asking root to start. The Code tab stays read-only until the workflow
stops, and root refuses graph saves that change the saved code bundles.

The **Errors** page lists the latest graph problems and failed editor operations.
The sidebar counts those same entries. An operation keeps its error visible
until it succeeds or is no longer needed.

**Two things a task holds that a spec has no place for.** Its display name goes
in `description`, the spec's one field for prose about a node — a node's own
name is `valid_node_name` and cannot hold "Draft the brief". The two are not
independent, though: **the node name follows the display name**, and `renameTask`
re-mints it and rewrites the dependencies and input port names that were derived
from the old one. Two things on disk are keyed by that name — the task's entry in
`workflow.yaml`, which both ends of every edge name, and `mount/<name>/`, which
holds what the task kept between runs — so once `task.saved` is true the rename
is the supervisor's `rename_node` to carry out, because the page cannot move a
folder. **The supervisor goes first and the page changes nothing until it has
answered**: `rename_node` refuses a name the graph already uses and a mount
folder already standing where this one is going, and a page that had rewired
itself before asking would be left holding edges naming a task no longer in it,
which the next autosave would write out as the graph. Its icon and colour
are *derived* from the node name rather than stored: a look is not something the
admin authors, so hashing the name is what makes a task recognisable across a
reload without inventing a key in the spec to keep in step.

**The wiring determines a task's ports.** The editor records a dependency
as the upstream task and the connection label. `GraphSpec.derive_ports`
combines the ports implied by these edges with each task's open ports.
The interactive task exposes `input` and `output` to the selected channel.
`ChannelDriver` routes a message to the open input, and the relay delivers
what the task emits on its open output. A scheduled run starts with its
scheduled task and needs no message from a visitor.

**A node the graph does not hold is never written.** The load brings back every
node in the graph, prompt and config included, so all of those are the page's to
edit — including the one `?node=` opened it on. What is left is the single agent
an interactive session runs, which the supervisor builds rather than reads and
which no graph names: it is drawn as a task, marked as not the page's, and left
out of every save. Sending it would put a node in the graph the admin never
authored.

**What the Agent tab sets is `AgentConfig`, spelled its way.** `nodeSpec` writes
`model`, `base_url`, `max_tokens`, `thinking`, `context_management` and
`allowed_tools` into the node's `config` block, which is the middle layer of the chain the supervisor
resolves before a session starts — so a key spelled differently here is a
setting that silently does nothing, and the page uses the dataclass's names
rather than its own.

**Two settings needed a switch the runtime did not have.** `thinking` is new:
the budget said *how much* a model may reason and nothing said *whether*, so a
node with no budget got the provider's own default — which for a reasoning model
is to reason. Off is therefore sent rather than omitted (`reasoning: {effort:
"none"}` on the Responses API, `thinking: {type: "disabled"}` on Anthropic
models that permit it). Opus 5.5 requires always-on adaptive thinking and rejects
an explicit off setting or a numeric budget. And the two
context modes were renamed from `auto`/`off` to `compaction`/`default`, which
they had always meant; `context_mode` reads the older spellings, and
`ContextManager` normalises in `__post_init__` rather than trusting its callers,
because every decision it makes is one comparison and an unrecognised mode would
read as "not compaction" and turn the policy off in silence.

**Temperature is gone from the page but not from the config.** The Responses API
rejects it on the models this is pointed at, so the control would offer a
setting that fails the request; the field stays for Anthropic and Ollama, which
take it, and a node that sets it by hand still gets it.

**A model id is typed, not picked, so the supervisor remembers.**
`Session._start_session` records the id the config chain ended on — what
actually ran, not what a client asked for — in `system/last_models.json`, and
`recent_models` hands the list to whichever client connects next. It is the
machine's list rather than a tab's, which is why it is not in browser storage:
the ids belong to the host the models run on. Noticed rather than configured,
which is what keeps it out of `settings.yaml`, and losing it costs one retyped
id. The picker shows the last three: it is the shortcut to what was just used,
not a history to read.

**The curated ids are the supervisor's too, and for a different reason.**
`list_known_models` answers `models.read_known_models()` — a hosted id, the
provider that serves it, and curated `context_window`, `max_output_tokens` and
`default_output_tokens` descriptors — plus the local engine names. Each
descriptor has a `value` and an `editable` flag: the recommended default is
editable, while the provider limits are read-only capabilities. It is answered
with no session, no keychain and no provider behind it: it is what the list
says a provider serves, not what an account can reach. The maximum is the UI
validation ceiling, the default is the initial response
budget, and the context window is runtime context-budget metadata. Selecting a
different curated model updates the response budget only when the current value
still matches the previous model's curated default. It is here rather than in
the page because it is knowledge about the providers the runtime routes to,
and every client that connects should offer the same list.

**A label is a name for people, and only the id is saved.** An entry's optional
`label` is what the page shows, and the wire form always carries one, the id
itself when the entry names none. The page writes the id into the task, so a
saved workflow still runs in a project whose list differs. The label is also
accepted as input, because someone who sees `kimi-k3` will type it, and
`kind_from_model` would send it to Ollama. `modelIdFor` resolves it in the page
and `known_model_id` in `_cfg_for`, the one path to a runtime, which has no list.

`cost_band` works out an entry's cost mark from its `cached_input_price`, against
two fixed limits. The ranges are the same for every provider, because people compare
models across providers. They are fixed rather than worked out from the list, so
adding or repricing one model does not move the marks of the others. The limits, 0.05
and 0.20, are round numbers near the points that split the list's prices into three
equal ratios. Prices span more than 100x, so equal-width ranges would put nearly every
model in the cheapest band. Prices are a guide, updated with the list. A voice model
has no cached rate to compare, so its entry sets `cost_band` by hand instead.

The list is data, in `<project>/system/known_models.yaml`, so adding a model
needs no code change. `semagentic/known_models.yaml` is the seed, shipped as
package data. `init` and a project reset copy it into the project, and a read
that finds no file copies it first, which covers projects made before the file
existed. The project file is re-read on each lookup, so an edit reaches the
next client and the next session without a restart. An unreadable file is an
empty list, and a picker entry with missing or non-positive limits is skipped.
For a shipped model id, omitted capability fields inherit the packaged
catalog. An explicit YAML null clears the inherited field. Entries marked
`kind: unlisted` supply capabilities for manually entered ids without
adding them to the picker. Only the supervisor reads these files.

A new task starts on the first OpenAI entry in the list that is not a voice model,
so the starting model follows the list's order. The supervisor picks it
(`models.new_task_model`) and sends it as `new_task_model` in `list_known_models`.
The editor does not pick it, because the browser's voice code must name no vendor
(`test_voice_neutral.py`). The editor writes a task's model into the node, so the runtime never has to know
this choice. A node saved without a model is different: it runs `AgentConfig.model`,
and the editor shows it with `DEFAULT_MODEL`, which must be the same id. That is
also what a new task falls back to before the list has loaded.

The browser refreshes its cached recent ids after every `pass_complete`,
including channel-driven passes, on job end or removal, and after
`stop_server` returns. Recording belongs to runtime startup, not shutdown:
stopping the server refreshes what the runtimes already persisted rather than
recording the editor's current selection as if it had run.

A hosted model's `thinking` entry gives the editor and runtime the same
capabilities. The supervisor resolves labels to ids and puts the selected
entry's capabilities in the session configuration. The runtime receives only
that resolved data, so it needs neither the project file nor a YAML parser.
The same config path applies capabilities when a running session changes models.

The editor shows the named `levels` while thinking is on, displays
`default_level` when available, and preserves incompatible saved settings
until the admin clears them. Choosing a level replaces a numeric budget.
`off_mode: between_tools` maps the zero budget to Claude's
`between_tools` mode. The shared request validator checks a level against
the selected entry and rejects a level paired with a budget. Adapters
translate a level to their own API field. An unset level or budget leaves
the choice to the provider.

The catalog updater reads `reasoning_options` from the exact provider's
model entry. It keeps provider-specific defaults and off modes when the
source omits them, and accepts a metadata file for provider-verified or
project-specific overrides.

**The history budget follows the model unless someone sets it.**
`max_history_chars` is unset by default, and unset means "size it from the
model's context window" with `history_chars_for()` in `context_manager.py`.
A hosted provider's `/models` does not report a context window, so
`Session._cfg_for` fills an unset budget from the known models list, which the runtime
image does not contain. A model the table does not know stays unset, and the
runtime sizes it from what the provider reports (vLLM's `max_model_len`),
falling back to `DEFAULT_HISTORY_CHARS`. A budget that is set is used as given:
the runtime does not raise it from metadata, so an admin can dial it down.
`list_known_models` carries the table's figure as an editable `history_chars`
descriptor, which the task editor shows. The page writes `max_history_chars`
only when the admin changes it, so a saved task keeps following its model.

**A local model's limits come from its server.** `local_model_info` takes a
local model id, its address and the task's output tokens. `models.local_model_info`
has the gateway fetch the server's `/models`, through `GatewayProcess.model_listing`,
a session of its own with no tools. A server on this machine is reached
directly; one elsewhere through a proxy identity allowed only its host, as an
MCP review is. `max_context_from_models` reads the window, the same parse the
runtime's `OpenAIProvider.get_model_max_context` uses. The answer is that
window, the same figure as the output limit, since a reply may use what the
prompt leaves of it, and the history budget the runtime will work out from the
window and the output tokens. The page asks when it shows a local model's task,
and again when its address or output tokens change, and shows the window and
the output limit read-only. An Ollama model is asked through `/api/show`
instead, a POST that `model_listing` sends when given a `body`. Its
`<family>.context_length` is the window, and its `thinking.values` become the
same `thinking` capability a curated entry carries: named levels, or a switch
when `false` is among them, or none for `[false]` alone or no list. A server that
is not running leaves them unknown, as does a bare Ollama tag, because the page
asks only for ids under an engine.

**An Ollama model runs at the window the history was sized for.** Ollama picks
a context size from GPU memory unless told, as small as 4k, and drops the start
of a prompt that does not fit, which is the system prompt and the tools. So the
Ollama adapter asks `/api/show` once per model, answers
`get_model_max_context` with that length, and sends it as `options.num_ctx` on
every request. The runtime's history budget and the server's context are then
the same number. The full length was chosen over the server's default because
Ollama advises it and at least 64k for agents; the cost is memory, which falls
on the admin's choice of model. A failed lookup sends no `num_ctx` and leaves the
budget at its default.

**Local models are curated nowhere, so what is offered is the engines.** What a
machine serves is whatever was pulled or loaded on it, which is thousands of
names; the part that can be listed is the prefix. So `LOCAL_ENGINES` in
`runtime/providers` is the same list twice over — the prefixes `kind_from_model`
routes, and what the editor's **Local model…** helper offers — and the client
composes `<engine>/<model>` from one of them and a typed name. `<none>` is that
helper's fourth choice and adds no prefix, which is how a bare `ollama pull` tag
and anything else the runtime routes by name are typed.

**The helper also asks where, under every engine.** A model id says which model
and cannot say which port, and one machine may serve several models on several
of them — so the address is a third control beside the id, and the two are
written to the node together: `model` and `base_url` are one decision. It is
under `<none>` as well as under a prefix, because `<none>` is one of the local
ways to name a model: a bare `ollama pull` tag is served here too. It is filled
in from the page default under every engine, `<none>` included — a bare id is a
local tag often enough that starting it empty would make the common case the one
that is typed out. Clearing it is the other answer, and the one a hosted id
typed under `<none>` needs: empty is unset, which is what leaves the provider on
its own address.

`syncBaseUrl` is the other path and covers only the menu. A row there is an id
with no address field. An engine-prefixed selection keeps the task's address
for the same engine or seeds one from the browser's preferences. A selection
without an engine prefix clears the task's address so the runtime uses the
provider default. Re-picking the current model preserves the current address.

Once set, the address is shown in a box under the model whenever the model is
served here — an id under an engine, or a bare id that has an address — and an
edit there writes the task's `base_url`. That box steps aside while the helper is
open, since the helper has its own.

The page seeds the address boxes from `localStorage`, using the last non-empty
address entered for that engine. `DEFAULT_LOCAL_BASE_URLS` supplies the initial
values. At runtime, the node uses the address saved in the graph or the default
for its model ID.

Three rules hold that helper together, and they are all the same rule: the
controls make *one* node between them. **Changing the engine clears the name and
resets the address**, because both belong to the engine being left — a carried
name composes `vllm/gpt-5.6-luna`, a carried port sends the new engine's id to
the old engine's server, and each is a value that looks typed and is wrong.
**It composes without redrawing**: moving between the controls is still
mid-edit, so a redraw would replace the one under the click that asked for it.
The node is written as it is typed and `Enter` is what closes the row.

**A client may forget an id and may not add one.** `forget_model` is the only
write, because a list of what ran fills with things nobody meant to keep — a
typo, something tried once — and what belongs in it is what actually ran. It
answers with the list that is left, so a client that removed one is not left
holding a different list from the next client to connect.

**`start_session` replaces the session that was running.** One supervisor holds
one session, and an editor moving between tasks starts one per task — so the
previous runtime is torn down rather than left holding a sandbox and a live
gateway grant, and the transcript goes with it. The transcript is what a client
attaching later is caught up from, and turns belonging to a node that is no
longer running are not a record of this session.

**The connection's state is reported in the chat and nowhere else.** `setState`
records it and `paintState` writes it beside **End this chat**, if a chat is
drawn; with none it writes nothing. A permanent dot in the sidebar was worse
than none: it read "connected" while there was nothing to be connected *for*,
and then disappeared at the moment a session made it worth reading. The states
that happen before a chat exists are not lost with it — connecting, a locked
keychain and a refused connection are the gate's, which is the one thing the
admin cannot get past, and a background save uses the save-status line. Each of those says
more than a word in a corner could.

The state is kept rather than only pushed, because the element showing it comes
and goes with the panel: a chat drawn after the last change has to be able to
ask what the state is instead of waiting for it to change again. That is why
`render` calls `paintState` last, after the redraw has decided whether there is
anywhere to paint.

**A redraw hands the admin back the field they were in.** The detail panel is
written as markup, so a redraw replaces every control in it — invisible while
the redraw is the click's own doing, and not when it is somebody else's. A
field commits when it is left, and the click that leaves it is the click that
puts the caret in the next control; the save's redraw then lands a round trip
later, on a panel the admin has already moved on in. `renderDetail` takes the
focused box and its selection before the panel goes and puts them back after,
by id, since the element itself did not survive. Only a box holds the focus
back: a button that lost it lost nothing visible, and returning it to
**Delete this task** would arm that button for the next Return. A control drawn
with the focus already claimed — the chat box does — keeps it, because that is
the later answer to where the admin is.

**A session's life is not the connection's life, and it is not the process's
either.** Closing the tab detaches; the session keeps running and the next page
attaches to it. `end_session` is what ends one: it tears the runtime down,
revokes the gateway grant and clears the transcript — the same three things
`start_session` does when it replaces a session — and then leaves the supervisor
serving. One supervisor holds one session at a time, so ending one has to leave
it able to start the next; an admin finished with a chat has not said they are
finished with the editor, and `shutdown` would have taken every authored task on
screen with it.

The page offers it as **End this chat**, a named button under the message box
rather than an icon in a row of icons, and red at rest rather than red on hover
— it is the one destructive control on the panel, and an outline that only turns
red under the pointer says so to somebody who has already reached it. It is
deliberately the only control there: a row that also offered leaving the view
and clearing the history read as three ways out of a chat, only one of which
ended anything.

**Starting a session with no node named runs a graph of one.** A chat with a
single agent is that agent as a node like any other — its own workspace, its
own prompt, its own sandbox. It is what the Test tab starts, and what
`?node=` attaches to in somebody's real graph.

**Two themes, one stylesheet, and no media query.** Every colour is a token, and
there are exactly two blocks of them: `:root` is dark and
`:root[data-theme="light"]` is light. `theme.js` writes a *resolved* theme into
that attribute — `light` or `dark`, never `system` — so the stylesheet never has
to ask what the system means. A `prefers-color-scheme` rule would work equally
well for the system case and would put the light palette in a second place,
which is the thing worth avoiding: a token added to one copy and forgotten in
the other is a colour that changes when the theme does.

It is loaded from `<head>`, before the stylesheet, and that is why it is its own
file rather than a few lines in `workflow.js`: a script at the end of the body
would let a light-theme user watch the page arrive dark and turn over. The
listener on `prefers-color-scheme` is what makes `System` mean *follow*, rather
than "whatever it was when this tab opened".

**The setting is the browser's, not the install's.** It goes in `localStorage`,
where losing it costs one click and a browser that refuses to store it still
draws. A theme is a fact about the room somebody is sitting in rather than about
the graph they are editing, so two tabs may honestly disagree and the supervisor
is not asked to arbitrate — unlike the model ids, which belong to the machine
the models run on.

**The two colour tables that are not in the stylesheet get reversed instead.**
A tool tag is one hue's deep end against its pale end; which of the two is the
background is the whole difference between the themes, so `toolSwatch` swaps
them rather than a second table existing to be kept in step. `theme.js` calls
`onThemeChange` when the theme actually changes, and the page redraws for those
tags alone — everything in the stylesheet has already followed the attribute.

**The page has no shell escape**, and that is a boundary rather than an
omission. A key like that would run a command on the machine the *client* is on;
for a page that machine is the browser, and the same key here could only mean
running commands on the supervisor's host, outside the sandbox that exists to contain
exactly that. The editor writes the model and tool grants to the workflow with
`save_graph`.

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

So the supervisor dates its replies. `Dispatcher._dated` puts its own reading
under `now` on every `result` frame — beside `id`, `rid` and `type`, as transport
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
* **No request of its own.** A probe would be a request like any other: root
  would give it a rid and the log would record it. Riding the replies adds
  nothing to either.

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
An MCP tool's description, shown on its server's page, is drawn by the same
renderer: it is a third party's text and often written in Markdown.

Rendering re-runs over the whole answer on each chunk rather than appending to
it, because Markdown is not decidable a chunk at a time — whether a line is a
list item, a table row, or still inside a fence depends on text that has not
arrived. The re-render is coalesced to one an animation frame, so the cost is
per frame rather than per token. Thinking output is not rendered: it is a
stream of reasoning rather than a document, and it is the one place where
appending is right.

**A chat panel is drawn afresh every time, and filled from the record.**
Switching to another tab of the editor replaces the panel, so the conversation
would otherwise look as though it had never happened while the supervisor was
holding all of it. Coming back therefore asks `attach` again — the same question
a new tab asks, answered from the same transcript, and not recorded, so asking
twice does not grow what is asked about. Nothing is kept in the page to redraw
from: a second copy of the record would be a second thing to keep in step with
the one the seam already keeps.

**A turn in flight keeps its nodes when that happens.** The view a turn streams
into holds the DOM nodes it is appending to, and a rebuilt panel has left those
detached — so the view is held on `session` rather than closed over by the call
that started it, and the replay hands the running turn the view it just drew
into. Without it the rest of an answer would arrive in a bubble nobody can see,
or open a second one under the first.

**The editor gets installation details when it connects.** The `attach`
reply includes the project and state folders and the running package's
`semagentic_version` for **System > Settings**. These values are available
before any task or workflow starts.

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

During a turn, the interrupt happens after the loop, where it also tells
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
the way an unhandled interrupt always would. The handlers stay installed until
`serve_clients` has finished shutting down, so an interrupt during shutdown
counts toward that third signal. It does not raise out of the shutdown partway.
Each shutdown step runs even if an earlier one raised; the failure is printed
and the next step runs. The egress proxy is closed last, and it is the step that
must not be skipped: its container and session networks belong to Docker, and
nothing else removes them once this process is gone. What a stop cannot do yet is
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
process that started them. Windows ignores the keyword, which is the right no-op —
it has no such job control, and the supervisor runs under WSL2 there anyway.

Nothing about killing them changes: the stop path still escalates to SIGTERM and
SIGKILL, and both still exit when the pipe from their parent reaches
end-of-file. What does change is that a `SIGKILL`ed supervisor no longer takes
them down with it — they exit on that end-of-file, but a container then depends
on `docker stop` never having run, which is what the session label and
reconcile-on-start in §3.6 are for.

**Loopback only, and refused otherwise.** The protocol carries no authentication.
`SupervisorListener` raises rather than binding a routable address, because doing
so would offer a session with the admin's agents and credentials to anything that
can route to the host. The machine boundary is crossed by an SSH tunnel, which
supplies the authentication and the encryption that §5.1 will eventually get from
TLS and a configured token. This is also how a Windows install is reached: the
server side runs inside a WSL2 distribution, since the runtime needs a Linux
container runtime.

**What the end of the input means is the transport's to say.** A client learns
its supervisor is gone by reading end-of-file, and `disconnect_reason()` is what
turns that into words: a child process has an exit code, and a server has an
address that stopped answering. Without it the client would be inspecting the
transport for a process handle that a socket does not have.

### A session outlives the clients watching it

A session belongs to the supervisor, not to the socket it is being watched
over. Closing a tab detaches a view and does nothing else: the runtime keeps
its history, a turn in flight runs to its end, and the next page attaches to
the same session and carries on. This is §5.2's "a conversation outlives the
clients watching it".

The alternative — a session that is the connection — cannot be made to work.
Whether a client is still there is not reliably knowable: a closed tab, a
dropped tunnel and a sleeping laptop are indistinguishable from a quiet admin,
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
taken over says so instead of going quiet.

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

Secrets are stored per OS user, keyed by the names in
`SECRET_NAMES` — `anthropic_api_key`, `openai_api_key`, `parallel_api_key`, `tavily_api_key`,
`brave_search_api_key`. `secret_name_from_env` and
`env_name_from_secret` map between those and the environment-style names used in
`.secrets.local`, which exists only as input to the import script.

**One store per OS user.** The gateway and relay each resolve the same default
backend under their OS account. Linux uses `semagentic.cfg` in the user's keyring
data directory. Other platforms use the service name `semagentic`. Linux
publishes a complete encrypted snapshot by atomic replacement, and workers
recheck their unlock when the file changes. Root never opens the store.
Channel settings can select named bot and app tokens with the role name as
their prefix. Exports omit those local selections.

### How the store is recognized

`default_secret_backend()` picks by platform, at import, and the choice is in code
rather than in the user's environment:

| Platform | Backend class | Store | Pinned? |
| --- | --- | --- | --- |
| Windows | `WindowsKeyringSecret` | Credential Manager (`WinVaultKeyring`) | Yes, unconditionally |
| Linux | `CryptFileKeyringSecret` | `keyrings.cryptfile` encrypted file | Yes |
| macOS, other | `KeyringSecret` | whatever `keyring` selects, which is the login Keychain | No |

The Windows row is reached only by a process running on Windows itself, which a
deployed install is not: the runtime starts in a container, and that needs a
Linux container runtime, so a Windows install lives inside a WSL2 distribution
and lands on the Linux row. The user guide documents the WSL2 path because that
is the one an admin deploys.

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
import time. This code neither sets it nor consults it: where an API key is
stored is not something the environment may decide, for the reason above — a key
written to one store and read from another reports a missing credential rather
than failing loudly. A caller that wants a different store passes one to
`configure_secret_backend()`, so the process writing the key is the one that
chose where it goes.

Both pinned backends resolve lazily. `default_secret_backend()` runs at import in
every process that imports the module, and resolving there would open — or create
— the user's store as a side effect of an import that may never read a secret.

`WindowsKeyringSecret` also overrides `_check_value`, because Credential Manager
caps a credential blob at 2560 bytes and keyring stores the password as UTF-16-LE.
Checking first turns an opaque Win32 error into a message naming the secret.

### Unlocking a passphrase-locked store

The encrypted file is locked with a passphrase, and the two processes that read
the keychain — the gateway, for model and tool keys, and the relay, for channel
tokens — run on pipes with no terminal to ask on. Each decrypts its own copy of
the store, so no secret value crosses a process boundary; only the passphrase
does, and only over their stdin pipes. The editor asks the admin for it.

1. The client asks the supervisor `needs_unlock` when it connects, and again
   before Start server.
2. The supervisor answers yes if the gateway's `secret_store_needs_passphrase()`
   says so, or if the relay last reported its store locked
   (`Dispatcher.keychain_locked`). The relay's half covers a relay restarted
   after the gateway was unlocked.
3. If the answer is yes, the client prompts, up to three attempts, and sends
   `unlock`.
4. The supervisor sends the passphrase to the gateway, which calls
   `unlock_secret_store(passphrase)` and so checks it. Only then is it written
   to the relay as an `unlock` frame, so a mistyped one never reaches the
   relay. Root then reconfigures the relay's channels, since a channel
   configured while the store was locked could not read its token. Neither the
   client nor the supervisor keeps a copy.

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
interactive run, and `serve --passphrase-file` covers a service-manager run.

**Reading many entries runs them on threads.** Each entry of the file has its
own salt, so each read derives a key with Argon2 (15 passes over 64 MiB, about
a third of a second). `get_secrets` reads every entry, and the Manage secrets
dialog calls it twice. `CryptFileKeyringSecret.get_each` therefore reads on up
to one thread per CPU, at most `MAX_PARALLEL_READS`. Argon2 releases the GIL, so
the reads run at the same time. It resolves the store and checks the key once,
before the threads start, and the threads do not resolve it again. A resolve
that finds the file changed can clear the key, and a read with no key reaches
the `getpass` prompt above. Other stores read one entry after another.

### Unlocking from a file

`serve --passphrase-file` is architecture §5.3's unattended start. Root reads
the passphrase from the file and runs the client's sequence itself, in
`unattended.unlock_with_file`: the gateway first, which checks it, then the
relay. It does this at startup, after both processes are up, and again on each
client connection, after the `start` calls that restart a gateway or relay
that died with its store locked. Nothing is read when neither store is locked.

Root reads the file each time rather than keeping the passphrase. The rule
that neither the client nor the supervisor keeps a copy is what keeps the key
to every secret out of the processes that read none, and a passphrase held in
root's memory for the life of the server would break it. The file is refused
when anyone but its owner may read it, because a store unlocked from a file is
only as safe as that file.

A passphrase that does not open the store stops the server at startup, before
it listens: a server that came up locked would silently break every node and
channel. Later, the same failure is printed and the store is left locked, so
the next client is asked as it always was. On a store that takes no
passphrase, such as the macOS Keychain, the option is refused, since the file
would be read and never used.

### Starting the server again after a restart

`start_server` and `stop_server` record the admin's choice in
`.semagentic/running.json` through `unattended.remember_running`. The browser
uses these methods, and root also accepts `start_workflow` and
`stop_workflow` as aliases. Root disarms schedules and stops admitting
messages at shutdown, leaving the record in place. At launch with
`serve --start`, `resume_server` starts the server if the record says it
was active. Root reports a locked store or workflow validation failure and
continues serving the editor with the server stopped.

The editor asks the admin to type `Bash` when granting it and collects any
outstanding confirmations for loaded tasks before sending `start_server`.
Root checks the saved workflow against the task names in `confirmed_bash`
and records only the tasks actually granted Bash in `running.json`. The
record stays local to the project. Both startup paths check those grants
and the approved MCP tool names before arming schedules or accepting input.
Workflow defaults and task exclusions apply to both checks. The editor
connection has admin privileges. Visitor connections cannot send these
requests.

`--status-file` reports the version, `server_running`, the channel, the count
of conversations with running containers, and the next scheduled time.
`workflow_running` is an alias for existing status readers.
`unattended.StatusWriter` writes the current snapshot every five seconds.
Root removes the file at shutdown.

### Writing secrets from the client

`tools/import_secrets_to_os_keychain.py` imports keys into the user's store.
The **Manage secrets** dialog in the editor (System → Danger zone) reads and
changes the same store from any running project.
Five verbs carry the whole of it — `secrets_status`, `needs_unlock`, `unlock`,
`get_secrets`, `set_secrets` — and none of them leaves a value or a passphrase behind in the
client or the supervisor: each is forwarded to the gateway exactly like `unlock`
already was, the one process that reads the store they land in or come from.

**Opening the dialog is itself a sequence, not one request**, because what it
has to do first depends on what is already true of the install:

1. `secrets_status` answers the built-in env names by group, whether the
  backend takes a passphrase, and whether any secret is present. The gateway
  does not read a locked store to determine presence.
2. `needs_unlock` asks the gateway whether the store is locked. When it is, or
  when an already-unlocked passphrase store holds secrets, the client prompts
  and sends `unlock` before requesting any values. A rejected passphrase
  leaves the dialog unopened.
3. `get_secrets` reads every built-in secret's actual value after that check,
  including for an empty store, and every custom secret the store holds. The
  dialog opens with those values rather than asking the admin to retype them.

The passphrase collected in step 2 is spent there and nowhere else — it proves
the admin may see and change what is already stored, and the dialog that opens
shows no passphrase field of its own, because that question has already been
answered before it drew anything.

**An install with nothing stored yet** opens blank fields without an upfront
prompt, provided there is no encrypted store file still requiring an unlock.

**A new project's first client checks the shared store.** Root records the
first attach in the project's `instance.json`
(`claim_first_attach`) and reports it once, as `first_attach` in the `attach`
reply. The page then asks `secrets_status` and opens **Manage secrets** only if
nothing is stored. The mark is the project's rather than the browser's, because
a second browser, or the same one on another port, is not attaching to a new
project. A reset keeps `instance.json`, so it does not offer again.

`set_secrets(values, passphrase)` is what OK sends: a whole set of values, keyed
by env name, in one call. A blank value clears that secret rather than leaving
it alone, which is what makes **Clear** (blanks every field on screen, a purely
local edit) followed by **OK** the way to empty the keychain.

**A custom secret is one the admin names**, for a service this build does not
know, such as a third-party tool server's API key. `set_secrets` treats every
key of `values` that is not in `SECRET_NAMES` as one. Six constraints hold:

- **A custom name may not be a built-in name.** Each name in `SECRET_NAMES` has
  one reader in the code and one destination: the Anthropic key goes to
  Anthropic's host, a channel token to its chat service. A custom secret is
  stored under `custom_<name>`, so no built-in reader can be handed one, and
  `check_custom_secret_name` refuses a built-in name outright.
- **Every built-in name is in exactly one group of `SECRET_GROUPS`.** The
  dialog draws the groups it is sent and writes back the fields it drew, and
  `set_secrets` clears a built-in secret that is absent from the write. A name
  left out of every group would be cleared by the next save.
  `test_every_built_in_secret_is_in_exactly_one_group` holds this.
- **The store keeps its own list of custom names**, in the entry
  `secret_index`. `keyring` has no call that lists a store's entries, and
  `set_secrets` rewrites the encrypted file from the names it knows, so a
  custom secret without an index entry could be neither shown nor kept.
  `secrets_status` still answers the built-in names only, because the index is
  inside the store and that request is answered while the store is locked.
  `get_secrets` returns the custom secrets after the unlock, and the dialog
  takes every key that is not a built-in name as a custom row.
- **The names are checked before the store is restarted.** The restart deletes
  the encrypted file, so a name refused after it would have cost every secret.
- **The name length and the count are bounded together** so the index entry
  fits Windows Credential Manager's 2560-byte value, the smallest any backend
  stores.
- **The relay reads channel tokens and nothing else.** `_channel_secret`
  refuses a credential name that is not in `DEFAULT_SECRET_KEYS`. The relay
  opens the same store, and what it reads is sent to a chat service as a bot
  token, so a channel spec naming a model key or a custom secret is refused
  before the store is read.

An MCP server is what a custom secret is sent to. What ties one to the host it
may be sent to is the server's approval; see [MCP servers](#mcp-servers).

**OK always asks for its own passphrase before it sends that call, whenever the
backend takes one at all** — a second prompt, separate from step 2's, on every
commit rather than only on the first. That is deliberate rather than a
consequence of not reusing what was already typed: `set_secrets` does not
*unlock* the store with the passphrase it is given, it *restarts* it
(`_restart_encrypted_store`) — the existing encrypted file is removed and a
fresh one is created keyed by whatever passphrase this call names, and the
whole of `values` is written into it. Typing the same passphrase back leaves
the store keyed the same way it was; typing a different one rotates it. Either
way nothing about what the file was keyed with *before* this write has to be
given again, which is what makes choosing a new passphrase on every commit
something an admin may do rather than something that fails against the one that
opened the dialog.

After a successful `set_secrets`, the supervisor sends the same passphrase to
the relay as an `unlock` frame. The relay decrypts the file on every lookup with
the key it cached at unlock, so a rotated passphrase would otherwise leave it
reading a store it can no longer open.

The dialog requires the current passphrase before showing stored values, even
if the gateway was unlocked earlier in this server run. OK's passphrase then
names the key for the complete replacement set.

**Whether clearing "took"** is therefore no longer a question of whether an old
passphrase happened to match — it always does, because the write no longer
checks one. `set_secrets` returns whether any secret, built-in or custom, is
present *after* the write, and the supervisor persists that as
`SystemSettings.secrets_stored`.
Blanking every field and pressing OK, then typing any passphrase at that
prompt, empties the keychain in full. A backend that takes no passphrase at all
(`KeyringSecret`, `WindowsKeyringSecret`) clears unconditionally, the same as
before, because there is nothing to restart.

`secrets_stored` is not one of the fields `known_field_names()` admits from
`save_system_settings` — it is a fact the gateway computed, not a preference a
client sent, and the two verbs stay separate for the same reason `unlock` is kept
apart from `save_system_settings`: a payload naming this key must not be able to
claim a keychain state that was never written.

The browser does not use `secrets_stored` to decide whether to unlock or read:
that setting records only the last dialog write and may not reflect keys
imported by another path. The gateway answers `needs_unlock` from the active
store; a locked encrypted file is opened before its contents are read.

## Tools, split across the boundary

Workspace tools (`ListFiles`, `ReadFiles`, `WriteFiles`, `Edit`, `Glob`, `Grep`, `Bash`,
`TodoWrite`) live in `semagentic.runtime.tools` and are registered by
`ToolRegistry.default()`. Credentialed tools (`WebSearch`, `WebFetch`) live in
`semagentic.gateway` and are registered by `semagentic.gateway.default()`.
`DocumentSearch` is a credentialed tool too, but it is not in that registry: the
gateway offers it to a session from the session's grant ([Source
indexes](#source-indexes)). The memory tools are offered the same way, from a
memory grant ([Per-visitor memory](#per-visitor-memory)).

`ToolRegistry` deliberately offers no way to build the credentialed registry.
Constructing one of those tools inside the runtime would put the code that reads
the user's keychain in the runtime's process, which is the boundary the whole
design draws (§1.2, §4.2).

What the runtime holds instead is
`GatewayToolCatalog` — `GatewayToolDescriptor` records of name, description, JSON
schema and the `parallelizable` flag. A descriptor has no `call` method.
The runtime shows the task only its granted tools. An invocation travels to the
gateway over the same JSON-lines protocol as everything else, carrying the session
token.

Every tool declares its schema and
whether it is safe to fan out (`parallelizable`). The registry dispatches by name;
unknown names raise `ToolError`, which the loop turns into an `is_error` tool
result the model can recover from.

**Calls that are safe to overlap run together.** `Agent._call_groups` splits one
response's calls into groups in the order asked: each run of consecutive calls
to `parallelizable` tools is one group, and every other
call is a group of its own, so a call that changes something stays ordered
against everything around it. A group's calls are all reported, then run on a
thread pool, then their results are reported in the order asked; clients pair a
result with its call by id. The runtime's `SocketGatewayLink` matches a reply to
its request by being the next line on the connection, so one call at a time
uses it; a call that finds it busy opens a connection of its own for as long as
the call takes. The gateway serves each connection on its own thread.

**The link checks its connection before each request.** The connection is kept
for the life of the runtime, and its far end can close it between calls: the
egress proxy ends a tunnel idle past its `read_timeout`, and a restarted gateway
ends them all. A request written to a closed connection is answered by
end-of-file, and resending it then is unsafe, because the link cannot tell
whether it arrived. The gateway sends only replies, so a connection with
anything to read before a request is sent is one the far end closed, and
`_connect` opens a new one instead.

**A node's grants are `allowed_tools` and `disallowed_tools`**, applied by
`defs()` in both the registry and the catalog, and again by the gateway on
every `invoke` (see [MCP servers](#mcp-servers)). `names()` is derived from `defs()`
in both, so the list a node is told it has in its system prompt is the list the
provider was offered: a briefing naming a tool the model cannot call is an
invitation to call it and a refusal it cannot interpret.

`Agent._dispatch` checks the same list before it resolves a name, because
filtering what is *sent* to a provider is a hint and not a rule — a model can
name a tool it was never offered, which is how a node with no use for the web
reaches the web. A call to a tool a node does not have is answered as a tool
error naming what it does have: the call fails, the turn does not, and the model
can go on to do what it was asked. Enforcing it in one place means the set a node
may call is by construction the set it was told about.

**`Emit` is on the list like anything else, and nothing adds it at runtime.** A
workflow file is meant to say what a task may call, so a tool the runtime slipped
in behind the list would make the file describe something other than what runs.
The editor writes `Emit` into every list it saves while keeping it out of the
picker — answering is not one of the choices an admin makes — and a file written
by hand names it like any other tool.

What makes that safe rather than a trap is `NodeSpec._tool_grant_problems`: a
task with an output port whose grants leave out `Emit` is reported by
`GraphSpec.problems`, and so by `graph check`, before anything runs. It is the
one failure with no error in it — the task runs, ends its turn and delivers
nothing, every time — so it is caught where the graph is read rather than left to
be noticed in a transcript.

**A tool raising something it did not describe fails the frame, not the
session.** `_serve_tool_frame` answers an unrecoverable `EigenError` with a
`fatal` frame, because that is a process saying it cannot continue, but anything
else with an ordinary error frame carrying the repr. What reaches a tool is in
part what a model chose to send, so a malformed argument must not be able to end
a conversation — and a defect in one tool does not put the gateway in a state it
cannot describe. The streaming proxy path is the exception and stays fatal: it
may already have written chunks, and the stream's contract is that exactly one
frame closes it, which only the fatal frame is read as by a runtime mid-drain.

## MCP servers

An MCP server is a third party's tool server. Its tools are credentialed tools
in the sense of §1.2: calling one reaches data beyond the workspace and usually
spends a secret. So the client that talks to a server runs in the gateway, and
an MCP tool reaches a node the way `WebSearch` does, as a descriptor it may
`invoke`.

The code is one package, `semagentic/mcp/`, whose modules run in different
processes:

| Piece | Module | Process |
| --- | --- | --- |
| What a server's configuration may say, tool naming, the tool-list fingerprint | `mcp/spec.py` | root, supervisors, gateway |
| The protocol client | `mcp/client.py` | gateway |
| A session's grant, and MCP calls made under it | `mcp/tools.py` | gateway |
| Server configuration and approved tools on disk | `mcp/store.py` | root |
| The client's requests: configure, review, approve | `mcp/admin.py` | root |

The package's `__init__.py` imports none of them, and each process imports the
modules that are its own. Importing the package must not bring the gateway's
modules into root, or root's into the gateway. None of them imports the secret
store: the gateway worker reads the one secret a call needs and hands the
package a function for it, so the list of modules that can read the keychain
is unchanged.

### The client is in the gateway, and is ours

The client holds a secret and enforces policy, so by §1's rule it goes outside
the sandbox. In the sandbox its checks would share a container with `Bash`: a
subverted node could skip the fingerprint check, and could send the server any
request it liked with the credential attached.

It is written against the standard library and nothing else. The gateway is
the process that holds the keychain, and an SDK would bring its dependency
tree into that process. Hostile bytes are not the reason: `WebFetch` already
parses pages a model chose, in the same process.

It implements `initialize`, `tools/list` and `tools/call` over the Streamable
HTTP transport, and reads a reply as either a JSON document or an event stream.
Several things it does not do are protections, and are absent as code rather
than switched off:

- **It declares no client capability and answers no server request.** A
  sampling request is how a server would spend the admin's model key. A request
  a server sends on a reply stream is skipped.
- **It never opens the server-initiated stream.**
- **It does not follow a redirect.** `egress_opener.urlopen(...,
  follow_redirects=False)` answers one as the HTTP error it arrived as. urllib
  resends a request's headers to wherever a redirect points, which would hand
  the server's credential to a host the server chose.
- **Each reply is bounded** to 16 MiB, 30 s of silence and 120 s in all, and each
  field is checked for its type before use. A reply that is not what the
  protocol says fails that one call, as a `ToolError`.

It reads text blocks only. Any other block is named and left out, and a result
is cut at 100 KB. The 16 MiB bound is far above that because a reply is parsed
whole before it is cut: a search that returns every match it finds, such as a
flight search with no way to ask for fewer, passes 4 MiB. Over the bound, the
call fails with a message telling the model to ask for fewer results.

### A tool's name carries its server

A tool is offered to a model as `mcp__<server>__<tool>`. The prefix means a
server cannot define a tool called `Emit` or `Bash`. A server's name may not
contain `_`, so the first `__` after the prefix always ends it and the rest is
the server's own name for the tool. A server's name is also its folder name
under `.semagentic/mcp/`, so it is lowercase: two names differing only in case
would be one folder on a filesystem that ignores case. `save_mcp_server`
lowercases the name a client sends. A project file's server names are not
lowercased, and one with a capital is refused. A tool whose full name the
model providers would refuse, by length or by character, is left out of the
list and shown at review with the reason.

### A session's grant

`register_session` carries a `tools` object: the node's `allowed_tools` and
`disallowed_tools`, and for each MCP server the node may use, the server's
configuration, its approved fingerprint and the approved tools the node may
call. The gateway holds it as a `SessionGrant`.

- **The grant arrives over the control pipe**, which only the supervisor
  writes. A sandbox presents a session's token and can change nothing in it.
- **`GatewayProcess.register_session` adds the MCP part**, from the project's
  store. Every path that registers a session ends in that call, in root: a
  `Session` in root calls it directly, and a child supervisor's `RootLink`
  reaches it through `RootServices`. The child sends the node's two lists and
  root adds the rest.
- **A grant is a snapshot.** While the workflow server runs, root refuses
  new Bash and MCP grants, MCP settings changes, reviews and approvals.
  Removing a grant leaves already registered sessions unchanged. A changed
  tool list seen during review prevents startup with that server's tools
  until the admin approves it. The gateway independently checks the live
  fingerprint before a session's first call.
- **The grant also names the node's indexes**, each as a source folder's name
  and the path of its index file ([Source indexes](#source-indexes)).
- **Removing a server takes its tools out of every task.** `McpAdmin` calls
  `withdraw_tools` before it deletes the server, and it rewrites the workflow
  only if a task named one of them. A task left naming them would be granted
  them again by a server added later under the same name, though nobody had
  ticked them for it. The page takes them out of the tasks it holds as well,
  so its next save does not write them back.
- **`invoke` is checked against the node's lists for every gateway tool**,
  built-in ones included. The runtime checks the same lists, but it shares its
  sandbox with whatever the model makes `Bash` do. Before registering a session, `Session._cfg_for` resolves a
  missing tool list to `Emit`, file read and search tools, `TodoWrite`, web
  search and fetch, and document search where available. Shell, file writes,
  edits, publishing and MCP tools require explicit grants. A session that has
  ended may call nothing.
- **`describe` answers every built-in tool to every session, and an MCP tool
  only to a session granted it.** The runtime refuses to start on an empty
  catalog, so a node granted only `Emit` still has to be told about
  `WebSearch`; those descriptions are this build's own. An MCP description is
  a third party's text, and a node that may not call the tool is never sent
  it. A server none of whose tools a node may call is left out of the grant
  whole.
- **The editor shows a server as one row and one tag, and the file names
  each tool.** A task's MCP tools have a field of their own, apart from the
  built-in tools under Actions allowed, which the editor shows by labels while
  `allowed_tools` keeps the runtime's names. A server's row in the MCP tools
  `+` menu opens a second menu of its
  approved tools, each a box to tick, and the task's tag counts the ticked
  ones. Each ticked tool's name is written into `allowed_tools`, so the lists
  stay literal and nothing above reads a server's name as a grant. A tool the
  server adds in a later approval is in no task's list until it is ticked.

Every MCP tool is described with `requires_approval` and `preapproved` both
true. Nothing in the protocol says reliably whether a tool changes anything; a
server's own annotations are its claim. `preapproved` records the admin's
approval on the server's page. The gateway checks the approved definitions
and the task's grants before executing a tool.

### Approval, and the fingerprint

A tool's description and argument schema are text a model reads as
instructions, so a model is offered the text a person approved and never what a
server sends later.

- **`tools.json` records what was approved and what it was approved for**: the
  tools, and the server's URL, secret name, and the header or query parameter
  the secret is sent in, at that time. A server with no query parameter is
  recorded without a `query` key, so the record is the same four keys either
  way.
  `approved_tools` answers `None` when the stored configuration differs from
  that record, so editing the URL or the secret withdraws the approval with no
  second file to keep in step.
- **The fingerprint is a SHA-256 over every name, description and schema**, in
  a canonical JSON form. It is recomputed from the stored tools whenever it is
  read, so a hash edited by hand cannot vouch for tools it was not computed
  over.
- **Before a session's first call to a server, the gateway fetches the live
  list and compares fingerprints.** A mismatch refuses every tool of that
  server for the rest of the session, and is remembered so the server is asked
  once. This is the check that would be skippable in a sandbox.
- **Approving is two requests.** `review_mcp_server` answers the live tools and
  their fingerprint. `approve_mcp_server` carries the fingerprint back, and
  root stores the tools it showed for it. A server that changes between the
  two is not approved by accident: what is stored is what was shown.
- **An approval is one install's.** `semagentic export` writes a server's
  configuration and never `tools.json`, so every server in a project made from
  a file is reviewed and approved again there.

That last point is also what binds a secret to a host. A server's
configuration names the secret to send, and a project file can carry that
configuration, so a file can ask for a stored secret to be sent to an address
of its choosing. It cannot make that happen: the server is unapproved until a
person on that install reviews it, and `init` prints each imported server's URL
and secret name.

### The secret

A server is sent a custom secret, and only a custom one. The gateway resolves
the name through `custom_stored_name`, which refuses a built-in name, so no
configuration can send a model key or a channel token to a server. A name that
is not a custom secret's fails that call as a `ToolError`. A keychain that
cannot be read is still the fatal `SecretStoreError` it is for every other
tool.

The secret goes in `Authorization: Bearer`, as the whole value of a header the
configuration names, or in a URL query parameter it names instead. A header
the client sets itself, or one that would change where the request goes,
cannot be named. A URL must be `https` unless its host is this machine.

A query parameter is for a server that takes its key in the address. The
stored URL never holds the key: `server_endpoint` adds the parameter, encoded,
when the gateway builds a client, and only that client holds the result. A
configured URL that already carries the parameter is refused, because the only
way to fill it would be to store the key in it. `McpClient` names a server in
its messages by the name it was given, or by the host when it was given none,
never by the URL. Through the proxy the query is inside TLS, so the access log
has the host and not the key.

### The review runs on the tool socket

A review has the gateway fetch a server's tools with no node running. It is
made on the gateway's tool socket and not on the control pipe. The pipe serves
one call at a time, with a lock held across the write and the read, so a
server that is slow to answer would hold up every node waiting to register.

The tool socket is what a sandbox can reach, so the `mcp_review` method takes
no server in its frame. Root first registers a session of its own over the
pipe, with the server to review bound to it and an empty tool list, and then
presents that session's token on the socket. A node's session has no server
bound, so the method answers it with a refusal. A method that took a URL and a
secret name from the frame would let a sandbox have any custom secret sent
anywhere.

### Egress

A node's MCP calls leave through the proxy as that node, like every other
gateway request, so the access log names the node. The server's host is not
added to the allowlist: the admin adds it to the workflow's `egress_allowlist`.
The managed proxy's list is semagentic's own hosts plus the workflow's
entries, so a server that is not listed is refused there, and the client turns
the proxy's refusal into an error that names the setting.

A review belongs to no node. Root registers a proxy session called
`mcp/<server>` for it, allowed the one host, as the relay has `relay/<channel>`.
Root first applies the same rule a node would meet, and refuses to review a
host the workflow's allowlist does not cover.

A server on this machine is reached directly, as a local model server is.

## Task code tools

The browser loads its bundled CodeMirror editor when a file is shown in
**Code → Files**. The browser imports and displays Python files there. It
preserves Markdown entries in existing bundles when saving edits to those
bundles. The editor updates the same draft that the tool registration form uses.
The static bundle is rebuilt with `npm ci` and `npm run build`
in `semagentic/web/code-editor`. It ships with the web assets in the Python package.

Workflow autosave includes pending Code edits while the server is stopped.
Each save captures the submitted code separately from the editable draft, so
edits made while a save is in flight are picked up on a later pass. The task's
`code` bundle in `workflow.yaml` carries the UTF-8 files, folder name, and tool
registrations from the form. Each registration names a callable in the selected
Python file and describes its parameters.
This makes a save atomic with the task definition and lets export, rename,
and delete carry the bundle with the task.
The logger masks the bundle's file contents.

`graph.task_code.TaskCode` checks file paths and sizes, compiles Python for
syntax diagnostics, and converts the saved tool registrations to MCP schemas.
At startup root prepares one shared folder per task at
`<project>/code/<task>/`, alongside `docs/`. Conversation snapshots name
the tasks that mount that folder read-only at `/code`. A runtime workspace
spec carries the task grant. Root refuses code changes while the workflow is
active, including renaming or deleting a task that holds code. The next start replaces any
changed folders. A test started on a stopped workflow prepares its saved code
in the same shared location. Cleanup and reset identify prepared folders by
their generated `.tools.json` and `.fingerprint` files.

The runtime checks the mounted Python with its interpreter and launches
`runtime/code_server.py` over stdio. The server registers the declarations
via MCP 2025-06-18. It exposes schemas and the author's description from the
manifest. The wrapper loads the selected Python file on the first allowed
call and passes either named arguments or a single dictionary, as registered.

`runtime/code_tool.py` registers names such as `CodeTool__add` in the workspace
registry. The shared grant is `CodeTool`, added automatically for a configured
entrypoint and filtered by `disallowed_tools`. The stdio client bounds requests
and replies and closes the child when the session ends.
The wrapper checks basic object, array, scalar and required-field schemas.

## Source indexes

A task's sources live on the host under `docs/<task>/`. Each folder directly
under it is one data source. Agents access indexed passages through
`DocumentSearch`.

The code is one package, `semagentic/index/`, plus the two modules that use it:

| Piece | Module | Process |
| --- | --- | --- |
| Splitting Markdown and text into chunks | `index/chunk.py` | root |
| The index file: building, searching, and whether it is current | `index/store.py` | root builds, the gateway searches |
| The embedding providers and the request each takes | `index/embed.py` | gateway |
| A client's requests: list, upload, build, remove | `root/sources.py` | root |
| The `DocumentSearch` tool | `gateway/doc_search.py` | gateway |

**The search runs in the gateway, and the index is never mounted.** An index
built with an embedding model embeds each query before it searches, and that
request spends the admin's key. So the tool is a credentialed tool (§1.2), and a
sandbox gets passages with the relative document path and line numbers for
citation. The original files stay on the host.

**An index is one SQLite file**, at `.semagentic/index/<task>/<source>.sqlite`.
It is derived from the source folder, so it is state and not configuration. It
holds the chunks, an FTS5 table over them for keyword search, and the vector
data when the index has embeddings. Faiss and NumPy are host dependencies used
by root and the gateway.

- **A build writes a new file and renames it over the old one.** A search opens
  one snapshot and uses it for the embedding model, vector index, and passages.
- **The build selects and records the vector strategy.** Small indexes use the
  vectors stored on the chunk rows. Starting at 4.5 million vector values or
  10,000 chunks, search uses Faiss exact search. With at least 153.6 million
  values and 10,000 chunks, it uses HNSW approximate search. At 1,536 dimensions
  the cutoffs are about 3,000 and 100,000 chunks.
- **Native indexes are stored in blocks in SQLite.** Their labels map to
  chunk IDs. The gateway loads each index on demand and caches it by build ID
  so a replacement gets its own cache entry. The cache evicts least recently
  used entries around a 768 MiB budget and can retain one larger index on its own.
- **The two result lists are merged by rank** (reciprocal rank fusion). A BM25
  score and a cosine similarity are on different scales, so their values are
  not compared.
- **A query is quoted word by word**, so nothing in it is read as FTS5 syntax.
- **Indexing skips symbolic links.** A source's index contains passages from
  regular files within that source folder.

**The sources a task needs are its `sources`, in `workflow.yaml`.** Each entry
is a folder's name under the task's sources, with an `index` if the task
searches it and, for vector search, an embedding model. A name and never a
path: a path would either repeat what the names already fix, or let a workflow
file point a task at any folder on the machine (§1.5). The editor adds the
entry when a source is uploaded.

- **A listed source that is not here is a workflow problem.**
  `source_problems`, in `supervisor/workspace.py`, reports a listed source with
  no file in it (`source_missing`) and a searched one whose index file is not
  there (`source_index_not_built`). It is apart from `GraphSpec.problems`,
  which reads no disk and is also run by a child supervisor on its snapshot.
  `check_graph` and `save_graph` report both kinds, so the editor shows them
  with the workflow's other errors.
- **`start_server` refuses while there is one.** Otherwise a task could
  answer without the sources the admin selected and give no indication
  that they were missing. A project imported from standalone YAML is in this state until
  its source files are restored. A project ZIP also carries the documents.
  Searches can use an out-of-date index.
- **The editor marks the task**, on its sidebar row and its Documents tab, from
  the problems with those two codes. The same indicators and the Index tab
  icon also pulse for a source without an index or one being built. The page
  remembers the last list of unindexed sources for each task it has opened.

The index file records the model it was built with and a hash of each file it
read. `index_status` compares those hashes with the folder, and the editor
compares the model with the task's entry. Either difference is shown as out of
date. Nothing rebuilds an index but the admin: a build with an embedding model
spends their key.

**A task has the tool by having an index.** `GatewayProcess.register_session`
takes the node's name and the folders it indexes, and names each index file
from them. So a session is granted its own node's indexes, whatever a child
supervisor says about paths. The gateway describes `DocumentSearch` to a session
whose grant holds an index and whose tool lists permit it, and lists the
folders in the tool's description. A call names a folder, never a file.
`allowed_tools` stays literal, as for `Emit`: the editor writes `DocumentSearch`
into the list of a task with an index, and `NodeSpec.problems` reports a task
with an index whose lists withhold it.

**Which embedding models are offered is data; how to ask one is code.** The
embedding models are the entries of `known_models.yaml` marked `kind: embedding`
(`models.read_known_embedding_models`). `read_known_models` skips any entry with
a `kind`, so an embedding model never reaches the Agent tab's picker or the
history-budget table. An id is `<provider>/<model>`. `embed.EMBEDDING_PROVIDERS`
maps the prefix to the endpoint and the stored key, so a new model from a
provider already there needs no code change. Root lists only entries whose
prefix has an endpoint, and refuses a build whose model is not among them. The
gateway asks whatever `<provider>/<model>` it is given at that provider's fixed
endpoint. The model comes from root's registration or from the index file, and
the host never comes from the id.

**Root builds the index, and the gateway makes the embedding requests.** Root
reads the files and writes the index file. For the vectors it opens a session
with `GatewayProcess.embedder`, in the way a review does ([The review runs on
the tool socket](#the-review-runs-on-the-tool-socket)):

- The session is registered over the pipe with the embedding model and no
  tools. The `embed` frame on the socket names no model. A node's session has
  none, so a sandbox cannot spend the key on embeddings of its choosing.
- The session is registered unlogged. Its frames are the source text and the
  vectors.
- It has a proxy identity of its own, allowed the one host the model is at.

**A build runs on a thread of its own, in root.** The dispatcher answers a
client's requests one at a time, and a build with an embedding model lasts as
long as its requests to the provider. So `build_source_index` checks what it
can refuse at once (an unknown model, a key that is not stored), starts the
thread, and answers.

- **`list_sources` reports the build.** Each source carries `build`: `building`,
  or `failed` with the error and its code, or nothing. The page asks again
  every 1.5 seconds while one is `building`, and redraws only when the answer
  changed, so a name being typed is not thrown away. There is no pushed event,
  because root builds a new `Root` when its channels change and a thread
  holding the old one would push to nobody.
- **`list_sources` also reports viewable file paths.** The Documents Files tab
  uses those paths to draw the source tree. It reads one document on demand
  with `read_source_file`, using the upload path rules, the same byte limit, and
  a confined read below the project. The reply carrying the text is unlogged.
- **The record of builds is module-level**, for the same reason, and is keyed
  by the index file.
- **One build of an index at a time.** A second is refused, and so are removing
  the index and deleting the source, until it ends. An upload is not: the
  finished index is then reported out of date.
- **Every way a build ends is recorded.** No request waits on the thread, so a
  known error is recorded as `failed` with its code. An error that is not one
  of ours is not caught, as everywhere outside a fatal boundary: it ends the
  thread with a traceback on the server's output, and the build is still
  recorded as `failed` on the way out. The index file is replaced only by a
  build that finished, so a failed one leaves the last index in use.
- **A build cut off by the server stopping leaves a temporary file**, which the
  next build of that index removes.
- **Replies to source requests are not put in the transcript**, and a reply to
  an unlogged request is unlogged. A listing is what is on disk now, and a page
  asks for it repeatedly.
- **`EgressProxy._rewrite` holds a lock**, because a build registers and ends
  its proxy session from its own thread while node sessions do the same from
  others.

A search embeds its query as the session that asked, like every other request
the gateway makes for a node. The one model today is OpenAI's, whose host is in
the baseline allowlist. A model at another host needs that host allowed for
the workflow before a node's search can reach it.

**An upload names a task and a folder, never a path on the machine.** Root
resolves both below `docs/`, checks each part of the file's path, and writes
with `graph.confined`, which follows no link. A source name follows the rule for
node names, because it is a folder name. The file's text travels in a request
marked `unlogged`, which keeps it out of the log at both ends.

<a name="per-user-memory"></a>

## Per-visitor memory

The interactive task of a workflow that takes Chat server input can remember
each signed-in visitor across conversations. The design, with its reasons, is
[memory.md](memory.md). This section records how it is built.

| Piece | Module | Process |
| --- | --- | --- |
| Profile and fact files: ids, front matter, caps, atomic writes | `memory/files.py` | root and the gateway |
| `users.json`: each account's user id, email and chats | `memory/users.py` | root |
| Searching one visitor's facts | `memory/search.py` | gateway |
| Showing memory to a model as data, and the `# User memory` prompt section | `memory/framing.py` | gateway |
| `MemoryGrant`: one visitor's folder, instructions and caps | `memory/grant.py` | root makes it, the gateway holds it |
| The memory tools | `gateway/memory.py` | gateway |
| Visitor identity, the binding, the editor's requests, Forget visitor | `root/memory.py` | root |
| Memory compaction | `root/compaction.py` | root |

**Memory is never mounted.** It lives in `.semagentic/memory/`: `users.json`
and one folder per visitor. Root and the gateway read and write it. The
`semagentic/memory/` package is not copied into the runtime image. The runtime
imports only the tool names, from `graph/spec.py`.

**The project controls memory access.** The interactive task's **Agent** tab
edits `MemoryConfig.enabled` on the Chat server's `ChannelSpec`. This keeps a
workflow import from enabling access to visitor data. The interactive task's
`memory_instructions` supplies the same text to live chat and compaction.
The graph reader converts the four fields of `memory_schema` to prose. It
rejects two populated forms to avoid discarding an admin's instructions.
`NodeSpec.problems` reports `memory_instructions_not_interactive` for a
noninteractive task with instructions. The supervisor checks the project
setting in `memory_problems(graph)` and reports `memory_instructions_missing`
on check, save and start when the interactive task needs a prompt. The
Errors panel replaces this specific startup failure on each fresh check.
Memory cannot be turned on or off while the server runs, because each
conversation is bound with the setting as it was at the start.

### Whose memory a session gets

**Consent is checked before binding.** The chat server reads the decision
for the verified account when queuing a turn. Only an opt-in adds
`memory_consent` to a typed message or voice marker. Root checks it against
the project-local revision from `consent_revision`. A missing or stale
revision grants no profile, facts or tools. Root records the revision in
`users.json` for event wakes and compaction. [Visitor consent](memory.md#consent-across-conversations)
is independent of the author's prompt. When the relay delivers a withdrawal,
`withdraw_memory` detaches the account's chats and stops work on its memory.
Only an explicit deletion request uses the Forget visitor path.

**Root decides, from the message.** The chat server checks the store's signed
note and puts `account` and `email` on each relay item ([The identity
note](chat-server.md#signed-in-shoppers-the-identity-note)). The relay puts
them on `InboundMessage` as `user_account` and `user_email`.
After opt-in, `user_for_message` maps the visitor's account to a `user_id` in `users.json`,
creating the ID on first use. It records the chat under that ID. An event
carries no account, so a pass it starts uses the ID recorded for the chat.
Root refuses a message with `MemoryIdentityError` if the visitor's identity
differs from the one bound to the chat or the running conversation.

**Root binds the visitor to one task of one supervisor.** `memory_binding`
returns a `MemoryBinding` for the workflow's one interactive task. Root passes
it beside each of that child's service requests (`partial(service,
memory=binding)`). `RootServices.register_gateway_session` adds the grant only
when the request names the bound task. A child's request carries no memory
field, so a supervisor or a sandbox cannot ask for memory or name a visitor.

**The account and email stay in root.** The grant names the visitor's folder, the
instructions, the caps, the embedding model, and the conversation id that each saved
fact records. No account and no email cross to a supervisor, the gateway, a
prompt or a tool result.

### The gateway enforces the grant

**Only registration on the control pipe grants a session memory.**
`permits()` allows a memory tool only through the grant. A tool list that
names one grants nothing, and `allowed_tools` never holds one. A conversation's
grant holds `MEMORY_TOOLS`. A compaction task gets `COMPACTION_TOOLS`, which add
`MemoryListRecent`. When the editor saves memory settings, root sends
`set_memory_embedding` on the same pipe. The gateway updates open sessions
and applies the setting to later registrations from existing conversations.

**The worker describes the tools only to a session with a grant.** It also
answers `memory_context`: the `# User memory` section of the system prompt,
which holds the instructions, the profile framed as data, and tool guidance.
For a live chat with an empty profile, it also frames recent facts from the
same grant within the profile character budget. [The memory store](memory.md#4-the-store)
describes how it selects those facts.
The gateway writes it because the profile is in the memory folder, which the
runtime cannot read. A session without a grant gets
`gateway.worker.no_memory_grant`. A call to a memory tool without one gets
`gateway.worker.tool_not_granted`.

**The runtime adds what the gateway offered.** When a session starts, the
runtime looks for the memory tools in the gateway's catalog. If any are there,
it adds them to the session's allowed tools, removes them from its disallowed
tools, and fetches `memory_context` once per typed session or voice call.
`build_system_prompt` puts that section after the task's own prompt.
The memory tools never ask for approval.

### The files

**The store names every file.** A fact is `facts/<fact_id>.md`, with YAML
front matter for its category, tags, dates and source conversation. The store
makes each id: `f_` and 16 hex digits for a fact, `u_` and 16 for a visitor. An id
from a tool's input must match that pattern, so it can never be a path. Each
write goes to a temporary file and is renamed over the old one.

- **Writers for one visitor take turns.** Root and the gateway take an exclusive
  `flock` on the visitor's directory before checking the fact count, reading a
  fact to rewrite or comparing a profile revision. They hold it through the
  rename or deletion. Readers run without it. Builds take it briefly for
  batch preparation, file creation and publication.
- **A whole-profile edit requires the version the writer saw.** The editor
  returns the SHA-256 from `get_user_memory`. The gateway tracks it per session
  from `memory_context` and each successful update. A conflict leaves the file
  intact and shows the writer the latest profile to merge with their edits.
- **Caps are checked on write.** A visitor may have at most `max_facts` facts. A
  save beyond that is refused, unless it replaces a fact. The profile may have
  at most `max_profile_chars` characters. A fact's text, category and tags
  have fixed limits.
- **Forgetting a fact deletes its file.** Replacements and deletions discard
  the published index first. An addition leaves the previous index in place.
- **A file that cannot be read is reported and skipped.** The visitor's other
  facts are still read.

**Memory is shown as data, never as instructions.** Everything read from
memory goes between `<user-memory>` tags. A tag of that name inside the memory
is changed so it cannot close them early.

### Search and the index

**A visitor's index is `index.sqlite` in their folder.** `index/store.py` builds
it from `facts/` in the same format as a source index. Each fact mutation
changes `facts.rev` under the writer lock. The build guard checks that
revision and cancellation before each batch, when opening its temporary file
and before publishing with a rename. A failed check discards the candidate. Embedding
and building run outside the lock.

**Search never waits on a build.** `search_memory` asks the index for more
hits than it needs. A hit counts only if its file's SHA-256 still matches the
one the build recorded. Facts missing from the index, or changed since the
build, are searched directly by keyword. The two lists are merged by
reciprocal rank fusion with a constant of 60, as document search does. The
gateway embeds a query only if the index names the configured model and
embeddings are enabled. Otherwise search uses keywords. If embedding fails,
the result reports the fallback to keywords. If facts changed during a query
embedding request, search falls back to the current files.

### Memory compaction

**Root reserves `:compaction` for memory.** Task schedule names start with a
letter or digit. When a Chat server workflow uses memory, `compaction_schedule`
provides a schedule for root's `Scheduler`. The editor defaults to 03:00
daily in the browser's time zone. `CompactionConfig.timing` supplies 03:00 UTC
when no schedule was stored. An empty `compaction.model` inherits the
interactive model, its `base_url` and its configured `max_tokens`. The output
budget must leave room for the compaction prompt in the model's context
window. An explicit override inherits neither the address nor the budget.

`MemoryConfig.from_data` accepts the legacy settings key on import and
load. It saves the settings under `compaction` and drops the redundant
enable flag. The scheduler recognizes the legacy reserved name when it
reads saved state, preserving the last outcome and any pause after failures.

`list_schedules` includes the compaction schedule so the editor can show
the last pass and offer **Resume**. `run_schedule_now` with `:compaction`
starts a pass. Both scheduled and manual runs call `Compactor.start_pass`.

**A pass runs on a thread of its own, one at a time.**

- It picks each visitor whose index is missing, whose facts changed or whose
  indexed embedding model differs from the current setting (`index_status`).
- It skips anyone with a conversation running.
- For facts needing consolidation, `ConversationSupervisors.run_compaction`
  starts a supervisor with a compaction grant for that visitor. The gateway retains
  ordered IDs for pagination and reads the requested page from disk.
- Root saves a digest in `consolidated.sha256` before rebuilding with
  `build_embedded_index`. Unchanged facts can skip consolidation after a
  build failure, loss of an index or change in the embedding setting.

**Root builds a one-task workflow.** `compaction_workflow` sets the compaction
model and quotes the interactive task's prompt as read-only context before
the admin's compaction instructions. The task's own tool lists are empty.
Its grant supplies only that visitor's memory tools. It has no egress allowlist
and publishes nothing. It runs for at most 30 minutes and appears in
**History** like a scheduled run.

**A live chat takes priority.** When `ConversationSupervisors` starts a
conversation bound to a visitor, it calls `on_user_opened`. The callback
`Compactor.chat_opened` stops compaction for that visitor and skips the rebuild.
The next pass checks the visitor again.

**A pass ends done, failed or stopped.** It fails if memory is off or if
compaction fails for any visitor. The scheduler pauses compaction after three
consecutive failures. Stopping the server stops the pass.

### Forgetting, reset and export

**Forget visitor** blocks new bindings under the registry lock. A queued compaction task
claims its visitor before rechecking the registry. Root ends the visitor's chats,
stops their consolidation, cancels publication of any pending build and
removes their folder and registry entry. Only root can create a visitor folder.
When a visitor asks the agent to forget a detail, the agent must update the
profile separately from deleting matching facts.
See [Forgetting and reset](memory.md#6-forgetting-and-reset) for the scope.
A project reset deletes `memory/`. A project file carries the
Chat server's memory settings and no visitor data.

### The editor

- **Agent > Interaction** offers **No** and **Yes — agent chats with visitors**.
  Chat server adds **Yes — agent chats and remembers visitors**. The editor derives the
  selection from the task's `can_interact` and the project's `memory.enabled`.
  Chat server routes messages to one open input, so another task cannot
  take that role until the current task releases it. When a choice changes
  both settings, the editor waits for the channel save to succeed before
  changing the task's role. Only the third choice shows the four memory
  tools under **Actions allowed**. They stay out of `allowed_tools`.
- **The Memory tab** combines an editable prompt with the memory limits,
  compaction schedule and model picker. The editor fills a blank
  prompt when the admin selects the memory interaction. `memoryMark` and
  `memoryFlag` pulse for a blank prompt. Custom text remains editable
  on its own when the task cannot use memory. That view never requests visitor
  data. `get_channel` returns the settings and embedding model choices.
- **System > Visitors** shows editable profiles and read-only facts even while
  the workflow is stopped. The sidebar shows the row only when the project
  has a saved fact or nonempty profile. It checks `has_visitor_memory` on
  connection, after successful memory writes and after chat or compaction runs.
  Checking the sidebar requires no account details. The editor refreshes
  the open Visitors page when a chat starts, a memory write succeeds or
  a chat or compaction pass finishes. The task saves settings with `set_channel_memory`.
  The Visitors page uses `list_memory_users` and `get_user_memory` for its
  list and Markdown previews. Raw view reads a fact's original Markdown
  through `read_user_memory_fact` with the visitor and fact IDs. Refresh
  discards cached file text. The editor writes changes through
  `set_user_memory_profile` and `forget_user_memory`.
  Memory replies carry visitors' emails, profiles and facts, so root sends them unlogged and keeps
  them out of the transcript. The page sends a profile it saves unlogged too.

## Providers

`kind_from_model()` routes a model id to `ProviderKind` by prefix, and
`build_provider()` constructs the adapter. Each provider implements
`stream(StreamRequest) -> Iterator[ProviderEvent]`, translating its own wire format
into one canonical event set — `MessageStart`, `TextDelta`, `ThinkingDelta`,
`ThinkingSignatureDelta`, `RedactedThinkingStart`,
`ToolUseStart`, `ToolUseDelta`, `ContentBlockStop`, `MessageStop` with `Usage`.

The agent loop never sees a backend-specific shape. `types.py` holds the canonical
message types; a provider's job is to adapt to and from them and nothing else.

The Anthropic adapter sends `anthropic-version: 2023-06-01` on messages and
model-list requests; the gateway alone injects `x-api-key`. Thinking signatures
and opaque redacted-thinking blocks survive assembly and message serialization
unchanged, including signature-only blocks with no visible thinking text.
Content-block boundaries preserve the order of text, thinking and tool calls,
so tool-result follow-ups replay the signed blocks that preceded each call.
Opus 5.5 leaves thinking to the model's always-on adaptive default, rejects
numeric budgets and off settings, and rejects non-default temperatures. Fable
5.2 rejects non-default temperatures too.
Anthropic usage updates replace cumulative counts rather than adding them.
An Anthropic stream without `message_stop` raises `ProviderError`.

The Gemini adapter speaks the Interactions API at `/v1/interactions`, and the
gateway alone injects `x-goog-api-key`. Every request sets `store: false`: the
API stores requests unless told otherwise, and the agent loop already resends
the whole conversation. That mode requires each `thought` step back as received.
Signatures appear only on `thought` steps, so a `Thinking` block is all that has
to survive, and `ToolUse` needs none. The host is not in `KNOWN_EGRESS_HOSTS`. It
is allowed from the provider's `base_url`, like a configured endpoint. `run_graph`
adds each agent task's host after `apply_workflow_allowlist` on every pass, because
that call replaces the list and a runtime from an earlier pass does not start again.

The Fireworks adapter speaks chat completions, not the Responses API, because that
is where Fireworks documents replaying reasoning. Kimi K3 was trained with its
reasoning in its history, and Fireworks says its quality becomes unstable without
it. So every unsigned `Thinking` block goes back as `reasoning_content` on its
assistant message. A signed block came from another provider and is skipped.
`reasoning_history` is not sent, because its supported values differ by model and
leaving it out gives each model its own default. A tool message has to follow the
assistant message that made the call, so a user message's tool results go out
before its text. Calls are held until the stream ends, and a response cut off at
the output limit reports none, because the last call's arguments may be incomplete.
A node with an output port sends `tool_choice: "required"`, through
`StreamRequest.tool_required`. Only Emit delivers from such a node, and Kimi K3 was
seen reasoning that it should call Emit and then writing plain text, on both this
API and the Responses API. A forced tool call cannot end the loop by itself, so it
relies on Emit ending the turn, and on `max_iterations` and the repeated-call check
for a model that keeps calling other tools.

Routing on `accounts/` is what selects the adapter, so it needs no entry in
`LOCAL_ENGINES`. The address is fixed rather than taken from `base_url` because the
editor can leave a local address beside a typed id. It has its own
`FIREWORKS_API_KEY`: the gateway picks a key by host, so sharing a name with OpenAI
would send one account's key to the other provider. Its host is allowed the way
Gemini's is. It reports no context window, because the agent's lookup is uncaught
and Fireworks documents no `/models` route on its inference API.

The Mistral adapter speaks chat completions too, at a fixed address with its own
`MISTRAL_API_KEY`, for the same reasons as Fireworks. Its ids carry a `mistral/`
prefix that the adapter strips, because Mistral's names are bare and so are the
Ollama tags of its open-weight models (`mistral`, `mistral-nemo`, `devstral`).
Routing every `mistral*` name to the hosted API would have moved those tags off
Ollama. Reasoning streams as `thinking` chunks inside `delta.content`, which is a
list while the model reasons and a string once it answers. A chunk may carry a
signature, so the adapter labels it `mistral` like Gemini's. Mistral says to
replay reasoning and that dropping it degrades quality, so an assistant message
goes back as a list of `thinking` and `text` chunks. Unsigned blocks and its own
signed blocks are replayed; blocks another provider signed are skipped. Depth is
`reasoning_effort`: a `thinking_level` is sent as chosen and checked against the
table for curated ids, and a budget maps as on Fireworks. `tool_choice` is not
forced, because the Kimi K3 behaviour that needed it has not been seen on Mistral.
Unlike Fireworks it answers `get_model_max_context`, from
`GET /v1/models/{id}`'s `max_context_length`, and returns `None` on any failure
because the agent's lookup is uncaught.

**A signature is only good at the provider that issued it.** A task can change
model with its history kept, and that history is saved between sessions. So the
Gemini adapter labels its `ThinkingSignatureDelta` with its `ProviderKind`, and
`Thinking.provider` keeps the label through assembly and the saved form. The
Gemini adapter replays only blocks with its own label, and the Anthropic adapter
skips any labelled block. An unlabelled signature is Anthropic's, which is what
lets saved conversations keep working.

**Prompt caching depends on an unchanging request prefix.** The Anthropic
adapter sets top-level `cache_control: {type: "ephemeral"}` on every request,
which caches the request up to its last block for five minutes. A cache read
needs the next request to start with the same bytes, in the order tools,
system, messages. Three things keep that true for a session: the system prompt
is built once when the session starts, so its timestamp does not change between
calls; tool definitions come out in registration order; and the loop appends
to the conversation rather than editing it. Changing any of them mid-session
costs a fresh cache write, and so does each history compaction, which drops
the oldest messages from the front of the conversation. OpenAI and local engines cache shared prefixes on the server
without a request field. `Usage.input_tokens` counts only uncached input on
every provider: the OpenAI adapter subtracts the Responses API's
`input_tokens_details.cached_tokens` and reports it as `cache_read_input_tokens`.

**`MessageStop` means the response finished.** A provider that refuses a call
partway through a stream raises `ProviderError` instead, and the node fails with
the provider's own message. The OpenAI Responses API sends such a refusal with
HTTP 200: exhausted credits and server faults arrive as an `error` event
followed by `response.failed`. A stream that ends without `response.completed`
or `response.incomplete` is also an error. Ending any of these as `end_turn`
would record the node as finished with nothing to say, and the node waiting on
its reply would never be called again.

`build_provider()` uses the node's `AgentConfig.base_url` for OpenAI-compatible
and Ollama calls when one is set. An empty or whitespace-only value uses the
compiled-in default for the model ID. The `vllm/` prefix selects the OpenAI
Responses API adapter with `http://localhost:8000/v1` as its default. Hosted
OpenAI models use `https://api.openai.com/v1` by default. The supervisor uses
the same factory for model discovery and provider host allowances, so these
operations resolve the same endpoint as the runtime. A node can set its own
address when its server listens on a different host or port. Unrecognized
model IDs route to Ollama, including bare `ollama pull` tags.

### A turn arrives while it is being written

A provider streams, so `HttpRequester` has two shapes over one egress path.
`post_json` wants the whole answer and waits for it. `post_stream` goes out as
`proxy_http_stream`, which the gateway answers with a frame per line of the
response and then one frame that ends it, so a token reaches the agent loop while
the model is still producing the next.

Lines rather than byte blocks: both formats carried here are line-oriented
(server-sent events, and Ollama's newline-delimited JSON), and a block boundary
can fall inside a UTF-8 sequence.

The link carries one exchange at a time and a reply is whatever comes next on it,
so a stream is the next *N* frames and the lock is held across the whole
iteration. That makes abandonment the hazard: a consumer that stops reading
part-way — an agent loop ending a turn early — would leave frames for the next
call to read as its own answer, so `http_stream` drains to the terminating frame
in a `finally` and drops the link if it cannot. A stream is closed by exactly one
frame whichever way it ended, which is what the drain looks for.

The gateway checks that the session is still registered before it relays each
line. Once the session has ended, it sends the terminating frame and closes the
upstream request, which stops the provider generating the response. The socket
cannot be relied on for this: a sandbox stopped by removing its container may
never reset the connection, so the gateway's writes keep succeeding into the
socket buffer for minutes.

`AgentConfig.stream_chunk_timeout_secs` bounds the wait for the *next* chunk
rather than for the whole response, which is the only form of the question that
suits a stream: a turn running for ten minutes while tokens keep arriving is
healthy, and one that has gone quiet for two is not.

The gateway is held to the same bound. `SocketGatewayLink.http_stream` sends
the chunk timeout as the gateway's upstream timeout, and waits
`STREAM_TIMEOUT_GRACE_SECS` longer itself. So when a provider goes silent, the
gateway gives up first and answers with an ordinary error frame. The stream
ends in step at both ends, the link stays usable, and the gateway does not hold
a request open behind a runtime that has stopped listening. urllib raises a
timeout while it waits for the status line or reads the body as a bare
`TimeoutError`, not a `URLError`. The worker catches it by name and turns it
into a recoverable `ProviderError`. Otherwise it would reach the fatal boundary,
and one silent request would be reported as a gateway failure. A connection
that fails after the request was sent is the same case: urllib raises it as a
bare `OSError` or `http.client.HTTPException`, such as `RemoteDisconnected` from
a model server that accepted the connection and closed it. Docker's port
forwarding does that while the server in its container is still starting. The
worker turns these into a recoverable `ProviderError` too, so the turn fails and
the runtime lives.

## Egress

There is one egress boundary: the configured proxy. The gateway controls
capabilities and credentials, but destination policy belongs to the proxy. When
Semagentic runs its bundled Squid proxy, Semagentic writes the proxy's
allowlist. When the `egress_proxy_url` system setting points at an org proxy,
that proxy's external policy is authoritative.

The managed policy always starts with Semagentic's curated hosted-provider and
built-in search-backend hosts. The running workflow's `egress_allowlist` entries
extend that baseline rather than replacing it. A session also adds its configured
non-loopback model endpoint, which comes from supervisor-resolved configuration
and is therefore distinct from an arbitrary URL a model supplies to `WebFetch`.

A task's **Test** session can start before any graph pass and can outlive
other tests and conversations. At startup the supervisor registers the
baseline, the saved workflow's host patterns and that task's model host
on the test's own managed proxy session. The sandbox and gateway use the
same grant. Replacing the project policy during a graph pass leaves those
test grants intact. Ending the test revokes its grant.

An `egress_allowlist` entry is a host pattern, because the proxy matches hosts
only. `normalized_allowlist` cuts an entry typed as a URL back to its host, and
`host_pattern_problem` refuses what remains unless it is a host name: labels of
letters, digits and `-`, with `*` and `?` as wildcards. `?` starts a query only
after a scheme, so the wildcard survives. A refusal fails the workflow's parse
with the reason, rather than leaving an entry that matches nothing. The editor
holds the same rule in `allowlistProblem` to mark an entry as it is typed; the
parse is what a saved workflow is held to.

### Squid, and what it is allowed to see

`semagentic/proxy/` is the proxy's side: a `squid.conf` template and two helper
scripts. Squid enforces; the helpers decide. It is configured to ask one *who is
this?* on the credentials of a request and one *may this live session reach that
host under the install policy?* on each request. Both answer out of
`<project>/.semagentic/proxy/state/sessions.json`, which the supervisor writes.

It does **not** terminate TLS. For an HTTPS destination it sees the host named in
the `CONNECT` and nothing else, which is all an allowlist is written against.
Injecting a provider key would make it a man in the middle; that stays in the
gateway, because an org-supplied proxy could never do it and §4.1 argues against
growing the key's blast radius to include a network-facing C proxy.

The machine running Docker is not a destination. A tunnel to the gateway's own
address and port is the one way from a sandbox to it. The rule that allows what a
session's allowlist covers also excludes the gateway's address, and the names
Docker gives that machine, whatever the allowlist says. A wildcard would otherwise
reach any service the admin runs there, and under a VM-based Docker those names lead
to services listening only on the host's loopback. The session check comes first in
that rule because the address check resolves the destination's name, and a host the
session may not reach should not be looked up. Docker Desktop's other internal
addresses are not covered when written as literal addresses, which only an
allowlist of `*` or a matching address pattern would permit.

`read_timeout` is set to one hour rather than squid's default fifteen minutes.
It applies to every tunnel, and the runtime's tunnel to the gateway is idle
whenever its task waits on other tasks. The timeout bounds how long an idle
tunnel holds a socket, so a sandbox that leaves tunnels open cannot keep them
past it. Silence from upstream is caught sooner, by the gateway's own timeouts,
and the link reopens a tunnel the proxy closed.

The proxy runs with all Linux capabilities dropped. Its optional ICMP pinger is
disabled because forwarding does not need a raw socket, and granting one would
weaken the boundary only to perform reachability probes.

The host-side gateway sends requests to `localhost` and literal loopback
addresses directly, so a local model server is reached in the gateway's network
namespace rather than in Squid's container namespace. Every other destination
uses the session's proxy credential and is subject to its policy. This exception
belongs only at the trusted gateway: a sandbox still has no direct egress route.

### Identity is a credential, not an address

Each node run is minted a **proxy token, separate from its gateway session
token** — one credential per boundary, so a sandbox reading its own `HTTPS_PROXY`
out of the environment learns nothing it can spend on the gateway. It reaches the
proxy as `http://<session_id>:<proxy_token>@semagentic-proxy:3128`.

The gateway uses the same credential at the proxy's host-published listener on
loopback. `semagentic-proxy` is an alias on a sandbox's session network and
cannot be resolved by the host process that runs the gateway.

### One proxy per project

Several projects can be served on one machine, and one Docker daemon can serve
several users, so every name the proxy makes is scoped by the project's instance
id: the container `semagentic-proxy-<instance>`, the uplink network
`semagentic-uplink-<instance>`, and a `semagentic.instance=<instance>` label on
every network and container. The host-side port is chosen free once per
`EgressProxy` and kept for its life, so a proxy restarted mid-run comes back
where the sessions already registered at the gateway expect it. Inside the
container squid still listens on 3128, which is what `HTTPS_PROXY` names.

Reconcile on start selects on the instance label and never on the session label
alone. Another project's sandboxes sit on networks that look the same apart from
that label, and removing them would cut a running project off the network.
Closing the proxy removes its uplink network too: Docker gives each network a
subnet from a finite pool, and one left behind by every project ever served
would eventually leave none for the next.

The container is `docker run -d --rm`, so it is detached from the server and
outlives one that never reaches its teardown. Only an orderly stop closes it;
a `SIGKILL`ed server leaves it running until the next `serve` of the same
project replaces it by name. The debugger is the usual source of that kill:
debugpy's Stop button kills the debuggee's process group with `SIGKILL` unless
the launch configuration sets `"onTerminate": "KeyboardInterrupt"`, which turns
the first Stop into a `SIGINT` the server's stop handler shuts down on. The
`Root: serve project` configuration in `.vscode/launch.json` sets it; a second
Stop is still the hard kill.

Proxy authentication rather than source address, because the credential names
the session independently of Docker's network addressing.

### The session file, and why it is a directory mount

The helpers re-read the file when its mtime changes, so registering a node costs
a file write and **no `squid -k reconfigure`**. The file has two pieces: the
top-level install allowlist, and the live sessions with their proxy tokens and
node names. Session changes are what happen per node run; destination policy is
install-level.

The directory is mounted into the container, never the file. The supervisor
replaces the file atomically, which swaps the inode, and a bind mount of a single
file follows the inode it was made with — so a file mount leaves squid reading
the copy that existed when it started, and revocation silently does not happen.

### One network per node run, and one way off it

A node's runtime gets its own `--internal` network with the proxy joined to it.
Its own, because two sandboxes on one network can reach each other and the grant
boundary is the agent (§1.5). Internal, because a sandbox with a route to the
internet has no reason to use a proxy at all.

That leaves the tool gateway unreachable — it is a process on this machine, and
an internal network has no route to it either. Rather than opening a second route,
the runtime reaches the gateway *through* the proxy, with `CONNECT` to the
gateway's address and port, allowed by an ACL naming exactly that. So the
sandbox's only reachable address is the proxy, and the access log at
`<project>/.semagentic/logs/proxy/access.log` is a complete record of what a node did on
the network — the tool channel included, attributed to the node.

Because that ACL names the gateway's port, and the gateway takes a fresh
ephemeral one each start, `squid.conf` is rendered *after* the gateway is up and
re-rendered whenever it restarts.

### The gateway egresses as its caller

The gateway makes provider calls for a runtime, so those calls reach the proxy
from the gateway rather than from the sandbox. Made as the gateway they would all
look alike: the audit trail would name one process for everything.

So `_Sessions` carries each session's proxy address, and a frame's handling is
wrapped in `egress_as` (`gateway/egress_opener.py`) — a thread-local, because one
connection is served on one thread, so the session a frame carries is the session
for the whole of its handling. `WebFetch` and `WebSearch` go through the same
opener, which keeps their traffic on the configured proxy.

### What a workflow is allowed

With the managed proxy, the running workflow's `egress_allowlist` is added to
the curated baseline, and a host that neither names is refused.
`apply_workflow_allowlist` always installs the result of `effective_allowlist`,
which is never empty, so an empty workflow list reaches the baseline and the
workflow's model hosts and nothing else. Provider API calls are outbound
requests too, but the curated baseline already covers them, so a list only has
to name the sites a workflow's tools should fetch.
An entry is an fnmatch glob on the host (`egress.host_matches`). A plain domain
also covers its `www.` host and no other subdomain, so an admin who writes
`espn.com` reaches `www.espn.com` too.

It belongs to the workflow rather than to a node because the proxy enforces one
policy for the whole run and cannot tell which node a request came from. One
proxy also serves the whole install, so this is install-wide policy set per run:
`apply_workflow_allowlist` installs it in `run_graph` before any node starts, and
two workflows running at once leave the later one's list standing for both.

The matcher itself is `semagentic/egress.py` and nothing else, copied into the
proxy image so Semagentic's bundled Squid helper applies one host syntax rather
than squid's `dstdomain` convention.

### When the install points at somebody else's proxy

The `egress_proxy_url` system setting names a proxy this install did not start.
The managed proxy does not run: no proxy container, no session networks, no
Semagentic allowlist, because the ACLs belong to whoever runs that proxy. A
workflow's own `egress_allowlist` is not enforced anywhere while it is set. Runtimes and gateway-owned
HTTP clients are pointed at it, and the user guide says the org proxy owns
destination policy rather than implying a boundary Semagentic does not control.

### What is enforced

With the managed proxy, every runtime is put on a session network whose sole
route out is the proxy. That is the enforcement boundary: a process in the
container can ignore `HTTPS_PROXY`, but it still has no route except the proxy.

## The graph

A node has a scope and an objective, consumes messages on named ports and
produces messages on named ports. `semagentic/graph/` holds the vocabulary both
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
admin declaring a node is what makes it findable, which is what removed the last
privileged node from the system.

**A port is an edge, named.** Nothing declares one. Every edge carries a name and
that name is the port at both of its ends, so the ports of a node are the names
of the edges that reach it. One name doing that work is what collapses several
separate decisions into one:

* two edges leaving a node under one name are one output port, and the producer
  emits once while each destination gets a copy — fan-out;
* two edges arriving under *different* names are two input ports, and the node
  waits for both — a join, with nothing marked required to obtain it;
* two edges arriving under the *same* name are one port fed from two places, and
  whichever arrives first gives the node a turn — which is also how feedback closes a
  cycle without adding a port the first pass would wait on forever.

**A workflow's interface is its interactive nodes, and nothing else.** No port is
ever declared. Every port that is not an edge is one of the two `can_interact`
opens — `input`, where everything from outside arrives, and `output`, which is
what leaves — so a worker node has no port onto the outside at all and its answer
has nowhere to go but back into the graph. That is what makes "what reaches the
outside" a question with one answer rather than a rule about which dangling port
counts, and it is why a pass's result and what a caller is told are the same
thing rather than two categories to keep apart.

**Communication ports are channel-neutral.** The relay and root handle
the differences between the Chat viewer and a messaging app. In either
case the node receives the message on `input` and replies on `output`.

**Cycles are allowed.** Feedback is ordinary — a reviewer sending work back is an
edge like any other — and refusing one was a consequence of scheduling by
topological order rather than a position anyone held. Taking turns (§Scheduling)
replaces that order, and a DAG is the case of it where every node takes one turn.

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

**The supervisor never follows a link inside a mount.** The supervisor is not
sandboxed, and a node can put a symlink anywhere in its own mount, `Bash`
included. The host resolves that link for whoever follows it. A link in an
outbox, followed, would read any file the user can read and carry it along an
edge or out to the chat. A link at `spec/node.json`, followed, would overwrite
any file the user can write. So every read and write the supervisor makes below
a mount goes through `graph/confined.py`. It opens each path component from the
workspace root with `O_NOFOLLOW`, reads a file only if it is a regular file, and
writes to a fresh `O_EXCL` temporary name that is then renamed into place. A
link in an outbox carries nothing. A link where a spec file goes is replaced. A
mailbox that is a link is removed and made again. A FIFO is not opened, because
opening one waits for a writer. `scratch/` is the one name the supervisor leaves
alone, because it never writes inside it. Without `dir_fd` support (Windows),
each component is checked with `lstat` instead, which refuses the same links but
leaves a window between the check and the use.

**Producing output has two routes on purpose.** `Emit` is the structured one: it
validates the port against the node's spec, so a wrong port name is a tool error
the model reads and corrects rather than a message that goes nowhere. Anything
else left in `outbox/<port>/` — a file written by `WriteFiles`, or by a shell command
— is harvested into an envelope, because that is a node producing something too
and refusing to carry it would make a node's real output depend on which tool it
happened to use.

### Images travel by reference

An image is made in one node, often passed through others, and shown to the
visitor, and it is too large to copy at every step. So it is stored once per
conversation and every message after that names it.

- **A tool's image is saved by the runtime.** `result_content()` in
  `mcp/client.py` keeps an MCP `image` block as an `ImageBlock` when its bytes
  are a PNG, JPEG, WebP or GIF by their first bytes (`graph/media.py`,
  `sniff_image`), whatever type the server declared, and no larger than
  `MAX_IMAGE_BYTES`. The gateway holds no workspace, so it returns the block
  over the tool socket. `runtime/tool_media.py` writes it to the node's
  `media/` folder through `confined` and replaces it with a note naming the
  path. The model is not shown the pixels; a node that wants to look can `ReadFiles`
  the file.
- **A message names its images.** `Emit` takes `attachments`: paths in the
  workspace, or `media:<id>` references to images the node was given. The
  runtime checks each path is an image in the workspace so the model can fix a
  mistake, and records the list in `Envelope.attachments`.
- **The supervisor stores each one once.** In `GraphRunner._settle`, before the
  turn's messages are queued or shown, `MediaStore.collect`
  (`supervisor/media.py`) reads each named path from the producer's workspace
  through `confined`, so a link carries nothing. It checks the type from the
  bytes again, because the runtime shares its sandbox with `Bash`. It writes the
  image to the conversation's `media/` folder, beside `mount/` and outside every
  sandbox, named by its SHA-256. The text's link to the path is rewritten to
  `media:<sha256>`, and `Envelope.media` holds `{id, content_type, size, alt}`.
  An attachment that cannot be carried is dropped with a notice; the message
  still goes.
- **A node may name only an image it has.** `media/given.json` lists, per node,
  the images it produced or was delivered. `_take` adds each image a delivered
  message carries. A reference not on the producer's list is dropped. Without
  that check a 64-digit id would be a way to name any image in the
  conversation, and an edge would become a read primitive. It is a file, so it
  survives a freeze and thaw.
- **A receiving node is told the references, not the bytes.** `AgentNode`'s
  briefing lists each image's reference, type, size and alt text.

**Leaving the graph.** An open output's `output` event carries `attachments`.
The page asks for each with `get_media` on the WebSocket, naming the job and the
id. `ConversationSupervisors.media` answers only for an id one of that
conversation's outputs named, and the answer is sent unlogged and unrecorded.
No HTTP route serves an image: the page's static files are served without the
token, and an image carries the same authority as the transcript. The page turns
the bytes into a `Blob` URL. `renderMarkdown` draws `![alt](media:<id>)` only
when the caller's `options.image` answers for that id, and the page answers only
for ids the message lists. Any other image, a remote one included, stays as text:
a remote image would be a request the model chose, to a host it chose.

**Channels.** For a channel conversation, `_event` in `root/conversations.py`
reads the output's images from the conversation's folder and sends them in the
`OutboundMessage` as base64, with `without_media_links()` taking the image
markdown out of the text. The relay holds no folder. Telegram sends each image
after the text with `sendPhoto`, or `sendAnimation` for a GIF so it keeps
moving. Discord sends all of them in one multipart message after the text.
Slack uploads each one with `files.getUploadURLExternal` and a POST to the URL
it names, which is held to `*.slack.com` and sent no token, then shares them
all in one `files.completeUploadExternal` after the text.
`ChannelHttp.request` takes `files` and `fields` for these uploads.

The images go when the conversation's folder does. A test session of a single
task (`spoken()`) carries no images: it has no conversation folder to keep them
in.

### Only an interactive node reaches outside the graph

`can_interact` makes a node the workflow's way in and out. It is the whole of the
difference: a node with the flag has two ports nobody declared — `input`, where
everything from outside arrives, and `output`, which is what leaves — and a node
without it has no port onto the outside at all. Every other node works from its
wiring, is handed messages on its input ports, and emits.

**What a person types is a message on a port, not a second way in.** A node has
one way to receive anything, and it is its inbox. A prompt handed straight to the
agent loop would be a channel no graph can wire and no other node has, and the
same agent would behave one way in a session and another in a pass.
`Session.run_turn` therefore delivers the text as an envelope and runs the turn
with nothing, which is exactly what `GraphRunner` does.

**Typing at a node that is not interactive is not a chat.** There is no way in
from outside to use, so the text is delivered once on the port the node's
upstream would have used. That is what the Test tab offers for a worker: the
message it is missing, rather than a conversation it cannot have. The page
collects that seed before starting the session, runs one turn, then shows the
result without another input box; ending the test is the only next action.

**An isolated task test does not change the node's port contract.** It builds
the node from its real spec and prompt, but runs no graph runner or neighbouring
task. The session reads every emitted output after the turn: open outputs are
replies to the tester, and wired outputs are sent to the client as explicitly
undelivered notes. The harness never invents a destination or a Test-only port,
so the node behaves as it would in a workflow. It clears persisted conversation
history before starting the runtime and when the test ends, so a test neither restores nor
leaves behind conversation state.

Task Test sessions are keyed by node name. Their status and transcript are
retrieved by that name, so changing Test tabs cannot display one task's events
as another task's test.

The system prompt's node communication section (`_node_communication`) is the
same mechanism for every node, stated from the node's side: messages on its
input ports arrive as a new user message; Emit on an output port is the only way
to send one; every message needs an answer sent with Emit, even one saying there
is nothing to add; calling Emit finishes its work on what it was given, and it
receives nothing more until new messages arrive. It lists the node's ports,
says which lead outside the workflow, and tells a node with none that it only
talks to other nodes. It says nothing about the node's role — whom to answer,
when to hand off, what to tell whom. That is the admin's prompt, which comes
first. Only a successful `Emit` call delivers a message: the runtime never
turns assistant text into an output.

**A node answers every message it is given.** Silence leaves the node that sent
the message waiting, and through it the visitor. A model does not always follow
the section, though: it writes its answer as a reply, or writes nothing. So when
a node that can call Emit ends a response with no tool call, `Agent.run` reminds
it once, as a user message, that nothing was sent and that every message needs
an answer, and names its output ports. A server that caches the prompt answers
that without reading the conversation again. If the next response calls no tool
either, the turn ends with the stop reason `sent_nothing`, and `GraphRunner`
reports the node failed. A response that stopped at `max_tokens` is not
reminded: the model was cut off, not unwilling, and the reminder would be
answered under the same limit. The turn ends with the stop reason `max_tokens`,
and `GraphRunner` reports the node failed with the limit and the setting that
raises it. Each provider reports that cutoff as `max_tokens`, Ollama's `length`
included. A node with no output ports cannot call Emit, and its
reply is all it produces. A successful pass that produces nothing on any port
gets a no-reply notice in the full transcript.

the only one it will get.
**A task remembers the conversation, not the turn.** A workflow starts a node
runtime lazily on its first turn and retains it until the workflow ends, so a
task carries its in-memory conversation through later user messages and graph
deliveries. The supervisor still writes `history.json` after each turn, so a
workflow restart or later resource-driven runtime eviction can restore it. A
runtime that has ended, after a fatal error or a crash, is not given another
turn. `GraphRunner._run_node` asks the backend whether it has `ended()`, and if
so releases it and starts a new one, which reads the node's `history.json` and
carries on its conversation.

So a turn loads `history.json` from its own workspace before it runs and writes
it back after, and `Node.history()` / `Node.restore_history()` are how that
reaches the agent. The file sits beside the mailboxes rather than in `scratch/`
because it has a lifetime of its own: `scratch/` is the task's and stays as long as
the workspace does, the mailboxes are one turn, and this is one conversation.

**One conversation can span many passes.** Each `run_graph` request
starts one pass. For a chat this can be a message, a voice call or a
turn triggered by an event. Closing the editor leaves the conversation
running. **End this chat** in History sends `end_workflow` with the job
ID. Root ends that conversation and keeps its transcript. A later
message opens a fresh folder for every task in the conversation.

**A settled interactive pass waits; it does not complete the conversation.** A
successful pass in a workflow with an open input port reports
`waiting_for_input`, keeping the workflow view and its retained node runtimes
available for the next message. `completed` is reserved for a successful
workflow that has no open input port.

**A task receives stable rules once and new work per turn.** The system prompt
carries the node communication section above, once. The structured Emit
definition is the authoritative port list. Each turn adds only newly arrived
work. A single
short message on an interactive node's external `input` port is passed through
verbatim; internal, multiple, or shortened deliveries include only the metadata
needed to distinguish them and a `ReadFiles` path when a preview is shortened. A
message is shortened only for a node granted `ReadFiles`. A node without it is given
every message whole, because such a path is useless to a node that cannot call
`ReadFiles`.
Topology and lifecycle rules are not repeated in user-role context.

**An Emit completes the turn, on any port.** A *turn* is one round of a node's work:
the agent loop run once over the messages delivered to it, from the first model
call to the last. The word is for developers only. Nothing the model reads uses
it, because the model is never told what it means; the prompt and the Emit
description describe the same mechanism in what the model observes, and
`test_nothing_the_model_reads_says_turn` keeps it that way. Once a successful Emit call is
made, the agent loop records the results of that response's tool calls and
stops without asking the model for another completion. What a node emits is
delivered only when its turn ends, so a completion after an Emit to another
task holds that task back while producing nothing it can deliver: text is not
sent, and any other message the node means to send belongs in the same
response. The Emit tool's description and the node communication section tell
the model this.

**What the node emits is the answer.** A tool call is a step; the Emit is the
reply. `Dispatcher` sends what the node put on a communication port after the
turn, and `GraphRunner` announces the same thing as each turn produces it — a
client drawing only the event stream would show a node reporting how many bytes
it wrote and never what they said. Because a communication port is the only kind
that leaves the graph, there is no second category of output to tell apart from
this one.

### Scheduling

`supervisor/runner.py` starts a pass, gives each node a turn once its ports hold what it
needs, and collects what came out.

**A node takes a turn when its messages have arrived.** There is no order to walk. A
node takes a turn when all of its wired input ports hold a message; a message on an *open* port
gives it a turn on its own, because an open port is the outside speaking, and the outside
does not wait for the other ports. Both conditions are read off the wiring — nothing
declares them, and there is no required/optional flag on a port, because an input
port with an edge into it already has a supplier the graph promised. A node with
no input ports at all takes one turn at the start, since nothing will ever arrive to
give it another. Ready nodes run on a bounded thread pool.

**A runner runs one part of the graph.** `GraphRunner` is given the tasks it
gives turns to: a conversation's runner gets the tasks outside every scheduled chain,
and a scheduled run's gets one chain. It still reads the whole graph, for the
edges and the checks, but nothing outside its tasks takes a turn. A chain's pass has
no seeds. It is started by `openings`, which maps the scheduled task to the
schedule's text, its first turn. A pass that a publish started has no seeds
either, and maps each listener it wakes to the publish's text. A task with an
opening takes a turn whatever waits on its ports, the way a message on an open port
gives it one.

**A node may take many turns in one pass.** That is what makes feedback ordinary:
a reviewer sending work back to a drafter is an edge like any other. Each turn
takes one message per port and those messages are gone, which is what keeps a
cycle from going round on work it has already done. Nothing else bounds a cycle:
a loop whose condition is never met keeps taking turns until the workflow or the server is
stopped. **A pass ends when no node can take a turn** — not when every node has run, because with a cycle there
is no such moment.

**Messages wait in a queue outside every mount point.** A workspace is prepared
before each turn, and preparing clears the two mailboxes so a node reads the
messages it was given rather than those and everything before them. A producer may
take another turn before its consumer does, so a message left in the producer's outbox
would be erased by the producer itself — the supervisor copies the payload out at
produce time and parks it under `queue/<node>/<port>/`, which no sandbox can see.
The queue belongs to the conversation, not to one pass. A message still waiting
when a pass ends is the next pass's input too: a plan that reached the front
door after its turn failed is read with the visitor's next message instead of
being lost. `Session.end_workflow` empties the queue when the conversation ends.
A frozen conversation keeps it, with what its tasks remember.

**Each reached node owns one session for the workflow.** Its id, token and grant
are registered before its first turn and revoked when the workflow ends. The
same live runtime takes the later turns, while distinct nodes retain distinct
sessions and grants.

**A failed node takes another turn only on a new message; nothing is skipped.** A
failure is often a moment's, such as a dropped connection, so a message that
reaches the node afterwards gives it another turn. Each turn takes the messages it
was given, so a node that keeps failing uses them up rather than looping. Its
consumers are not marked anything at all: they were never
scheduled, and a node waiting for a message that never came is the ordinary state
of a node with nothing to do rather than a fault to report. An error nobody
declared is deliberately not caught there — it happened in the supervisor rather
than in a sandbox, so it goes to the fatal boundary like any other unknown.

The pass's outcome is everything put on an open output port, kept as each turn
produced it rather than read out of the outboxes at the end — a node takes more
than one turn, and by the end its outbox holds only the last thing it said. Each is
also announced as it happens, because an open output is somebody outside waiting.
Nothing is filed: the result answers a request, and an archive would be a staler
second copy of it.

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

### Voice calls

A voice call is held by the runtime of the task it is on, in its container. The
session with the voice model goes through the gateway, which holds the key. The page
only captures and plays audio. So a tool call reaches the runtime directly and the page
cannot forge one, and no token ever reaches a browser. The channel model of §1.7 is
unchanged: a voice task is an interactive task.

```
Chat viewer ⇄ built-in chat server ⇄ relay ⇄ root ⇄ child supervisor ⇄ runtime ⇄ (egress proxy) ⇄ gateway ⇄ (egress proxy) ⇄ voice model
```

**A task chooses its voice model, and no shared code knows which it chose.** A task is a
voice task when its own `model` starts with a prefix an adapter claims
(`NodeSpec.voice_model`). There is no flag to disagree with that, and `known_models.yaml`
says nothing about it. A model named only in the workflow's `defaults` does not count.
The page gets the prefixes from `list_known_models`, so a name typed by hand is recognised
as well as a listed one. The `voice` block holds how the task talks and does not make it
a voice task. It is kept on any model, so changing the model back and forth loses nothing.
`runtime/live_providers/` holds one adapter for each API, the only code that
knows that API's messages. `LiveCall` tells an adapter what it means to say, and reads
what it sends back as events (`Heard`, `Said`, `Audio`, `TurnComplete`, `ToolCall` and
so on). `tests/test_voice_neutral.py` fails if a vendor's name reaches the shared code,
and a made-up protocol in `tests/test_voice_runtime.py` runs a whole call.

These are not `runtime/providers/`, whose `Provider.stream` takes one request and streams
one reply, where a voice model holds a two-way session open for the whole call.

To add a voice model, add its adapter, its row in `_ENDPOINTS` in `gateway/live.py`, its
host in `LIVE_HOSTS` in `egress.py`, and its key in `secrets.py` if it needs a new one.
The last three are outside the adapter on purpose: an adapter runs in the sandbox, and
where to connect with which key is what a sandbox must not choose.

**A voice task works only during a call.** A voice model cannot take a typed turn, and a
task has one model. `VoiceEnabledRunner._ready` never offers a voice task a typed turn, so
what reaches its ports between calls stays queued until `Call.feed` passes it into the next
call. `Session.run_turn` refuses typed tests on a voice task, and
`ChannelDriver` refuses typed messages from visitors outside a call.
`GraphSpec._voice_problems` requires Chat server for workflow calls.
`chat_server_problems` checks built-in hosting and the single interactive task
against project settings. The agent still builds a typed
provider it never calls, and `_allow_model_host` keeps that provider's address out of the
egress allowlist. An event a voice task listens to starts no turn, and its text is lost.

**A Test session can hold a call, with no runner or child supervisor.** `TestCall` in
`supervisor/call.py` holds the session's runtime through the same `call` verb. It runs on its own
thread, unlike a typed test turn on the dispatcher's worker, because a call lasts minutes and the
request that hangs up has to get through. While it is open the runtime is reading its stdin for
call frames, and a request sent to it would never be answered, so `Session._refuse_during_call`
turns them away and `status` answers from what it held when the call started. Ending the session
hangs up first. The editor requests the selected node's audio rates with
`call_info` and sends its audio through `Dispatcher._read_from` by node.
The Test transcript shows the task's Emits without running connected tasks.

**Visitor calls use the admitted chat.** The [built-in server](chat-server.md#built-in-hosting)
pairs the visitor's socket with a private relay connection. `ChannelDriver`
submits a call on the open input's task. The same chat and call request ID
must match the pending pass for audio or hang-up to reach its child. Audio
is unlogged and goes only to that visitor. Spoken text is recorded as
`call_said` and sent through the chat reply path. Each new call reads the
current profile through the session's memory grant. A reconnect within
the same call keeps the same prompt. GPT-Live receives explicit instructions
to delegate introductions and memory lookups to its tool model when memory
is available. **Hang up** closes the call and sends the same end marker as
**End this chat**. A dropped socket alone ends the call while keeping
the conversation open for the visitor to resume.

**Voice has its own code path.** The rule to keep is that a workflow with no voice
task runs no voice code, and that typed code has no branch for a call:

| Layer | Voice code | What it adds to shared code |
| --- | --- | --- |
| Runner | `supervisor/call.py` | `Session.run_graph` picks the runner class, `_allow_model_host` |
| Backend | `call`, `call_write` | Nothing in `run_turn`, `_stream` or `_write` |
| Runtime | `runtime/live.py` | The `call` verb, and dropping call frames outside a call |
| Gateway | `gateway/live.py` | One method in `_serve_frame`, the grant in `_Sessions` |
| Root | Parts of `conversations.py` | A `call` field on a pending pass, like `chain` and `wake` |
| Page | `web/voice.js` and `chat_serv/viewer/voice/call.js` | Call controls with shared `voice-audio.js` and `voice-worklet.js` |

**A call is one pass, and each spoken exchange is one turn.** A turn is the same thing
it is for a typed node: one round of a node's work, with its output collected at the
end. Two things differ, and they are why `VoiceEnabledRunner._schedule` is a loop of
its own rather than branches in `GraphRunner._schedule`:

- The typed loop ends when nothing is running, and a silence on a call is exactly that.
- The typed loop runs each node's turn on the worker pool. A call would hold one of
  the `max_parallel` slots throughout, which could leave none for the workers it is
  waiting on. So a call runs on threads of its own.

The rules for who takes a turn stay shared: `_ready`, `_can_take_turn`, `_take` and
`_settle`. A change to the shape of the typed loop does not reach the call's loop by
itself, so change both. A retained runner is `VoiceEnabledRunner` only if a voice task
is among its tasks. A scheduled chain cannot contain one, so its runner is always plain.

**The voice model decides when a turn happens**, not the runner. The runtime reports the
end of one with `call_turn_done`, on an adapter's `TurnComplete` or `Interrupted`. An Emit
made with no speech under way is a turn of its own, because nothing else would end one.

**A call never empties the node's mailbox.** `_take` empties it to prepare a turn, and
could then wipe an Emit that has not been collected. So `Call.feed` passes queued
messages straight into the session, and `Call.forget_collected` removes only the
outbox files it delivered. It collects envelopes and not loose files, because an Emit
may be under way, and its payload is written before its envelope. A message in the
session cannot be read back with the ReadFiles tool, and its images are not passed on.

**GPT-Live's tools are called by a second model, and `LiveCall` cannot tell.** GPT-Live has no tool
calls of its own. Its session uses Responses delegation: it hands work to `_RESPONSES_MODEL` over the same
connection, on the same key and host. The adapter offers that model the task's granted tools, and
reads each of its function calls as `ToolCall`. So a call takes the path every voice model's does, through
`_call_tool` and `Agent._dispatch`. The result goes back as `function_call_output`, followed by `response.create`,
because a result alone does not resume that model. Parallel calls are off, because a call runs its tools one
at a time. Every tool is a function and none is a hosted tool such as `web_search`, which would run outside
the task's grants and the gateway. The second model is a constant, so an admin chooses one model for a task,
as on any other voice model. Its validation of the tools happens after the session starts, so the adapter
reports that failure as `WorkFailed`, as it does a failed response. `LiveCall` then tells the model, which tells
the visitor, rather than leaving it waiting.

**A model that marks no turns has them ended by a timer.** GPT-Live is full duplex and reports no
turn end or interruption. `turn_gap_seconds` makes `_watch_audio` end a turn after that long with
no transcript text either way. Audio does not count: on real calls its traffic matched a continuous
24 kHz stream for the whole call, however little was said, so it would keep a turn open until the
call ended. A pause in the middle of what someone is saying splits their turn, which costs a second
chat bubble and nothing else.

**Calls use the task's grants.** `LiveCall` offers the definitions from
`Agent._tool_defs` and runs requests through `Agent._dispatch`. This checks
the grant even if a model names a tool it was never offered.

**A command run by `Bash` gets no stdin.** The runtime's stdin carries every frame the supervisor sends,
and on a call that includes the audio and `call_end`. A command that inherited it could read them.

**A tool never holds up the call.** `_read_model` is what moves the model's audio to the page, so a tool
run there would silence the model until it finished. Any tool but Emit runs on the `live-tools` thread,
one at a time in the order asked, as a typed turn runs anything that changes something. Emit stays on the
reading thread because it only writes a file, and a request for a worker should not wait behind a slow
tool. So an Emit asked for after a slow tool can go out before that tool finishes. A result does not end a turn, because it leaves
nothing to collect. It is not written to the node's conversation history either, which holds the transcript, so the next
call has what was said about it. A tool still running when a call ends finishes, and what it found goes
nowhere: `LiveCall.send` drops it and the connection is closed.

**`speak` says whether a result is worth talking about.** `LiveCall` passes it to `tool_result`, and an
adapter turns it into what its API offers. A message going out is nothing to speak about, and a failure or
a tool's result is, once the model has finished what it is saying. On Gemini these are `SILENT` and
`WHEN_IDLE`. GPT-Live has no equivalent, so its adapter ignores `speak`.

**What a call tells the model depends on its wiring and its tools.** `_call_instructions` describes handing work
off only when a task has a connection to another node. With none, nothing can answer an Emit, and a model told otherwise
says it is waiting for an answer that never comes. So with no tools either, it is told it cannot look anything up. An
open `output` port is described as what it does on a call: text on the visitor's screen, not read aloud, with no reply. The
source and published folders are named only to a model with a tool besides Emit. A tool that is refused is still
recorded as a call and a failed result, so the transcript shows what the model tried.

**A voice task sends to one worker, through one connection.** `GraphSpec._voice_problems`
reports anything more. A voice model cannot be relied on to say which of several a request
is for. A task needing several puts one in front of them that passes the work on, which
keeps the routing in the workflow where the admin can see it. It holds for every voice
model, so changing a task's model cannot break its wiring.

**A reply is a message, not an answer to a call.** The admin wires an edge back, and what
comes back arrives on the voice node's input port as it would for a typed interactive
node, under the same rules, so two wired input ports are a join here as well. Nothing
pairs an Emit with what returns. So Emit is answered at once, and a voice node with no
edge back is told, through `Port.returns`, that no reply will come. What an adapter does
with an arriving message is its own: Gemini's goes in as `realtimeInput.text`, and GPT-Live's as
`session.commentary.append`, which holds at most 500 tokens, so a long one goes in pieces.

**The runtime cannot interrupt its own read of stdin.** So a call that ends from its
side (the model going away, or no audio from the page for `NO_AUDIO_SECONDS`) sends
`call_over`, and the supervisor answers `call_end`. Frames may still be on their way
when a call ends. Nothing answers them, or the reply would be read as the answer to
the next request, so the main loop drops them. For the same reason nothing is sent
after the verb has answered, even by a tool still running on its own thread.

**Audio is marked `unlogged`, and `message_entry` honours that** at every hop. Root's
`_call_audio_out` also keeps it out of the conversation's record. On the way in it is
read in `Dispatcher._read_from` rather than queued for the worker, because speech that
waits is speech that arrives late, and transport does not give it a rid, because each
rid is a write to disk. `Call` drops audio past `_OUTGOING_FRAMES`, so a stall on the
way to the model loses a moment of speech rather than building up a delay or blocking the
wire to root, which also carries root's answers. What is said is recorded as
`call_said` events, and each turn's transcript is written to the node's conversation history.

**The gateway dials, and only for a granted session.** The supervisor grants one provider
over the pipe when it starts the runtime of a voice task (`grant_voice`), the one that
task's model needs, so no sandbox can ask for it or spend another provider's key. The
destination is that provider's row in `gateway/live.py`, not named by the caller. A key
may be in the URL, where a provider documents no other way, and the URL is written to the
socket and nowhere else. `worker.py` reads the key, keeping
`gateway/live.py` out of the set of modules that can reach the keychain. After the
upgrade, a connection is the session's: one line each way is one WebSocket message, and
none is logged. `_Sessions.end` closes open sockets itself, because the proxy checks a
tunnel only when it opens.

**A voice model's host is allowed per workflow.** A row in `LIVE_HOSTS` need not be in
`KNOWN_EGRESS_HOSTS`, which applies to every install. `run_graph` adds it after
`apply_workflow_allowlist` on every pass of a workflow with a task on that model, because
that call replaces the list and a call reconnects as long as it lasts. Under an org proxy,
that proxy decides.

**A connection may not last a call.** When an adapter says `MoveConnection`, or a
connection ends and `can_resume` says it can carry on, `LiveCall` opens a new one. A close
code that says the request was refused (`_NOT_RETRIED`) ends the call instead. How a call
resumes, how much conversation history it starts with, and how a message arrives without cutting off
what the model is saying all differ by API, so each is the adapter's.

## A node's prompt

A node's own prompt is the whole of its system prompt. There is no shared base
text underneath it, because a base prompt describes one agent and this system
runs several with different scopes: a bookkeeping node told it is a coding
assistant is being told something false, and every node would carry instructions
about work that is not theirs. `build_system_prompt` adds context rather than instruction
— the date, and the tools this node actually has — both facts about the run that
a node cannot look up. A task with access to a visitor's memory also gets the
`# User memory` section the gateway writes ([Per-visitor memory](#per-visitor-memory)).

**A prompt is a file, at both ends.** It is authored as `prompts/<name>.md`,
paired with `nodes/<name>.json` by name alone — no key points either way, so
there is one place a prompt lives and nothing to keep in step. `NodeSpec.prompt`
is therefore the one field no spec file carries; `load_node` fills it from the
file beside the spec, and a `prompt` key written into the JSON is refused with a
message naming the file to write instead, since ignoring it would leave a prompt
the admin wrote and nothing applied.

The same split survives into the workspace: `spec/node.json` is the structure and
`spec/prompt.md` is the prose. The supervisor writes both before the sandbox
starts and the runtime reads both, so no frame carries any node's prompt past a
sandbox that should only know its own. `AgentConfig` has no prompt field for the
same reason: it is not a setting a client may send.

What a node is working on *this run* is a different question with a different
answer every time, so the inbox is described in the turn instead — which keeps
the system prompt exactly the text the admin authored.

## The project's files, and a node's workspace

One folder holds everything a project keeps: the folder `semagentic init` made a
project and `semagentic serve` was pointed at. Its top holds what configures
the project — `workflow.yaml`, `docs/`, and `system/` with the project's
settings and the model ids it noticed; `.semagentic/` inside it holds what
running it produces. `home.project_root()` answers the first and
`home.semagentic_home()` the second. All of it belongs to the supervisor, which
is not sandboxed and reads and writes it directly. These subtrees of it are
ever handed to a sandbox: `.semagentic/conv/<id>/mount/<name>/`, bind-mounted
into that node's container at `/workspace`; `code/<name>/` at `/code` when
the task has a Code bundle; each `.semagentic/published/<task>/`
the node's `uses_files_from` names, at `/published/<task>`, read-only; and, for
a node whose `publishes` is on, `.semagentic/conv/<id>/publishing/<name>/` at `/publish`. One
node at a time. The workspace and code belong to the task. The published
inputs belong to the tasks that produced them and are mounted read-only.

**A child supervisor gets the project and its execution root.** It resolves
shared code from beside the authored workflow and looks up the project instance
id for container labels. The project and execution root arrive in the
`configure` frame.

**The tree itself is not repeated here.** It is written out once, with what
lives in each folder, in the docstring of `semagentic/graph/layout.py`; that is
the canonical listing and the place to change it. Three things follow from the
mount line, and they are the whole of the scoping:

**A task's files use container paths.** The container sees its workspace at
`/workspace`, optional code at `/code`, and any published inputs or outputs
assigned by the supervisor. Host document paths remain outside the runtime.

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
`semagentic.graph` is handed them, never the project folder itself, so nothing
in the sandboxed half can work out where anything else is.

**The workspace.** A node works in its own folder, and that folder is the only
host path its sandbox is given. The supervisor owns the choice: `working_dir` is
overwritten on every config it builds, so neither the directory the admin ran the
command in nor a value in a client payload can move a node. A client that could
name the folder could name any folder, which would make the mount a suggestion.
`prepare_node_workspace` creates it before the runtime starts, because Docker
creates a missing bind-mount source as root and would leave the node a workspace
it cannot write in.

**Inside it**, four things, split by who writes them: `.semagentic/` holds what
the node *is* — its spec and its prompt, written by the supervisor into the one
directory `WorkspacePath` already refuses file-tool writes into; `inbox/<port>/`
and `outbox/<port>/` are the two mailboxes; `scratch/` is whatever the node keeps
between runs, which exists because a node may be stateful and needs somewhere
that is not wiped when the next run delivers new inputs.

The spec inside the workspace is a **copy**. A node can write in its workspace,
so a spec it could rewrite is a scope it could widen: the authored file stays
outside, and the copy is rewritten from it before every run.

This is a layout rather than a boundary in one respect worth stating plainly:
everything in the mount is writable by the node it belongs to, `inbox/` and
`spec/` included. A node cannot reach another node's — that is the mount, and it
is real — but it can rewrite its own. What it gains by doing so is bounded: the
prompt is read once when the session starts and rewritten from the authored file
before every run, and what arrives in the inbox next is whatever the supervisor
delivers after clearing it. Holding either read-only against `Bash` would take a
second mount for each, which is not worth the split.

**Task documents stay on the host.** `save_graph` creates `docs/<name>/` for
the admin's documents. Root indexes the files and the gateway returns
passages through `DocumentSearch`. `rename_node` moves the folder with the
task and `remove_node` deletes it together with its indexes.

**Which node runs.** The caller says. `Supervisor._node` looks the name up in the
graph and refuses one that is not there, naming what it could have named. Naming
*nothing* is a different question — a session with no graph behind it, which is
the interactive case — and that is answered by constructing a graph of one node
(`interactive_node`, called `session`). It is not a node in anybody's graph and
has no standing in one; if the admin has written `nodes/session.json` it is read
like any other spec, and absent, it runs with no prompt, because inventing one
would be the global prompt this design removed under another name.

**Whose config, resolved where.** The chain is CLI flags → the node's own
`config` → the workflow's `defaults` → compiled defaults, all resolved in the
supervisor, in `_cfg_for`. That is not tidiness: the middle layer is keyed on the
node, and the supervisor is the process that reads the graph. Which is why the
client sends only what a run named explicitly rather than a resolved
`AgentConfig` — a full config from that end would overwrite the node's own with
the client's guess at it, since every field would be present in the payload.

**Three levels of configuration.** A node's own config (`AgentConfig`) is
per-session and goes to the runtime. A workflow's settings (`WorkflowSettings`)
are written into the workflow document, so a workflow opened on another install
runs with the same answers. `system/settings.yaml` carries what the *install*
runs with, and travels nowhere. There is nothing in it to remember: which node
runs is the admin's graph to say, per run.

**Nothing is configured through the environment.** `system_settings.load()`
reads the file and `system_settings()` hands it to whoever asks; a reader takes
the field it wants. No setting is copied into a variable on the way, so no value
in this system can arrive from the shell that launched the command. The settings
file is the only place an admin changes one, and `constants.py` holds what an admin
does not change at all.

The settings, and what each one decides:

| Key | Meaning |
| --- | --- |
| `log_path` | A directory for root-owned per-conversation audit logs, default `logs/`, resolved from the install root unless absolute. |
| `auto_save_interval_seconds` | How often an open editor saves the graph. |
| `history_policy` | What is done with a conversation that outgrows the context window. The editor writes it into every node's `context_management` as it saves, which is where it takes effect. |
| `egress_proxy_url` | An organisation's proxy this install did not start. Setting it stops semagentic running one of its own. |

An empty value counts as unset. A key this version does not recognize is ignored
rather than fatal, and `load()` treats an unreadable or malformed file as absent
for the same reason: these are settings, and refusing to start over a stray
character would make every run depend on a file nobody may have opened.

A bad value is answered for where it is read, not where it is written. The
`resolved_*` methods fall back to a compiled default for an interval that is not
a positive number, or a history limit that is not a positive whole one, so
saving a nonsense value cannot be what stops an editor saving.

**The project is a command-line argument, not a variable.** `home.project_root()`
raises until `home.set_project()` has been called; there is no default folder to
fall back on. It has to work that way: the project locates the settings file, so
it is resolved before any setting exists, and anything settable from outside the
process would be choosing which project every other setting is read from.
`semagentic serve` and a child supervisor's `configure` frame are the callers in
the product; the test suite is the other, giving every test a temporary project
of its own.

**One server per project.** `semagentic serve` holds an exclusive `flock` on
the project directory for the life of the process. Two servers on one project
would share its instance id and with it every Docker name, so the second would
remove the first one's proxy and networks. The lock is released when the
process exits, however it exits.

**The instance id scopes the project's Docker resources.** Empty `init` writes
it into `.semagentic/instance.json`: a slug of the folder name plus six
random hex digits, because a folder name alone is not unique — two projects
called `work`, or two users on one Docker daemon who both called theirs
`gameday`. Moving the folder keeps it.

**`init` on a folder that is already a project clears it and makes it again.**
Empty `init` clears all files and subdirectories in an existing project and
creates a fresh instance id. An import clears the managed project files
through `workspace.delete_project_files` and keeps unrelated files and the
instance id. The `--from` file is loaded before cleanup. Initialization holds
the directory lock throughout the operation, so a running server is refused.
A folder that is not a project and holds a `workflow.yaml` is refused.

**The project file is a format, not a file the project keeps.**
`root/project_file.py` reads and writes it. The ZIP holds a `project.yaml`
manifest with `workflow`, `channels`, and `mcp_servers` sections and separate
editable files under `code/<task>/` and `docs/<task>/<source>/`. The manifest's
`code.files` names paths within the task's archived code folder. `init --from`
restores those files to the workflow bundle and stores the configuration in
`workflow.yaml`,
`.semagentic/channels/<channel>/config.json` and
`.semagentic/mcp/<server>/config.json`, and
`semagentic export` builds the file back from those. Export defaults to ZIP and
reports progress by archive member. Light export (`-l`) writes standalone YAML
with document source references and omits task code bundles and their generated
tool grants. `init --from` selects the importer by extension and also accepts
standalone YAML project files with inline code.

**The version is the Semagentic release that wrote the file.** The workflow
writer uses `semagentic.__version__` for authored files, execution snapshots
and embedded workflows. Both project exporters write that same value in
the manifest. The file readers and the chat relay use the same
`protocol_major` parser to check versions against the running release. The manifest and
workflow can differ in minor or patch number. Loading leaves the source
unchanged. Saving writes the running version.

An archive is validated and its documents staged before `init` can clear an
existing project. Code entries must match the manifest's code paths and document
entries must belong to a source folder within a task in the workflow. Archive
members are read by name and documents are restored through confined writes.
Search indexes are derived state and are rebuilt after import.

- **A channel section carries only `admission`**, the one setting an admin
  makes in the editor. `init` builds the stored spec from
  `default_channel_spec` and replaces the admission. The keychain entry name
  and the provider hosts are never read from the file. A file that could set
  `secret_key` could have the relay send another keychain entry to the chat
  service as its bot token, and one that could set `provider_hosts` could widen
  where the process holding that token connects.
- **`allow_from`, invites and the cursor are never written.** They record who
  was admitted on the exporting install. The exported text is built from named
  fields, so a field added to `ChannelSpec` later is not exported until someone
  adds it here.
- **An export holds only the workflow's input channel**, the `input` in the
  workflow's settings. The channel store keeps the settings of a channel the
  workflow used earlier, and exporting those would describe a project other
  than the one that runs. A channel with no stored settings yet is exported
  with its defaults, which is what `ensure_channel` would store on the first
  run.
- **An unknown top-level key is refused, and so is an unknown key in a
  channel or an MCP server.** A section added later makes an older build
  refuse the file instead of starting the project without it.
- **An MCP server section carries its URL, secret name, and the header or
  query parameter, and never its approved tools.** See [MCP servers](#mcp-servers).
- **`write_channel_config` takes the state folder as an argument for `init`**,
  for the same reason `delete_project_files` takes the project folder.

The admission in a file was chosen on another install, and `anyone` opens the
workflow to every sender who finds the bot. `init` prints each imported
channel's admission for that reason.

**Export is a command, not a client request.** The file is written on the
machine that holds the project, at a path given on that machine's command line.
No client request names a path on the server, so there is none for writing this
file either. It reads the saved configuration and source files, so it takes no
lock and can run while the project is served. A ZIP is written to a temporary
file and replaces the destination after the archive closes successfully.

**The listening port is remembered.** `instance.json` also records the port the
project last served on, and `serve` uses it again while it is free, choosing and
recording a free one otherwise. A stable port matters because the browser keeps
its job history per origin, and an origin includes the port. `--listen` names an
address outright and is not recorded.

**A client edits these over the wire.** `get_system_settings` and
`save_system_settings` are separate dispatcher verbs from the graph's, because
they are a separate document — and keeping them apart is what stops a client
writing the install's settings by describing a graph. A save takes only the
fields `known_field_names()` names, writes the file, and applies the result to
the running supervisor, so a client is never told a setting took while the
supervisor still runs on the old one. The settings ride along with the `attach`
reply as well: a client without them would autosave on the wrong interval until
a second request answered.

**What is compiled in.** `constants.py` holds the values that are the same for
every run of a version: the runtime and proxy images, the container CLI, the
workspace subdirectory, the three provider base URLs, the gateway's default bind
address, and whether the supervisor writes a log at all. These decide things
like whether the agent runs in a container, and where an API key is sent — the
tier the design is about rather than a preference. `constants.py` imports
nothing from the rest of the package, because the logger and the sandboxed
runtime both read it and an import reaching into the supervisor would pull the
supervisor into the sandbox image.

Two values that were once configurable are now neither a setting nor a constant.
The gateway's bind address is passed on the worker's command line
(`gateway.bind.BIND_HOST_FLAG`), because it is the supervisor telling its own
child what to bind rather than anything an admin chooses. A working tree bound
over the image's source is a constructor argument to `ContainerLauncher`, passed
by whoever is doing that.

`tests/test_supervisor_settings.py` holds the rule rather than leaving it to care:
no module may read one of these names from `os.environ`, and no module may keep
a constant naming one.

**What the client is told.** The runtime sees `/workspace`. The supervisor adds
the host workspace path to status replies it sends the client.

## Where the runtime runs

`ContainerLauncher` is the only runtime launcher. It runs `docker run -i --rm
--read-only --cap-drop ALL --security-opt no-new-privileges`, a bind mount at
`/workspace`, a read-only one at `/code` for a configured Code bundle, a
read-only one at `/published/<task>` for each published folder it reads, a
read-write one at `/publish` when it publishes, a tmpfs
at `/tmp`, and the invoking uid so files the agent writes stay owned by the
user. It never adds `-t`: a TTY rewrites the byte stream and
corrupts JSONL framing.

The runtime and proxy Dockerfiles make their copied Python code readable by
the invoking uid, including when the build context has owner-only modes.

The container invariants worth stating explicitly:

**No secret crosses the boundary in the environment.** The only variables set
inside the container are `PYTHONUNBUFFERED` and `PYTHONDONTWRITEBYTECODE`, neither
read by this code. The session token arrives in the `start_session` frame over
stdin, so it appears neither in `docker inspect` nor in what `Bash` reads from
`env`.

**The gateway binds an address the container can reach.** A container's own
`127.0.0.1` is the container, so the supervisor binds the address of Docker's
network, asked of the daemon rather than assumed — a daemon with a custom `bip`
uses another range. That address is on this machine only where Docker runs directly
on it. Docker Desktop runs Docker in a VM, so its networks and their gateways exist
only inside the VM, and binding one fails with "Cannot assign requested address".

`gateway_bind_address` therefore tries the bind and falls back to loopback, which
the VM forwards to under `host.docker.internal`. It tries rather than checking the
platform because holding the address is the condition that matters. The worker
still reports the address it bound, because the supervisor's own connections to the
gateway come from this machine. `gateway_host_in_container` renames loopback only
where an address is handed to a container: the proxy's configuration in
`EgressProxy.start`, and the endpoint in `as_seen_by_runtime`.

Both the proxy and a runtime without a session network get `host.docker.internal`
from `--add-host`. `semagentic serve` checks that squid can connect to the gateway
before it accepts a client, because otherwise a host that blocks the connection
shows up later as every tool call failing with a proxy error.

**The image is checked before it is run.** `docker run` on a missing image writes
pull progress to the same stdout the JSONL protocol uses, so `_require_image()`
inspects first and reports what to do as a plain startup failure.

**A release runs only the images built with it.** `sh/build/build.sh --release`,
which `.github/workflows/release.yml` runs, pushes the runtime and proxy images to GHCR, then writes
their references, each with its version tag and digest, into `semagentic/images.json`
in the wheel. The images have to be pushed first because the digest does not exist
until then. Before publishing to PyPI, the release workflow installs the
wheel in an isolated environment and runs `semagentic --help` to check that
the CLI imports its packaged modules. A test bundle comes from the same
script and the same steps. It loads the images into local Docker instead,
and `images.json` names them by local tag. `constants.py` reads that file,
so the image is still fixed by the build and not by the user's environment.
`pull_published_images` downloads what is missing when `semagentic serve` starts, and
sends the progress to stderr, where it cannot reach the protocol. The file is
gitignored, so a source checkout has none: it runs the `:dev` images and never
downloads them, because a downloaded image would run published code in place of the
checkout's.

**A release publishes the Debian source that the images' licenses require.** Most
Debian packages in the images are under GPL-3, an "or later" GPL or LGPL, or a
permissive license. Those let the source be offered from another server, so
`NOTICE.md` points to snapshot.debian.org. GPL-2, LGPL-2 and LGPL-2.1 without "or
later" have no such clause. The source has to be offered from the same place as the
binaries. `sh/build/debian-packages.txt` lists every Debian binary package in the two
images and marks those packages `ship`. The marks are per binary package because one
source package builds several binaries under different licenses: `libcom-err2` comes
from e2fsprogs but holds none of e2fsprogs' GPL-2 tools. After it pushes the images,
`build.sh --release` copies each image's dpkg database out for both platforms, without
running the image. Then `sh/build/debian_source.py` checks every installed package
against the list, and stops the release on one the list lacks, because nobody has
reviewed its license. A base image can gain packages with no edit to this repository,
for example when the `python:3.12-slim` tag moves to a newer Debian. For each marked
package, the script downloads the version of the source package it was built from,
from snapshot.debian.org, and checks each file's SHA-1. That archive keeps every
version Debian has published, while the Debian mirrors drop a version once a newer one
replaces it. Both images start from `python:3.12-slim`, so they carry one Debian
release, and each source package ships in one version rather than two. The release pushes the
source as `ghcr.io/semagentic/gpl-source:<tag>`, a `scratch` image with one layer per
package version. It is built with `SOURCE_DATE_EPOCH=0` and `rewrite-timestamp`, so an
unchanged version produces the same layer, and the registry stores it once across
releases. A test bundle skips all of this, because it is not given to anyone else.

**Stopping an agent means stopping its container.** `docker run` is only a client; killing
it leaves the container running with nothing reading its output, so `stop()` stops
it by name first. Each agent container carries a `semagentic.session=<id>` label so a
supervisor that crashed can find and remove what it orphaned (§3.6), and a
`semagentic.instance=<instance>` label so that cleanup never reaches another
project's containers.

## Logging

When `audit_mode: true`, one root-owned JSONL audit file per conversation, at
`<project>/.semagentic/logs/<id>_log.jsonl`. The `log_path` system setting is
a directory relative to the state folder unless it is absolute. The root routes
its child-supervisor and gateway frames for an execution into that execution's
audit file. With audit mode off (the default), no audit file is created, and
no process makes entries for that conversation. Building, redacting and
encoding an entry costs the same whether or not it is kept, and a streamed
reply produces one per chunk in two processes. Ending the conversation removes
its execution root; with audit mode on, the root and audit log are retained.

**How "make none" reaches each process.** The logger treats a process whose
output is `none` and which has no sink as discarding (`logger.discarding()`):
`log_message`, `log_fatal` and `write_entry` return before building anything.
Root runs on `none`, so root is always discarding for its own entries. A child
learns the same thing from `--no-log` on its command line, which its `__main__`
guard reads through `child_output()`:

* **Child supervisor.** `SupervisorProcess` passes `--no-log` when it has no
  audit path.
* **Runtime.** `ContainerLauncher._argv` passes `--no-log` when the supervisor
  that starts it is discarding. The flag is part of the runtime image's
  interface, so the image must be rebuilt with the code that passes it.
* **Relay.** `RelayProcess` passes it when root is discarding. Relay entries
  go to root's own log, which root does not write.
* **Gateway.** One gateway serves every conversation, so there is no single
  answer for it at launch. Root marks a control frame `"log": false` when its
  conversation has no audit log (`conversation_log.audited()`), and a session
  registered by such a frame keeps that mark. The worker makes no entry for a
  frame or session marked this way. Its unmarked entries go to root as before.

**How an entry finds its conversation.** Most entries route by identity.
`SupervisorProcess` writes its own transport entries, and drains its child's
stderr, straight to `self.audit_log_path`. A child supervisor serves one
conversation, so there is nothing to work out.

The gateway is the exception, because one gateway serves every conversation. Its
entries reach root two ways, and `semagentic/conversation_log.py` handles the two
separately.

* **Root calls the gateway.** The call runs on the reader thread of the child
  that asked. `SupervisorProcess._service` names the conversation with
  `serving()`, and `GatewayProcess` reads it back with `current_tag()` further
  down the same stack. It is a `ContextVar` rather than a global because several
  children can be inside a gateway call at once, and each thread has to see its
  own value.
* **The gateway worker streams upward.** Those entries arrive on one stderr pipe
  shared by every conversation, drained on a thread with no caller above it.
  Nothing on that thread knows whose entry it is. So root sends the tag down on
  the control frame, the worker stamps it on what it writes, and
  `write_conversation_entry()` files the entry on that stamp.

The tag is the conversation's execution root name. The audit file is named after
the same thing, so the two agree without a second identifier to keep in step.

A tool frame's tag comes from the session it presents, never from the frame. A
sandbox that could name its own conversation could write into another one's log.
Control frames may declare it, because that pipe has one writer: root.

Routing never reads `rid`: an entry is filed by its tag. An entry that arrives
with no live conversation to place it goes to root's own log rather than being
dropped.

**A rid names one request from outside, everywhere.** Root gives one to each
request that comes into the system: a channel's message, when
`ConversationSupervisors.submit` takes it, and a request from the page, as
root's transport reads it (`Transport.stamp`, set by a dispatcher given
`mint_rid`). Every frame sent while handling that request carries the number,
on every hop and in every log. A frame no outside request caused has none: the
teardown of a conversation that went idle, or of a server stopping. A stop the
page asked for carries the rid of that request, into the child's teardown.

The numbers come from `RequestIds`, one count for the project, saved to
`.semagentic/request_id` before each is handed out. A count per log would
restart at 1 whenever a conversation thawed, and give one conversation two
numbers, one in root's log and one in the conversation's. A count per client or
per child is worse: every reconnect and every thaw starts again.

Matching a reply to its request is a different job, and each hop does it its
own way. The page numbers what it sends with `id`, and the dispatcher puts that
`id` on every frame it sends for the request until the result, then forgets it.
An `id` is the sending connection's own, so a new connection clears the ones
left. A child matches root's answers by the `id` on `root_request`. The pipes to
the runtime and the gateway carry one exchange at a time, so their replies are
matched by order.

The root is the only process that appends audit files. The gateway calls
`force_stream_output()` in its `__main__` guard, and the runtime, child
supervisor and relay call `child_output()`, which streams unless given
`--no-log`. Streamed entries are JSON lines on stderr, which the parent drains; the client queues its entries and forwards
them over the control channel at moments the supervisor is reading — forwarding
during a streaming turn would fill the pipe while the supervisor blocked writing
the next event to a client that had stopped reading, wedging both.

Entries carry `rid`, which `tools/log_to_csv.py` groups them by. Within a
group it folds the two entries of one message, the sender's send and the
receiver's receive, into one row with the latency between them. A request and
its reply are two messages, so two rows. The page's send of a request has no
rid, because root gives it one on receipt; the tool gives the send the rid of
its receive (`adopt_rids`). It pairs entries within a log; it does not decide
which log they belong to.

`_redact()` masks any field whose key names a credential — `token`,
`session_token`, `api_key`, `authorization`, `x-api-key`, `passphrase`, `password`
and the rest of `_SECRET_KEYS` — before an entry is written. It matches on the key
rather than the shape of the value, because a secret is identified by what it is
for. A diagnostics bundle that leaks a session token would be worse than no bundle
at all (§6.5).

It also writes an image's bytes as their length. An image travels as base64 in a
`data` field beside its `media_type` or `content_type`: from the gateway to the
runtime, and from root to the relay. A map is hundreds of kilobytes, and the log
is for reading. A `data` field with no type beside it is kept.

A frame marked `unlogged` makes no entry at all. That is how the audio of a voice
call stays out of the log at every hop it crosses.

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

`tools/log_to_csv.py` accepts the audit file to convert. Supplying the
conversation's `<instance-id>_log.jsonl` keeps every transport hop for that
execution in one trace.

## Boundaries that are tested, not just documented

The claims above are about processes, so they are tested as such rather than
asserted in prose:

| Test file | What it holds down |
| --- | --- |
| `tests/test_secret_process_boundary.py` | Only `gateway/search.py` and `gateway/worker.py` may reach the secret store — checked statically, by import graph in live client/supervisor/runtime processes, and behaviourally by driving a real credentialed tool call and proving the keychain was untouched in the runtime. A positive control asserts the gateway *does* load it, so the suite cannot pass by the capability having disappeared. |
| `tests/test_process_boundaries.py` | The runtime package imports nothing from outside itself, never names the gateway implementation, and cannot construct a gateway of its own; the gateway outlives the session and is closed even on a fatal one; every session gets its own identity, registered before the runtime starts; and a terminal's interrupt is the supervisor's to act on — three real processes and one real group signal, asserting the shutdown handshake completed and nothing died of the signal itself. |
| `tests/test_secrets.py` | The per-platform store selection, the env escape hatch, lazy resolution, and the passphrase flow — including that nothing reads `keyring_key`. That the encrypted file's entries are read at the same time, a locked file is not read, and one unreadable entry leaves the others read. |
| `tests/test_builtin_chat.py` | Built-in and external chat isolation, visitor sign-in, sharing, the round trip through the container and relay, and scheduled announcements on two separate Chat viewers. |
| `tests/test_container_launcher.py` | The `docker run` argv, and the errors for a missing image or a missing container runtime. Also that a node run gets its own network rather than a name for this machine, and that the proxy credential never reaches the command line, which is the same property the session token has and for the same reason. |
| `tests/test_agent_workspace.py` | That a node works in its own folder rather than the admin's directory, that no config payload can move it, that the folder exists before the runtime starts, that a node is told what it is inside its own workspace and finds no other node's prompt there, and that the spec it can rewrite is a copy. |
| `tests/test_supervisor_settings.py` | That a setting in `settings.yaml` reaches the code reading its variable, that the environment still wins over it, that unknown keys survive a rewrite, and that nothing in the file says which node runs. |
| `tests/test_graph_spec.py` | Every refusal the validator owes the admin, one per rule: a bad name, an edge to a port no node has, a cycle, a duplicate edge, an agent node with no prompt, a function node with no callable — plus the topology a run depends on, the report a client draws the graph from, and that a node authored whole is the node its two files read back as. |
| `tests/test_scheduled_runs.py` | That a scheduled run runs its chain from the schedule's text, starts in a folder of its own with only what its chain published, publishes every task's files when it succeeds and none when a task fails or it times out, that two runs of one chain never overlap while two chains may, and that a run the server died in is ended. |
| `tests/test_published.py` | That a version is staged as a copy, goes out by switching `current` only when it changed, keeps the one before it, and follows no link a task left; that a publishing folder is refilled in place and the later of two conversations wins; that readers get each folder read-only and publishers theirs read-write; that a conversation's runner runs no chain task and a chain's runs only its own; that a woken listener takes a turn with nothing on its ports; that the node is told the folders and when each was published; and that a rename moves the folder and its listeners. |
| `tests/test_conversation_publishing.py` | That a conversation task that publishes is staged before its child starts, publishes and raises `publish` after a pass that succeeds, changed or not, raises nothing for a publisher that did not run, and is put back after one that fails; that a conversation starts from another's publish; that an event's message wakes its listeners with no notices for a person and raises no event; that a scheduled run raises `publish` whether or not it changed anything, and a failed one raises nothing; that delivery wakes an event's listeners in every chat and reaches nobody for an undeclared event, an event nobody listens to, or a stopped workflow; and that each admitted visitor chat receives its own listener turn. |
| `tests/test_mailbox.py` | That delivery copies rather than moves, that fan-out gives each consumer its own, that nothing half-written is ever visible, that a payload name cannot climb out of the mailbox, and that a file left in an outbox counts as output. |
| `tests/test_workspace_links.py` | That the supervisor follows no link a node leaves in its mount: a linked file, envelope, payload or port in the outbox carries nothing; a FIFO does not block; a linked spec file or spec folder is replaced rather than written through; and emptying a mailbox removes links without following them. A positive control checks that regular files are still read and written. |
| `tests/test_graph_runner.py` | That the edges are the schedule, that independent nodes really do run at once, that every node run holds its own session and token, that a failed node fails its descendants and not the run, that the outcome is the sink outputs, and that a tool result's interactive app is sent on as the gateway holds it for that node's session. |
| `tests/test_node_kinds.py` | That a function node runs its own code, cannot load any from outside its workspace, and is handed its inputs as plain data; and that `Emit` refuses a port the node does not have. |
| `tests/test_process_logging.py` | That a passphrase and a session token never reach the log. |
| `tests/test_gateway_proxy.py` | That gateway-owned outbound requests get the provider headers they need without making the gateway responsible for destination policy. |
| `tests/test_egress_proxy.py` | The managed proxy's host matching and session file: that a glob covers subdomains and not the domain, that a plain domain covers its `www.` host and nothing deeper, that the matcher allows everything on an empty list while a workflow that lists nothing reaches only semagentic's own hosts, and that a workflow's authored entries are lowercased, cut back to their host, with blanks dropped, and refused with the reason when what remains is not a host name. Then the file squid's helpers read: that a live session on its own token authenticates and a wrong one does not, that a session absent from the file may reach nothing, that revocation takes effect without restarting squid, and that a file which will not parse leaves the last good answer standing rather than refusing every live session. |
| `tests/test_egress_container.py` | The egress boundary against real containers, because none of it means anything faked: that a node reaches what the allowlist names and is refused what it does not, that a sandbox has no route of its own to the internet or to the tool gateway, that it reaches the gateway through the proxy anyway, that **one sandbox cannot reach another**, and that the access log names the node that reached out. Skipped without a container runtime, or when the proxy or probe image is missing or built for another platform than this machine's Docker runs — which is not the same as passing. |
| `tests/test_proxy_http_stream.py` | That a streamed response arrives a frame at a time rather than as one body, and the desync that would follow if it did not close cleanly: a consumer abandoning a stream part-way must not leave its remaining frames for the next call to read as its own answer, whether it closed the stream or merely dropped it. Also that the buffered path keeps its own method, that a second caller cannot interleave on one link, and that a stream whose gateway session ends stops reading upstream. |
| `tests/test_websocket_transport.py` | The wire a browser will use, spoken as a browser speaks it: a real handshake checked against RFC 6455's own example, masked client frames, a fragmented message reassembled, a ping answered mid-message, and the refusals — no token, wrong origin, unmasked frame, a length larger than this end will assemble. That an origin named with `--allow-origin` is admitted, matched on scheme, host and port, and that it admits no other origin and still needs the token. Also that a line client is still served on the same port, and that a client which says goodbye and then lingers does not hold the session open. For the page: that it and every asset it names — scripts, stylesheet, icon sprite, both font files — are served from this port with the right content types and are named by nothing outside it, that a path it does not have says so, and that the route table admits no traversal and no method but `GET`. For the doorman: that the page and a refusal are both answered *while a session is running*, that a second client waits unanswered and is handshaken when its turn comes, and that past the queue's bound a client is told rather than held. |
| `tests/test_authored_graph.py` | That a client can author a graph, remove a node from it, and then run a node of it, without a session existing at all — which is the shape of the thing under test. Saving a graph writes each node as the two files `load_node` reads back, with the prompt beside the spec and never inside the JSON; a name that is not a node name is refused before anything is written, as is an agent node with no prompt, and one unwritable node leaves the whole graph unwritten. What is loaded is what may be sent again, wiring included, and a spec the saved graph does not name is out of play. Deleting a node takes both its files, its entry and every edge at either end of it, keeps what it wrote in its workspace, is not an error for a node already gone, and refuses a name that is not a node name. Then the whole of what the Test tab does, plus every authoring verb routed by `Dispatcher`, over a real socket — save, start, and the fact that starting a second node stops the first node's runtime and drops its turns from the transcript a later client is caught up from. |
| `tests/test_recent_models.py` | That the curated ids carry the provider that serves them, arrive grouped by it, and route to that provider, and that the engine names offered are prefixes the runtime routes; that the model ids an install has run are remembered, most recent first, deduplicated and capped; that a file which will not parse offers nothing rather than failing, because a client that cannot be told what ran before offers less rather than not connecting; that the id recorded is the one the config chain ended on and not the one a client asked for; and that the list is answered before any session exists. |
| `tests/test_supervisor_transport.py` | That one session contract holds over both transports — the same `Supervisor.serve` a browser is served by, driven by the line client in `tests/supervisor_client.py` — and that a listening supervisor refuses to bind anything but loopback. For stopping: that `request_stop` ends a session through its own teardown and not around it, that a stop arriving mid-turn waits for the whole turn and loses no event, that a client dying mid-turn leaves its session running for the next client to attach to, and that a failure which is *not* the client's stops the server. |
| `tests/test_mcp_client.py` | The MCP client against a server on loopback: the handshake, both reply forms, paging, a session the server ended, and each refusal — a redirect, an oversized or malformed reply, a protocol version it does not speak, a request the server makes of it. |
| `tests/test_gateway_mcp.py` | That a session may call only what its grant names, built-in tools included; that an MCP tool is described only to a node granted it; that the live tools are compared with the approved fingerprint before the first call and a changed server is refused; that a built-in secret is never sent to a server; and that `mcp_review` serves only a session registered to review. |
| `tests/test_mcp_store.py` | That editing a server's URL or secret withdraws its approval, that a hand-edited hash vouches for nothing, what a node's session is granted, the two-request approval, the review's proxy identity and allowlist rule, and the whole path through a real gateway process. |
| `tests/test_unattended.py` | That a credential file gives its one line and is refused when missing, empty, longer than a line, or readable by others; that a token file refuses a guessable token or one a URL would have to escape; that unlocking from a file gives the gateway the passphrase before the relay, gives a wrong one to the relay never, and reads nothing when no store is locked; that the running record follows start and stop; and that the status file is written at start, kept current, readable by others, and removed at close. |
| `tests/test_chat_server.py` | That two visitors each see only their own chat while the relay sees both in one stream; that the cookie is a secret apart from the chat id; that `latest` never goes back after rows are deleted; that a reply sent twice under one `reply_id` is written once; that every endpoint needs the protocol version, the relay's need the current token, and no answer carries CORS headers; the per-visitor and per-address limits; and that the standalone package remains independent and the relay speaks only the wire protocol. Then the relay's chat server plugin against the chat server over a real socket, carrying a visitor's message in and its reply back out. |
| `tests/test_chat_page.js` | That the chat page shows HTML the workflow writes as text and makes no element of it, links only `http` and `https` addresses, and contains no call that parses text as HTML or runs it as code. |
| `tests/test_memory_isolation.py` | That one visitor's search and tools cannot reach another visitor's facts; that a tool's input cannot name a folder, a visitor or a path, and a path-like fact id is refused; that root grants memory only from its own binding and only to the bound task; that a session with no grant is described no memory tool and refused one, and a tool list naming one grants nothing; that a conversation's grant lacks the compaction task's `MemoryListRecent` tool; that the account and email never reach a child's request, a file, the grant on the wire or the prompt section; and that a compaction task holds one visitor's grant, no tools of its own, no publisher and no egress allowlist. |
| `tests/test_chat_server_identity.py` | That the chat server accepts a note signed with its secret and refuses a bad signature, an expired note, or any note when it has no secret; that logging in, logging out and switching accounts each start a new chat; that account and email reach the relay's items; and that the relay refuses malformed ones. |
| `tests/test_session_lifetime.py` | That a session belongs to the server and not to the page watching it: that closing a tab leaves it running and tears nothing down, that the next tab is served without waiting and is caught up on the turns and prompts it missed, that it continues the same runtime rather than a fresh one, that a second tab displaces the first and says so, and that ending a session is something a client has to ask for. |

Adding a module to `ALLOWED_SECRET_READERS` is a security decision, not a refactor:
it widens a secret's blast radius by one process.

## Package layout

```
semagentic/
  root/             the server an admin runs: the project, its clients and conversations
    project.py      semagentic init and serve: the project folder, its instance id,
                    the one-server lock, and the remembered port
    project_file.py the project file: what init --from reads and export writes
    unattended.py   serve's options for running with nobody at the editor:
                    credential files, unlocking from a file, --start, the status file
    sources.py      a client's source requests: list, upload, build an index
    memory.py       whose memory a message is, the binding to one task, the
                    editor's memory requests, and Forget visitor
    compaction.py   compact each visitor's memory and rebuild its index
    chat/           project-wide built-in chat
      hosting.py    container, visitor port and private relay connection
      preview.py    Chat viewer and API on the editor's forwarded port
      sharing.py    provider selection and project-scoped credential location
  supervisor/       session lifecycle, launchers, gateway process, log writing
    server.py       the process: the accept loop, the gateway it owns, stopping
    dispatcher.py   the client seam: reading a connection, routing every verb
    session.py      one node's session: its runtime, and what it runs with
    backends.py     the container backend, which starts and drives the runtime
    runner.py       scheduling a graph, and carrying data along its edges
    call.py         a voice call, and the runner of a workflow that can hold one
    settings.py     settings.yaml: the settings this install runs with
    proxy_process.py  the egress proxy container: its lifetime, the session
                    file it is read from, and one network per node run
    models.py       the curated model ids, and last_models.json: what this install ran
    workspace.py    the install's files, and the per-node workspaces
    transport.py    the client seam: a child's pipes, a socket, or a WebSocket
    httprequest.py  the HTTP request a browser client opens with, and the answers to it
  relay/            the channel plugins, and the process they run in
    relay.py        the plugin contract, and the only reader of channel tokens
    spec.py         ChannelSpec, and each built-in channel's secret and hosts
    channel_http.py   a plugin's HTTPS calls, through its channel's proxy identity
    channel_ws.py   a plugin's held-open WebSocket, through the same identity
    plugins/        telegram, discord, slack, chat_server
  web/              the workflow editor, served on the supervisor's client port
    dashboard.py    the route table: which file a request path names
    workflow.js     the workflow being authored, its two-way map to a graph,
                    and the panels that draw it
    theme.js        which of the two themes is drawn, decided before first paint
    app.js          the connection, the gate, and the tab with a session behind it
    markdown.js     answers and MCP tool descriptions, rendered to DOM nodes
                    and never to HTML text
    messages.js     what is wrong, said in the editor's terms: a workflow
                    problem by its code, any other error tidied
    icons.js        the icon sprite, written out rather than fetched
    index.html      the page and its stylesheet — no build step, no CDN
  gateway/          credentialed tools, provider key injection, the only keychain reader
    egress_opener.py  the opener a request is made with: the caller's, not this
                    process's, so the proxy log names the node that caused it
    doc_search.py     the DocumentSearch tool: a task's search of its indexed sources
    memory.py         the memory tools: one visitor's profile and facts, for one session
  memory/           per-visitor memory; left out of the runtime image
    files.py        profile and fact files: ids, front matter, caps, atomic writes
    users.py        users.json: each signed-in account's user id, email and chats (root)
    search.py       one visitor's search: the index's current hits and the facts since
    framing.py      memory shown to a model as data, and the # User memory section
    grant.py        the memory grant root gives one gateway session
  index/            search indexes over a task's source folders
    chunk.py        Markdown and text, split into chunks that name their lines
    store.py        one SQLite file per folder: build, search, and whether it is current
    embed.py        the embedding providers, and the request each takes (gateway)
  mcp/              MCP servers; each module names the process it runs in
    spec.py         a server's configuration, tool naming and the tool-list
                    fingerprint, shared by root, the supervisors and the gateway
    client.py       the protocol client: initialize, tools/list, tools/call (gateway)
    tools.py        what one session may call, and its MCP calls (gateway)
    store.py        each server's configuration and approved tools (root)
    admin.py        a client's MCP requests: configure, review, approve (root)
  proxy/            the egress proxy's side, copied whole into its image
    squid.conf.in   the config the supervisor renders per install
    sessions.py     the session file, and how a helper notices it changed
    session_auth.py who is this? -- one live session, on its own token
    session_acl.py  may this live session reach that host under the install policy?
  graph/            what a node is, what travels an edge, where it sits
    spec.py         Node, Port, Edge, Graph — what makes one runnable, and
                    the reading and writing of the files they are authored in
    envelope.py     one message on one port, written whole or not at all
    confined.py     file access below a root that follows no link
    mailbox.py      an inbox, an outbox, and the copy that crosses an edge
    layout.py       what is inside a node's workspace
  runtime/          the agent loop, providers, workspace tools — the sandboxed half
    server.py       one node's session, its verbs, and its system prompt
    nodes.py        what runs when a node is scheduled: agent, function or tool
    live.py         a voice call: threads, tools and turns, on any voice model
    live_providers/ one adapter for each voice model's API
    providers/      anthropic, openai, ollama adapters over a common event set
    tools/          read, write, edit, ls, glob, grep, bash, todo, emit
  egress.py         the host matcher used by the managed egress proxy
  websocket.py      the WebSocket frame codec, for the server end and the client end
  home.py           the project folder and its .semagentic state folder, standard library only
  secrets.py        the Secret contract, the per-platform stores, one per project
  config.py         AgentConfig and layered settings resolution
  logger.py         JSONL entries, redaction, per-process output mode
  constants.py      what this build is fixed at, standard library only
  system_settings.py  what the install runs with, and the file it lives in
  startup_env.py    .secrets.local parsing, standard library only
Dockerfile        the runtime image used by agent tasks and the built-in chat server
Dockerfile.proxy  the egress proxy image: squid, plus the helpers that answer
docs/
  design/           this file, the architecture doc, its diagrams and PDF build
  user/             the user guide
tools/              keychain import, log-to-CSV
chat_serv/          standard-library chat server
  core/             visitor and relay protocol, identity and SQLite
  external/         website service, commands and optional demo
  builtin/          managed socket server, voice, maps and Docker Desktop bridge
  shared/           website bubble and shared browser code
  viewer/           built-in viewer, settings, voice, maps and vendor files
  sharing/          provider interface, Cloudflare implementation and quick tunnels
  examples/         custom website bubble
tests/
```
