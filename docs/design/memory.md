<a name="per-user-memory-for-the-chat-server-channel"></a>

# Per-visitor memory for the Chat server channel

*Memory lasts across conversations. Each visitor's interactive task and compaction
task share one store. See [Forgetting and reset](#6-forgetting-and-reset) for the
deletion contract and [Decisions and next steps](#12-decisions-and-next-steps)
for where to pick up this work.*

Section numbers written `§n.n` refer to
[semagentic-architecture.md](semagentic-architecture.md).

In this document, **memory** means this per-visitor memory. What a task keeps of
one conversation's messages is its **conversation history** (`history.json`).

---

## 1. Goals and boundaries

A workflow served through the **Chat server** channel talks to many visitors
over time. Some workflows need to remember a returning visitor: a health
triage workflow tracking symptoms and follow-ups, a scheduling assistant
tracking meetings and availability, or a store concierge remembering
preferences and past orders.

Each served project runs one workflow (§1.8), so memory kept under a project
is per visitor and per workflow. Seven rules bound the design:

1. **Chat server channel only, and off until the admin turns it on.** Telegram,
   Discord, Slack, group chats and scheduled chains never get memory. The admin chooses **Yes — agent chats and remembers visitors**
   under **Agent > Interaction**. The project stores that permission with the
   channel's settings in `.semagentic/channels/chat_server/config.json`.
   Opening someone else's `workflow.yaml` never turns memory on. A project file
   restores the whole project, including the channel's memory settings (§7).
2. **Identity comes from a verified sign-in.** Built-in hosting uses
   admin-issued sign-in links. An external store signs a note naming
   the logged-in account (§3). Chat text cannot establish an identity.
   Built-in hosting requires sign-in when memory is on. External hosting
   also supports anonymous visitors, who chat without memory. A verified
   visitor must opt in before any cross-conversation memory is available.
3. **One identity per chat.** A chat keeps the identity it started with. When
   the page's login changes, the chat server starts a new chat. So one
   person's memory never shows up in a chat that another person continues.
4. **The account and email stay outside every sandbox.** They are kept by the
   chat server, Root and the editor. No task receives them. Root maps each
   account to an opaque `user_id`.
5. **Memory belongs to the visitor.** Memory outlives each `conv/<id>/` folder
   (**End chat** or `suspended_timeout_minutes`). It is kept under
   `.semagentic/memory/<user_id>/`. Renaming or replacing the interactive task
   never orphans it.
6. **Only the interactive and compaction tasks get memory tools.** A Chat server workflow
   has exactly one interactive task (`ChannelDriver` refuses a workflow without
   exactly one open input). Only that task gets memory tools in a
   conversation. Worker tasks (`can_interact: false`) run in their own
   containers on their own `--internal` networks, with no memory tools and no
   visitor identity. The compaction task (§5) gets access for one visitor
   at a time.
7. **Root determines the visitor's identity.** Root binds each
   conversation's `user_id` to its `SupervisorProcess` on Root's side of the
   pipe. Neither a supervisor nor a sandbox can pass a `user_id` or a path to
   reach another visitor's memory. Memory is served through gateway tools, never
   through a mount.

---

<a name="2-what-the-author-defines"></a>

## 2. What the admin defines

A workflow can serve any domain, so memory has no fixed categories. The admin
says what to remember on the interactive task's **Memory** tab. The task's
**System prompt** stays about role, tone and behaviour.

### The Memory tab

Choosing **Yes — agent chats and remembers visitors** opens access to **Memory**
after **Code**. The editor fills a blank prompt with editable guidance about
preferences, goals, dated commitments and sensitive details to exclude.
Clearing it exposes **Use default**. The workflow stores the text as
`NodeSpec.memory_instructions`. A legacy `memory_schema` is read as prose
covering profile headings, fact categories, capture rules and exclusions.

Root includes this prompt in both live chat grants and compaction grants.
Built-in guidance covers search, corrections, forgetting, dates and profile
updates. Admins can specify headings and categories when a domain needs
them. The prompt travels with the workflow and contains no visitor records.

The memory limits and compaction controls appear below the prompt.
**System > Visitors** manages visitor profiles and facts independently.
Custom instructions stay editable when the task cannot use memory. That
view never fetches visitor records.

### The start gate

With memory on, a blank prompt pulses the brain icon on the task's **Memory**
tab and in the sidebar. Clicking the sidebar icon opens the tab. Root refuses
to start until the task has instructions or memory is switched off.

---

## 3. Identity

### Built-in sign-in

The admin verifies a visitor and supplies a stable account ID in the
**Open chat …** dialog or on the Chat server channel page. Both share
the latest remote sign-in link for that account within the editor tab.
When the admin creates a link, a fresh random code goes over the managed
container's control pipe. While the workflow is stopped, a short-lived
container handles the issue or revocation without opening any chat sockets.
SQLite keeps only the code's hash. A reusable link expires 24, 48 or 72
hours after issue, as chosen by the admin. Issuing another for that
account invalidates the previous link.
The page reads the URL fragment, removes it from history and exchanges the
code by POST for a random, secure, HTTP-only session cookie. Each redemption
creates an independent 24-hour session. Signing out removes the current
session. The admin's **Revoke sign-in** removes the link and all sessions
for that account in one transaction. Stored memory and admission by invite
are independent of those credentials.

The relay scopes built-in chat IDs and account IDs before sending them
to root. The chat prefix `~` and the account prefix beginning with NUL
cannot occur in those positions in the external protocol. A built-in
visitor and a website customer with identical account names therefore
have distinct conversations, grants and memories. The account label is
available in the editor's Visitors list.

### The signed note for external hosting

The chat server runs on the store's site, so it receives the store's login
cookie. It cannot read that cookie: only the store's own code knows what it
means. So the store's server tells the chat server who is logged in, in a
short note it signs.

- **The secret.** `python -m chat_serv make-identity-secret` makes a secret and
  keeps it in the chat server's database. The admin gives the same secret
  to the store's server.
- **The note.** When the store's server renders a page for a logged-in
  visitor, it writes a note naming the account's id on the site, its email
  address, and an expiry time. It signs the note with HMAC-SHA256 using the
  secret. Any server language can do this. The page puts the note on the
  bubble's script tag as `data-identity`.
- **The format.** `<payload>.<signature>`, both base64url. The payload is JSON:
  `{"sub": "<account id>", "email": "<address>", "exp": <unix seconds>}`.
- **The check.** The bubble sends the note with each request, in a
  `Semagentic-Identity` header. The chat server checks the signature and the
  expiry. A note that fails either check is refused with a coded error, and
  the bubble asks the visitor to reload the page. A refused note is never
  treated as no note.
- A page for a visitor who is not logged in has no note.

### Consent across conversations

The channel has one editable `memory.consent_message`. Root supplies its
default separately from the model's memory instructions. A project-local
revision in `.semagentic/channels/chat_server/consent.json` identifies
the current wording. Importing a copy of the project creates its own revision.
The chat server stores decisions against the verified account and revision
in SQLite. Both decisions survive new sessions and changes of email.
The client gets a token bound to the account, revision and current choice
so a stale page cannot decide for a different account or notice.

A visitor can change the decision in Chat settings. The chat server ends
the account's chats before the next turn with new permissions. On
withdrawal it clears queued grants and sends a control row to root. Root
detaches the account's chats and stops compaction. Deletion is a separate,
optional choice. Neither decision changes the authored workflow or the
retention of conversation records.

### One identity per chat

The chat server records the identity a chat started with on the chat's
`visitors` row. A request with a different identity ends that chat and starts
a new one, with a new cookie. That covers another account logging in, the
visitor logging out, and an anonymous visitor logging in.

Each `in` item on `GET /api/relay/messages` carries the chat's `account` and
`email`. The relay treats an item without either field as anonymous.

Root checks the same rule. A conversation is bound to the identity of its first
message. A later message in it with a different identity is refused with a
coded error.

<a name="users"></a>

### Visitors

Root keeps `.semagentic/memory/users.json`. Each account id maps to an opaque
`user_id`, with the account's email and the chats it has used. The key is the
site's account id because it stays fixed when an email address changes. The
email is kept so that a later milestone can write to the visitor.

After opt-in, root records the current revision and `(chat_server, chat) → user_id`.
An event waking the chat and a scheduled compaction both require a matching
revision, including for visitors with existing memory.

---

## 4. The store

Each visitor's memory is a folder of Markdown files, so an admin can read,
search and compare it with ordinary tools.

```text
.semagentic/memory/<user_id>/
    profile.md            the profile, organized under short headings
    facts/<fact_id>.md    one fact per file
    facts.rev             opaque revision changed on every fact mutation
    consolidated.sha256   digest of the facts last successfully tidied
    index.sqlite          built from facts/ during compaction (§5)
```

**The profile** is one Markdown file, rewritten whole. Its default cap is 4,000
characters. The runtime reads it once per typed session or voice call for
the system prompt. The prompt stays the same between turns, so prompt caching
works. Redialing in the same chat loads the current profile.

When a live chat starts with an empty profile, the gateway includes a
**Recent saved facts** section if any facts qualify. It selects the five
most recently written fact files by modification time, so startup only
parses a few files even for a large store. It skips unreadable files,
facts with a `valid_until` date and entries that exceed the remaining
profile character budget. Each entry stays whole. The section is framed
as visitor data and leaves the stored profile and its revision unchanged.
Compaction reads the facts through its own paging tool.

**A fact** is one file. Its body is the fact itself. Its front matter holds:

- `category`: free text guided by the memory instructions
- `tags`: optional keywords
- `occurred_at`, `valid_until`: optional ISO-8601 dates or times
- `created_at`, `updated_at`, `source_conv`: where and when it was written

The default cap is 200 facts per visitor. The admin can raise it. At the cap,
`MemorySave` refuses new facts with a tool error. Compaction can free space
by merging duplicates and deleting expired facts.

### Writing

- Root and the gateway lock the visitor's directory from the first check through
  the write or deletion. Replacements use a temporary file renamed into place
  so readers see a complete file. Searches run without the lock. Builds hold
  it briefly to prepare each batch, open their temporary file and publish it.
- The gateway names each fact file with a random id. The model never supplies
  a path. An id the model passes (`replaces_id`, `MemoryForget`) must name an
  existing file in that visitor's `facts/`.
- `MemorySave` writes a new fact, or rewrites the fact named by `replaces_id`.
- Deleting or replacing a fact discards the published index (§6). A new fact
  leaves the index available for older facts.
- `MemoryUpdateProfile` and the editor replace `profile.md` only if its SHA-256
  still matches the profile the writer saw. On a conflict, the writer gets
  the current profile to merge their edits into.

### Memory is data, not instructions

The profile, recent facts in the system prompt and every `MemorySearch`
result are framed as data from earlier conversations, never as instructions.

There is no filter on what is saved. A visitor's memory is written in that visitor's
own conversations, by the same task with the same tools. A stored instruction
therefore reaches nothing the visitor could not type into a live chat. What
limits the harm is what the task is allowed to do (§1.1). A filter on wording
would also catch what memory exists to keep: "from now on, always call me Sam"
is a preference.

### Search

`MemorySearch` combines the built index with a direct look at the files:

- **The index** answers with keyword search (FTS5) and, when the configured
  embedding model matches the index, vector search. It uses a flat scan or
  a FAISS index depending on size, exactly as document search does
  (`index/vectors.py`). The two result lists are merged by rank.
- **A hit counts only if its file is unchanged since the build.** The build
  records each file's SHA-256 (`index/store.py`). A hit whose file was changed
  or deleted after the build is dropped.
- **Files added or changed since the build are searched directly**, by keyword,
  and merged by rank with the rest. They get vectors at the next index rebuild.
- With no index yet, every file is searched directly by keyword.

Search never writes. Saving never waits on an embedding call or an index
build.

---

## 5. Compaction

Memory compaction updates each visitor's profile, merges duplicate facts,
removes expired or superseded information and rebuilds the search index.
It operates on saved memory across conversations. Chat history compaction
summarizes messages within a conversation.

### Settings

The **Memory** tab always shows the **Compaction model**,
**Compaction schedule**, optional **Compaction instructions** and **Run now**
button. The editor defaults to 03:00 daily in the browser's time zone.
Without a saved schedule the server defaults to 03:00 UTC. Only
`memory.enabled` governs scheduling.

The compaction model follows the interactive task, including a custom model
address and the configured output token budget. A separate model ID in
`compaction.model` overrides this choice and uses its own defaults. The
**Use agent model** action clears the override.

### Timing

Root arms the compaction schedule alongside the workflow's schedules using
`Scheduler` (`root/scheduler.py`). The reserved name `:compaction` keeps its
state separate from every task schedule. When a run comes due, Root starts
a compaction pass. The scheduler applies the same timing rules as for a
task chain (§1.9).

- A missed run can start when the server comes back within the catch-up window.
- A run due while a pass is still going is skipped.
- Three failed passes in a row pause the schedule until someone resumes it.
- **Run now** starts a pass immediately.

### One pass

1. **Check each queued identity again.** Root records the current visitor before
   checking the registry so **Forget visitor** can stop a pass already in progress.
   Skip a missing or retiring visitor and anyone with an open conversation.
2. **Decide which work is due.** Changed facts need consolidation. A missing,
   unreadable, stale or model-mismatched index needs a build. A current index
   also counts as evidence of a completed consolidation for an existing store
   with no `consolidated.sha256` yet.
3. **Consolidate when needed.** Root starts a supervisor, as it
   does for a scheduled run (§1.9). Root never drives a sandbox itself: the
   process that holds Docker access never reads model output (§3.4). The
   supervisor runs one compaction task that Root builds:
   - Its model and instructions come from the settings.
   - It is given the memory instructions, the interactive task's system prompt as context it
     does not follow, and the visitor's profile. It reads the facts with
     `MemoryListRecent`. Offset zero orders the fact IDs once. Later pages
     read just their slice of that order, skipping deleted files. Deleting a
     duplicate on page one cannot shift an unread fact off page two.
   - Its only tools are the memory tools for that one visitor: `MemorySearch`,
     `MemoryListRecent`, `MemorySave`, `MemoryForget` and
     `MemoryUpdateProfile`. It has no `Emit`, no edges, no `PublishFiles`, and
     no web, shell or MCP tools.
   - It runs for at most 30 minutes.

   The compaction task rewrites the profile, uses consistent categories, merges
   duplicates, and deletes expired or replaced facts. Its supervisor ends
   before the next visitor's starts. Root records a digest of
   the resulting fact IDs and file contents before requesting embeddings.
4. **Rebuild when needed.** Root builds `index.sqlite` from `facts/` with the
   document-index builder. It asks the gateway for embeddings using the model
   selected at build time. A model change, a lost index or a failed build
   can be handled in this step alone if the consolidated digest still matches.
5. **Record the outcome.** If compaction fails for any visitor, the pass fails.
   Three consecutive failures pause the schedule. The interactive task's
   **Memory** tab shows the error.

### Live chats during a pass

- **A live chat takes priority.** If a visitor opens a chat during compaction,
  Root stops that visitor's run and skips the rebuild. The next pass checks
  the facts again and can finish an interrupted merge or profile update.
- **A mutation during a rebuild invalidates the candidate.** Each fact write
  changes `facts.rev` under the visitor directory lock before changing Markdown.
  A build captures that revision. It checks the revision and cancellation
  under the same lock before each embedding batch, when opening its temporary
  database and when renaming it into place. Embedding and constructing the
  index run outside the lock. A stale build is discarded.

---

## 6. Forgetting and reset

**One fact.** `MemoryForget` discards the visitor's
published index before removing the file. A rewrite also discards it because
it can contain the previous text. If the index cannot be removed, the operation
fails before changing the fact. Other visitors keep their indexes. Keyword search
over the remaining Markdown works immediately.
If a fact changes during a query embedding call, search drops those results
and uses the current files. A later eligible pass restores vector search.

**A request to forget a subject.** The agent must remove the subject from the
free-text profile and delete every matching fact. Each file has its own write.
Deleting a single fact by ID cannot identify paraphrases in the profile or
other facts. The editor treats individual facts as read-only.

**One visitor.** Root marks the identity as being deleted under the registry
lock. It blocks new chat bindings, ends existing chats, stops the supervisor
and revokes publication by an in-flight build. It removes the folder under
its writer lock, then removes the account mapping. Only Root can create a
visitor folder. A late gateway write cannot recreate it. A queued compaction task rechecks
the old ID even if the same account has since returned with a fresh ID.

**Scope.** These operations govern saved memory and its published index.
They cannot retract text already in a prompt, a conversation transcript, an
audit log or an in-flight provider request. A running build can finish work
on a temporary file before discarding it. Never promise erasure of all copies.

**The project.** A project reset (`reset_project`) deletes
`.semagentic/memory/` with the rest of the project's state.

---

## 7. Export and import

A full ZIP export, imported, restores a project's authoring state. Memory adds
to it:

| What | Exported |
|---|---|
| `memory_instructions` | yes, in the workflow |
| The Chat server channel's memory settings, including whether memory is enabled, caps, embedding model and compaction settings | yes, under `channels` |
| `.semagentic/memory/`: visitors, profiles, facts and indexes | never |

Import checks the memory settings with the same checks as the editor's request
and refuses a file whose settings fail them. The YAML export (`-l`) carries the
same settings.

---

## 8. Storage and process boundaries

```text
<project>/
    workflow.yaml               the interactive task's memory_instructions (no visitor data)

<project>/.semagentic/
    channels/chat_server/
        config.json             memory settings (off by default)
    memory/                     written by root and the gateway; never mounted in a container
        users.json              account id -> user_id, email, chats
        <user_id>/
            profile.md
            facts/<fact_id>.md
            facts.rev
            consolidated.sha256
            index.sqlite
```

End to end:

```text
Store's server: signs a note naming the logged-in account
  │  the page carries it as data-identity
  ▼
Chat server (chat_serv/core/app.py, chat_serv/core/store.py)
  │  checks the note; one identity per chat, on the visitors row
  │  stamps the revision on opted-in messages and voice markers
  │  GET /api/relay/messages carries account, email and any consent revision
  ▼
Relay (relay/plugins/chat_server.py)
  │  decodes account and email onto InboundMessage; refuses malformed ones
  ▼
Root (conversations.py, supervisor_process.py, services.py)
  │  memory on, verified account and current opt-in → user_id in users.json
  │  binds user_id to the conversation's SupervisorProcess
  │  refuses a later message in it with a different identity
  │  records (chat_server, chat) -> user_id for passes an event starts
  │  register_gateway_session:
  │    • interactive task of a bound conversation -> memory grant for that visitor
  │    • compaction task for that visitor         -> memory grant for that visitor
  │    • anything else                           -> no memory grant
  ▼
Gateway (worker.py, gateway/memory.py)
  │  describe: the memory tools
  │  memory_context: the # User memory section, with the instructions and the
  │    framed profile (no account, no email)
  │  invoke: reads and writes only that visitor's folder
  ▼
Interactive task's sandbox (runtime/server.py)
  • adds the advertised memory tools to its allowed tools
  • fetches the # User memory section once per typed session or voice call
  • has no memory mount and never sees the account or email
```

---

## 9. Implementation

One piece of work, listed by area. Every new error is an `EigenError` with a
`code="<area>.<name>"`, as the repo requires.

### Rename a conversation's memory to conversation history

- `memory.json` becomes `history.json`. In `graph/layout.py`, `MEMORY_FILE`,
  `memory_file`, `read_memory`, `write_memory` and `clear_memory` say history
  instead, as do their callers, `SupervisorProcess.close(forget_memory=...)`,
  and `Node.memory()` / `Node.remember()` in `runtime/nodes.py`.
- Prose that means a conversation's messages says "history": users.md,
  designs.md, relay.md, and architecture §1.9 and §1.10.
- A conversation frozen before the rename resumes without its history.
- The runtime image is rebuilt.

### Chat server (`chat_serv/`)

- A `make-identity-secret` command, and the secret in the chat server's database.
- Check the note on every visitor request. Refuse a bad or expired note with a
  coded error.
- `account` and `email` columns on `visitors`. Start a new chat when the
  identity changes.
- `account` and `email` on each `in` item of `GET /api/relay/messages`.
- The bubble (`shared/semagentic-chat.js`) reads `data-identity`, sends it on
  each request, and asks the visitor to reload when the note is refused.

### Relay (`relay/message.py`, `relay/plugins/chat_server.py`)

- `user_account` and `user_email` on `InboundMessage` (`to_wire`, `from_wire`).
- `chat_server_message` checks both (bounded length, no control characters)
  and refuses a message with a malformed one.

### Workflow and channel settings (`graph/spec.py`, `relay/spec.py`, `supervisor/channel_store.py`)

- `NodeSpec.memory_instructions` is a string. Only an interactive task
  can have a nonempty value.
- `memory_problems(graph)` in `supervisor/workspace.py` reports a missing
  prompt when memory is active (`memory_instructions_missing`).
- `MemoryConfig` on `ChannelSpec`, valid only for `chat_server`: `enabled`
  (default off), `embedding` (a model id, or empty for keyword search only),
  `max_profile_chars` (4,000), `max_facts` (200), and `compaction` (`schedule`, `model`, `instructions`).
- `set_channel_memory(...)` in `channel_store.py`.
- Tool names: `MEMORY_SEARCH_TOOL`, `MEMORY_SAVE_TOOL`, `MEMORY_FORGET_TOOL`,
  `MEMORY_UPDATE_PROFILE_TOOL`, `MEMORY_LIST_RECENT_TOOL` (compaction only), and
  `MEMORY_TOOLS`.

### Export and import (`root/project_file.py`)

- `memory` joins `_CHANNEL_KEYS`. It is written on export and checked on
  import.

### The memory package (`semagentic/memory/`, left out of the runtime image)

- `users.py`: `users.json`, written atomically under a lock.
- `files.py`: reading and writing profile and fact files: front matter,
  temporary file and rename, id checks, caps.
- `search.py`: the search in §4, over `index/store.py` and `index/vectors.py`.
- `framing.py`: how the profile and search results are framed as data, and
  the `# User memory` section of the system prompt.
- `grant.py`: `MemoryGrant`, the one visitor's folder, instructions and caps that root
  sends the gateway.
- In `index/store.py`, `build_index` leaves out a file that is deleted while
  the build reads it, instead of failing.

### Root

- On Chat server messages, resolve the account to a `user_id`, bind it to the
  `SupervisorProcess`, and refuse a later message with a different identity.
  Record `(chat_server, chat) → user_id`, and look it up on passes an event
  starts.
- In `RootServices.register_gateway_session`, give a memory grant only to the
  interactive task of a bound conversation, or to that visitor's compaction
  task.
- `root/compaction.py`: the compaction pass of §5, armed through `Scheduler` under its
  reserved name. One supervisor per visitor. Stop compaction for a visitor who
  opens a chat. Guard publication and retry indexing independently. Record the outcome.
- **Forget visitor** stops the visitor's chats and compaction run before deleting
  the folder.
- `delete_project_files()` includes `memory/`.

### Gateway (`mcp/tools.py`, `gateway/memory.py`, `gateway/worker.py`)

- Root gives a `SessionGrant` its `MemoryGrant` through `register_session` on
  the control pipe. The pipe also carries `set_memory_embedding` to update
  the search model for open sessions and later registrations.
- `gateway/memory.py`: `describe(grant)` (the tool schemas),
  `session_context(session)` (the `# User memory` section with the instructions, the
  framed profile, and how to use the tools), and `invoke(session, name, input,
  post)` (the tools, against that visitor's folder only).
- `worker.py` advertises and serves them, answers the `memory_context` frame
  with `session_context`, and refuses a call from a session with no memory
  grant.

### Runtime (`runtime/server.py`)

- `start_session` adds the advertised memory tools to `cfg.allowed_tools`, as
  `_include_code_grant` does. The runtime fetches the `# User memory` section
  through `GatewayLink.memory_context` at typed session start or when
  `LiveCall.run` starts a call.
- `build_system_prompt` puts the task's system prompt first, then that
  section.

### Editor (`root/server.py`, `web/workflow.js`, `web/app.js`)

- Root requests: `get_channel` returns the memory settings, the embedding
  models from `known_models.yaml`, and whether their keys are present.
  `set_channel_memory`. `check_graph` and `start_server` include
  `memory_problems`. Visitor memory uses `has_visitor_memory`, `list_memory_users`,
  `get_user_memory`, `read_user_memory_fact`, `set_user_memory_profile`,
  and `forget_user_memory`.
- The interactive task's **Memory** tab (§2), with `memoryMark(task)` and
  `memoryFlag(task)` beside `sourcesMark`, `sourcesFlag` and
  `codeRegistrationMark`.
- **Agent > Interaction** combines the task's `can_interact` with the
  project's Chat server setting `memory.enabled`. Both **Yes** choices make
  the task interactive. Only **Yes — agent chats and remembers visitors** enables the
  memory tools under **Actions allowed** and the live **Memory** pane.
  This choice is available only with Chat server. Memory is off by default
  and cannot be turned on or off while the server runs. The editor never
  writes the memory tools to `allowed_tools`.
- The task's **Memory** tab holds the prompt, embedding model, caps, compaction
  settings, last pass's outcome and **Run now**. Compaction shares the task's
  model picker and saves an override in `compaction.model`.
  The last pass's outcome comes from `list_schedules`, under
  the reserved name `:compaction`.
- **System > Visitors** appears when any visitor has a saved fact or a
  nonempty profile, including while a call is in progress. It lists each
  account label or email. The document viewer
  opens the editable profile first. It lists facts by category and text,
  supports filtering, and reads the original Markdown on demand
  for raw view. Root looks up the visitor by ID and reads the fact by ID
  from that visitor's folder.
  **Forget visitor** asks for confirmation.
  The sign-in control in Chat server settings suggests only built-in account IDs.
- Replies to requests for the visitor list carry emails, profiles and facts, so they
  are unlogged and kept out of the transcript. So is a profile the page saves.
- Errors go through `errorText` and `ProtocolError.fromReply`.

---

## 10. Tests

- **Store and search** (`tests/test_memory_store.py`): front matter round
  trip, caps, `replaces_id`, forget deletes the file, ids outside the visitor's
  folder refused. Search drops a hit whose file changed or was deleted after
  the build, finds a file added after the build by keyword, and works with no
  index. A build survives a fact deleted while it runs.
- **Identity** (`tests/test_chat_server_identity.py`): a good note is
  accepted. A bad signature or an expired note is refused. Logging in, logging
  out and switching accounts each start a new chat. No note means an anonymous
  chat. `account` and `email` appear on relay items, and the relay refuses a
  malformed one.
- **Flow** (`tests/test_memory_flow.py`): memory lasts across ended
  conversations. A pass an event starts finds the visitor. Root refuses a message
  with a different identity. Anonymous chats get no memory, and other channels
  never do. Export and import round-trip the settings and carry no visitor data.
  Reset and **Forget visitor** delete the folder.
- **Compaction** (`tests/test_memory_compaction.py`): armed through the Scheduler under
  the reserved name. Skips open chats and forgotten visitors. Stops a visitor's
  compaction run when their chat opens. Tests index-only retries, model changes and
  deletion while a provider call is in flight. A failure for one visitor fails the pass.
- **Security suite (§8.2)** (`tests/test_memory_isolation.py`): visitor A cannot
  reach visitor B's folder. A supervisor or sandbox cannot name a `user_id` or a
  path. A worker task gets no memory tools and is refused on a direct gateway
  call. The account and email never reach a prompt, a tool result or a mount.
  Each compaction supervisor holds one visitor's grant and no egress or publish tool.
- **Rename**: the existing tests of a conversation's history, updated for
  `history.json`.
- `tests/test_process_boundaries.py`, `tests/test_error_codes.py` and
  `tests/test_messages_ui.js` still pass.

---

## 11. Documentation (part of the work)

1. **[semagentic-architecture.md](semagentic-architecture.md)** covers the
   visitor boundary in §1.10, the memory grant and lifecycle in §7.8 and
   isolation tests in §8.2.
2. **[users.md](../user/users.md)**: a **Memory** section covering how to turn
   it on, the **Memory** tab, the signed note for the store's developer,
   anonymous visitors, the memory tools under **Actions allowed**, the **Visitors**
   page, **Forget visitor**, and compaction. Links to it from **Chat server**,
   **Actions allowed**, **The project file** and **Project files on disk**.
   "History" where it means a conversation's messages.
3. **[designs.md](designs.md)**: the mechanisms as built, including `memory_instructions` and
   `memory_problems`, Root's per-supervisor binding, the memory grant on
   `SessionGrant`, the gateway's file writes, search and its hash check, the
   compaction pass on the Scheduler, the runtime's prompt and tools, and the editor
   requests and marks. "History" where it means a conversation's messages.
4. **[chat-server.md](chat-server.md)**: the identity secret and note,
   `data-identity`, one identity per chat, and the new fields on
   `GET /api/relay/messages`.
5. **[relay.md](relay.md)**: "history" where it means a conversation's
   messages.

---

## 12. Decisions and next steps

### Why keep retrieval

| Source | How it reaches the model | What it is for |
| --- | --- | --- |
| Profile | Included once per typed session or voice call | Stable details useful in most conversations |
| Visitor facts | Recent facts when the profile is empty, plus `MemorySearch` | Personal history relevant to this turn |
| Task documents | Selected by `DocumentSearch` | Reference material supplied by the admin |

The profile saves repeated lookups. Retrieving selected facts is a form of
retrieval-augmented generation over personal memory. The Markdown files are
authoritative. The index is a disposable accelerator and enables semantic
matches when a question and a fact share few words. Consolidation can read
the files directly. Keep both stages on one schedule and keep expensive
work off the chat path.

### What the measurements tell us

A local check used short synthetic facts, a keyword query matching five
files, and no provider calls. Median elapsed times over three searches were
about 37 ms for 200 facts, 182 ms for 1,000 and 916 ms for 5,000 without an
index. With a keyword index they were 37, 182 and 892 ms. Both paths read,
parse and hash every file. A separate index lookup plus five file reads
took about 1 ms but omitted freshness checks. These timings describe one
machine and workload. The 100,000-fact configuration ceiling is not a tested
capacity target. The default is 200 per visitor.

### Where to resume

1. **Measure retrieval quality and latency.** Repeat the experiment with
   realistic sizes and paraphrased questions. Track file reads, missed
   matches, stale hits and time spent in provider calls. Test before the first
   compaction pass and after a failed build.
2. **Avoid a full scan per query.** Explore tracking added, changed and
   removed IDs alongside the published revision. Query the index, check
   candidate files, and search the changed set directly. Account for manual
   edits and interrupted writes before relying on the change tracking.
3. **Reduce rebuild cost.** Evaluate incremental SQLite keyword updates and
   reusing embeddings for unchanged content under the same model. Remove
   obsolete text and vectors on forget. Retain the discard-and-rebuild path
   for recovery. No live write should wait for the embedding provider.
4. **Bound consolidation cost.** Paging avoids repeated directory scans,
   but the model still reads every fact. Try changed facts plus related
   memories, with periodic full reviews for expiry and missed duplicates.
   Compare token use, runtime and missed corrections against a full pass.
5. **Revisit storage only with evidence.** Consider a database as the
   authoritative store if measured workloads require it. Preserve per-visitor
   isolation, inspectability and deletion semantics in any migration.

For every step, rerun the deletion races in `tests/test_memory_compaction.py`,
the file and search tests in `tests/test_memory_store.py`, and the gateway
and identity cases in `tests/test_memory_isolation.py` and
`tests/test_memory_flow.py`. A stale build must never restore a forgotten
fact or recreate a forgotten visitor's folder.
