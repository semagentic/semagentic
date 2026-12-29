# Semagentic Harness — Architecture

*How Semagentic runs a workflow on the admin's machine, isolates its tasks
and controls access to tools, data and credentials.*
{: .subtitle }

**Scope.** This describes Semagentic v0.1.0. The **admin** chooses which
workflows to run, configures their tasks and supplies credentials.
**Visitors** interact with a running workflow through a channel (§1.7).
A task in the editor is a node in the workflow graph.

One admin can serve several projects on the same host. Each project has
its own workflow and run state. All projects run by the same OS user
share a credential store (§1.8). The trust assumptions in §9.1 apply to
both local and remote installs.

**How this document relates to the others.** [designs.md](designs.md)
covers implementation details. [relay.md](relay.md) and
[memory.md](memory.md) cover channels and visitor memory. The
[open design issues](open_issues.cmd) record departures from the intended
boundaries and proposals for future work.

---

## Contents

- [1. The one idea](#1-the-one-idea)
    - [1.1 Threat model](#11-threat-model)
    - [1.2 Two classes of tool](#12-two-classes-of-tool)
    - [1.3 Two enforcers, two questions](#13-two-enforcers-two-questions)
    - [1.4 Three boundaries, three guarantees](#14-three-boundaries-three-guarantees)
    - [1.5 The agent is the unit of capability](#15-the-agent-is-the-unit-of-capability)
    - [1.6 Collaboration without shared trust](#16-collaboration-without-shared-trust)
    - [1.7 Channels: the outside world as an input](#17-channels-the-outside-world-as-an-input)
    - [1.8 The project is the unit of deployment](#18-the-project-is-the-unit-of-deployment)
    - [1.9 Scheduled work runs beside the conversations](#19-scheduled-work-runs-beside-the-conversations)
    - [1.10 Per-visitor memory stays on the interactive boundary](#110-per-visitor-memory-stays-on-the-interactive-boundary)
- [2. Components](#2-components)
    - [2.1 What each process holds](#21-what-each-process-holds)
    - [2.2 `WorkspacePath` is a guardrail, not a sandbox](#22-workspacepath-is-a-guardrail-not-a-sandbox)
- [3. Process topology](#3-process-topology)
    - [3.1 Process roles](#31-process-roles)
    - [3.2 Local mode — the default](#32-local-mode--the-default)
    - [3.3 Remote mode — same install, different host](#33-remote-mode--same-install-different-host)
    - [3.4 Process lifetimes](#34-process-lifetimes)
    - [3.5 A node run's lifetime](#35-a-node-runs-lifetime)
    - [3.6 When the orderly path doesn't happen](#36-when-the-orderly-path-doesnt-happen)
- [4. Key management](#4-key-management)
    - [4.1 The rules](#41-the-rules)
    - [4.2 Secret classes](#42-secret-classes)
    - [4.3 The sandbox environment](#43-the-sandbox-environment)
    - [4.4 LLM keys: inject at the gateway](#44-llm-keys-inject-at-the-gateway)
    - [4.5 Credentials for remote tools](#45-credentials-for-remote-tools)
- [5. Local vs remote: what actually differs](#5-local-vs-remote-what-actually-differs)
    - [5.1 Code](#51-code)
    - [5.2 Who owns liveness](#52-who-owns-liveness)
    - [5.3 Deployment requirements](#53-deployment-requirements)
- [6. Packaging and distribution](#6-packaging-and-distribution)
    - [6.1 Two images, three container roles](#61-two-images-three-container-roles)
    - [6.2 Container engine requirements](#62-container-engine-requirements)
    - [6.3 Isolation quality varies by host](#63-isolation-quality-varies-by-host)
    - [6.4 Versioning](#64-versioning)
    - [6.5 Support without observability](#65-support-without-observability)
- [7. Mechanisms in outline](#7-mechanisms-in-outline)
    - [7.1 The workflow document](#71-the-workflow-document)
    - [7.2 Supervisor — starting a node run](#72-supervisor--starting-a-node-run)
    - [7.3 Backend — the container launch](#73-backend--the-container-launch)
    - [7.4 Agent runtime — dispatching a tool call](#74-agent-runtime--dispatching-a-tool-call)
    - [7.5 Tool gateway](#75-tool-gateway)
    - [7.6 Egress proxy and host policy](#76-egress-proxy-and-host-policy)
    - [7.7 Images in a conversation](#77-images-in-a-conversation)
    - [7.8 Per-visitor memory](#78-per-visitor-memory)
- [8. Testing the boundaries](#8-testing-the-boundaries)
    - [8.1 Testing strategy](#81-testing-strategy)
    - [8.2 The security suite](#82-the-security-suite)
- [9. Deployment boundaries](#9-deployment-boundaries)
    - [9.1 What the admin must trust](#91-what-the-admin-must-trust)
    - [9.2 Deliberately out of scope](#92-deliberately-out-of-scope)

---

## 1. The one idea

A model can choose a shell command. The command can read its environment,
change files and contact network services. Giving that shell the admin's
environment would give it the admin's authority.

> **Run model-directed code inside the task sandbox. Keep the admin's
> credentials, access checks and scheduling decisions outside it.**

The agent loop, provider adapters, workspace tools and task code run in
the sandbox. The gateway spends provider credentials on the host. The
supervisor delivers messages between tasks. Root runs the project and
decides which conversations and schedules may start. These host processes
handle untrusted data, including requests shaped by the model. They must
validate that data at each boundary.

![Figure 1](diagrams/03-process-boundaries.svg)

*Figure 1 — The default managed proxy, built-in chat server and two
active tasks run in four separate containers.*
{: .caption }

### 1.1 Threat model

The design trusts the admin to set policy. The admin defines each node's
capabilities, reviews its tools in the editor and specifies the paths
between nodes. Whoever runs the installation chooses which workflows to
run and supplies credentials. Visitors can request work but cannot change
the workflow or approve actions.

The three main threats can arise independently or together.

1. **A malicious or misaligned model** can choose harmful actions even
   when the request is legitimate. A system prompt can guide the model but
   cannot enforce policy. Assume the model can use every capability granted
   to its node, including arbitrary code execution if it has shell access (§2.2).
2. **A malicious visitor** can use direct prompt injection to persuade the
   model to misuse a node's capabilities. Root enforces channel admission
   (§1.7). When per-visitor memory is enabled, root binds access to the identity
   verified by the chat server. A visitor cannot change that identity by
   claiming to be someone else in a message (§1.10).
3. **A malicious external tool** can use indirect prompt injection in a tool
   description or result to steer the model. A provider can also collect
   private data from the arguments of a legitimate call. Approving an MCP
   tool gives no assurance about how the provider handles those arguments
   or what it returns (§1.2).

**The harness enforces limits on the calling node.** The same checks apply
whether the model chose an action on its own or followed a hostile instruction.
They do not depend on the model detecting an attack.

| Risk | Control and limits |
|---|---|
| **Access beyond the node's scope** | The supervisor selects the node's mounts. The gateway checks the session's grants for tools and data outside those mounts (§1.5, §7.3, §7.5). |
| **Privilege escalation across nodes** | Each task has separate mounts and a gateway session. The managed proxy gives each run its own network. An edge carries data without transferring grants (§1.5, §1.6). |
| **Data exfiltration** | The managed proxy restricts external destinations. Allowed hosts can still receive sensitive data. Gateway loopback calls and deployments with an external proxy have different limits (§1.3, §7.6). |
| **Destructive changes** | The admin reviews tools and confirms Bash access before startup. Shell commands and task code can change anything writable in the sandbox. A failed turn can leave workspace changes behind (§2.2, §5.2). |

**Review every path from private data to an external recipient.** Neither
the gateway nor the proxy determines whether a tool needs each argument.
For example, a node with memory access can pass a private detail to a worker
that includes it in a call to an external tool (§1.6, §1.10).

### 1.2 Two classes of tool

Where a tool runs depends on the access it needs.

| Class | Tools | Where they run |
|---|---|---|
| Workspace | `ReadFiles`, `WriteFiles`, `Edit`, `ListFiles`, `Glob`, `Grep`, `Bash`, `TodoWrite`, `Emit`, `PublishFiles` and tools registered by `CodeTool` | Inside the task container, with that task's mounts and network. |
| Gateway | `WebSearch`, `WebFetch`, `DocumentSearch`, per-visitor memory tools and approved remote MCP tools | In the gateway, which can spend credentials and access host data granted to the session. |

The same tool protocol can serve two different trust levels. A task's
Code bundle runs as a local Python subprocess speaking MCP over standard
input and output. It shares the task sandbox. A configured remote MCP
server receives requests from the gateway. Its credentials stay outside
the sandbox.

`Emit` writes a message for the supervisor to collect. `PublishFiles`
stages changes for root to publish after a successful pass (§1.9).
Neither tool writes directly to another task's workspace.

The same division applies to model calls. A provider adapter builds
the request inside the task. The gateway attaches the appropriate
credential and sends the request (§4.4).

**Search and memory stay on the host.** The gateway answers
`DocumentSearch` from the task's granted indexes and returns passages
with paths and line ranges for citation. Memory tools operate on one
visitor's folder and enforce size limits (§1.10, §7.8). Both searches
can use a credentialed embedding model without giving the task its key.

**MCP tool approval covers the tool definition.** The trusted MCP client runs
in the gateway. It exposes only tools that the admin approved and the node
has permission to use. Before a session's first call to a server, the gateway
compares the live tool list with the approved definitions. A change to a name,
description, schema or supported UI metadata blocks the call pending review.
The check cannot verify the server's behaviour or the accuracy of its results
([MCP servers](designs.md#mcp-servers)).

The runtime image contains selected Python modules. It omits the gateway
and `secrets.py`. Task containers receive neither the keychain files nor
the admin's provider credentials (§4.3).

### 1.3 Two enforcers, two questions

The gateway checks **which operations a session may request**. The
managed egress proxy checks **which destinations a connection may reach**.

| | Tool gateway | Managed egress proxy |
|---|---|---|
| Checks | Session identity and operation-specific grants | Proxy login, destination and connection policy |
| Applies to | Tool calls, model requests and data operations sent to the gateway | Task egress, tunnels to the gateway and proxied requests from host processes |
| Limits | General model HTTP requests use destination-based key selection (§4.4) | Host rules cannot decide which information belongs in a request |

A shell command can try to open a connection without calling a gateway
tool. The managed proxy still checks its destination. Conversely, a
task can send private data to an approved search tool. Both checks can
pass even when the query reveals more than the provider needs.

With the managed proxy, the supervisor places each task on an internal
Docker network with the proxy as its only peer. The runtime reaches the
gateway through a `CONNECT` tunnel. The gateway uses the session's proxy
identity for external HTTP requests. It connects directly to `localhost`
and literal loopback addresses, including local model servers.

**An external proxy changes the boundary.** Setting `egress_proxy_url`
disables the managed proxy, its per-run networks and the workflow host
allowlist. Proxy-aware clients use the configured address. The deployment
must enforce network isolation and outbound routing independently (§7.6).

### 1.4 Three boundaries, three guarantees

| Boundary | Mechanism | What it protects |
|---|---|---|
| Process | The gateway and relay run separately from the agent loop. | A task receives session credentials instead of the admin's provider keys and channel tokens. |
| Sandbox | Docker namespaces, restricted mounts and a read-only root filesystem. | A task sees its own processes and the host files selected for its role. The managed network controls its route out. |
| Machine | The editor connects to a loopback listener, optionally through a tunnel. | The admin can move the browser off the execution host without moving workspaces, the keychain or Docker access. |

These protections work together. A separate process running as the same
OS user would still have that user's filesystem access. The task also
needs a restricted filesystem, process namespace and network. Host
processes and the Docker daemon belong to the same trust domain (§3.4).
The admin must trust the editor used to manage secrets (§4.2).

### 1.5 The agent is the unit of capability

A **workflow** is a graph of agents or Python functions joined by named
edges. The admin grants each node the tools and data its role requires.
The supervisor and gateway apply those grants separately for each node.
With managed egress, the workflow's host policy spans its tasks (§7.6).

| Capability | Declared in `workflow.yaml` | Enforced by |
|---|---|---|
| Which folders | the node's name for its workspace and optional Code bundle, plus the tasks whose published files it reads (§1.9) | bind mounts on that node's sandbox, chosen by the supervisor (§7.3) |
| Which sources it may search | the node's `sources` with an `index` and permission to use `DocumentSearch` | the gateway resolves the task and source names to host indexes (§7.5) |
| Which tools | workflow defaults, node `config.allowed_tools` and `config.disallowed_tools`, plus specific grants for code and memory | the runtime filters the tools presented to the model and the gateway checks each invocation it serves (§7.4) |
| Which destinations | `settings.egress_allowlist` plus baseline hosts and model endpoints | the managed proxy, when enabled (§7.6) |
| Which tasks receive messages | directed `edges` | the supervisor, which delivers the messages (§1.6) |

**One task run, one session.** A task starts in its own container with a
distinct session ID and gateway token. Two conversations using the same
task have separate workspaces and sessions. With the managed proxy each
run also gets its own proxy token and internal network. A single shared
internal bridge would still let the containers talk to one another.

The session grant controls gateway tools and data. It does not select an
independent provider account for each task (§4.4).

**The supervisor chooses the folder.** It derives each workspace from
the execution folder and validated task name. A workflow cannot supply a
host path for the workspace. Shared code and published files enter through
separate, explicit mounts (§7.3).

**A workflow names sources by task and folder.** Root resolves those
names to `docs/<task>/<source>/` on the host. Two tasks that need the
same documents each have their own copy. A task with search permission
receives matching passages through the gateway. Neither the source
folder nor its index is mounted in the task.

**Separating roles limits direct access.** The admin can give external
tools to a worker and limit the interactive node to exchanging messages.
Visitors can still influence what the worker receives. Its own grants
determine what it can do with that data (§1.6).

### 1.6 Collaboration without shared trust

A workflow edge lets one node send data to another. Each node retains its
own grants. The sender writes a message to its outbox. The supervisor queues
the message outside both sandboxes and delivers it to the recipient's inbox.

**A worked example.** A `concierge` node answers tenants over chat. It needs a balance
that lives in a ledger. The `bookkeeper` node has the searchable ledger index.
The workflow joins them with an `ask` edge and an `answer` edge.

![Figure 3](diagrams/04-edges.svg)

*Figure 3 — The supervisor delivers a question and its answer. Each node
keeps its own permissions.*
{: .caption }

1. The concierge uses `Emit` to request a balance on the `ask` port.
2. The supervisor queues the request and delivers it to the bookkeeper's
   inbox when the bookkeeper takes its turn.
3. The bookkeeper searches its ledger index with `DocumentSearch` and receives
   the matching passages from the gateway.
4. It emits the figure on `answer`.
5. The supervisor delivers the figure into the concierge's inbox.

**Four rules govern messages between nodes.**

1. The admin declares each edge and its direction.
2. Each node runs in its own sandbox with its own mounts and session.
3. A message gives the recipient no additional permissions.
4. The supervisor attributes each delivery to the sending task. With the
   managed proxy, separate networks block direct contact (§1.5).

**An edge can expose private information.** In Figure 3, the interactive
node learns a balance from a ledger it cannot read. Repeated questions can
reveal more of the ledger. If a visitor induces a node to use its privileges
on the visitor's behalf without authorisation, the node acts as a
*confused deputy*.

**An edge can also carry hostile instructions.** A visitor can influence
what the interactive node sends to a worker. A tool result can influence
what the worker sends back. Each recipient must treat the message as
untrusted, even when the sender belongs to the same workflow (§1.1).

The editor shows each edge so the admin can review where information
flows. A declared connection controls direction and routing. It does not
validate the business meaning of a request or authorise a particular
visitor to see the answer.

**Images cross edges by reference.** The supervisor keeps the image
in the conversation's media store. Receiving tasks can forward the
reference without a copy of the pixels (§7.7).

**Published files can carry data across conversations.** A task can read
another task's published files through a read-only mount granted by
`uses_files_from`. Files can contain private data or hostile instructions.
Review who can read them even if the tasks share no edge. Event subscriptions
(`listens_to`) control when a task runs and grant no file access (§1.9).

The graph fixes the available destinations. A model can choose an output
port on its task. It cannot create a new connection or launch another
task by name.

**What gives a task a turn?** A *pass* is the work triggered by one
message, scheduled run or event. A visitor message on an open input, a
scheduled opening or an event can start a turn. Otherwise a task with
wired inputs waits for a message on every wired port. A task without
inputs can run once at the start of a pass. Each turn takes one message
per occupied port. Feedback edges can give a task several turns.

The supervisor runs ready tasks concurrently up to `settings.max_parallel`,
with at most one turn per task at a time. A pass ends when there is no
ready or running task. Messages still queued for a join can wait for a
later pass in the same conversation.

### 1.7 Channels: the outside world as an input

The workflow's `settings.input` selects one channel. New workflows
default to `chat_server` with **Built-in** hosting. To route an incoming
chat message, the channel driver requires exactly one open input. The
interactive task receives messages on `input` and replies on `output`.
Workflows consisting entirely of scheduled chains can run without an
interactive task (§1.9).

In the editor, **Open chat** opens a local visitor page for built-in
hosting. With memory on, the admin creates a personal sign-in link
instead. **History** shows transcripts and lets the admin end a chat
or stop a scheduled run. The **Test** tab can run a single task while
the workflow server is stopped.

A **channel** is one chat service, such as Telegram. The **relay** is the process that
runs the channel plugins. It holds each channel's connection, decodes what arrives,
announces it to root, and sends replies back out. [relay.md](relay.md) describes it in
full.

**The relay runs in a separate process.** It parses visitor messages
and third-party identifiers. Its normal duties require channel
credentials. It does not launch task containers, administer the
keychain or decide which tools a task may use.

**Transport and policy are separate.** The relay manages connections,
decodes provider responses, bounds field sizes and handles retries. Root
decides which senders to admit, which workflow receives a message and how to
route the reply.

**The relay initiates connections.** It polls Telegram and external chat
servers and opens connections to Slack and Discord. With the managed
proxy, each external channel has a separate login such as `relay/telegram`
and its own provider host list. Built-in hosting uses a private socket
and requires no channel token or external egress grant.

**Root enforces the channel's admission policy.** An open channel accepts
messages from anyone who can reach it. An invite-only channel checks the
sender against `allow_from`. The admin can issue an expiring, limited-use
invite to add a sender to that list. Root also drops duplicate messages.

Admission gives a visitor permission to send messages. The relay decodes
untrusted input, and each receiving node's grants limit what a hostile
instruction can cause (§1.1). Root keys each conversation by channel and
chat ID. It routes a message to that conversation's supervisor, starting
one if needed.

**Chat server separates reachability from admission.** The
[chat server](chat-server.md#built-in-hosting) can run in its own container
on the Semagentic host or on the admin's website. Built-in hosting starts
with **Local only** access. The admin can explicitly share the visitor
page over HTTPS. Sharing exposes the visitor page and its API while keeping
the editor and relay endpoints private.

Chat server defaults to **Anyone who can message it**. Admission and
visitor identity are separate. Built-in hosting requires a personal
sign-in link when memory is enabled, even for a local preview (§1.10).

Both hosting modes support text and image replies. Built-in hosting
also supports interactive maps (§7.7) and live voice calls. In a voice
workflow, the interactive task's model takes a call through the gateway.
The browser captures and plays audio. The runtime handles model tool
calls. Visitors can type during the call and hang up without ending the
chat. They have no authority to approve tools.

### 1.8 The project is the unit of deployment

A **project** is a folder containing one workflow. `semagentic init`
creates a project and `semagentic serve` runs it. Each served project has
its own root, gateway, relay and, by default, managed proxy. The workflow
starts its built-in chat container only when it uses that hosting mode.

| Scope | What belongs to it |
|---|---|
| OS user | One Semagentic credential store shared by all that user's projects (§4.2). |
| Project | Workflow, settings, channel admissions, MCP reviews, source documents, indexes, visitor memory, published files and saved conversations. |
| Running project | A loopback listener, host processes and Docker resources labelled with the instance ID. |
| Conversation or scheduled run | A workflow snapshot, task workspaces, message queues, transcript and media (§3.4). |

**A separate project does not isolate credentials.** For example, a
public bot and a private bookkeeping workflow in different projects have
separate histories and tool grants. Both gateways can use the same model
keys. An admin editing stored keys from either project changes the shared
store. The projects also rely on the same OS permissions and Docker
daemon. Use separate trusted hosts for mutually untrusted administrators.

**Identity and locking.** An instance ID combines a slug of the project
folder name with random hex digits. Root keeps it in
`.semagentic/instance.json` along with the remembered listener port.
`.semagentic/serve.lock` prevents two servers from using the same project
folder. Moving the folder keeps its ID. Use export and import to create
an independent copy, since copying the entire state directory would
also duplicate its Docker identity.

**Configuration and state.** `workflow.yaml` holds the graph, prompts
and task code. The host prepares registered bundles under `code/<task>/`.
`docs/<task>/<source>/` holds uploaded documents and `system/` holds
project settings and the model list. The git-ignored `.semagentic/`
directory holds runtime state. Keep it private.

**What travels.** `semagentic export` writes a ZIP with a project manifest,
task code and source documents. A light export writes YAML without code
bundles or documents. The manifest carries channel settings and MCP
configuration, including secret names. Keychain values, local approvals,
admissions, visitor data and indexes stay behind. Review imported code
and settings before running them. Rebuild the required indexes. Starting
from the editor checks for missing sources and indexes (§7.1).

**Reset and initialization differ.** The editor's project reset and
`init --from` preserve an existing project's instance ID and unrelated
files while replacing managed project data. **Plain `semagentic init`
on an existing project clears the entire directory and creates a new
identity.** None of these operations clears the shared credential store.

### 1.9 Scheduled work runs beside the conversations

A workflow that answers visitors on Discord might also refresh a
research report every six hours. One scheduled run can prepare files
for all conversations, including ones that start later.

**A schedule starts a chain.** The scheduled task and all tasks connected
to it by edges in either direction form the chain. Tasks outside all
scheduled chains serve conversations. A scheduled run executes its
chain once, independently of the number of open conversations.

**A scheduled chain has no message edges to a conversation.** An edge into
a conversation would need to select a chat. An edge in the other direction
would let a visitor steer shared background work. Tasks can share published
files and subscribe to events through separate declarations (§1.6).

**A chain can run unattended.** Root checks the workflow before arming
its schedules.

- A task has at most one schedule. The scheduled task has no incoming
  edge and receives the schedule's message at the start of the run.
- No task in that chain is interactive.
- Only one task in a connected chain has a schedule. A fresh run cannot
  wait for an input from a second schedule.
- The chain uses the grants reviewed before startup (§5.2).
  Scheduled work can continue with the editor closed.

**Root starts a supervisor for each scheduled run.** It creates a fresh
folder and runs only the chain, with no previous conversation history.
Different chains can overlap. If the same chain is busy, the scheduler
skips that occurrence. After downtime, the scheduler can catch up one
missed occurrence from the past hour. Root limits a scheduled run to
one hour. The scheduler pauses a schedule after three consecutive failures.

**Root controls publication.** An agent can publish files only if its tool
grants explicitly include `PublishFiles`. Published files are available across
conversations to tasks that name the publisher in `uses_files_from`. Each
reader gets a read-only mount. Root manages the shared versions because
each supervisor serves only one conversation or scheduled run.

- Root stages a writable `/publish` folder for each publisher in its own
  execution folder. It starts from the latest published version. Root
  refreshes the staging folders between conversation passes.
- If a pass reports a failed task, root skips publication. It refreshes
  the conversation's staging folders or discards the scheduled run's
  staging folders. This does not undo other workspace writes or
  external tool calls.
- After a successful pass, root copies each changed folder into a new
  version and atomically replaces that task's `current` link. Readers
  see the new version through the existing read-only mount. Copying
  preserves symbolic links without following them on the host.
- **Publication is atomic per task.** A reader can see one task's new
  version before another's. If publication fails partway through, earlier
  replacements stand. Concurrent passes can start from the same version.
  The last publication wins, with no merge of overlapping edits.

**Task completion raises an event.** A successful conversation or
scheduled pass raises `finish_turn` once per task that ran, after
publication succeeds, even when no files changed. Failed passes,
compaction and passes triggered by events raise no further events.

**Listening and reading are independent.** A task subscribes to another
task's completion by listing `<task>:finish_turn` in `listens_to`. To read
the publisher's files, it must also name the publisher in `uses_files_from`.
A task may read published files without subscribing to events. A scheduled
task cannot subscribe to or read published files from its own chain.

**Events can cross conversations.** Root sends an event to eligible
listeners in every recorded chat on the active channel, including when
the source task ran for a single visitor. The event gives the source,
event name and time. It carries no message body. A listener can read
separately granted files and use `Emit` on `output` to announce a change.
A voice task requires a call and cannot take an event-triggered turn.

Root keeps the delivery list separate from conversation history. It can
resume a suspended conversation or start a fresh one for a listed chat.
When a visitor selects **End this chat**, root removes that chat from the
list until the visitor starts another chat. With no admitted chats, the
publisher can still publish files and no listener turns start.

Only conversation tasks receive event-triggered turns. A task in a
scheduled chain runs when its own schedule comes due. An event-triggered
pass can publish files, but suppressing its completion events prevents
two listeners from waking each other indefinitely.

<a name="110-per-user-memory-stays-on-the-interactive-boundary"></a>

### 1.10 Per-visitor memory stays on the interactive boundary

A new conversation starts with its own workspace and model history. A
workflow can also remember a signed-in visitor across conversations.
Ending a chat and forgetting a visitor are distinct operations. History
retention is separate again (§3.5).

**The admin opts in.** Only the Chat server channel supports memory. On
the interactive task, **Agent > Interaction** enables it and **Memory**
sets the instructions, limits, embedding model and compaction settings.
The switch belongs to the channel. The task's `memory_instructions` live
in `workflow.yaml`. A workflow file alone cannot enable memory. A project
import can restore that setting.

**The server identifies the visitor.** Built-in hosting with memory
requires a personal sign-in link. An externally hosted site supplies a
signed identity. An anonymous visitor has no memory grant. The relay
keeps built-in and external identities distinct. Root maps a verified
account to an opaque user ID and rejects identity changes within a bound
chat. A claim in the message text cannot change that binding.

**Root binds the grant.** Root keeps the binding on its side of the
supervisor pipe. For an ordinary chat, it attaches a memory grant only
to the single interactive task's gateway session. Workers have no memory
mount or memory tools. The gateway gives the task a profile and scoped
tools, without passing the account or email as identity fields. A task
can still pass private details along an edge or to an external tool.
Review those paths even when each worker has narrow grants (§1.6).

**Visitor state stays on the host.** The gateway reads and writes profile
and fact files under `.semagentic/memory/<user_id>/`. The admin can
inspect memory, edit a profile or forget a visitor. Reset clears the
project's visitor data. Export excludes it.

**Compaction is separate work.** Root processes one visitor at a time,
skipping open chats. When consolidation is needed it runs a separate
one-task workflow with only that visitor's memory tools. Index rebuilds
can also run without a model turn (§7.8).

---

## 2. Components

### 2.1 What each process holds

| Role | Implementation | Responsibility and authority |
|---|---|---|
| Editor | `semagentic.web` | The admin's browser edits the workflow, approves tools, inspects history and handles secret values in Manage secrets. |
| Root | `semagentic.root` | Serves the project, owns admission, routing, schedules, indexes, publication and memory bindings. Runs Docker and forwards admin requests, including secret edits. |
| Supervisor | `semagentic.supervisor` | Runs one execution snapshot, schedules task turns, operates task containers, moves envelopes and manages session credentials. |
| Gateway | `semagentic.gateway` | Reads the credential store, authenticates sessions, runs host tools and makes model requests. |
| Relay | `semagentic.relay` | Reads channel credentials, operates the selected transport and normalizes messages. |
| Managed proxy | Squid with `semagentic.proxy` helpers | Authenticates proxy sessions, checks destinations and logs requests. |
| Built-in chat server | `chat_serv.builtin` | Serves visitors in a separate container with its own sessions, chat database and private relay endpoint. |
| Task runtime | `semagentic.runtime` | Runs the node, provider adapters and local tools in a container with its own session and mounts. |

`semagentic.graph` defines tasks, edges, messages, validation and workspace
layout. Host and runtime code share these definitions. The host selects
the paths. The runtime receives a view of its own workspace, with a copy
of the task specification. Changing that copy cannot change the host's
graph or gateway grant.

### 2.2 `WorkspacePath` is a guardrail, not a sandbox

`runtime/workspace_path.py` checks paths for `ReadFiles`, `WriteFiles`,
`Edit`, `ListFiles`, `Glob` and `Grep`. File tools can read the workspace
and granted publishing folders. They cannot write to `spec/`,
`/published/<task>` or `/publish`. The `PublishFiles` tool can change
the publisher's staging folder.

`Bash`, task functions and bundled Python tools run with the container's
OS permissions. A read-only bind mount applies to all of them. A Python
path check in a file tool applies only to calls through that tool.
For example, `spec/` sits inside the writable workspace.

**Host access through a mount.** A task can leave a symbolic link in
its workspace. If the supervisor followed that link while delivering
a message or collecting an attachment, it could act on a file outside
the mount with the host user's authority. The supervisor uses
`semagentic.graph.confined` to traverse workspace paths without
following links and to open only regular files. The container and the
host-side checks protect opposite directions of the same boundary.

---

## 3. Process topology

### 3.1 Process roles

A request crosses several processes. The editor talks to root. Visitor
messages enter through the relay. Root owns the project, a supervisor
runs each active conversation and a runtime executes each task that
takes a turn. The gateway and managed proxy serve all of the project's
conversations.

![Figure 2](diagrams/01-reference-architecture.svg)

*Figure 2 — A Telegram message reaches a task, which calls a hosted
model and replies through the relay. This example uses the managed proxy.*
{: .caption }

Root owns shared state and the handles for the gateway, relay and proxy.
The supervisor runs a snapshot of the graph and owns the per-task
workspaces and queues for one execution. It requests gateway and proxy
operations over a pipe to root. Each task gets its own session, so the
gateway can tell two simultaneous runs of the same task apart.

The supervisor drives each runtime over standard input and output.
No public service connects directly to a task. A visitor reaches the
built-in chat server or the external channel. Root and the supervisor
carry admitted input to the runtime. The editor's **Test** tab uses an
isolated task session managed by the serving process.

Built-in chat hosting adds one container shared by the project's
visitors. It stays up between visits while the workflow runs. External
hosting uses the website's copy of the chat server instead (§6.1).

### 3.2 Local mode — the default

The editor and host processes run on the admin's computer. The following
example uses the managed proxy and built-in chat.

```
Admin's computer
├── Browser                    Editor and local Chat viewer on distinct origins
├── Root                       Loopback listener, default port 8080
│   ├── Supervisor             One per active execution, connected by pipes
│   ├── Tool gateway           Control pipe and authenticated session socket
│   └── Relay                  Channel connections and private chat endpoint
├── Managed egress proxy       Container on an uplink and each task network
├── Built-in chat server       Container with visitor and relay sockets
└── Task runtimes              One container per active task in each execution
```

Root remembers the project's port and can select a free one if it is
busy. The gateway listens on a separate ephemeral port. With the managed
proxy it uses the Docker uplink gateway address when the host can bind
it, falling back to loopback on hosts where Docker supplies forwarding.
The proxy publishes its own port on loopback for host-side clients.

**Loopback limits reachability.** Other programs and web pages on the
same computer can still attempt a connection. The editor WebSocket
requires the token from the URL root prints. Root also checks a supplied
`Origin` against local HTTP origins and the admin's explicitly allowed
origins. Keep the full editor URL private. Sharing a visitor page uses a
separate route (§1.7).

### 3.3 Remote mode — same install, different host

The admin can run the same installation on a home server, a VM or
another machine they control. Only the editor browser moves.

```
admin's laptop                  admin's own host
└── browser   ──SSH tunnel──►   root, supervisors, gateway, relay
                                egress proxy, optional built-in chat server, agent runtimes
```

Root still binds to loopback. An SSH tunnel carries the editor
connection. Alternatively a front end can terminate TLS, authenticate
the admin and forward to loopback. `serve --allow-origin` adds its
origin. `serve --token-file` reads a fixed editor token. Root's
WebSocket checks apply in either case.

On Windows, Semagentic runs inside WSL 2. The Windows browser can reach
it through loopback. This is a local installation.

### 3.4 Process lifetimes

| Lifetime | Processes | Starts | Ends |
|---|---|---|---|
| Project | Root, gateway, relay and optional managed proxy | `semagentic serve` | Project shutdown |
| Running workflow | Channel connections, schedules and optional built-in chat server | **Start server** or resume with `--start` | **Stop server** or project shutdown |
| Active conversation | One supervisor | First admitted message, event or resume | Suspension or end of chat |
| Scheduled run or memory consolidation | One supervisor | A run starts | Completion, cancellation or timeout |
| Task run | One runtime container | Task's first turn | Its runtime is stopped, normally when the supervisor stops |

Each execution has a folder under `.semagentic/conv/<id>/`. Root records
the workflow snapshot, conversation metadata and transcript there. The
supervisor prepares `mount/<task>/` and routes messages through queues
outside the mounts. Task containers can stay alive between turns.

Stopping the workflow suspends its conversations, ends scheduled runs
and stops visitor page sharing. The chat database persists on disk. The
editor, gateway, relay and managed proxy remain available until the
project exits.

At project startup, root starts the gateway first. Its port is needed to
configure the managed proxy. Root checks connectivity and then starts
the relay. An editor connection also checks these processes and starts
missing ones (§3.6).

Published files, event recipients, visitor memory and saved histories
survive an ordinary shutdown. Closing the editor leaves a running
workflow available. Stopping one conversation releases its task
containers without stopping the others.

#### The one real privilege

**Docker access is a host privilege.** Root starts the proxy and chat
containers. Supervisors start task containers. Neither mounts the Docker
socket into those containers. Running a task in a sandbox depends on
trusting the daemon and every host process that can direct it.

These privileged processes handle untrusted input. Supervisors decode
runtime frames and copy messages and attachments. Root handles events,
records transcripts and routes visitor content. Neither needs to execute
task Python or shell commands on the host. Keeping this distinction
requires validation of paths, message fields and session ownership.

### 3.5 A node run's lifetime

A task's sandbox normally lives from its first turn to the end or
suspension of the active execution.

![Figure 4](diagrams/05-lifecycle.svg)

*Figure 4 — Startup at each lifetime and what stops when the workflow stops.*
{: .caption }

**Startup.** The supervisor prepares the workspace, refreshes the
task's specification and clears its mailboxes. It keeps the authored
workflow outside the mount. Startup follows this order.

1. Mint the session ID, gateway token and separate managed proxy token.
2. Register the gateway session through root with the task's tool and
   source grants. Root adds an applicable visitor memory binding.
3. With the managed proxy, register the proxy login and attach the proxy
   to the task's new internal network.
4. Launch the container and send the session configuration, gateway
   address and token in the `start_session` frame over standard input.

Registering first prevents a race with the runtime's initial tool
discovery. A failed start triggers cleanup of grants and network
resources. Root also tracks registrations made through a child so it
can revoke outstanding grants if the child exits (§3.6).

**Shutdown.** Root takes the conversation out of active routing and
stops its child in the background. The launcher stops the named
container. Stopping only the local `docker run` client could leave it
running. The supervisor ends the gateway session, removes the managed
proxy grant and releases the network.

| State | What happens to the execution folder |
|---|---|
| Suspended | The next message can resume it. Root snapshots the current workflow again, retains saved workspaces and history by task name, and drops departed tasks. |
| Ended | History remains available. New messages cannot resume that execution. |
| Past `max_saved_conversations` | Root trims the least recently active suspended or ended records. With audit mode off, it removes the folder. With audit mode on, it keeps the folder for review and removes its conversation record. |

A trimmed suspended chat starts a fresh execution if it receives another
message. The chat server's database and per-visitor memory have separate
lifetimes.

### 3.6 When the orderly path doesn't happen

Root and its host children use pipes to detect disconnects. Docker
resources also carry project labels. On its first start the managed
proxy reconciles leftover session networks for the project's instance
ID. A saved transcript cannot tell root whether a remote side effect
completed.

| Interruption | What the next connection or startup can recover |
|---|---|
| Editor disconnects | Work continues. A new editor connection reloads the current History. |
| Visitor leaves a voice call | The call ends. The chat remains subject to its normal timeouts. |
| Supervisor exits | On the next message root closes the old child, releases outstanding grants and can reuse its execution folder. In-flight work can be lost. |
| Gateway or relay exits | Calls or channel delivery can fail. Attaching an editor checks the services again. A restarted process may need the keychain unlocked again. |
| Managed proxy stops | Requests using it can fail. Root checks the proxy when an editor attaches. The session file alone cannot restore a connection. |
| Root exits or the host restarts | On the next `serve`, root reads saved conversation records. Unfinished chats return suspended and interrupted scheduled runs are marked ended. Resuming the workflow itself requires **Start server** or `--start` (§5.3). |

---

## 4. Key management

### 4.1 The rules

**Keep provider and channel credentials out of the task sandbox.**
A task can request a credentialed operation and receive its result.
That is different from handing the task the key itself.

**Count every process that handles a value.** Ordinary model and tool
requests, channel transport, admin edits and visitor sign-in follow
different paths. A process that can display a stored key belongs inside
the credential trust boundary, even if it never opens the keychain.

### 4.2 Secret classes

| Credential | How it is used |
|---|---|
| Model keys | The gateway authenticates requests to Anthropic, OpenAI, Gemini, Fireworks and Mistral. It also makes credentialed embedding requests. |
| Search keys | The gateway calls Parallel, Tavily or Brave Search. |
| Custom MCP secrets | The gateway resolves the configured name when reviewing or calling a remote server (§4.5). |
| Channel credentials | The relay uses Telegram and Discord bot tokens, Slack bot and app tokens or an external chat server token. Built-in chat uses private sockets. |
| Keychain passphrase | On Linux the editor or a protected file supplies it through root. The gateway verifies it before the relay unlocks its own backend. |
| Editor token | Root generates it or reads it from a file. The browser presents it when opening the admin WebSocket. |
| Task session credentials | The supervisor mints a gateway token and a separate proxy token. Each is valid for that session at its respective service. |

**One credential store per OS user.** The gateway and relay open the
same store independently. Linux, including WSL 2, uses the encrypted
`semagentic.cfg` file. macOS normally uses the login Keychain under
the service name `semagentic`. A missing or cleared Linux store needs
no startup prompt. A project reset leaves the store intact (§1.8).

**Administration crosses the process boundary.** Only the gateway and
relay open the keychain during normal service. In **Manage secrets**,
the editor requests actual stored values, including channel tokens,
through root and the gateway. Updates travel back through root. Masking
a field on screen does not hide its value from the admin browser. Treat
access to the editor as access to that user's credentials. The task
runtime and conversation supervisor do not participate in those edits.

**Sharing has separate credentials.** For a permanent visitor address,
the host's Cloudflare integration stores tunnel credentials outside the
project, under the user's `.cloudflared/semagentic/` directory. The
project path and instance ID select the subdirectory. These credentials
are separate from the shared provider keychain.

### 4.3 The sandbox environment

The launcher passes the following settings to a task using the managed
proxy. Docker and the base image also supply ordinary environment
variables.

```bash
PYTHONUNBUFFERED=1           # the supervisor reads stdout one line at a time
PYTHONDONTWRITEBYTECODE=1    # the root filesystem is read-only
HTTPS_PROXY=http://<session_id>:<proxy_token>@semagentic-proxy:3128
                             # plus HTTP_PROXY, and the lower-case twins of both
```

The launcher passes the four proxy variables to Docker by name. Their
values stay off the command line but are visible inside the container
and to anyone inspecting its environment through Docker. An external
proxy uses its configured URL instead of this managed login.

The gateway address and token arrive on standard input. They are absent
from the launch arguments and environment. The runtime has to know the
token, so the design treats it as authority available to the task.
The gateway checks the session even if a caller bypasses the model's
tool list. The launcher never needs to copy the admin's shell environment
or provider keys into a task.

### 4.4 LLM keys: inject at the gateway

For a text model the provider adapter constructs a request in the
runtime. It sends `proxy_http` or `proxy_http_stream` to the gateway.
The gateway prepares headers for the destination host and sends the
request using the session's egress policy. Streaming responses return
incrementally. This keeps provider-specific request formats in the
runtime and credential handling in the gateway. Squid can check HTTPS
tunnels without terminating TLS.

**Destination determines the key.** The gateway matches the requested
host against the provider header table. A host with no match receives
no injected provider header. The task's selected model guides the
adapter, but the general HTTP methods do not restrict the session to
that model or account. Allowed provider destinations therefore matter
even for a task with few tools. The gateway's loopback exception applies
to HTTP requests generally (§1.3).

**Voice has a separate grant.** A voice task opens a live connection
through the gateway. The gateway checks the session's granted provider
and uses its own provider endpoint. The runtime handles live model
events and tool calls. The visitor browser receives audio without a
provider credential.

### 4.5 Credentials for remote tools

An MCP server configuration names a custom secret and how to send it.
The gateway reads the value when opening the client and supplies a
bearer token, named header or configured query parameter. It also uses
that credential to list tools during review. The admin therefore needs
to trust the server address before starting a review.

The admin approves the tool definitions and grants individual tools
to tasks. Those checks limit which operations a task can ask for.
The remote service decides what the configured account can do. Two
tasks using the same server configuration use the same credential.

---

## 5. Local vs remote: what actually differs

### 5.1 Code

Both deployments run the same wheel on the host. The editor uses the
same WebSocket protocol and the host runs the same graph, tool gateway,
relay and Docker launcher. `ContainerSandboxBackend` is the supported
implementation of `SandboxBackend`. The host platform selects the
`Secret` backend (§4.2).

| Concern | Local | Remote |
|---|---|---|
| Admin browser | On the execution host or its desktop | On the admin's computer |
| Editor transport | Loopback WebSocket | SSH forward or trusted front end to the loopback listener |
| Projects and keys | On the local computer | On the execution host, under the serving OS account |
| Task isolation | Docker on the local machine | Docker on the execution host |

The visitor channel is independent of the editor connection. An admin
can operate the editor locally and share the visitor page remotely,
or administer a remote host while keeping its visitor page private.

### 5.2 Who owns liveness

A dropped connection can mean a closed tab, a sleeping laptop or a network
failure. Root manages conversations independently of client connections.

- **A conversation survives a disconnect.** A turn in progress can finish
  while the editor is closed. On reconnect, the editor requests the current
  list of conversations and their transcripts. Closing the visitor page
  ends a live voice call and leaves the conversation available.
- **An idle chat can resume.** Root suspends an idle conversation after
  `idle_timeout_minutes`. After `suspended_timeout_minutes` in suspension,
  the chat ends. An admin or visitor can also end it explicitly where
  the channel supports that action (§3.5).
- **Tool reviews happen before startup.** The admin grants tools
  to each task in the editor, reviews MCP tool definitions and confirms
  Bash access by typing `Bash` after a warning. Root checks the saved grants
  before accepting messages or starting schedules. An unattended restart
  can reuse the previous start's Bash confirmations for the same tasks.
  Tasks use their grants without waiting for an admin. Visitors have
  no approval authority (§1.1, §7.5).

### 5.3 Deployment requirements

The [installation guide](../user/users.md#install) covers Linux on
x86-64 or ARM64, macOS on Apple silicon and Windows through WSL 2.
The host runs Python 3.10 or newer and a Docker-compatible CLI with a
running Linux container engine. The documented install uses uv and
Python 3.12. The host needs access to the release images unless they
are already available locally. Default operation needs no public
inbound port.

A remote host also needs a secure route for the editor (§3.3). For
unattended service, `semagentic serve` accepts these options.

| Option | Effect |
|---|---|
| `--passphrase-file FILE` | Unlock the encrypted store at startup and when needed after a restart. Root reads the file when needed. Keep it accessible only to the service user. |
| `--start` | Resume a workflow recorded as running at shutdown. Recheck the saved workflow and tool confirmations. A locked store or failed check prevents the workflow from starting. |
| `--status-file FILE` | Write a status snapshot for local monitoring. |

The passphrase file applies only to a store that takes a passphrase.
An interactive admin can instead unlock it in the editor. Stopping
the workflow explicitly clears the request to resume it.

---

## 6. Packaging and distribution

A release consists of a Python wheel on PyPI, container images in GitHub
Container Registry and a standalone website chat server ZIP on GitHub
Releases. The wheel supplies the host processes and browser assets.

### 6.1 Two images, three container roles

The two images that Semagentic runs cover three container roles. The managed
egress proxy has its own image. Agent tasks and the optional built-in chat
server use the same runtime image in separate containers.

- **The runtime image** is a Python base plus the runtime's source files. The runtime
  imports nothing outside the standard library, so there is no `pip install` step. The
  image is built from a list of files rather than the whole package, which is what keeps
  `secrets.py` and the gateway out of it (§1.2).
- **The proxy image** is squid plus the two helper scripts that answer its questions, and
  the host matcher they share with the rest of the system (§7.6).

For built-in hosting, root mounts the wheel's `chat_serv` package read-only
and runs `python -m chat_serv.builtin` with Docker networking disabled.
The container has its own data directory and private Unix sockets.
Root forwards visitor traffic and the relay uses a separate socket.
The launcher limits the chat container to one CPU, 384 MiB of memory
and 160 processes. Ordinary task containers do not inherit those limits.
The chat container gets no agent workspace, Docker socket or keychain
access. Sharing the visitor page uses the same container.

The release build publishes `linux/amd64` and `linux/arm64` variants.
A third registry package, `gpl-source`, supplies corresponding Debian
source. Semagentic runs only the runtime and proxy images.

The relay and its bundled channel plugins run on the host
([relay.md](relay.md)). For external chat hosting, the website runs the
standalone `chat_serv` package from the ZIP. It includes the browser
integration and the external service. It can run with the Python standard
library alone. It receives no project files or built-in hosting credentials.

### 6.2 Container engine requirements

Linux uses Docker Engine directly. The macOS and Windows installation
guides use Docker Desktop, with WSL 2 integration on Windows. Semagentic
calls the Docker CLI. It relies on bind mounts, user-defined internal
networks, host forwarding and the container lifecycle operations in
§7.3. An alternative engine needs those behaviors as well as compatible
command syntax.

### 6.3 Isolation quality varies by host

On Linux, task containers normally share the host kernel. Docker
Desktop runs Linux containers in a Linux environment on the desktop
host. The VM boundary around that environment does not give every task
its own kernel. In all three deployment paths, task isolation depends on
the container configuration and the network policy in force (§1.3).

### 6.4 Versioning

**One release version.** `semagentic/__init__.py` defines `__version__`
and assigns `CHAT_PROTOCOL_VERSION = __version__`. The wheel and
documentation read the project version. The standalone ZIP builder
writes the protocol value into the packaged chat server. The server
supplies it to the browser integration.

- The release workflow verifies the Git tag against `v` plus the project
  version, for example `v0.1.0`. It publishes the images first and writes
  their immutable digest references into `semagentic/images.json` in the
  wheel. `serve` pulls missing release images. Source checkouts use
  locally built `:dev` images and local test bundles use their own tags.
- The relay sends its protocol version with requests and checks the
  response. The server checks the caller too. Built-in and external
  hosting both require a matching major version.
  The other host processes and task runtime rely on being deployed
  together, without a general startup version negotiation.
- Workflow files, execution snapshots and project exports use the full
  Semagentic release string. Loaders require the expected format and a
  matching major version. Both light YAML and ZIP imports check the
  project manifest and its embedded workflow against the running release.

### 6.5 Support without observability

**History** stores conversation events independently of audit mode.
With `audit_mode` enabled, a conversation or scheduled run also has a
JSON Lines log of process traffic. The default path is
`.semagentic/logs/<id>_log.jsonl`. The managed proxy has a separate
`.semagentic/logs/proxy/access.log` in either mode.

The logger omits frames marked `unlogged`, masks recognized credential
fields and replaces image payloads with a size description. It cannot
recognize every secret or personal detail in free text. Review prompts,
tool arguments, responses and destinations before sharing any log.
See [Audit mode and logs](../user/users.md#audit-mode-and-logs) for
retention and log paths.

---

## 7. Mechanisms in outline

### 7.1 The workflow document

Each project stores its workflow in `workflow.yaml`. The admin declares
the nodes, their capabilities and the paths along which they can exchange
data. The table lists the fields that govern execution and access.

| Scope | Field | Purpose |
|---|---|---|
| Workflow | `format`, `version` | Identify the document format and the Semagentic release that wrote it. |
| Workflow | `defaults` | Set defaults for node configuration. |
| Workflow | `settings` | Select the channel, parallelism, timeouts, saved conversation limit and managed host allowlist (§1.7, §7.6). |
| Workflow | `nodes` | Define each agent or function by name and kind. |
| Workflow | `edges` | Name the directed message paths between nodes (§1.6). |
| Node | `prompt`, `config` | Specify agent instructions, model and tool selection, including `allowed_tools` and `disallowed_tools`. |
| Node | `entrypoint` | Name the workspace Python function for a function node. |
| Node | `code` | Register an agent's bundled Python tools (§7.4). |
| Node | `can_interact`, `voice`, `memory_instructions` | Declare the interactive role, voice preferences and guidance for visitor memory. The task's own model selects voice operation. |
| Node | `sources` | Name document folders and specify which ones to index for search (§7.5). |
| Node | `schedules` | Start a chain independently of conversations (§1.9). |
| Node | `uses_files_from` | Grant read-only access to other tasks' published files. |
| Node | `listens_to` | Subscribe to task events independently of file access. |

Tasks run on the curated runtime image. The supervisor mounts a task's Code bundle
read-only at `/code`. Source documents stay on the host under
`docs/<node>/<source>/`. The gateway serves indexed passages through
`DocumentSearch`. The editor's **Start server** path checks that each
listed source has files and each indexed source has an index. Unattended
resume with `serve --start` checks the tool and channel configuration
but skips those source checks. Verify the files and rebuild indexes
after moving or importing a project (§1.8).

### 7.2 Supervisor — starting a node run

The graph runner starts a runtime lazily. It reuses the same runtime
for later turns in that execution. The following is the order of
operations for a managed network (§3.5).

1. Resolve workflow defaults, task configuration and run overrides.
   Prepare the task workspace, Code bundle and publishing mounts.
2. Mint a session ID and separate gateway and proxy tokens.
3. Ask root to register the gateway session. Include the task name,
   effective tool lists, indexed sources and host-side proxy URL.
   Root attaches any memory grant from its own binding.
4. Ask root to register the proxy login and allocate the task network.
5. Call `backend.start_session` with the runtime configuration, gateway
   endpoint, request ID and network. The endpoint includes the proxy URL
   visible to the container and a flag to tunnel the gateway connection.

The gateway and proxy handles in a child supervisor are requests over
its pipe to root. The task runtime never receives that pipe.

### 7.3 Backend — the container launch

The launcher runs `python -m semagentic.runtime --stdio` with
`docker run -i --rm`. A TTY would interfere with the JSON Lines protocol.
The following options describe a normal task launch.

| Setting | Purpose |
|---|---|
| `--name`, `semagentic.instance` and `semagentic.session` labels | Identify the container and its owner for teardown. |
| `--read-only`, `--tmpfs /tmp` | Keep the image read-only and provide temporary storage. |
| `--cap-drop ALL`, `--security-opt no-new-privileges` | Drop Linux capabilities and block privilege gains on execution. |
| `--user UID:GID` | Use the invoking user's IDs so the task can write its workspace. Run the host service as a non-root account. UID 0 would override the image's non-root default. |
| `/workspace` | Writable mount for this task's spec copy, mailboxes, scratch files and history. |
| `/code` | Read-only task code when configured. |
| `/published/<task>` | One read-only mount per declared publisher. |
| `/publish` | Writable staging mount for a publishing task. |
| `--network` | With managed egress, select the task's own internal network. The only other member is the proxy. |
| `-e` | Pass Python settings and proxy variables as described in §4.3. |

With an external proxy the launcher skips the dedicated network and
adds a host gateway alias. The runtime connects to the tool gateway
directly. An external proxy URL alone cannot confine a shell's traffic.

### 7.4 Agent runtime — dispatching a tool call

The supervisor applies workflow defaults, task overrides and any run
overrides. If `allowed_tools` is omitted, the default list is `Emit`,
`DocumentSearch`, `ReadFiles`, `ListFiles`, `Glob`, `Grep`, `TodoWrite`,
`WebSearch` and `WebFetch`. An explicit empty list grants none of those.
The runtime filters available tools using both allow and deny lists.

Availability also depends on the task. `Emit` needs an output port.
`PublishFiles` requires an explicit publisher grant. A registered Code
bundle contributes its named tools through `CodeTool`. Memory tools
come from a separate gateway grant (§7.8).

For each model call to a tool, the runtime checks the effective tool
names, then looks in the workspace registry and the gateway catalog.
A local tool runs inside the container. A gateway tool receives an
authenticated `invoke` request. The gateway checks its own copy of the
grant before performing the operation.

**Local dispatch is a guardrail.** A shell or bundled Python function
can perform operations outside the file-tool interface. The mounts and
network bound those operations. The runtime cannot expand a gateway
grant by changing its own tool registry.

### 7.5 Tool gateway

The gateway has two interfaces. Root holds the **control pipe** for
session registration, revocation, keychain administration and service
control. A child supervisor asks root for the operations it needs.
The **session socket** accepts only the following operations after the
gateway checks the session ID and token.

| Operation | Additional check or effect |
|---|---|
| `describe`, `invoke` | Return tool descriptions or check a requested invocation against the session's grants. |
| `proxy_http`, `proxy_http_stream` | Prepare provider headers by destination and send the request under the session's egress policy (§4.4). |
| `live_open` | Check the session's live provider grant before opening a voice stream. |
| `embed` | Require the embedding model registered for an index build. |
| `memory_context` | Require a memory grant for one visitor. |
| `mcp_review`, `mcp_app` | Require the appropriate review or application access and check the requested resource (§7.7). |

An authenticated socket caller cannot register its own session. The
gateway retains an independent grant for each session. A recoverable
tool error is reported to that caller. Closing one session leaves the
others in place.

**Source search.** A task's grant names the task and its indexed sources.
The gateway resolves the corresponding indexes on the host and offers
`DocumentSearch` only with the necessary indexes and permission. Root
uses a separate build session when an index needs embeddings. This
restricts the `embed` operation. General model HTTP calls have the
different scope described in §4.4.

**MCP approval.** The gateway presents the approved tool definitions and
compares the live list with its approved fingerprint on first use of a
server in that session. A mismatch blocks calls. While the workflow
runs, root rejects new Bash and MCP grants, changes to task code and
requests to save, review or approve MCP servers.

### 7.6 Egress proxy and host policy

The managed proxy uses Squid with two helpers. `session_auth.py`
checks the login. `session_acl.py` checks the destination for a live
session. Root's proxy controller atomically replaces `sessions.json`.
The container mounts the containing directory read-only so the helpers
can see replacements without restarting Squid.

**Request order matters.** Squid requires authentication and allows a
`CONNECT` tunnel to the configured gateway address and port. Other
`CONNECT` requests require port 443. For ordinary destinations Squid
checks the session's host policy and excludes the gateway address and
Docker host aliases. It disables caching and leaves HTTPS encrypted.
The gateway authenticates its own requests independently of Squid.

**Host selection.** The project starts with built-in provider and search
hosts, adds the workflow's `egress_allowlist` and enables non-loopback
model endpoints as needed. Matching ignores case and accepts globs.
A plain domain also covers its `www.` host. A wildcard `*` accepts every
host at the matching step. The other Squid restrictions still apply.

Ordinary task sessions use the project list. A graph pass sets that
shared list and adds provider hosts. A pass can therefore change the
destinations available to other concurrent tasks. Channel logins and
isolated editor tests can have their own host lists. The access log
records proxy requests. Direct gateway calls to loopback go outside
that log.

**External proxy.** When the admin sets `egress_proxy_url`, Semagentic
starts no Squid container and creates no session networks. The workflow
allowlist and Squid logging described here apply only in managed mode
(§1.3).

### 7.7 Images in a conversation

A task can generate an image in its workspace or receive one from
a gateway tool. For example, an MCP server may return a static map.
The runtime saves a supported tool image under `/workspace/media/` and
tells the model its path. A model with `ReadFiles` and image support can
inspect that local file. Interactive maps follow a separate path below.

**A message names its images.** `Emit` takes an `attachments` list of
workspace paths or previously delivered media references. Message text
can refer to a file as `![Day 1 route](media/day1.png)`. A path in the
text alone does not attach the image.

**One media store per conversation.** `Emit` accepts up to ten
attachments. The supervisor reads each new file without following
symbolic links. It checks for a regular file, a 10 MiB size limit and
PNG, JPEG, WebP or GIF signature bytes. It warns and omits attachments
it cannot carry. It stores each distinct image once outside the task
mounts, under its content hash.

```
.semagentic/conv/<id>/media/<sha256>.<ext>
```

The supervisor rewrites matching references in the text to
`media:<sha256>`. Fan-out to three consumers creates three envelopes
with references to the same image. The original file can also remain
in the producer's workspace.

**An image reference is scoped to its recipients.** The supervisor
records the images each task supplied or received. A task can forward
one of those references through `Emit`. Knowing a hash alone confers
no right to forward it. An edge delivers metadata and a reference.
It does not copy the image bytes into the recipient's workspace.

**Images in History.** The `output` event lists each attachment's
`id`, `content_type`, `size` and `alt` text. The editor requests the
bytes with `get_media` over its admin WebSocket. Root checks whether an
output in that conversation named the image. The editor renders a local
Blob URL for a listed `media:` reference, keeping credentials out of
image URLs and avoiding automatic fetches from model-supplied links.

**Delivery and retention.** Root reads the bytes and passes them to
the relay. Telegram uses `sendPhoto`, Discord and Slack upload files,
and Chat server stores the image with the reply. Its visitor API checks
the chat cookie before returning the image. The supervisor's media files
follow execution-folder retention (§3.5). The chat database holds its own
copy for the visitor service.

**Interactive maps.** A map is a separate application result from an
approved MCP tool. The gateway holds the result for the originating
session. The supervisor retrieves it through root, and the conversation
retains a bounded snapshot of its data. The built-in Chat viewer can
open maps published by its own interactive task. Root checks the chat
and map binding and the gateway checks the current approval before
serving map data. The viewer renders the data with the bundled map
renderer. Mapbox credentials stay in the gateway.

<a name="78-per-user-memory"></a>

### 7.8 Per-visitor memory

Per-visitor memory extends root's conversation routing and the gateway's
`SessionGrant`. It adds no mount to the task container.

**Identity.** The chat server verifies a sign-in link for built-in hosting or
a signed identity from an external store (§1.10). The relay scopes built-in
identifiers separately from external ones, so matching account names on the
two hosts cannot grant access to the same memory. See [built-in sign-in](memory.md#built-in-sign-in).

**Binding and grant.** Root records the account and its chat IDs in
`.semagentic/memory/users.json`. This lets an event-triggered pass
recover a chat's identity without an account in the event. On
`register_gateway_session`, root checks the task name against the
binding it holds for that supervisor. Only the interactive task in a
bound chat or the dedicated compaction task can get the grant.

**Markdown files on the host.** Each visitor has a folder under
`.semagentic/memory/<user_id>/`.

- `profile.md` holds the profile, organized according to the task's
  `memory_instructions`.
- `facts/<fact_id>.md` holds one dated fact and its metadata, including
  category, tags, optional occurrence and expiry times and provenance.
- `index.sqlite` indexes the fact files for search.

**Writes and deletion.** The gateway chooses fact IDs and uses atomic
file replacement. Profile writes check a revision so an outdated edit
cannot silently overwrite a newer one. `MemoryForget` deletes a fact.
It does not rewrite the profile or earlier transcripts. The admin's
**Forget visitor** action also stops work for that visitor and removes
the visitor's memory folder.

**Search.** `MemorySearch` combines keyword and optional vector search.
It checks indexed entries against the current fact files and searches
new or changed facts by keyword. Search works before the first index
build. If the selected embedding model differs from the index or a
vector request fails, keyword search remains available.

**Session context.** The runtime discovers `MemorySearch`, `MemorySave`,
`MemoryForget` and `MemoryUpdateProfile` through `describe`. It requests
memory context at the start of a typed session or a new voice call.
The gateway supplies instructions and the current profile, or a bounded
selection of recent facts while the profile is empty. It marks saved
content as data. Treat that content as untrusted, just like the original
visitor message.

**Compaction.** Root runs a separate schedule using the interactive
task's model unless the admin selects another. When facts have changed,
a one-task supervisor consolidates one visitor's memory. It receives
the admin's instructions, the task prompt as context and the four
memory tools plus `MemoryListRecent`. There are no edges, publishing,
web, shell or MCP tools. The run has a 30-minute limit.

Root rebuilds the index after successful consolidation. A model change
or a failed index build can require only a rebuild. Open chats take
priority. If a chat opens during compaction, root stops that visitor's
run and defers the work. The project export carries the settings and
instructions without any visitor records.

---

## 8. Testing the boundaries

The tests below show where the release's boundaries are exercised.
They vary in scope. A check of Docker arguments establishes what the
launcher requests. A running container test checks what the host enforces.

### 8.1 Testing strategy

1. **Unit tests** check graph validation, policy decisions, data formats
   and routing with controlled inputs.
2. **Session and protocol tests** use scripted providers and real process
   boundaries to check registration, requests, events and teardown.
3. **Isolation tests** use files, sockets, live processes and containers
   where the property depends on them (§8.2).
4. **End-to-end tests** exercise browser and workflow behavior. The
   separate `tests/live_trip_planner.py` acceptance check uses real
   model calls.

Review skipped tests as well as failures. Docker, browser and platform
prerequisites determine which checks run on a particular host.

### 8.2 The security suite

The files below are under `tests/`. The network isolation tests use the
managed proxy.

| Boundary exercised | Test files |
|---|---|
| Managed host policy, proxy-only gateway route, isolation between tasks and destination logging | `test_egress_container.py`, `test_egress_proxy.py` |
| Task mounts, container options, effective user and credentials kept off the command line | `test_container_launcher.py` |
| Secret-store imports and live runtime separation | `test_secret_process_boundary.py` |
| Runtime imports, registration before startup and grant cleanup after a failed start | `test_process_boundaries.py` |
| Passphrase and session-token masking in process logs | `test_process_logging.py` |
| Limits of file-tool checks and host handling of links in a writable mount | `test_bash_escapes_workspace.py`, `test_workspace_links.py` |
| Scoped index access, source uploads and embedding grants | `test_source_search_tool.py`, `test_sources_admin.py`, `test_source_index.py` |
| Project identity, reset, exports and retained state | `test_project.py`, `test_project_reset.py`, `test_project_file.py` |
| Conversation lifetimes, publication and scheduled work | `test_root_conversations.py`, `test_conversation_publishing.py`, `test_published.py`, `test_scheduled_runs.py` |
| Image forwarding, MCP app grants and visitor map access | `test_media.py`, `test_mcp_apps.py`, `test_visitor_maps.py` |
| Built-in chat, sharing, visitor identity and protocol compatibility | `test_builtin_chat.py`, `test_chat_sharing.py`, `test_chat_server_identity.py`, `test_relay_chat_server.py` |
| Voice grants, call lifetime and worker dispatch | `test_voice_gateway.py`, `test_voice_runner.py`, `test_visitor_voice.py` |
| Visitor memory binding, search, deletion and compaction | `test_memory_isolation.py`, `test_memory_flow.py`, `test_memory_compaction.py` |

---

## 9. Deployment boundaries

### 9.1 What the admin must trust

Before exposing a workflow to visitors, review these four boundaries.

- **Host and editor.** The host account, Docker daemon and admin browser
  are trusted. Other projects under that account share its keychain
  (§1.8, §4.2).
- **Network.** The managed proxy provides per-run networks and a shared
  project host policy. An external proxy requires separate network
  controls. The gateway can reach local services directly (§7.6).
- **Tools and data.** An approved provider can receive any data the
  task sends it. Review the combination of grants, message edges,
  published files and event recipients (§1.6, §1.9).
- **Retention.** Ending a chat stops its execution. Saved History, audit
  records, the chat database and visitor memory have distinct lifetimes
  (§3.5, §6.5, §7.8).

### 9.2 Deliberately out of scope

A Semagentic installation serves workflows for one trusted administrator.
Visitors can have separate chats and memory, but they do not administer
projects. Hosting mutually untrusted customers who control their own
workflows, credentials or Docker resources is outside this design.
