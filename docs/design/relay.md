# The relay: chat channels as a way into a workflow

How a message sent from a chat app — Telegram, Slack, and whatever comes after —
becomes a workflow pass, and how the answer gets back.

**This is a proposal. None of it is built.**
[designs.md](designs.md) describes the mechanisms that exist in the tree today;
this describes one that does not yet, so the two are kept apart until it lands.
The section numbers cited as §n.n are
[semagentic-architecture.md](semagentic-architecture.md)'s.

- [The shape](#the-shape)
- [Root and supervisors](#root-and-supervisors)
- [Why the relay is a process of its own](#why-the-relay-is-a-process-of-its-own)
- [Pull and push](#pull-and-push)
- [Inside the relay](#inside-the-relay)
- [The wire between the relay and the supervisor](#the-wire-between-the-relay-and-the-supervisor)
- [Credentials the supervisor never holds](#credentials-the-supervisor-never-holds)
- [The supervisor's side](#the-supervisors-side)
- [Two chats, compared](#two-chats-compared)
- [Lifetime](#lifetime)
- [What does not change](#what-does-not-change)
- [Decisions still open](#decisions-still-open)
- [Implementation plan](#implementation-plan)

## The shape

A workflow already has exactly one opening onto the outside world: an
interactive node's `input` and `output` ports. `graph/spec.py` says so in the
comment above `COMM_IN`, and says the names are channel-neutral on purpose —
"a prompt typed by a person is the channel bound to them today, but a schedule
firing or a message arriving from somewhere else is the same port and the same
envelope."

The relay is that other channel. It is a process that runs channel plugins,
announces arrived messages to the supervisor, and sends replies back out. A
plugin owns the network protocol for the service it speaks to: Telegram code is
the only Semagentic code that opens Telegram's API, Slack code is the only code
that opens Slack's, and so on.

```
                  ┌──────────────┐
    commands ───▶│              │
    (stdin)       │              │
                  │    RELAY     │
    events   ◀───│              │
    (stdout)      │  telegram.py │
    logs     ◀───│  slack.py    │
    (stderr)     └───────┬───────┘
           ▲               │ HTTPS_PROXY: relay/telegram
         │               ▼
         ┌─────┴──────┐                    ┌───────┐     ┌──────────┐
         │ SUPERVISOR │                    │ SQUID │───▶│ Telegram │
         └─────┬──────┘                    └───────┘     └──────────┘
           │
           ▼
   ┌────────────┐
   │ GraphRunner│──▶ node sandbox ──▶ the model
   └────────────┘
```

Two words are used precisely throughout and do not mean the same thing:

- a **channel** is one chat service. Telegram is a channel. It is the domain
  word, and it is what a user configures.
- the **relay** is the one process those channels' plugins run in.

## Root and supervisors

The process that accepts browser clients and owns the install is the **root**.
It owns what an operator authors: `workflow.yaml`, install settings, channel
configuration, participant invites, the relay, the gateway and the proxy. It
does not run a participant's workflow itself.

A **supervisor** is one child process root creates for one conversation. It
owns one execution of the authored workflow: its dispatcher, graph runner, node
runtimes, transcript, workspace, pending queues and log. Root chooses an opaque
instance id, snapshots the authored workflow into that execution root, and
passes the root to the child. A raw provider conversation id never becomes a
path component.

The package split follows that ownership:

```
semagentic/root/          install-lifetime process, channels and child registry
semagentic/supervisor/    one workflow execution and its node runtimes
```

`semagentic.root` owns the authored workflow, channel configuration and
admission, relay, gateway, proxy, per-conversation audit logs, and the registry
of conversation supervisors. `semagentic.supervisor` owns exactly one execution root. It runs
that workflow snapshot and starts its node runtimes. It streams execution log
entries to root, which writes the audit log outside the execution root. It
reaches root-owned gateway and proxy lifecycle operations through its
child-process wire; it never imports root's live process handles.

```
Telegram participant ─▶ relay ─▶ root ─▶ supervisor ─▶ node sandboxes
                       │
Telegram participant ◀─ relay ◀─ root ◀───┘
```

Several participants can therefore use one Telegram bot without sharing a
model history, workspace, mailbox, runtime or transcript. Root serializes
messages for one `(channel, conversation)` and may run different supervisors
concurrently, subject to install-wide limits.

```
~/.semagentic/
  workflow/workflow.yaml           root-authored workflow
  system/settings.yaml             root settings
  channels/<channel>/              root-managed channel configuration
    config.json                  secret_key and allow_from
    state.json                   cursor and channel state
    invites.json                 pending participant invite hashes
  conv/<instance-id>/              one supervisor-owned conversation
    workflow.yaml                root's snapshot, renewed when the conversation thaws
    mount/<node>/                one node's sandbox-visible workspace
    queue/<node>/<port>/         supervisor-only pending envelopes
    conversation.json            which conversation it is, and whether frozen or ended
    transcript.jsonl             the conversation's events
  logs/<instance-id>_log.jsonl    this execution's audit log (audit mode only)
  proxy/                           shared proxy configuration and grants
```

`queue/` remains outside `mount/`: a node sees only the messages the supervisor
has delivered into its inbox, not work waiting to be scheduled. A channel
conversation that goes quiet is frozen: its supervisor stops and
`conv/<instance-id>/` is kept, so the chat's next message carries on in it. An
ended browser conversation keeps its folder the same way. Only falling past the
workflow's `max_saved_conversations` removes `conv/<instance-id>/`. No audit log
is written unless `audit_mode: true`; that setting retains both the run and its
audit log after the conversation is gone. Project reset is refused while the workflow
is running, and otherwise deletes every `conv/<instance-id>/` with the rest of the
project's state.

**Ending a conversation happens in two parts.** `ConversationSupervisors.end`
removes the registry entry itself. It then starts a thread to stop the child
supervisor, which keeps `conv/<instance-id>/` and tells the child to keep its
nodes' memory. `_freeze` has the same two parts.

Removing the entry belongs in the caller. Once `end` returns the conversation is
unreachable, so the next message on it starts a fresh child rather than reaching
one that is being stopped.

Stopping the child is the slow half. It waits for a container to stop, which is
longer than *End this chat* should hold the browser, and by then nothing needs
the answer.

`wait_for_ended` covers the one caller that must wait. `close` uses it on the way
down, where returning early would leave children running with nobody to stop
them.

## Why the relay is a process of its own

Three places this code could live, and the reasoning that lands on a fourth
process rather than either of the two that already exist.

### Not in the tool gateway

The gateway is a **responder**. Every loop in `gateway/worker.py` is a read
loop: the control pipe reads a frame and answers it, the tool socket reads a
frame and answers it, and if nobody sends it anything it does nothing at all.
It holds every secret the user owns, and it derives who is calling from which
of its two routes a frame arrived on rather than from anything the frame
claims.

A channel is the opposite of all three. It initiates. It holds long-lived
connections to a third party. It decodes bytes whose content an attacker
chose. Putting it there would mean hostile input parsed in the address space
that holds the keychain, and a third caller class that is neither the
supervisor nor a sandbox, which is exactly the distinction the two-route model
exists to make.

### Not in the supervisor

The supervisor is the most privileged process that holds no secret: it shells
out to `docker run`, it mints the session ids and tokens that grant access to
the gateway, and it owns the authored graph and every node's workspace. §3.4
already says of it that it "should be the smallest, and it should never parse
model output."

It does parse untrusted input today — browser frames — but not input an
attacker chose. A browser frame comes from a page the listener itself served,
over loopback, carrying a token that page could only have obtained from the URL
the listener printed, with an origin check the browser will not let a page
forge. Nobody outside can make the supervisor decode bytes of their choosing.

A chat message is the opposite: anyone who can find the bot can put arbitrary
content into the fields the decoder reads. In Python the realistic failure is
not memory corruption but a wrong type raising inside a thread, an unbounded
allocation from an uncapped field, or a path built from a platform-supplied id.
Those cost a channel when they happen in the relay. They cost the process that
runs Docker when they happen in the supervisor.

### The split that actually matters

"Channels in the supervisor" bundles two things, and only one of them is in
question:

| Piece | Where it belongs | Why |
| --- | --- | --- |
| **Transport** — the poll loop, the HTTP calls, decoding provider JSON, reconnect and backoff | the relay | it is I/O with a third party and decides nothing |
| **Driver** — admission, which workflow a message feeds, turning it into a pass, turning an output into a reply | the supervisor | it decides, and deciding is the supervisor's |

So the relay carries no workflow policy. What a message *does* stays where
every other decision in the system is made. The relay does normalize and bound
provider payloads before they become Semagentic messages, because the
supervisor should decide on a small internal shape rather than parse Telegram's
raw JSON.

### The process boundary, and the container question

§1.4: "Most of the security win is at the process boundary, not the container."
That holds here. Moving the transport out of the supervisor already takes it
away from the Docker socket, the keychain import path and every node workspace,
and it costs a spawn.

A container would add one increment: a network on which only the configured
egress proxy is reachable. That is worth having and is not urgent. The reason
the egress proxy *must* be a container does not transfer — squid is a container
because a node's network is created `--internal`, which leaves it no route out
at all, and the only way to be reachable from such a network while also having
a way out is to be a container attached to both. Nothing needs to reach the
relay, so that argument is absent.

Containerize it if channel plugins ever become installable by anyone but us
(§6.1) — at that point the container stops being an increment and becomes the boundary that
makes third-party plugins safe to run at all.

## Pull and push

The phrase "incoming message" hides two different network shapes, and the
difference decides how much infrastructure is needed.

| Shape | Who dials | Needs a public address | Channels |
| --- | --- | --- | --- |
| **Poll** | we do, repeatedly | no | Telegram `getUpdates` |
| **Dial out and hold** | we do, once; they push over it | no | Slack Socket Mode, Discord, IRC |
| **Webhook** | they do | yes, plus TLS and an open port | Twilio, LINE, Slack HTTP mode |

Only the third needs anything listening. For the first two, **the connection
and the data travel in opposite directions**: the relay makes an ordinary
outbound HTTPS request, the far end holds it open until there is something to
say, and the message arrives as the response.

That is the whole reason this feature does not require an inbound listener, a
certificate, a tunnel or a forwarded port. An install behind NAT on a laptop
can run a chat channel.

Inside our own processes the direction is the other way round: the relay
announces to the supervisor without being asked. That is a push, and it is
available because the relay *can* reach the supervisor — it is its child and
owns a pipe to it.

**Pull where we cannot be dialled, push where we can.**

### Shape 2 costs something the other two do not

**Shape 1 is ordinary HTTPS, but it still belongs to the channel.** Every
Telegram call is one request and one JSON response — the long poll is just a
GET the far end declines to answer for twenty-five seconds. That can look like
the gateway's `proxy_http` shape, but putting it there would give every
registered runtime a way to ask the gateway to open Telegram. Telegram is not a
model endpoint or a shared credentialed tool; it is one channel provider, and
only the Telegram channel should be able to reach it.

So the plugin opens the provider URL itself, through the configured egress
proxy. Under the managed proxy, the supervisor registers one proxy identity per
channel — `relay/telegram`, `relay/slack` — with an allowlist for that
channel's provider hosts. Under an org-provided proxy, Semagentic cannot
enforce that host list; the relay uses the configured proxy and the org policy
decides whether the channel provider is reachable.

**A dial-out-and-hold channel is a websocket, and a websocket is not that.** One
connection stays open for hours while both ends send whenever they have
something to say. It misses the gateway's shape on four counts rather than one:

| | `proxy_http` | a websocket |
| --- | --- | --- |
| Lifetime | one request, then done | hours |
| Direction | server to client, after your request | both ways, either side, any time |
| Protocol | HTTP throughout | HTTP for the handshake only; after `101 Switching Protocols` it is a binary frame stream |
| Payload | decoded as UTF-8 text | binary frames, with ping and pong to answer inside a timeout |

`proxy_http_stream` does not rescue it. It streams the lines of one response
downward, which is what server-sent events need, and gives a caller no way to
send anything back up a stream that is still open. `urllib` will not perform the
upgrade in any case: it treats `101` as an unexpected status and offers no way
to take over the socket underneath.

So such a channel needs one of two things, and each gives up a property:

- **A websocket capability in the gateway.** The gateway would then hold
  per-connection state, stay duplex, and live for hours at a time — the opposite
  of what it is, where every loop is a read loop and every frame gets exactly one
  answer. It puts a long-lived stateful surface into the process that holds
  model and tool-provider secrets.
- **Proxied egress of the channel's own.** `CONNECT host:443` tunnels a
  websocket through squid, which still checks the destination and still logs it
  as the channel. A service of this shape authenticates after the socket
  is open — Discord sends its bot token in an `IDENTIFY` payload — so the
  channel transport holds that token.

The containable answer is the second: channel transports own their provider
connections and are forced through a scoped proxy identity. Shape 1 and shape 2
then differ in protocol mechanics, not in ownership. The gateway stays a
request/response broker for tools and model provider traffic; it is not a
general outbound socket service for channels.

## Inside the relay

```
semagentic/relay/
    __main__.py         the process entry point
    relay.py            Relay: plugin lifecycle and threads
    protocol.py         frames, the one module the supervisor also imports
    spec.py             ChannelSpec
    message.py          InboundMessage, OutboundMessage
    normalize.py        provider JSON to bounded internal messages
    channel_http.py     provider HTTPS, through the channel's proxy URL
    registry.py         plugin id to class
    plugins/
        telegram.py     TelegramChannel
```

`semagentic/relay/` may import the secret store, but only for channel-provider
credentials. It may not import the supervisor, the gateway, the runtime, the
graph runner or the client. The supervisor imports `protocol`, `spec` and
`message` from it and nothing else — the vocabulary both ends of the wire
share. That rule is what keeps the process boundary from eroding into a
shared-memory design with a pipe in the middle, and it is checkable in a test
the way the runtime's import rule already is.

### The plugin contract

```python
class ChannelPlugin(ABC):
    """One chat service. Owns its wire format and nothing else."""
    id: str

    def start(self, ctx: ChannelContext) -> None: ...
    def stop(self) -> None: ...
    def send(self, message: OutboundMessage) -> None: ...
    def probe(self) -> ChannelStatus: ...


@dataclass
class ChannelContext:
    spec: ChannelSpec
    cursor: Optional[str]                          # where this channel left off
  secret_key: str                                # the configured keychain name
  credential: str                                # the channel-provider token
  proxy_url: str                                 # this channel's egress identity
    deliver: Callable[[InboundMessage], None]      # hands one message up
    checkpoint: Callable[[str], None]              # records a new cursor
  http: Callable[[HttpRequest], HttpResponse]    # opens through proxy_url
    stopping: threading.Event
    log: Callable[[str], None]
```

A plugin knows how to connect, decode and send. It does not decide who may
speak, which workflow a message feeds, whether a pass may start, or how a long
reply is split. Those are the same for every channel and belong to core, which
is what keeps channel number two from being a second implementation of the
first one's policy.

`start` spawns whatever the shape needs — a poll loop for Telegram, a socket
reader for a dial-out-and-hold channel. The contract accommodates both because
it says nothing about either.

The credential comes from the OS keychain and is read by the relay, not handed
through the supervisor. The supervisor may read the configured `secret_key` —
for Telegram, `TELEGRAM_BOT_TOKEN` — because that is a key name, not the token
value. It never receives the value.

### Normalization is relay-owned; admission is not

```python
def normalize_update(raw: dict, spec: ChannelSpec) -> Optional[InboundMessage]
```

The relay parses provider JSON, caps field sizes, converts provider ids into
strings, drops payloads that cannot become an `InboundMessage`, and may suppress
obvious duplicate updates in memory. It does not decide whether a sender may
drive a workflow.

Admission belongs to the supervisor's channel driver:

```python
def admit(message: InboundMessage, spec: ChannelSpec, seen: SeenMessages) -> Admission
```

Checked in order: the channel is enabled, the message is not one already seen,
the sender is named in `allow_from`, the text is within the install's
`channel_message_max_chars` bound, and a
workflow declares this channel as its input. `Admission` is `ACCEPT`,
`IGNORE` — not for us, say nothing — or `REFUSE`, for us and not allowed, said
once.

It is supervisor-owned for one reason: an allowlist bug is a decision bug, and
decisions belong where every other workflow decision is made. Keeping it there
also makes the policy exhaustively testable with no network and no clock beyond
an injected one.

Deduplication is not defensive programming. Chat services redeliver after a
reconnect as ordinary behaviour, and without `seen` a network hiccup produces a
second answer to a question already answered.

### The relay keeps no durable state

The only thing a channel needs to remember between restarts is where it left
off — Telegram's update offset. Rather than write a file, a plugin calls
`checkpoint(value)`, the relay emits a `cursor` event, the supervisor persists
it, and it comes back in the next `configure`.

So the relay owns no durable path on disk. It can be killed at any moment and
lose nothing but the poll window in flight, whose redelivery the supervisor's
admission already handles. It remains an I/O process with only channel
credentials and no authored workflow state, which is what makes containerizing
it later a packaging decision rather than a migration.

## The wire between the relay and the supervisor

Three streams on the child, and **no request/reply pairing anywhere**.

```
supervisor ──stdin──▶  relay     commands
supervisor ◀─stdout──  relay     events
supervisor ◀─stderr──  relay     log lines, through the existing LogDrain
```

### Commands, down

```json
{"type":"configure","proxy":{"telegram":"http://…"},
                    "channels":[ {…ChannelSpec…} ],
                    "cursors":{"telegram":"48211"}}

{"type":"send","id":"7f3a","channel":"telegram",
               "conversation":"12345","text":"…","reply_to":"678"}

{"type":"stop"}
```

### Events, up

```json
{"type":"ready"}
{"type":"channel_state","channel":"telegram",
                        "state":"connected|degraded|failed","detail":"…"}
{"type":"message", …InboundMessage fields… }
{"type":"cursor","channel":"telegram","value":"48213"}
{"type":"sent","id":"7f3a","ok":true}
{"type":"fatal","error":"…"}
```

### Why the two streams do not answer each other

The gateway's control pipe is strictly one request then its reply, with the
lock held across both halves and the reply identified by arriving next. That
shape is precisely why nothing can be announced on it: an unsolicited line
would be read as the answer to whatever question was outstanding.

This wire is new, so it is not built that way. The `id` on `send` is a
correlation token so a later `sent` event can name it, not a request id — the
supervisor never waits for one. Nothing here holds a lock across a round trip,
so a slow send cannot delay a registration and a wedged relay cannot stall a
graph pass.

**The token travels in the first frame, never on the command line.**
`supervisor/launcher.py` already gives this reasoning for the node session
token: a value in `argv` appears in `ps` and in `docker inspect`. The relay is
therefore spawned with no arguments at all, and everything it needs arrives in
`configure`.

**`configure` replaces the whole set.** Adding, removing or re-crediting a
channel is one frame, so there is no incremental-update protocol to get wrong —
the same argument `save_graph` makes about the unit a client authors.

### Backpressure, in both directions

Two places this can wedge, and each needs an answer in the code.

**A wedged relay must not block the supervisor.** stdin is a pipe with a fixed
buffer, so a direct write from the dispatcher's worker thread could block
inside a graph pass. `RelayProcess` therefore owns a bounded queue and one
writer thread: `send` enqueues and returns, and a full queue fails that one
send — reported as an undelivered reply — rather than stalling the turn. This
is the reasoning `log_drain.py` already gives about not gating a child.

**Messages can arrive faster than passes run.** A pass takes seconds to
minutes; someone can type faster than that. `ChannelDriver` holds one pass in
flight per conversation and submits the next when it settles. That is not a
performance choice: two passes against one workflow would interleave on the
same node workspaces.

## Credentials the supervisor never holds

The relay needs to call `https://api.telegram.org/bot<TOKEN>/getUpdates`. The
token is stored in the OS keychain under the `secret_key` the user configured
for that channel. For Telegram the key is `TELEGRAM_BOT_TOKEN`, which
maps to the keychain entry `telegram_bot_token`. The relay reads that
channel-provider credential; the supervisor never receives the value, and the
gateway does not broker Telegram traffic.

The boundary is by kind of secret:

| Secret | Held by | Why |
| --- | --- | --- |
| model and credentialed-tool provider keys | gateway | they are spent on behalf of node runtimes |
| channel-provider credentials | relay, or later a channel plugin process | they are spent by channel transports |
| no secrets | supervisor | it decides and owns Docker, so it should not also hold credentials |

This gives up the old claim that the relay holds no credential. The stronger
property is that each credential lives with the process that must spend it, and
the supervisor still holds none.

### Channel egress is scoped per channel

The relay opens provider sockets, but not on the open internet. Each configured
channel gets its own proxy identity. Under the managed proxy the supervisor
registers, for example:

```json
{
  "sessions": {
    "relay/telegram": {
      "token": "…",
      "channel": "telegram",
      "allow": ["api.telegram.org"]
    }
  }
}
```

The relay receives the proxy URL for that channel in `configure`, and the
Telegram plugin uses it for every `getUpdates`, `sendMessage` and `getMe` call.
Squid logs the destination as `relay/telegram`, and a node runtime does
not inherit the ability to reach Telegram. Under an org-provided proxy there is
no Semagentic session file to write; the relay uses the configured proxy and the
org policy decides what hosts are reachable, exactly as it already does for
runtime egress.

Every way one of those calls can fail reaches the plugin as a `ProviderError`.
The poll loop retries on that error and on nothing else, so any other exception
ends its thread and the channel stops receiving. `urllib` wraps a failure to send
a request, but not one that happens while waiting for or reading the reply: a
connection closed with no response, a timeout, a body cut short. `ChannelHttp`
converts those too. A long poll sees the first of them whenever the managed proxy
is stopped under it, which a project reset does.

This is intentionally per channel rather than per relay process. A single relay
may run several first-party plugins, but each gets only the proxy URL for the
channel it serves. If plugins become third-party or otherwise untrusted, the
next boundary is one plugin process per channel, each with its own keychain
reads and proxy identity.

## The supervisor's side

```
semagentic/supervisor/
    relay_process.py    RelayProcess     spawn, commands, teardown
    relay_events.py     RelayEvents      drain stdout onto the driver
    channel_driver.py   ChannelDriver    message to pass, output to reply
```

```python
class RelayProcess:
    def start(self, *, gateway, proxy, specs, cursors) -> None   # idempotent
    def send(self, message: OutboundMessage) -> None             # enqueues, never blocks
    def configure(self, specs, cursors) -> None
    def close(self) -> None

class RelayEvents:
    def __init__(self, stream, on_event: Callable[[dict], None])

class ChannelDriver:
    def on_event(self, event: dict) -> None      # message, cursor, sent, channel_state
    def on_output(self, event: dict) -> None     # a workflow output becomes a reply
```

`ChannelDriver` keeps the domain word rather than the process word: it is the
supervisor's own code and it decides what channel traffic does, which is not the
relay's business.

It reaches execution through `ConversationSupervisors.submit(message, endpoint)`.
Root owns that registry. It keys a conversation by `(channel, conversation)`,
creates a child supervisor with one opaque execution root when none exists, and
otherwise queues the message behind the pass already running for that
conversation. A browser prompt and a channel message call this same method.

### How a message becomes a pass

**The workflow names the channel, not the other way round.**
`WorkflowSettings.input` is the binding: `"Prompt"` for the chat box, or a
channel such as `"telegram"`. A `ChannelSpec` therefore says only how to reach a
service and who may speak through it; where its messages go is a property of
the workflow, set where a user is already authoring one.

This is the direction that makes the exclusivity enforceable. A workflow has
exactly one `input`, so it receives from exactly one channel, and the constraint
is a single authored field rather than an agreement several config files have
to keep.

The endpoint itself is derived rather than configured. `GraphSpec.open_inputs()`
already computes the open input a pass may seed, and the interactive node's open
output is already what leaves — so naming either in a channel spec would be a
second place that knows what a graph's own reader knows.

Routing is then a lookup: a message arrives on a channel, the driver
finds the workflow whose `input` names it, and seeds that workflow's open input.
With one workflow per install that is reading one field. A message for a channel
no workflow declares is refused and the sender told, rather than dropped into a
silence they cannot interpret.

The driver submits a normalized message to root's conversation registry. Root
builds the child request:

```json
{"method": "run_graph",
 "params": {"inputs": {"assistant:input": ["…the message text…"]}}}
```

Root sends the pass with no id on it. The child supervisor gives it one as it
takes the request, numbering its own passes from 1. That id then travels with the
pass through the child's dispatcher, graph events, gateway lifecycle calls and
root-service frames, which is what groups the pass in the execution log.

**A pass id is unique within its conversation, not across them.** Every child
numbers from 1, so two conversations running at once use the same ids. Nothing is
confused by that. The id appears only in the audit log its own conversation
writes, and no routing decision reads it: a gateway entry is filed by the tag
naming its conversation (designs.md, *Logging*).

Root could not mint a better id in any case. A channel pass has no browser
request to take one from, and a browser's ids restart at 1 on every reconnect.

One hop pays for this. The `run_graph` frame is logged without an id at either
end, because root does not yet know the id the child is about to give it.
Everything the child does under that pass carries it.

Two other ids travel nearby, and neither is the pass id. Root keeps the browser's
request id where there is one and answers the browser under it, which is how a
reply reaches the request that is waiting for it; a channel pass has no browser
request to answer. A root-service frame carries an `id` of its own, which pairs
one service call with its reply inside the pass.

Root's registry pairs a running pass with its conversation by the child
supervisor running it. So when `on_output` fires, the reply goes to the
conversation whose message caused it rather than to whichever conversation spoke
most recently.

**What a browser does while a workflow is bound to a channel.** It watches. The
editor renders no prompt box when the input type is not `"Prompt"` and sends no
seeds, so an attached client sees the pass in the transcript — both the inbound
text and the answer — without being able to drive it. That is the existing
behaviour of the page, not something this design adds, and it is why "which door
does the reply go to" has one answer rather than needing a rule.

For the transcript to read correctly the driver marks the prompt event with its
origin — the channel and the sender's label. Without it a watching
browser shows a conversation that appears to be talking to itself.

### Inviting participants

`allow_from` is the supervisor's admission list for a channel. An operator may
write it directly when they know a participant's Telegram user id, but the
ordinary setup path is an invite.

An invite code is a temporary bearer grant, not a standing password. The
operator asks the supervisor to create one for a channel. The supervisor shows
the raw code once, stores only its hash in
`~/.semagentic/channels/telegram/invites.json`, and records an expiry measured
in days rather than minutes. A tenant can then receive the code out of band —
an email, a lease packet, a notice from the manager — and send `/start <code>`
to the bot.

The relay forwards that as an ordinary normalized message. Before workflow
routing, the supervisor checks the code hash, channel, expiry and remaining
uses. A valid one records the message's `sender` id in that channel's
`allow_from`, consumes one use, replies once, and never sends the invite text to
the workflow. An expired, unknown or already-used code is refused generically.

The relay does not decide invitation. It neither stores invite records nor edits
`allow_from`; it only carries the message. The supervisor owns both
`invites.json` and `allow_from` because they are admission policy, and admission
is what decides who may drive a workflow.

Channel state is split by lifecycle:

```
~/.semagentic/channels/telegram/
  config.json     secret_key, allow_from, provider hosts
  state.json      cursor and last channel_state
  invites.json    pending invite hashes, expiries and remaining uses
```

## Two chats, compared

**The relay adds a door, not a path.** A chat session and a session driven from
the chat box are not two kinds of session: they are one kind, reached two ways.
Everything that makes a prompt into an answer — the queue, the worker thread,
the workflow identity, the transcript, the graph pass, the node workspace, the
sandbox, the gateway, the model — is one implementation, and it is the one that
exists today.

That is the whole architectural claim of this design, and the two traces below
are here to show it rather than assert it.

### Where the two paths join

`ConversationSupervisors` is the join. Root normalizes a browser prompt into a
`("browser", "operator")` conversation and a Telegram update into
`("telegram", chat_id)`, then calls the same `submit()` method. The registry
creates or reuses one child supervisor, whose own dispatcher queue is the one
place the workflow executes.

There is no browser graph-runner path and no channel graph-runner path. The
root only identifies conversations, applies admission policy, and routes events
between an attachment or relay and the child.

**A workflow has one input source, and it is declared.** `WorkflowSettings.input`
is that declaration — `"Prompt"` for the chat box, a channel's name for a
channel — and the two doors are alternatives rather than peers. The editor
already behaves this way: with an input type other than `"Prompt"` it renders no
prompt box and sends no seeds, so a workflow bound to a channel is one the
browser watches rather than one it drives.

That the two arrive at one queue is therefore a property of the implementation
and not a mode anybody selects. Nothing would break if a request came from each
— they would run one after the other, as two browser requests do — but no
authored workflow can ask for that, and it is not a case the design sets out to
serve.

**What "received and recorded" means at that moment** is worth being exact
about, because it is less than it sounds. When the relay announces a message it
has done two things: checked it against the list the user authored, and noted
its id so a redelivery is not answered twice. Nothing durable has been written.
The recording that matters happens inside, on the existing path — the prompt
into the dispatcher's transcript, and the envelope into the node's inbox on
disk — and it happens identically for both doors.

### What is new, and what is reused

| Stage | Browser | Channel | Status |
| --- | --- | --- | --- |
| Carrying the text to this host | WebSocket frame | relay, poll, `admit()` | **new** |
| Onto `ConversationSupervisors` | root browser handler | `ChannelDriver` | same registry |
| Running the request in turn | child `Dispatcher._work` | same | unchanged |
| Workflow identity and status | child `dispatch_request` | same | unchanged |
| Transcript of the pass | child event forwarded through root | same | unchanged |
| Seeding the graph | `Session.run_graph`, `_sow` | same | unchanged |
| Firing nodes, one pass | `GraphRunner` | same | unchanged |
| Node workspace and mailboxes | `prepare_node_workspace` | same | unchanged |
| The sandbox and the agent loop | `runtime/` | same | unchanged |
| Reaching the model | `proxy_http_stream` through squid | same | unchanged |
| Collecting what was emitted | `_keep_outputs` | same | unchanged |
| Consuming the output | the attached connection | an output sink | new consumer, existing event |
| Carrying the text back off this host | WebSocket frame | relay, `sendMessage` | **new** |

Two rows are new. Two rows gain a caller or a consumer. Everything else is the
same code running in the same threads.

### A browser chat

1. The page sends `run_graph` with `inputs` over the WebSocket.
2. `Dispatcher._read_from`, on a thread of its own, does one thing with it:
   `_requests.put(msg)`. Nothing runs on the reading thread, which is what lets
   the work outlive the tab.
3. `Dispatcher._work` takes it and calls `dispatch_request`, which mints a
   `workflow_run_id` on the first prompt and calls `Session.run_graph`.
4. `GraphRunner._sow` turns the prompt into an envelope and queues it;
   `_schedule` fires the node whose open input port now holds a message;
   `_run_node` prepares the workspace and starts the container if this is the
   workflow's first firing.
5. The agent loop reads its inbox and asks its provider, which calls the
   gateway's `proxy_http_stream`, which calls the model through squid as that
   node's session.
6. The node calls `Emit` on its `output` port.
7. `_keep_outputs` sends an `output` event as it happens; `pass_complete` and
   the `run_graph` result follow when nothing more can fire.

### A Telegram chat

1. The relay is already sitting in a `getUpdates` call it made itself. Telegram
   answers it with the message.
2. `admit()` runs. The relay writes one `message` line on stdout and returns
   immediately to polling.
3. `RelayEvents` hands it to `ChannelDriver`, which submits a `run_graph`
   request through `Dispatcher.submit`.

**Steps 3 to 7 of the browser chat then happen unchanged** — same worker
thread, same `dispatch_request`, same `Session.run_graph`, same envelope in the
same inbox, same container, same gateway, same model.

4. The `output` event reaches the sink as well as the transcript. The driver
   matches the `rid` to the conversation and calls `RelayProcess.send`.
5. The relay's plugin calls `sendMessage` through the gateway, and announces
   `sent`.

### Where they differ

| | Browser | Telegram |
| --- | --- | --- |
| Transport in | WebSocket frame | a line on the relay's stdout |
| Onto `_requests` | `Dispatcher._read_from` | `ChannelDriver` via `submit` |
| **`_requests` through the `output` event** | **identical** | **identical** |
| Consumer of the output | the attached connection | the output sink |
| Transport out | WebSocket frame | a line on the relay's stdin |

The node sees an envelope on its `input` port with text in it and cannot tell
which produced it. Nothing in `graph/` or `runtime/` changes to make this work.

A browser attached while a Telegram message runs sees the whole pass in its
transcript, because the transcript belongs to the dispatcher rather than to
whoever asked. Watching on the laptop what was asked from a phone is a
consequence of that, not a feature built for it.

### What the relay does not add

The list is worth stating, because each of these is a thing a messaging feature
commonly grows and each would be a second implementation of something that
already exists:

- **No second scheduler.** One pass at a time per workflow, decided by the same
  worker thread for both doors.
- **No second transcript.** A channel pass is recorded where a browser pass is,
  which is why a client attaching later is caught up on both.
- **No second notion of a session or a workflow identity.** `workflow_run_id`
  is minted on the first prompt whichever door it came through.
- **No second route to the model.** The node reaches its provider through the
  gateway exactly as it always has; the relay is not on that path at all.
- **No second prompt path into a node.** A channel message becomes an envelope
  on an open input port, which is the only way anything reaches a node.
- **No second approval mechanism** — which is why approvals with nobody
  attached is an open decision rather than something the relay quietly answers.

The constraint that keeps it this way: **if the relay ever needs to know about
a workflow, a graph, a session, a node or an approval, the boundary has
slipped.** It admits, announces, and carries. It decides nothing.

### One round trip, as a timeline

```
t=0.0    relay ─────▶ supervisor   {"type":"message", …}
t=0.0    relay resumes polling; it is done with this message entirely
t=0.0    driver submits; the worker picks it up
t=0.0…45 the pass runs. No traffic between the two processes at all.
t=45.0   supervisor ─▶ relay       {"type":"send","id":"7f3a", …}
t=45.0   supervisor carries on; it is not waiting for a reply
t=45.3   relay ─────▶ supervisor   {"type":"sent","id":"7f3a","ok":true}
t=70.0   relay ─────▶ supervisor   {"type":"cursor","value":"48213"}
```

The relay has no idea a pass is happening. If a second message arrives while
the agent is still thinking, the relay announces that one too, immediately;
holding it is the driver's job.

## Lifetime

The relay is install-lifetime, like the gateway and the proxy (§3.4).

### Starting

```
clear_log()
gateway.start(bind_host)      existing
start_proxy(proxy, gateway)   existing
relay.start(...)              new
listener accepts              existing
```

After the proxy, because `configure` carries both the gateway endpoint and the
proxy URL. `start` is idempotent and called on every accept, exactly as
`gateway.start` already is — which is how a relay that died between clients
comes back with no new recovery machinery.

The relay's first frame is `{"type": "keychain", "locked": ...}`, and `start`
reads it before returning. A relay restarted after the gateway was unlocked has
its own copy of the store locked, and this is how root learns that without
opening the store itself: `needs_unlock` answers yes, and the next client's
passphrase is forwarded to both processes. Stopping a workflow sends `configure`
with no channels rather than closing the process, so the store stays unlocked
across runs.

Two failure classes, deliberately not treated alike:

| Failure | Treated as | Why |
| --- | --- | --- |
| the process will not spawn | a startup failure; the server stops | a broken install, like a gateway that will not start. Carrying on turns one loud failure into a silently missing feature. |
| one channel will not connect — bad token, revoked bot, a 409 from a second poller | a `channel_state` event: logged, shown, retried with backoff | user configuration, not a broken install. A wrong token must not stop the editor from working. |

### Stopping

The `finally` block in `serve_clients` is the only teardown and stays that way.
The relay inserts itself in one place:

```
session.finish()        existing
relay.close()           new
gateway.close(None)     existing
proxy.close()           existing
listener.close()        existing
```

Before the gateway, because it calls the gateway. Closing the gateway first
would leave in-flight sends failing against a socket that has gone.

`close()` writes `stop`, waits briefly so plugins can close their connections,
then terminates, then joins the `LogDrain` — the same shape and the same
ordering as `GatewayProcess.close`, including joining the drain after the
process is gone so the entries explaining why it stopped are read rather than
left in the pipe.

### Dying

EOF on stdout is how the supervisor learns the relay is gone.

- **It is not fatal to the server.** The relay is marked down, queued sends are
  dropped with an undelivered note, and the next `start` brings it back.
- **A restart re-registers.** A new process gets a fresh session and proxy
  identity, and the old ones are ended first, so a dead relay leaves no live
  grant behind.
- **Restarting is bounded.** A relay that dies repeatedly inside a short window
  stops being restarted and reports `failed`. A supervisor that respawns a
  crashing child forever is a busy loop that hides the bug.
- **A plugin that raises is none of the above.** Each runs under a wrapper that
  catches everything, reports `channel_state: degraded` with the reason, and
  restarts that plugin with backoff. One channel's bug costs that channel.

## What does not change

- The gateway's control pipe, its lock, and its reply-is-the-next-line rule.
- `_TOOL_METHODS` and the tool socket. A sandbox gains no method and no
  reachability.
- `_Sessions`, the token check, `egress_as`, and the shape of `GatewayRequest`.
- `graph/`, `runtime/`, `proxy/`, `transport.py`, `Session`, `GraphRunner`.

A node cannot tell a chat from a browser, and nothing in the sandbox or the
graph package is asked to.

## Decisions still open

1. **Ending a conversation.** The browser has an *End this chat* button that
   calls `end_workflow`. A chat has no button. A `/end` command handled in
   `ChannelDriver` before the text becomes a seed is the smallest answer — it
   is an instruction to the install, not something the agent should see — but
   an idle timeout is defensible too.
2. **Approvals with nobody watching.** A node asking for approval reaches the
   attached browser and waits. With no browser open there is nobody to ask, and
   a channel-driven pass would block on something that will never arrive. The
   options are to refuse such a pass, to auto-deny and say so in the chat, or
   to deliver the approval into the chat itself. Auto-deny with a clear message
   is the smallest honest answer; chat-delivered approvals are a later step.
3. **Several conversations on one channel.** A workflow receives from one
  channel, which is settled. What is not is what happens when two chats on that
  channel speak — today they would share the one workflow the
   supervisor holds, its memory and its node workspaces, which is right for one
   person's two devices and wrong for two people. `allow_from` bounds who may
   speak; it is not multi-user support. A workflow per chat means making
   `Dispatcher` hold several, which is a larger change worth doing on its own.
  The shape to keep meanwhile is that `ChannelDriver` keys everything on the
   conversation even while there is only one.
4. **Where `channel_state` surfaces.** The log is enough to start. Showing it
   in the editor means adding it to the `attach` payload, which is already
   where a client learns install-wide facts.

## Implementation plan

Two stages. The first is the infrastructure every channel will use; the second
is one channel built entirely on it, which is also the test of whether the
first is the right shape.

### Stage A — the relay and its wire

| Work | Where |
| --- | --- |
| `ChannelSpec`, `InboundMessage`, `OutboundMessage`, frame codec | `relay/spec.py`, `relay/message.py`, `relay/protocol.py` |
| provider normalization and in-memory duplicate suppression | `relay/normalize.py`, plugin modules |
| `ChannelPlugin`, `ChannelContext`, registry | `relay/relay.py`, `relay/registry.py` |
| the http callable over the channel's proxy URL | `relay/channel_http.py` |
| process entry point, plugin threads, the supervising wrapper | `relay/__main__.py`, `relay/relay.py` |
| `RelayProcess`, `RelayEvents`, `ChannelDriver`, `admit()` | `supervisor/` |

Changes to what exists:

| File | Degree | What |
| --- | --- | --- |
| `secrets.py` | small | add the Telegram channel credential name |
| `proxy/sessions.py`, `supervisor/proxy_process.py` | small | per-session allowlists, so each channel gets only its provider hosts |
| `supervisor/server.py` | small | start after the proxy, close before the gateway, idempotent restart on accept |
| `supervisor/dispatcher.py` | small | `submit()`, and an output-sink list called from `_send_workflow_event` |
| `supervisor/channel_store.py` | small | channel config, cursor state and invite records under `~/.semagentic/channels/<channel>/` |

A stub plugin that reads from a file is enough to drive the whole path in tests
before any real service is involved.

### Stage B — Telegram

Chosen first because it is shape 1: a bot token and nothing else, no public
URL, no QR pairing, no device session to persist. Slack needs a Request URL or
Socket Mode, Discord a persistent websocket and an intents negotiation,
WhatsApp QR pairing and state on disk. Telegram is the one where this stage is
only the plugin.

| Piece | What it does |
| --- | --- |
| `start` | one poll thread; the cursor arrives in `ChannelContext` |
| the loop | `getUpdates` with `timeout=25` and `allowed_updates=["message"]`, honouring `stopping`; bounded backoff on error; a 409 reported once and loudly, because it means two installs share a token |
| decode | update to `InboundMessage`: chat id to conversation, `from.id` to sender, `message_id` for dedupe. Non-text produces a media reference and empty text |
| `send` | `sendMessage`, split at 4096 characters on a paragraph boundary where there is one, never inside a fenced code block |
| `probe` | `getMe`, for status |

Configuration a user writes, at `~/.semagentic/channels/telegram/config.json`:

```json
{
  "channel": "telegram",
  "secret_key": "TELEGRAM_BOT_TOKEN",
  "allow_from": ["123456789"]
}
```

The workflow that receives from it sets `input: "telegram"` in its own settings.
Nothing here names a workflow, a node or a port.

**The editor's input picker gains an option.** `workflow.js` renders one
`<option value="Prompt">` today; a configured channel belongs beside it, which
means the client has to learn which ones exist. `attach` is where it already
learns install-wide facts, so the configured channels and their state go there
alongside `home` and `system_settings`.

### Tests

The suite runs offline, and this feature can hold to that.

- Supervisor admission exhaustively, with no network and an injected clock.
- Channel store round trips for `config.json`, `state.json` and `invites.json`,
  including hashed invite codes, expiry, use counts and `allow_from` updates.
- Invite commands handled before workflow routing, so `/start <code>` enrolls a
  participant without reaching the graph.
- Relay normalization and duplicate suppression against provider-shaped payloads.
- The Telegram plugin against a fake `http` callable: decode, cursor handling,
  chunking, the 409 path, backoff.
- The frame codec round-tripped, the way the authored graph round trip is
  asserted rather than the two ends agreeing separately.
- One end-to-end test driving `ChannelDriver` against a real `Dispatcher` with
  a stub relay: an inbound message produces a `run_graph` submission, and an
  output event produces a `send`.
- The import boundary: `semagentic.relay` imports nothing from the supervisor,
  the gateway, the runtime, the graph runner or the client, while its import of
  the secret store is limited to channel credentials — beside the existing test
  that holds the sandbox line for `semagentic.runtime`.
- That no bot token reaches the log, beside the existing assertions for session
  tokens and passphrases.

### Documentation when it lands

- `docs/design/designs.md` gains a Relay section, and this file is folded into
  it or retired — the design guide describes what exists, and at that point
  this will.
- `docs/user/users.md` gains the channel configuration keys and the secret
  name. Its settings tables claim to be complete, so leaving them out makes
  them wrong.
- `README.md` gains at most a line under usage.
- `semagentic-architecture.md` is not touched unless asked. Adding the relay to
  its staged plan is a separate decision, and its section numbers are cited
  from code.
