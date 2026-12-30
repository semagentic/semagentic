# Chat server hosting and protocol

The Chat server channel serves visitors through a separate browser page or
a bubble on a shop's website. The same relay plugin and message protocol
serve both. The install includes the Python server and browser assets in
`chat_serv/` ([external setup](../../chat_serv/README.md)).
[designs.md](designs.md) describes the mechanisms as built.
[relay.md](relay.md) describes the relay this channel runs in. Section numbers
written §n.n are [semagentic-architecture.md](semagentic-architecture.md)'s.

- [Built-in hosting](#built-in-hosting)
- [External hosting](#external-hosting)
- [Words used here](#words-used-here)
- [The shape](#the-shape)
- [One message, start to finish](#one-message-start-to-finish)
- [The protocol](#the-protocol)
- [The chat page](#the-chat-page)
- [Visitors, admission and trust](#visitors-admission-and-trust)
- [Inside the install](#inside-the-install)
- [Security](#security)
- [What the store is responsible for](#what-the-store-is-responsible-for)
- [Limits and timing](#limits-and-timing)
- [What this does not do](#what-this-does-not-do)
- [Decisions still open](#decisions-still-open)
- [Status](#status)

## Built-in hosting

New workflows default to **Chat server** with **Built-in** hosting and
**Anyone who can message it**. Access starts as **Local only**. Saved
website configurations keep **External**. The built-in Chat viewer
supports voice calls and interactive maps. Admins grant tools and
test individual tasks in the editor.

```
Preview tab ────► /chat/ on the editor port ─► visitor.sock ─┐
Shared page ────► Cloudflare tunnel ─────────► public.sock ──┤ chat_serv
Project relay ──► private HTTP connection ───► relay.sock ───┘   ↕
            ↕                                                 SQLite
      Root and workflow
```

**Local operation.** Starting a workflow on this channel starts one
`chat_serv.builtin` container per served project. It shares the runtime
image with the agent containers. Root mounts the installed `chat_serv`
package read-only in the chat container. All visitors share that container
until the workflow stops. The [managed proxy](../user/users.md#docker-containers)
runs for the lifetime of the project.

The chat server has private data and socket directories, a read-only root filesystem, no
external network, no added capabilities and no Docker or keychain access.
Limits are one CPU, 384 MiB of memory and 160 processes or threads. The
main database is capped at 1 GiB, with separate journal and temporary files.
The parent closes the control pipe to shut down the server.

**Editor preview.** The editor receives an unlogged launch path. The
browser resolves it against the editor's origin, including any local port
assigned by SSH or VS Code. For a loopback editor address the listener
redirects the launch path to `chat-<project>.localhost` on that port.
The visitor host serves only the matching preview and rejects editor
assets and editor WebSocket upgrades. Only there does the listener exchange the launch
secret for a project-scoped, HTTP-only cookie and redirect to a clean URL. The
visitor's chat cookie has its own lifetime. Shared sign-in links use the
public HTTPS address. When memory is on, root starts the built-in server
with `require_signin`. The server checks for a valid session before
reading a chat, accepting a message, serving an image or ending a chat.

With memory off, **Open chat** under **Local only** uses a sibling path
ending in `-local/` on a separate `chat-<project>-local.localhost` host
with its own launch and chat cookies. The preview maps
requests back to the project's visitor API and omits sign-in cookies in
both directions.
This keeps anonymous chat separate from local visitor sign-in sessions.

The listener checks the host and requires a matching origin on writes.
It serves the installed page and script directly. Only visitor API requests
go to `visitor.sock`, with the visitor cookies and protocol version. The
preview accepts bounded JSON and image responses and scopes returned
cookies to this project. The editor token stays out of the Chat viewer
and the container.

**Private relay.** Only the private Unix socket accepts relay requests.
The container generates the protocol token and supplies it on that socket.
Root passes the socket path only to the relay process. A workflow or
project import cannot name a socket. On native Linux the host pins the
socket inode before connecting. On Docker Desktop, where the VM boundary
prevents sharing sockets, the host forwards each connection over Docker
stdio. The container handles relay HTTP requests on both paths. The relay reads from
zero on first use because this queue belongs to the project from creation.

**Remote sharing.** The admin clicks **Start sharing** or creates a
remote visitor sign-in link on the Chat server channel page or in
**Open chat …**. Both show the same URL for copying. The sidebar's
**Open chat** reuses a valid generated link.
Before the workflow runs, the supervisor can ask its [sharing
provider](designs.md) to start a temporary or named Cloudflare tunnel.
The supervisor reserves a loopback port and uses the same project-specific
path as the visitor server. Until the public socket is ready, the listener sends
a fixed, uncached HTTP 503 response. It does no HTTP parsing. Once the chat
container accepts the tunnel origin, the listener forwards bytes to
`public.sock`. The URL and port stay the same across startup and visitors.
`publish_chat` accepts `temporary` or `permanent`. Permanent mode requires
the configured hostname. Setup and server startup alone never publish it.
On this hostname the visitor service redirects `GET /` to the project
path after checking the host and origin. A restarted tunnel uses a new
local port with the same public hostname and path.

For temporary anonymous sharing, the supervisor sets one deadline when
the tunnel opens. The listener enforces it even before workflow startup
and with the editor closed. With memory on, each sign-in link expires
independently. No shared deadline applies to a permanent address or to
a tunnel requiring sign-in. Stopping sharing
leaves local chat and the relay running. Changing the memory mode, switching
to external hosting or resetting the project cancels a prepared tunnel.
Stopping the workflow disables preview and closes the sharing port and
tunnel. The editor stays available. Exports
carry the hosting choice and exclude live sharing grants, sessions, login
links, the chat database and relay credentials.

**Identity.** The admin verifies a visitor and issues a link for a stable
account ID. The admin chooses a 24, 48 or 72-hour lifetime for each code.
The code is reusable from creation until expiry, revocation or replacement.
Each redemption starts a separate 24-hour browser session.
Each new link records its connection in the login table. The visitor socket
accepts local codes and the public socket accepts remote codes. Issuing a
new link replaces the previous code for the account across both connections.
Both use the same built-in account and memory. [Memory §3](memory.md#3-identity)
covers session and account boundaries. Invites still govern admission.
Root checks the built-in chat ID against the allowlist on each message.
A signed-in account can have multiple chat IDs. A refused visitor can
redeem an invite in that same chat and resend their message without a
restart. Only the new message reaches the workflow.

**Chat viewer.** Both visitor listeners use the exact asset list and
policies in `chat_serv/viewer/assets.py`. The standalone page loads the shared
Markdown, message, keyboard and polling code in `semagentic-chat.js` with
`data-core`. Its entry point is `visitor.js`. It exchanges sign-in codes,
handles account changes across tabs and mounts content handlers according
to the session response's `capabilities`. At startup root passes the name
of the task with the workflow's single open input to the built-in server.
The session response includes this `task_name` for the labels on live,
replayed and copied replies. Root also supplies its package version at
startup. The viewer reads `semagentic_version` from the session response
for **Chat settings > About**. The chat protocol has its own version field.
The browser stores only validated
display preferences in a versioned local storage entry scoped by origin,
project path and a digest of the account ID or the guest profile. Storage
failure leaves in-memory preferences usable.

**Live activity.** Root sends a label only when the interactive task's
status changes. Typed requests and built-in tools use **Working**.
A `thinking_chunk` signals **Thinking** without sending its text.
An MCP `tool_call` supplies the server name for **Using mapbox** or the
equivalent label for that server. Root tracks calls by ID so a
`tool_result` restores the latest outstanding tool's label, or **Working**
when all tools finish. Opening a voice call alone shows no activity.

The viewer waits 500 ms before showing the latest label. It holds each
label for 1.5 seconds, skipping any intermediate changes. A written or
spoken reply, cancellation or the end of the request clears both the
visible label and pending updates immediately. Silent PCM frames during
a full-duplex call leave the label in place.

For typed chats the relay posts each update to `/relay/activity` on the
private socket. The built-in store keeps one snapshot per chat in memory,
checks the originating message against chat end markers and wakes held
requests. The viewer passes the last opaque `activity` ID on its chat poll
so a change can wake it without advancing the message cursor. Calls use
the calling tab's WebSocket instead. Neither path adds a message to SQLite.

New maps open automatically in a visible tab unless the visitor selects
**Open on click**. Replaying saved messages leaves their maps closed.
The Chat viewer mounts one content pane and divider beside the chat.
`viewer.js` owns positioning, resizing, fullscreen and the lifetime of the
selected reply. The chat stays mounted throughout. Each renderer gets an
abort signal for its requests and listeners. Opening a different reply,
closing the pane or clearing the conversation aborts the previous renderer
and removes its frame. Only the installed map renderer can open a pane.

**Voice calls.** When the sole interactive task uses a voice model, root
passes the adapter's input and output sample rates to the container at
startup. The session advertises them as `capabilities.voice`. The page
opens the microphone on a click, then posts to `api/visitor/call` to
establish the chat cookie and check sign-in and rate limits.

The browser opens a WebSocket at the same path. The preview checks the
launch cookie, host and origin and writes its own handshake. On the public
socket the container checks the tunnel host and HTTPS origin and writes the
handshake. The container resolves the visitor cookies, allows one call per
chat and records a call request in the inbound queue. The message ID
identifies this attempt, including when the visitor calls again in the same chat.

The relay claims the live request on `relay.sock` with its chat and message
IDs. Only a matching, unclaimed socket can start a call, so replaying the
queue after a restart cannot dial the model. The container forwards bytes
between the pair and rechecks the session and chat end marker during the call.
The private socket reports the input rate. The relay accepts 40 milliseconds
of mono PCM16 per frame, with a one-second burst allowance, and gives root
the same scoped chat and account as for a typed message. Root checks admission
and capacity before starting the call and rechecks admission once a second
while receiving audio. The browser supplies only microphone samples on this socket.

Audio, playback interruptions and call state use the live connection.
Both speakers' transcripts travel as ordinary relay replies, keyed to the
call request. A visitor speech row displays as the visitor's words while
its outbound direction keeps it out of the relay's input queue. Ending
the chat invalidates late replies through the usual message ID check.
**Hang up** releases the microphone, closes the call socket and posts to
`api/visitor/end` through the same handler as **End this chat**. The
end marker follows any typed message in flight. A failed request can
be retried without reopening the microphone. A socket disconnect alone
leaves the conversation available for reconnection.
The external protocol has no call endpoint.

**Interactive maps.** Built-in hosting with `rendering: html` advertises
`interactive_maps: true` on the session endpoint. A map is one private
relay reply carrying `content` with `type: "mapbox"` and an opaque
`id` of the form `m_<32 lowercase hex digits>`. It follows the text and
uses the same `in_reply_to` guard as images. The server stores the unique
ID and fallback text. Listings return both. The browser never supplies
a resource URI, tool name, node or job ID to the server.

1. For both typed turns and voice calls, the supervisor resolves the
   runtime's map ID through the gateway using the calling task's session.
   Root records up to four verified renders per turn for the interactive
   task. Its next open `output` publishes them. An unfinished
   turn, an internal task result or a result without a reply publishes nothing.
2. Opening a map requests `GET api/visitor/content/<id>` with the protocol
   header and chat cookies. The server verifies identity, ownership and
   absence of a later end marker before and after the read. The in-memory
   queue holds at most four pending requests for up to 28 seconds, with
   limits of 12 opens per chat and 60 per project per minute. Tile reads
   append `/tiles/<style>/<z>/<x>/<y>` to the same content path. They use
   the same checks with a separate limit of eight concurrent reads, 180
   tiles per chat and 600 per project per minute.
3. On the private socket the relay polls `GET /relay/content` independently
   of the durable cursor. It returns a result by `POST /relay/content`.
   Request nonce, chat and content ID must all match. Neither path exists
   on the public listener. Root checks current admission and the publication
   in the active or suspended conversation, then checks again after fetching
   map data through the [approved gateway grant](designs.md).
4. A transient reply carries map layers and markers, one image tile, or
   a fixed failure category. The visitor receives no MCP document, raw
   resource snapshot or Mapbox token. The installed `map-host.html`
   combines the local Leaflet distribution, attribution logo and renderer
   in an opaque sandbox with network connections disabled. A private
   message port connects it to the Chat viewer. The host requests tiles
   under the current map ID and puts map controls outside the frame.
   Closing a map, leaving the session or ending the chat cancels requests
   and removes the frame.

The rest of this document describes external deployment and the common
visitor and relay protocol. The HTTPS provider rules apply to external
hosting. The standalone page, session routes and private socket paths
belong to the managed version.

## External hosting

A business builds a Semagentic workflow to talk with its customers. It wants
that workflow on its own website, as a bubble in the corner of each page. A
shopper clicks the bubble and types a question. The workflow answers in the
same bubble.

### The scenario this design assumes

One business serves many of its own customers:

```
one business
  ├── one Semagentic install, running the workflow
  └── one chat server on the business's own site, with one table
          ├── visitor Ana  ──►  her own chat  ──►  her own conversation in the install
          ├── visitor Ben  ──►  his own chat  ──►  his own conversation in the install
          └── every other visitor, each with a chat of their own
```

- **The business runs one Semagentic install.** It serves the workflow.
- **The business runs one chat server, on its own site.** That one chat server
  serves every visitor to the site. All their messages go in one table.
- **Each visitor gets a chat of their own.** The chat server gives each chat
  a name of its own, its chat id, and tells visitors apart by it. The install
  gives each chat its own conversation, all with the same workflow.
- **Nothing is shared between businesses.** A second business runs its own
  install and its own chat server. Nobody runs one chat server for many
  businesses ([What this does not do](#what-this-does-not-do)).

### The three parts

The design has three parts:

- a **chat server channel** in Semagentic, beside Telegram, Discord and Slack;
- a **chat server**: five web endpoints and a database table, on the store's
  own site;
- a **chat page**: one script file that draws the bubble.

Semagentic writes all three. The install runs the channel. The store runs the
chat server and the chat page on its own site, and looks after them.

With external hosting the install serves no Chat viewer and accepts no
inbound channel connections (§1.7). The relay asks the store's site for new messages, the
same way it asks Telegram. So the workflow can run anywhere: a hosted machine,
an office server, or a laptop behind a home router.

## Words used here

| Word | Meaning |
|---|---|
| business | the company that serves a Semagentic workflow to its own customers |
| admin (workflow author) | the person who configures the workflow and manages access to it for the business |
| store | the business, in its role of running its website |
| store's site | the business's website, where the bubble appears |
| developer | whoever builds and looks after the store's site, often someone the business hires |
| visitor | anyone who chats with the running workflow through the Chat viewer or the website bubble |
| chat | one visitor's conversation with the workflow |
| chat id | the name the chat server gives a chat; every message carries one, so everyone can tell whose it is |
| message id | the number the chat server gives each message and reply, from one counter shared by every chat |
| chat server | the API endpoints and the table, running on the store's site |
| row | one message or one reply, as the chat server keeps it in its table |
| chat page | the script file that draws the bubble and talks to the chat server |
| chat server token | the secret the relay shows the chat server to prove it is the business's install |

The admin connects the workflow to the store's chat server. The same person
may also manage the website.

## The shape

```
 visitor's browser               store's site                        install (anywhere)
┌────────────────┐            ┌─────────────────────┐             ┌───────┐    ┌──────┐
│  chat page     │  sends ──► │  chat server        │ ◄── asks ── │ relay │ ─► │ root │ ─► workflow
│  (the bubble)  │ ◄── asks   │  5 endpoints        │  replies ─► │       │ ◄─ │      │
└────────────────┘            │  1 table            │             └───────┘    └──────┘
                              └─────────────────────┘
```

Every arrow is an ordinary web request. Nothing stays connected. Both the chat
page and the relay ask the chat server for what is new, every few seconds.

| Part | Who writes it | Who runs it |
|---|---|---|
| Chat server channel: settings, relay plugin, editor panel | Semagentic | the admin, in the install |
| Cap on open chats, limit on message length | Semagentic | the admin, in the install |
| Chat page | Semagentic | the store, as a file on its site |
| Chat server | Semagentic writes a ready-made one; a developer may write their own from [The protocol](#the-protocol) | the store, on its site |

**Why the store runs the chat server.** The store already runs a website. The
chat server is five more endpoints on it. Nobody else has to keep a public
service running for the store.

**Which stores can run it.** A site that runs its own server code can: a custom
site, or one on hosting that runs PHP or Python. A site builder that runs no
code of its owner's cannot. Such a store needs someone else to run the chat
server for it. That is outside this design
([What this does not do](#what-this-does-not-do)).

**Why ordinary requests, and not a connection held open.** A held connection
needs a program that stays up for hours. Much ordinary web hosting cannot run
one. Every web host can answer a request and save a message in a database. The
cost is a delay of a second or two, which is fine for a chat.

## One message, start to finish

This is one visitor's message, at a glance.
[An example with two visitors](#an-example-with-two-visitors) walks through
the same steps when several visitors write at once.

1. A visitor types a question into the bubble. The chat page sends it to the
   chat server (**Send a message**). The chat server saves it as message 42.
2. The relay asks the chat server for messages after 41 (**Get new messages**)
   and gets message 42.
3. The relay hands the message to root. Root checks that this visitor may talk
   to the workflow (admission, §1.7). It starts or continues the visitor's
   conversation, and the workflow runs.
4. Root records 42 as the last message read, so a restart does not ask for it
   again.
5. The workflow's answer goes back through the relay, which sends it to the
   chat server (**Post a reply**). The chat server saves it as message 43.
6. The visitor's chat page asks for anything new in its chat
   (**Get the chat**). It gets message 43 and shows it.

**The workflow can speak first.** An event delivered to a chat (§1.9) produces
a reply with no message before it. The relay posts it the same way. It waits in
the table until the visitor's chat page next asks.

**Root's short notices travel the same way.** Root tells a chat when a message
is queued and when a request ends without a reply. External chats also
receive a notice when work starts. The built-in viewer shows live activity
while the visitor waits.

## The protocol

This section is for a developer building a chat server. It says what to
build, and why each rule is there. A chat server that follows it works with any
Semagentic install.

A chat server does three jobs:

1. It takes messages from visitors' browsers and keeps them.
2. It hands those messages to the relay, and keeps the relay's replies.
3. It shows each visitor their own chat, and nobody else's.

**Everything is kept in one database table.** Each message a visitor sends is
one **row** in that table. So is each reply the workflow sends back. A row
holds the text, which chat it belongs to, and whether it is a visitor's
message (`in`) or a reply (`out`).
[What the chat server stores](#what-the-chat-server-stores) lists every column.

Two values in each row make all three jobs work: the **chat id**, which says
whose the row is, and the **message id**, which says what is new. The next
three parts explain them, with an example. The endpoints come after.

### Chat ids: telling visitors apart

Every visitor gets a chat id the first time their browser talks to the
chat server. Every row the chat server stores carries the chat id of the chat it
belongs to. That is how the chat server and the relay know which message is
whose.

- **The chat server makes the chat id.** It is a random value, such as
  `c_9f3a71d2e0b84c55`.
- **The relay only passes it along.** It never makes one up and never changes
  one. When the workflow answers, the relay sends the reply with the same chat
  id the question came with.
- **The install keeps one active conversation per chat id.** Root starts a
  conversation when the visitor writes, and continues it until it ends.
  The next message then starts a new conversation under the same chat id.

**How the chat server knows which browser is which.** The browser holds a cookie.
The chat server keeps a mapping from the cookie to the chat id:

```
cookie in the browser   ──  the chat server's mapping  ──►   chat id     ──►   that chat's rows
s_Xq7Lw0… (secret)                                       c_9f3a71d2…
```

The cookie and the chat id are two different random values, on purpose:

- **The cookie is a secret.** Whoever holds it can read the chat. Only the
  browser and the chat server ever have it.
- **The chat id is not a secret.** The relay, the install and the admin all
  see it. It appears in the install's records and in the editor. Because it is
  not the cookie, seeing it gives no way to read the chat.

The cookie holds at least 128 random bits. It is set `HttpOnly`, `Secure` and
`SameSite=Lax`, on the visitor's first message. The chat server stores a hash of
it, not the cookie itself.

**A signed-in shopper** is told apart by cookie too. The site's server also
names their account in a signed note, and the chat keeps that identity
([Signed-in shoppers](#signed-in-shoppers-the-identity-note)).

**A visitor who clears their cookies** gets a new chat id, and so a new chat.
Their old chat stays in the table until it is deleted.

**What a chat id may contain:** 1 to 128 characters, each a letter, a digit,
`_`, `:` or `-`. The relay drops a message whose chat id breaks this rule.

### Signed-in shoppers: the identity note

The chat server runs on the store's site, so it receives the store's login cookie.
It cannot read it: only the store's own code knows what it means. So the
store's server tells the chat server who is signed in, in a short note it signs.
The install uses it to remember each shopper across chats
([memory.md](memory.md)).

- **The secret.** `python -m chat_serv make-identity-secret` makes a secret and
  keeps it in the chat server's database, in a table of its own. The store's
  server is given the same secret. A new secret replaces the old one, and
  notes signed with the old one fail.
- **The note.** `<payload>.<signature>`, both base64url; padding is accepted.
  The payload is JSON: `{"sub": "<account id>", "email": "<address>", "exp":
  <unix seconds>}`. `sub` is 1 to 256 characters and `email` at most 254,
  neither with control characters. The signature is HMAC-SHA256 of the
  payload's base64url text, keyed with the secret as UTF-8. A note is at most
  2,048 characters.
- **Where it travels.** The store's server writes it on the bubble's script
  tag as `data-identity`. The page sends it with every visitor request in a
  `Semagentic-Identity` header.
- **The check.** Every visitor request but **Get an image** that carries a note
  has it checked. A wrong signature or malformed payload is refused with 403
  and code `identity_refused`, a passed `exp` with 403 and `identity_expired`,
  and any note while the chat server has no secret with 403 and
  `no_identity_secret`. A refused note is never treated as no note: the page
  stops and asks the visitor to reload.
- **One identity per chat.** The chat server records the account and email a chat
  started with, on the chat's cookie mapping. A request whose identity has
  another account (another account signed in, the shopper signed out, or a
  visitor who was not signed in signed in) ends that chat, clears the cookie
  with `Max-Age=0`, and is answered as a request with no chat. A message then
  starts a new chat with a new cookie. The same account with a new email
  keeps its chat.

### Message ids: one counter for the whole chat server

Every row gets a message id when it is written. It is a whole number, taken
from **one counter shared by every chat**. Visitors' messages and the
workflow's replies take numbers from the same counter. A database's
auto-increment column does exactly this.

The message id answers one question: "what is new since I last asked?" The
relay and every chat page ask it the same way, with `after=` and the last id
they saw.

**Why one counter, not one per chat.** The relay needs everything new from
every visitor. With one counter it asks a single question, "anything after
42?", however many visitors there are. With a counter per chat, it would have
to ask about each chat in turn.

### An example with two visitors

Ana and Ben are on the store's site at the same time. Their chat ids are
shortened here to `c_ana` and `c_ben`; real ones are random. The table fills
up like this:

| id | chat | direction | text |
|---|---|---|---|
| 41 | `c_ana` | in | Do you ship to Canada? |
| 42 | `c_ben` | in | What is your return policy? |
| 43 | `c_ana` | out | Yes, we ship to Canada. |
| 44 | `c_ana` | in | How long does it take? |
| 45 | `c_ben` | out | You can return anything within 30 days. |
| 46 | `c_ana` | out | About a week. |

`in` is a visitor's message. `out` is the workflow's reply.

**What the relay does.** It asks for visitors' messages from every chat at
once, after the last id it handled.

1. The relay asks for messages after 40. It gets 41 from Ana and 42 from Ben.
   It hands both to root, and remembers 42.
2. Root now has two conversations, one for `c_ana` and one for `c_ben`. They
   run side by side.
3. Ana's answer is ready first. The relay posts it with `chat: c_ana`. The
   chat server writes it as row 43.
4. Ana writes again, and that is row 44. The relay asks for messages after 42
   and gets only 44. Row 43 is a reply, and the relay is never sent replies.
5. Ben's answer is posted with `chat: c_ben` and becomes row 45. Ana's second
   answer is posted with `chat: c_ana` and becomes row 46.

**What each chat page sees.** A chat page asks only for its own chat. The
chat server finds the chat from the page's cookie, and returns that chat's rows
and no others.

| Whose page asks | It gets rows |
|---|---|
| Ana's | 41, 43, 44, 46 |
| Ben's | 42, 45 |

Each page sees gaps in the numbers. The missing numbers belong to other
chats. **Gaps are normal.** Nobody ever asks for "the next number". They ask
for "everything after the last one I saw", so a gap changes nothing.

### Three rules about message ids

1. **Ids only go up.** A row written later always has a higher id.
2. **Ids are never reused**, even after old rows are deleted.
3. **A row must never appear after a higher id has already been returned.**

The third rule is the one that is easy to break. Ana and Ben press Send at the
same instant. The database gives Ana's row 47 and Ben's row 48, but finishes
saving Ben's first. The relay happens to ask just then. It sees 48 and
remembers 48. A moment later Ana's row 47 is saved. From now on the relay asks
only for messages after 48, so it never gets 47, and Ana never gets an answer.

To keep the rule, write rows one at a time: under a lock, or in a database
that has a single writer, such as SQLite. At a small store's volume this costs
nothing.

### Where the relay picks up after a restart

The relay keeps one number: the id of the last message it handed on. This is
its **cursor**. The install saves it. After a restart the relay asks for
messages after its cursor and carries on. Messages visitors sent while the
install was off have been waiting in the table, and arrive then.

**The very first time**, the relay has no cursor. It asks without `after`. The
chat server answers with no messages, and with `latest`: the highest id it has
given out. The relay takes that as its cursor. So a new install starts from
now, and is not handed the store's old chats.

### Rules for every request

- HTTPS only, on port 443. The install's egress proxy opens no other port.
- An address other than the install's own machine. The egress proxy runs in a
  container, where `localhost` is the container. A chat server on the same
  machine is tested through a public HTTPS address, such as a tunnel's.
- Request and answer bodies are JSON, in UTF-8. The one exception is an
  image's bytes, answered by **Get an image**.
- Every request carries the header `Semagentic-Chat-Server: 0.1.0`, the
  caller's protocol version ([Versions](#versions)). The one exception is
  **Get an image**, because an `<img>` element cannot send a header.
- Every JSON answer carries the chat server's protocol version, as `"version":
  "0.1.0"`, errors included.
- Every successful answer is status 200.
- Every error answer has the body `{"error": "what went wrong", "code":
  "short_name", "version": "0.1.0"}`.
- All ids are sent as strings, message ids included.
- Each side ignores a field it does not know.

**The base address.** The developer chooses where the endpoints live, for
example `https://shop.example/chat/api`. The admin enters that address in
the install. The paths below are relative to it.

**The version header also protects visitors.** A browser will not send a
custom header from another site's page unless the chat server allows it, through
CORS. The chat server must not allow it. So another site cannot post messages as a
visitor.

| Status | Meaning | Returned by |
|---|---|---|
| 200 | done | all five |
| 400 | malformed request, empty text, an image that is not what it says, a missing or malformed version (code `version`), or a major version mismatch (code `incompatible_version`) | all but Get an image |
| 401 | the chat server token is missing or wrong | the relay's two |
| 404 | code `unknown_chat`: a reply for a chat id the chat server has never had; or no such image in this visitor's chat | Post a reply, Get an image |
| 405 | the wrong method for the path | all five |
| 413 | text or an image too large | Send a message, Post a reply |
| 429 | too many requests; the `Retry-After` header says how many seconds to wait | any the chat server limits |

### Versions

**Built-in and external hosting require the same major version.** Send the
full version (`MAJOR.MINOR.PATCH` plus any prerelease or build suffix).
Compare only the numeric major component. For example, `1.2.0` accepts
`1.1.0`, `1.3.1`, `1.2.0rc1` and `1.2.0+build.7`. It refuses `2.0.0`.
A custom server reports the Semagentic release whose protocol it implements.
The comparison also applies when the major number is zero. The
[API stability promise](../dev/api.md) begins at v1.0.0.

The external server checks the `Semagentic-Chat-Server` header before
processing each relay or visitor request except **Get an image**. It returns
HTTP 400 with its own `version` and code `incompatible_version` for a
major version mismatch or `version` for a missing or malformed header.

The relay checks the `version` field on every successful poll and reply
acknowledgment. A missing or malformed version or a different major
number fails the operation. A failed version check on a poll stops the
channel before the relay delivers any messages or advances its cursor.

### The endpoints

| Endpoint | Called by | Proves who it is with |
|---|---|---|
| `POST /visitor/messages` — Send a message | the chat page | the cookie, and the identity note if the page has one |
| `POST /visitor/end` — End the chat | the chat page | the cookie, and the identity note if the page has one |
| `GET /visitor/chat` — Get the chat | the chat page | the cookie, and the identity note if the page has one |
| `GET /visitor/images/<id>` — Get an image | the chat page's `<img>` | the cookie |
| `GET /relay/messages` — Get new messages | the relay | the chat server token |
| `POST /relay/replies` — Post a reply | the relay | the chat server token |

#### Memory choices

Both clients read `memory` on `GET /visitor/chat` and submit a choice to
`POST /visitor/memory` with the same verified identity. The built-in
server receives the notice on startup. The external server receives it
through authenticated `POST /relay/memory`. See the [visitor API](../dev/api.md#memory-consent)
and [relay API](../dev/api.md#relay-api) for the fields.

The server serializes choices with text and call markers in SQLite. A
pending choice blocks both. A change inserts end markers across the
account's open chats. Withdrawal also inserts a separate `memory_off` or
`memory_forget` control row, ordered with messages on the same cursor.
Only consenting turns carry the project's revision. A visitor cannot
supply a revision in a chat message to grant memory.

#### Send a message: `POST /visitor/messages`

The chat page calls it when the visitor presses Send.

```
POST /chat/api/visitor/messages
Semagentic-Chat-Server: 0.1.0
Content-Type: application/json
Cookie: semagentic_chat=s_Xq7Lw0…

{"text": "Do you ship to Canada?"}
```

The chat server:

1. Refuses empty text with 400, and text over 8,000 characters with 413.
2. Checks the identity note, if there is one
   ([Signed-in shoppers](#signed-in-shoppers-the-identity-note)).
3. Finds the chat from the cookie. With no cookie, or a chat that started with
   another account, it creates the chat: a new chat id, a new cookie, the
   mapping between them with the note's account and email, and a `Set-Cookie`
   header on the answer.
4. Refuses a visitor who is sending too fast with 429.
5. Writes a row: a new message id, the chat id, direction `in`, the visitor's
   name if it knows one, and the text.

```json
{"version": "0.1.0", "id": "41"}
```

**Invites are ordinary messages.** The chat page sends `/invite K7P2QX9M`
through this same endpoint, and the chat server stores it like any other text.
Root recognises it ([The chat page](#the-chat-page)).

#### End the chat: `POST /visitor/end`

The page sends the protocol header and its cookie, with no request body. The
chat server uses only the cookie to find the chat, never a caller-supplied chat id.
It writes an end marker in the same ordered stream as visitor messages and
returns `{"version": "0.1.0", "id": "45"}`. Repeating the request before the
visitor sends another message returns the same end id. With no chat to end or
no visitor messages, the id is `null` and nothing is written.

The relay passes the marker to root as a control event. Root ends that
conversation and stops delivering scheduled updates to the chat until the
visitor writes again. The chat id, cookie and admission are unchanged.

#### Get the chat: `GET /visitor/chat`

The chat page calls it once when it loads, then every 2 seconds while the
panel is open and every 60 seconds while it is closed.

```
GET /chat/api/visitor/chat?after=43&wait=25
Semagentic-Chat-Server: 0.1.0
Cookie: semagentic_chat=s_Xq7Lw0…
```

The chat server:

1. Finds the chat from the cookie. With no cookie, it answers with an empty
   list and creates nothing.
2. Returns that chat's rows, in both directions, with an id greater than
   `after`, oldest first.
3. Without `after`, returns the chat's last 50 rows. This is what a page that
   has just loaded asks for.

```json
{
  "version": "0.1.0",
  "items": [
    {"id": "44", "from": "visitor", "text": "How long does it take?", "at": "2026-11-26T18:04:30Z"},
    {"id": "46", "from": "agent", "text": "About a week.", "at": "2026-11-26T18:04:41Z"},
    {"id": "47", "from": "agent", "text": "", "image": {"alt": "The route from the ferry"}, "at": "2026-11-26T18:04:42Z"}
  ]
}
```

| Field | Meaning |
|---|---|
| `id` | the row's message id |
| `from` | `visitor` for an `in` row, `agent` for an `out` row |
| `text` | the text; empty on an image |
| `image` | on a reply that is an image: `{"alt": what it shows}`. The page loads it with **Get an image** |
| `at` | when the row was written, in UTC |

The page remembers the highest id it has been given, and sends it as `after`
next time. An item `{"id": "45", "type": "end"}` clears the visible history.
Earlier rows remain in the database until the normal retention cutoff.

#### Get an image: `GET /visitor/images/<id>`

The chat page's `<img>` element calls it, to show a reply that is an image.
`<id>` is that reply's message id.

```
GET /chat/api/visitor/images/47
Cookie: semagentic_chat=s_Xq7Lw0…
```

The chat server:

1. Finds the chat from the cookie.
2. Answers with the image's bytes and its type, such as `Content-Type:
   image/png`, if the row is an image in that chat.
3. Answers 404 otherwise: no cookie, another chat's image, a row that is not
   an image, or no such row.

**Why it needs no version header.** An `<img>` element cannot send one. The
header's job is to stop other sites from posting as a visitor, and this
request only reads. Another site's page cannot load the image with the
visitor's cookie either, because the cookie is `SameSite=Lax`, which a
browser leaves off another site's image requests.

**Serve it as an image and nothing else.** Send `X-Content-Type-Options:
nosniff`, so a browser never reads the bytes as anything but the type named.
The ready-made chat server also sends `Content-Security-Policy: default-src
'none'`, for a visitor who opens the image in a tab of its own.

#### Get new messages: `GET /relay/messages`

The relay calls it over and over, as long as the channel runs.

```
GET /chat/api/relay/messages?after=42&wait=25
Semagentic-Chat-Server: 0.1.0
Authorization: Bearer <chat server token>
```

The chat server:

1. Refuses a missing or wrong token with 401.
2. Returns `in` rows from **every** chat with an id greater than `after`,
   oldest first, at most 100. It never returns `out` rows.
3. Without `after`, returns no messages, only `latest`.

```json
{
  "version": "0.1.0",
  "latest": "44",
  "messages": [
    {"id": "44", "chat": "c_ana", "name": "", "text": "How long does it take?",
     "account": "1234", "email": "ana@example.com"}
  ]
}
```

| Field | Meaning |
|---|---|
| `latest` | the highest id the chat server has given out, to any row |
| `id` | the message's id |
| `chat` | the chat it belongs to |
| `name` | what to call the visitor, or empty if the chat server does not know |
| `text` | what the visitor typed |
| `account` | the store account the chat started with, or empty for a visitor who was not signed in |
| `email` | that account's email, or empty |
| `memory_consent` | the current notice revision for an opted-in account, otherwise absent |

`account` and `email` are optional. A chat server that sends neither has
no signed-in visitors. The relay drops a message whose `account`
or `email` is not text within its limit, has control characters, or has an
email without an account.

When an answer holds 100 messages, the relay asks again at once, after the
last id it got.

An end is an item `{"id": "45", "chat": "c_ana", "type": "end"}` with no
`text`, so a relay that does not understand it cannot pass it on as a prompt.
The relay checkpoints its id in the same order as visitor messages.

#### Post a reply: `POST /relay/replies`

The relay calls it when the workflow answers a chat.

```
POST /chat/api/relay/replies
Semagentic-Chat-Server: 0.1.0
Authorization: Bearer <chat server token>
Content-Type: application/json

{"reply_id": "r_5b0e2c9a41d7f683", "chat": "c_ana", "text": "About a week."}
```

**A reply is text, or one image.** A reply that is an image has `image` in
place of `text`:

```
{"reply_id": "r_9c4d1e7a20b3f856", "chat": "c_ana",
 "image": {"type": "image/png", "data": "iVBORw0KGgo…", "alt": "The route from the ferry"}}
```

| Field of `image` | Meaning |
|---|---|
| `type` | `image/png`, `image/jpeg`, `image/webp` or `image/gif`. Never SVG, which is a document that can run script. |
| `data` | the image's bytes, as base64: at most 10 MiB before encoding |
| `alt` | what the image shows, for people who cannot see it; may be empty |

The relay sends a reply's text first, then each of its images as a reply of
its own. So one request carries at most one image, and the visitor sees them
in that order.

The chat server:

1. Refuses a missing or wrong token with 401.
2. Refuses a reply that has both `text` and `image` with 400.
3. For an image, refuses a `type` not in the list above with 400, and one over
   10 MiB with 413. It also refuses, with 400, bytes that are not the type
   they are called, because it serves them under that type.
4. If it already has a row with this `reply_id`, answers with that row's id
   and writes nothing.
5. Refuses a chat id it has never had with 404 and code `unknown_chat`.
6. Refuses late replies to an ended chat with 409 and code `chat_ended`.
   A reply can include `in_reply_to`, the originating visitor message id as
   a string, so the chat server can refuse it even after a new conversation starts.
7. Writes a row: a new message id, the chat id, direction `out`, the text or
   the image, and the `reply_id`.

```json
{"version": "0.1.0", "id": "46"}
```

**Why `reply_id`.** The relay sends a reply again when it gets no answer: the
answer may have been lost on its way back. The `reply_id` lets the chat server see
that the second copy is the same reply, so the visitor does not get it twice.

**A reply to a visitor who has left is still saved.** They see it when they
come back, as long as their cookie is still there.

**The text is Markdown**, as the workflow wrote it. The chat page decides how
to show it. The chat server accepts at least 16,000 characters. The relay splits a
longer reply into several, at line breaks.

**An image's request is large.** A 10 MiB image is about 14 MiB as base64.
The site's web server must let a request that size through to
`/relay/replies`; many refuse anything over 1 MiB until told otherwise.

### Holding a request open: `wait`

Both "Get" endpoints take `wait`, the longest the caller is willing to wait,
in seconds. The chat server may use it or ignore it:

- **Answering at once** is always correct, even with nothing new.
- **Holding the request** until something arrives, or until `wait` seconds
  pass, makes replies appear sooner and means fewer requests. It also keeps a
  server worker busy for that time, which some hosts cannot spare.

### What the chat server stores

One table holds every message and reply:

| Column | Holds |
|---|---|
| `id` | the message id: from the shared counter, never reused |
| `chat` | the chat id |
| `direction` | `in` for a visitor's message, `out` for a reply |
| `name` | the visitor's name, on `in` rows; may be empty |
| `text` | the text |
| `reply_id` | the relay's `reply_id`, on `out` rows; unique |
| `created_at` | when the row was written |
| `image_type`, `image`, `alt` | on a reply that is an image: its type, its bytes, and what it shows |

The cookie-to-chat mapping lives in a second small table, or in the site's
ordinary session store. It holds the cookie's hash, the chat id, and the
account and email the chat started with. A third table holds the identity
secret, kept as it is because checking a signature needs it.

**How long chats are kept** is the store's choice. The ready-made chat server
deletes rows after 30 days.

### The chat server token

- The chat server makes it, from a setup command or an admin page: 32 random
  bytes, shown once.
- The admin enters it in the install as the secret `CHAT_SERVER_TOKEN`.
- The chat server stores only its hash, and compares tokens in constant time.
- To change it, the chat server makes a new one, and the old one stops working.

### Building a chat server: a checklist

1. Create the message table and the cookie mapping.
2. Make the chat server token.
3. Build the API endpoints.
4. Require a full version with a [matching major number](#versions) in the
   `Semagentic-Chat-Server` header on every request except **Get an image**.
   Put the chat server's own full version in every JSON answer.
5. Check that each image's bytes are the type it is called, take no other
   types, and serve images only to their own chat.
6. Write rows one at a time, so ids never appear out of order.
7. Limit how fast one visitor may send.
8. To know signed-in shoppers, keep an identity secret, check each request's
   note, and keep one identity per chat
   ([Signed-in shoppers](#signed-in-shoppers-the-identity-note)).
9. Send no CORS headers, so no other site can call the visitor endpoints.
10. Let a request of about 14 MiB through to `/relay/replies`.
11. Delete old chats on a schedule.
12. Serve the chat page file, and add its script line to the site's pages.

## The chat page

The [UI style guide](../ui/style-guide.md) covers the standalone Chat viewer
and the embedded widget. The chat script carries its styles in a
shadow root and follows the device's light or dark theme. A site can set
`data-color` for its own accent. Neither mode depends on editor assets.

One script file. The store serves it from its own site and adds one line to
each page:

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

`data-api` is the chat server's base address. A few more `data-` attributes
set the bubble's title, its first line, and its colour. `data-identity`
carries the signed note for a signed-in shopper, which the page sends as the
`Semagentic-Identity` header.

**What it does:**

- It draws a round button in a corner of the page. Clicking it opens the chat
  panel. The panel fits small screens and can be resized with its corner grip
  on larger screens.
- It draws inside a shadow root, which keeps the store's styles from changing
  the bubble and the bubble's styles from changing the store's page.
- While the panel is open, it asks **Get the chat** every 2 seconds. If the
  chat server holds requests open, it keeps one request waiting instead.
- While the panel is closed, it asks every 60 seconds. If the workflow has said
  something new, it shows a dot on the button. Hiding the panel does not end
  the chat; **End chat** clears the panel and queues an explicit end.
- After a reload it reads the last 50 items and shows those after the most
  recent end marker, if any.
- When the chat server refuses its identity note, it stops asking and says to
  reload the page, which brings a fresh note.
- It makes no request to any other site, and it tracks nothing.

**How it shows the workflow's text.** The workflow writes Markdown. The page
shows a small part of it: paragraphs, line breaks, bold, italics, code, lists
and links. Anything else is shown as plain text. The page builds each element
itself. **It never inserts the workflow's text as HTML.** So nothing the
workflow writes can run as code on the store's site. A link opens in a new tab,
and only `http` and `https` links are made clickable.

**How it shows an image.** A reply that is an image is shown as one, loaded
from **Get an image** by its message id. Clicking it opens it full size in a
new tab. Its `alt` is the image's description for screen readers.

**Invite links.** When the channel admits invited visitors only, an invite is
a code, as on Telegram. Any page of the store's site can carry it:
`https://shop.example/?chat_invite=K7P2QX9M`. The page opens the bubble, sends
`/invite K7P2QX9M` as the visitor's first message, and takes the code out of
the address bar.

**Keyboard and screen readers.** The bubble is a button with a label. The
panel can be used without a mouse. New messages are announced to screen
readers.

## Visitors, admission and trust

What the install does with a chat id once the relay hands it a message.

**One chat id, one conversation.** The relay passes the chat id as both the
conversation and the sender (`InboundMessage.conversation` and `.sender`).
Root keeps one conversation per chat id, and admits by chat id.

**Who may talk is the admin's choice, as on every channel.** The setting is
the channel's admission (§1.7):

- **Anyone**, the default. The bubble is usually a public help bubble, there
  for every visitor, and the store's site decides who sees it. The cap on open
  chats ([Inside the install](#inside-the-install)) bounds how many run at once.
- **Invited**, for a chat meant for some people only. Each of them redeems an
  invite code first.

**The install trusts the chat server about who sent a message.** It gives the
chat server the same trust it gives Telegram's sender ids. The admin chooses which
chat server to trust by entering its address and token. Usually it is the business's
own site.

**The install trusts the chat server about who is signed in**, in the same
way. A message's `account` and `email` reach root. After opt-in, root maps
the account to an opaque user id and binds that visitor's memory to the
conversation ([memory.md](memory.md)). No task sees the account or the email.

**Visitors can influence how an agent uses its grants.** Only the admin
can change a task's tool list. The agent can use those tools even when the
editor is closed.

## Inside the install

What Semagentic changes. The relay keeps no state on disk, and root keeps
admission, as for every channel ([relay.md](relay.md)).

### The channel's settings

In `relay/spec.py`:

- `chat_server` joins `DEFAULT_SECRET_KEYS`, with the secret `CHAT_SERVER_TOKEN`. That
  table is what makes it a built-in channel, so root's channel requests and
  the project file accept it.
- `DEFAULT_ADMISSION` gives it `anyone`, as Discord and Slack have: the site
  decides who sees the bubble.
- `ChannelSpec` gains `service_url`, the chat server's base address. It must
  be `https`, on the default port, not `localhost` or a loopback address, with
  no user name, query or fragment.
- The channel's allowed host is the host in `service_url`, not a fixed list
  like Telegram's.
- **A chat server channel never starts without a `service_url`.** An empty host list
  lets a channel's proxy identity reach any host (`host_allowed` in
  `egress.py`). A chat server channel is stored before its address is set, so three
  checks stand in the way: starting the server refuses a chat server channel with no
  address (`channel_problems`), root registers no proxy grant for a channel
  with no hosts (`_relay_proxies`), and the plugin's `start` refuses too.
- External hosting requires `rendering: static`. Switching from built-in
  hosting resets the mode to static.
- `ChannelSpec` gains `max_open_chats` ([The cap on open chats](#the-cap-on-open-chats)).

In `secrets.py`, `CHAT_SERVER_TOKEN` joins `SECRET_NAMES`. The relay reads it from
the project's store like the other channel tokens. No other process reads it
(§4.2).

### The relay plugin

`relay/plugins/chat_server.py` holds `ChatServerChannel`. `relay/registry.py`
registers it. It works like the Telegram plugin, which also polls.

**Asking for messages.** One thread runs a loop:

1. Ask **Get new messages** with `after` set to the last cursor and `wait=25`,
   with a 35-second timeout.
2. Hand each message on with `ctx.deliver`, then `ctx.checkpoint` its id. On
   the very first answer, checkpoint `latest`.
3. Ask again at once if messages came back. Otherwise ask no sooner than 2
   seconds after the last request started.

**Connection state.** The plugin sets `reports_state` and reports:

| State | When |
|---|---|
| `connecting` | before the first answer |
| `connected` | after a valid poll response with a matching major version |
| `degraded` | while retrying a network error, a 5xx, a 429 or a body that is not JSON. The wait doubles from 1 second to at most 30, as Telegram's does. A 429's `Retry-After` is honoured, up to 60 seconds. |
| `failed` | on 400, on 401 or 403 (the token is refused), on 404 (the address is wrong), on a missing or malformed version, on a different major version, on a missing `latest`, or on a `latest` lower than the cursor (the ids went back). The plugin stops. Retrying cannot fix any of these. |

**What it accepts.** The relay decodes what the store's site sends, and
assumes nothing about it:

- An answer over 1 MiB is refused, through `ChannelHttp.request`'s
  `max_bytes`. A well-known provider can be trusted to send sane sizes. A
  store's site is code nobody has reviewed.
- At most 100 messages are used from one answer.
- `id` must be digits, at most 20 of them. `chat` must pass the rule in
  [Chat ids](#chat-ids-telling-visitors-apart). `name` is cut to 120 characters, with
  control characters removed.
- `text` is passed on whole. Root refuses one over the install's
  `channel_message_max_chars`. The relay never shortens a message, because a
  shortened question can mean something else.

**Sending.** `send` posts **Post a reply**, splitting text over 16,000
characters at line breaks. Each piece gets a new random `reply_id`. A 429 of
ten seconds or less is waited out once. Otherwise a failed send is reported
failed, as on other channels, because waiting holds the relay's command loop.
Then each of the reply's images goes as a reply of its own, under its own
`reply_id`, with a 60-second timeout. Root sends only PNG, JPEG, WebP and GIF,
each up to 10 MiB, at most ten to a reply. The plugin checks the type again,
because the chat server serves the image under it, and cuts `alt` to 1,000
characters.

**Each piece maps to an `InboundMessage`** like this:

| `InboundMessage` | From |
|---|---|
| `channel` | `chat_server` |
| `conversation`, `sender` | `chat` |
| `sender_label`, `conversation_label` | `name`, or `Visitor` and the chat id's last four characters |
| `message_id`, `reply_to` | `id` |
| `text` | `text` |
| `user_account`, `user_email` | `account`, `email` |

### The cap on open chats

Each open conversation runs its own supervisor and containers. A public
bubble could start dozens at once, and every one spends the business's model
credit.

- `ChannelSpec.max_open_chats` is the most conversations on a channel that may
  be open at once. An open conversation is one whose supervisor is running.
  Once it goes idle under the workflow's idle timeout, it stops counting.
- `ChannelDriver` checks the cap after admission, before it submits the
  message. It asks `ConversationSupervisors.open_chats` how many of the
  channel's conversations have a supervisor running. A visitor past the cap is
  told the chat is busy and to try again in a few minutes. Nothing starts.
- A message to a conversation that is already open is never refused by the
  cap. A visitor mid-conversation is not cut off.
- Chat server, Telegram, Discord and Slack each default to 100 concurrent
  chats. The admin can set **Max concurrent chats** to a whole number from
  1 to 1,000 on each channel.

The cap limits how many chats run at the same time. It does not limit what
they spend over a day ([Decisions still open](#decisions-still-open)).

### Root, the editor and the project file

- **Root** (`root/server.py`, `supervisor/channel_store.py`) gains two
  channel requests: `set_channel_service_url` and
  `set_channel_max_open_chats`. The first is refused while the server runs,
  as a credential change is, because the address decides the relay's proxy
  grant. `get_channel` returns both values.
- **The project file** (`root/project_file.py`) adds `service_url` and
  `max_open_chats` to `_CHANNEL_KEYS`. An exported project carries the
  address, which is not secret. It never carries the token.
- **The editor** (`web/workflow.js`) adds a `chat_server` entry to `CHANNELS`,
  labelled "Chat server", with a plain chat icon rather than a brand icon. Its
  setup line says to set up the chat server on the site, then copy its token
  and its address. The Configure panel adds the address. It hides the
  rendering choice. Every channel's panel includes **Max concurrent chats**. A new
  invite is shown as `/invite CODE`, and the setup steps say that any page of
  the site also takes it as `?chat_invite=CODE`.
- **Error codes** follow the repo's rule. The plugin's errors carry
  `plugins.chat_server.<name>`. The new root requests carry `root.server.<name>`.

## Security

| Risk | What stops it |
|---|---|
| A stranger floods the bubble | the chat server's per-visitor rate limit; the install's length limit; the install's cap on open chats |
| A visitor reads someone else's chat | the cookie is random and `HttpOnly`; **Get the chat** returns only the cookie's own chat; the chat id the install sees is not the cookie |
| Another site posts as a visitor | the custom version header, which a browser will not send from another site; the chat server allows no other site |
| Someone posts replies as the workflow | the relay's endpoints need the chat server token |
| The chat server token is stolen | the chat server stores only its hash and compares in constant time; the install keeps it in its secret store, read only by the relay; making a new token stops the old one |
| The workflow's text runs code on the store's site | the chat page never inserts text as HTML, and makes only `http` and `https` links |
| An image runs code on the store's site | only PNG, JPEG, WebP and GIF are taken, never SVG; the chat server checks the bytes are the type named, and serves them with `nosniff` |
| A visitor signs in to the chat as another shopper | the identity note is signed with a secret only the store's server and the chat server hold; it expires; a chat keeps the identity it started with |
| The identity secret is stolen | the attacker can sign in to the chat as any shopper, and so reach that shopper's memory through the workflow; making a new secret stops the old one |
| A visitor loads someone else's image | **Get an image** answers only for an image in the cookie's own chat |
| The store's site sends the relay huge or malformed answers | the relay's size, count and id checks; its proxy identity reaches only the store's host |
| The store's site is broken into | the attacker can read the chats and pose as any visitor. They still cannot approve a tool, change the workflow, or make the install reach any other host. This is the same exposure as a chat server such as Telegram. |
| A visitor tries to talk the workflow into misusing a tool | not new to this channel: visitors are hostile input (§1.1), limit each task to the tools visitors should be able to influence |
| The relay restarts and asks again from an older cursor | the cursor is checkpointed after each message, so the gap is one message at most; root drops a message it has already seen |

## What the store is responsible for

- Running the chat server as part of its site, and keeping it working.
- Applying Semagentic's updates to the chat page and the ready-made chat server.
- Looking after the stored chats: who can read them, and how long they are
  kept. They are its customers' data, in its own system.
- Keeping the chat server token safe, and making a new one if it leaks.
- Keeping the identity secret on its own server, if it signs notes, and making
  a new one if it leaks.
- Setting a per-visitor rate limit. The chat server is the only part that sees
  visitors' addresses.
- Adding the script line to its pages.
- Telling visitors they are talking to an automated assistant, where the law
  asks for it.

## Limits and timing

| What | Value | Kept by |
|---|---|---|
| A visitor's message | 8,000 characters (`channel_message_max_chars`) | the install; the chat server also refuses longer |
| One reply | 16,000 characters; the relay splits longer ones | the relay |
| One image | 10 MiB, one to a reply, at most ten to the workflow's answer | the install; the chat server also refuses larger |
| One request to `/relay/replies` | about 14 MiB, for an image as base64 | the chat server; the site's web server must let it through |
| An image's description | 1,000 characters sent; the ready-made chat server takes 2,000 | the relay |
| Messages in one answer | 100 | the chat server; the relay ignores more |
| One answer to the relay | 1 MiB | the relay |
| How long a request may be held | 25 seconds | the chat server chooses, up to this |
| The relay's pause after an empty answer | 2 seconds, counted from when it last asked | the relay |
| The relay's wait after an error | 1 second, doubling to 30 | the relay |
| The chat page's checks, panel open | every 2 seconds, or one held request | the chat page |
| The chat page's checks, panel closed | every 60 seconds | the chat page |
| History shown after a reload | last 50 items | the chat server |
| Messages from one visitor | 10 a minute in the ready-made chat server | the chat server |
| New chats from one address | 30 an hour in the ready-made chat server | the chat server |
| Max concurrent chats | 100 per channel by default | the install |
| How long chats are kept | 30 days in the ready-made chat server | the chat server |
| Chat server token | 32 random bytes | the chat server |
| Identity secret | 32 random bytes | the chat server |
| Identity note | 2,048 characters; account 256, email 254 | the chat server; the relay checks account and email again |
| Cookie value | at least 128 random bits | the chat server |

**The load on the store's site.** A chat server that answers at once gets one
request from the relay every 2 seconds, about 43,000 a day. A chat server that
holds requests gets about one every 25 seconds while it is quiet. Each open
bubble adds one request every 2 seconds. A closed one adds one a minute.

## What this does not do

- **Interactive maps on store websites.** The external widget accepts static
  images. Only the installed built-in Chat viewer hosts the Mapbox viewer.
- **Stores on site builders.** Their owners cannot run server code. Someone
  would have to run a chat server for them, speaking this same protocol.
  Nothing in the install would change.
- **One chat server for many businesses.** Each business runs its own. A
  shared chat server would also need a way to keep businesses apart, such as a
  token for each one. The install's side would not change.
- **Replies that appear word by word, or a typing indicator.** A reply appears
  whole, when it is done.
- **More than one bubble per project.** A project has one chat server channel. A
  second bubble for a different workflow is a second project.

## Decisions still open

1. **A ready-made chat server in another language, and how developers get it.**
   The [website download](../../chat_serv/README.md) requires Python with SQLite.
   A PHP service could use the same HTTP protocol on hosts that only run PHP.
2. **How long the ready-made chat server keeps chats.** 30 days is a guess.

## Status

**Built:**

- `semagentic/root/chat/hosting.py` owns the project container, loopback
  forwarding, sharing and login commands. `preview.py` handles the editor
  connection. `sharing.py` supplies the provider in `chat_serv/sharing/`
  with a project-specific credential location. `chat_serv/builtin/server.py`
  accepts connections on the three private sockets.
- In Semagentic: the `chat_server` channel in `relay/spec.py`, `CHAT_SERVER_TOKEN` in
  `secrets.py`, `relay/plugins/chat_server.py`, the size limit in
  `relay/channel_http.py`, the two root requests, the start check, the cap in
  `supervisor/channel_driver.py`, the project file keys, and the editor's Web
  chat panel.
- `chat_serv/core/` holds the WSGI protocol, identity checks and SQLite store.
  Both servers use `shared/semagentic-chat.js`. The managed server also
  serves the viewer assets from `viewer/`.
- `chat_serv/external/` implements the website service, demo, `serve`,
  `make-token` and `make-identity-secret`. For `serve --demo` without a
  public URL, `sharing/tunnel.py` opens a temporary Cloudflare tunnel.
  `sh/build/chat_server.py` packages just the website files, instructions,
  example and licenses for [external setup](../../chat_serv/README.md).

**Tests:**

- `tests/test_chat_distribution.py` replaces the unpacked website code
  between a message and its reply, using the same database and the
  public protocol across restarts.
- `tests/test_builtin_chat.py` covers the browser, relay process, hosting
  changes, account isolation, limits and visitor-only publishing.
- `tests/test_relay_chat_server.py`: the plugin against a fake `ctx.http`, and the
  channel's settings.
- `tests/test_chat_server_channel.py`: root's requests, the start check, the
  proxy grant, the cap, and the project file.
- `tests/test_chat_server.py`: the chat server, the example with two visitors,
  and the plugin against a running chat server over a real socket.
- `tests/test_chat_page.js`: the chat page never makes HTML of the workflow's
  text.

**Not yet done:**

- A live run on a public HTTPS name. The relay needs HTTPS on port 443 with a
  real certificate, so the chat server has to be on one. A quick tunnel to a
  local copy is enough. The ready-made chat server is told that address with
  `--public-url`, and reports the chat server address made from it.
