# Per-user memory for the Chat server channel

*Design and implementation plan for memory that lasts across conversations,
kept per user, and given only to a workflow's interactive task and its
dreamer.*

Section numbers written `§n.n` refer to
[semagentic-architecture.md](semagentic-architecture.md).

In this document, **memory** means this per-user memory. What a task keeps of
one conversation's messages is its **conversation history** (`history.json`).

---

## 1. Goals and boundaries

A workflow served through the **Chat server** channel talks to many visitors
over time. Some workflows need to remember a returning visitor: a health
triage workflow tracking symptoms and follow-ups, a scheduling assistant
tracking meetings and availability, or a store concierge remembering
preferences and past orders.

Each served project runs one workflow (§1.8), so memory kept under a project
is per user and per workflow. Seven rules bound the design:

1. **Chat server channel only, and off until the operator turns it on.** The
   browser's Chat channel, Telegram, Discord, Slack, group chats and scheduled
   chains never get memory. The switch is on **Workflow > Channels > Chat
   server** and is stored with the channel's settings
   (`.semagentic/channels/chat_server/config.json`), not in `workflow.yaml`.
   Opening someone else's `workflow.yaml` never turns memory on. A project file
   carries the channel's settings, the switch included, because it restores a
   whole project (§7).
2. **Identity comes from the store's own login, never from chat text.** The
   store's server signs a short note naming the logged-in account (§3). The
   chat server checks the signature. Nothing the visitor types, and nothing
   the browser sends on its own, can name an account. A visitor who is not
   logged in chats normally, with no memory.
3. **One identity per chat.** A chat keeps the identity it started with. When
   the page's login changes, the chat server starts a new chat. So one
   person's memory never shows up in a chat that another person continues.
4. **The account and email stay outside every sandbox.** They are kept by the
   chat server, Root and the editor. No task receives them. Root maps each
   account to an opaque `user_id`.
5. **Kept by user, not by task.** Memory outlives each `conv/<id>/` folder
   (**End chat** or `suspended_timeout_minutes`). It is kept under
   `.semagentic/memory/<user_id>/`. Renaming or replacing the interactive task
   never orphans it.
6. **Only the interactive task and the dreamer get it.** A Chat server workflow
   has exactly one interactive task (`ChannelDriver` refuses a workflow without
   exactly one open input). Only that task gets memory tools in a
   conversation. Worker tasks (`can_interact: false`) run in their own
   containers on their own `--internal` networks, with no memory tools and no
   user identity. The only other holder is the dreamer (§5), for one user at a
   time.
7. **Root binds the user; nothing below it names one.** Root binds each
   conversation's `user_id` to its `SupervisorProcess` on Root's side of the
   pipe. Neither a supervisor nor a sandbox can pass a `user_id` or a path to
   reach another user's memory. Memory is served through gateway tools, never
   through a mount.

---

## 2. What the author defines

A workflow can serve any domain, so memory has no fixed categories. The author
says what to remember on the interactive task's **Memory** tab. The task's
**System prompt** stays about role, tone and behaviour.

### The Memory tab

When memory is on for the Chat server channel, a **Memory** tab appears on the
interactive task, after **Code** (`Agent` · `Graph` · `Documents` · `Code` ·
`Memory` · `Schedule` · `Test`). It stays visible on any task that already has
a saved schema.

The tab edits `NodeSpec.memory_schema` in `workflow.yaml`:

- **Profile sections.** The sections each user's profile keeps. For health
  triage: `Symptoms`, `Medications`, `Allergies`, `Follow-ups`. For a
  scheduling assistant: `Timezone`, `Availability`, `Upcoming meetings`,
  `Contacts`.
- **Fact categories and capture rules.** What to save as dated facts, and when
  to fill in `occurred_at` and `valid_until`.
- **Exclusions** (optional). What must never be stored, such as card numbers,
  government IDs or passwords.

The schema travels with the workflow and holds no user data. The live agent
and the dreamer both follow it.

### The start gate

While memory is on, the interactive task must have a schema before the server
starts:

- While the schema is empty, the task's **Memory** tab icon pulses. A third
  pulsing icon appears beside the task's name in the sidebar, next to the
  `Documents` and `Code` flags. Clicking it opens the task's **Memory** tab.
- Root reports the empty schema as a startup problem, beside `source_problems`
  and `channel_problems`, and refuses to start the server.

---

## 3. Identity

### The signed note

The chat server runs on the store's site, so it receives the store's login
cookie. It cannot read that cookie: only the store's own code knows what it
means. So the store's server tells the chat server who is logged in, in a
short note it signs.

- **The secret.** `python -m chat_serv make-identity-secret` makes a secret and
  keeps it in the chat server's database. The operator gives the same secret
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

### One identity per chat

The chat server records the identity a chat started with on the chat's
`visitors` row. A request with a different identity ends that chat and starts
a new one, with a new cookie. That covers another account logging in, the
visitor logging out, and an anonymous visitor logging in.

Each `in` item on `GET /api/relay/messages` carries the chat's `account` and
`email`. This is an additive change within protocol 0.x.

Root checks the same rule. A conversation is bound to the identity of its first
message. A later message in it with a different identity is refused with a
coded error.

### Users

Root keeps `.semagentic/memory/users.json`. Each account id maps to an opaque
`user_id`, with the account's email and the chats it has used. The key is the
site's account id because it stays fixed when an email address changes. The
email is kept so that a later milestone can write to the user.

Root records `(chat_server, chat) → user_id`, so a pass that an event starts in
that chat finds the same user.

---

## 4. The store

Each user's memory is a folder of Markdown files, so an operator can read,
search and compare it with ordinary tools.

```text
.semagentic/memory/<user_id>/
    profile.md            the profile, organized by the schema's profile sections
    facts/<fact_id>.md    one fact per file
    index.sqlite          built from facts/ by the dream (§5)
```

**The profile** is one Markdown file, rewritten whole. Its default cap is 4,000
characters. It is read once when the interactive task's session starts and
placed in its system prompt. The prompt then stays the same for every turn of
the conversation, so prompt caching works.

**A fact** is one file. Its body is the fact itself. Its front matter holds:

- `category`: free text that follows the schema, never a fixed list
- `tags`: optional keywords
- `occurred_at`, `valid_until`: optional ISO-8601 dates or times
- `created_at`, `updated_at`, `source_conv`: where and when it was written

The default cap is 200 facts per user. The operator can raise it. At the cap,
`MemorySave` of a new fact is refused with a tool error, and the dream makes
room.

### Writing

- The gateway writes every file to a temporary file and renames it into place,
  so no reader sees half a file.
- The gateway names each fact file with a random id. The model never supplies
  a path. An id the model passes (`replaces_id`, `MemoryForget`) must name an
  existing file in that user's `facts/`.
- `MemorySave` writes a new fact, or rewrites the fact named by `replaces_id`.
- `MemoryForget` deletes the fact's file. When a user asks the agent to forget
  something, it is deleted and no copy is kept.
- `MemoryUpdateProfile` rewrites `profile.md`.

### Memory is data, not instructions

The profile in the system prompt and every `MemorySearch` result are framed as
data from earlier conversations, never as instructions.

There is no filter on what is saved. A user's memory is written in that user's
own conversations, by the same task with the same tools. A stored instruction
therefore reaches nothing the user could not type into a live chat. What
limits the harm is what the task is allowed to do (§1.1). A filter on wording
would also catch what memory exists to keep: "from now on, always call me Sam"
is a preference.

### Search

`MemorySearch` combines the built index with a direct look at the files:

- **The index** answers with keyword search (FTS5) and, when an embedding
  model is set, vector search. It uses a flat scan or a FAISS index depending
  on size, exactly as document search does (`index/vectors.py`). The two
  result lists are merged by rank.
- **A hit counts only if its file is unchanged since the build.** The build
  records each file's SHA-256 (`index/store.py`). A hit whose file was changed
  or deleted after the build is dropped.
- **Files added or changed since the build are searched directly**, by keyword,
  and merged by rank with the rest. They get vectors at the next dream.
- With no index yet, or with dreaming off, every file is searched directly by
  keyword.

Search never writes. Saving never waits on an embedding call or an index
build.

---

## 5. Dreaming

Over many conversations, facts pile up. Meetings pass their `valid_until`,
symptoms resolve, facts repeat, and the profile drifts from the facts. The
dream tidies each user's memory and then rebuilds that user's index.

### Settings

On **Workflow > Channels > Chat server > Memory**:

- dreaming on or off
- a schedule, with the same fields as a task's schedule
- a model, which may differ from the chat model
- optional consolidation instructions

The last pass's outcome and a **Run now** button are shown beside them.

### Timing

The dream uses Root's `Scheduler` (`root/scheduler.py`). When the server
starts, Root arms the dream schedule beside the workflow's own schedules. The
Scheduler gives it what it gives a task's schedule:

- one missed time is run when the server comes back
- a time that comes due while a pass is still going is skipped
- three failed passes in a row stop the schedule until someone resumes it
- **Run now** starts a pass at once

When the dream schedule comes due, Root starts a dream pass instead of a
chain. Only the timer is shared. A dream is not a chain (§1.9).

The Scheduler keeps each schedule's state under its name, so the dream
schedule has a reserved name that no task can have.

### One pass

1. **Pick the users whose memory changed.** A user needs a dream when their
   index is missing or out of date: `index_status` reports a file added,
   changed or removed since the build. No separate "last dreamed" record is
   kept.
2. **Skip anyone with an open conversation.** They stay out of date, so the
   next pass picks them up.
3. **Dream each user in turn.** For each user, Root starts a supervisor, as it
   does for a scheduled run (§1.9). Root never drives a sandbox itself: the
   process that holds Docker access never reads model output (§3.4). The
   supervisor runs one dream task that Root builds:
   - Its model and instructions come from the settings.
   - It is given the schema, the interactive task's system prompt as context it
     does not follow, and the user's profile. It reads the facts with
     `MemoryListRecent`.
   - Its only tools are the memory tools for that one user: `MemorySearch`,
     `MemoryListRecent`, `MemorySave`, `MemoryForget` and
     `MemoryUpdateProfile`. It has no `Emit`, no edges, no `PublishFiles`, and
     no web, shell or MCP tools.
   - It runs in `auto`, because nobody is there to approve.
   - It runs for at most 30 minutes.

   The dreamer rewrites the profile, brings categories in line with the
   schema, merges duplicates, and deletes expired or replaced facts. Its
   supervisor ends before the next user's starts.
4. **Rebuild the index.** When a user's dream ends, Root rebuilds
   `index.sqlite` from `facts/` with the document-index build (`build_index`).
   That build writes a new file and renames it over the old one. It asks the
   gateway for embeddings the way a source build does (`root/sources.py`).
5. **Record the outcome.** A pass in which any user's dream failed is a failed
   pass. A dream that keeps failing therefore stops the schedule after three
   passes, and its error shows on the Chat server's **Memory** page.

### Live chats during a pass

- **A chat that opens while its user is being dreamed** makes Root stop that
  user's dream and skip the rebuild. The user stays out of date for the next
  pass. The worst left behind is a half-finished merge, or a profile the live
  agent then rewrites. The next dream redoes both from the facts.
- **Saves and deletions during a rebuild** do not race with it. The rebuild
  only reads `facts/` and writes `index.sqlite`. The live tools only write
  `facts/` and `profile.md`. A fact saved or changed during the build is
  missing from the index or fails the hash check (§4), so search reads it
  directly until the next dream. A fact deleted during the build is left out
  of it.

---

## 6. Forgetting and reset

- **One fact.** `MemoryForget`, or **Delete** in the editor, deletes its file.
- **One user.** **Forget user** in the editor ends that user's open
  conversations and stops their dream, then deletes their folder and their
  entry in `users.json`. Ending the conversations first keeps a live session
  from writing into a folder that is being deleted.
- **The project.** A project reset (`reset_project`) deletes
  `.semagentic/memory/` with the rest of the project's state.

---

## 7. Export and import

A full ZIP export, imported, restores a project's authoring state. Memory adds
to it:

| What | Exported |
|---|---|
| `memory_schema` | yes, in the workflow |
| The Chat server channel's memory settings: the switch, caps, embedding model and dream settings | yes, under `channels` |
| `.semagentic/memory/`: users, profiles, facts and indexes | never |

Import checks the memory settings with the same checks as the editor's request
and refuses a file whose settings fail them. The YAML export (`-l`) carries the
same settings.

---

## 8. Storage and process boundaries

```text
<project>/
    workflow.yaml               the interactive task's memory_schema (no user data)

<project>/.semagentic/
    channels/chat_server/
        config.json             memory settings (off by default)
    memory/                     written by root and the gateway; never mounted in a container
        users.json              account id -> user_id, email, chats
        <user_id>/
            profile.md
            facts/<fact_id>.md
            index.sqlite
```

End to end:

```text
Store's server: signs a note naming the logged-in account
  │  the page carries it as data-identity
  ▼
Chat server (chat_serv/app.py, chat_serv/store.py)
  │  checks the note; one identity per chat, on the visitors row
  │  GET /api/relay/messages: each "in" item carries account and email
  ▼
Relay (relay/plugins/chat_server.py)
  │  decodes account and email onto InboundMessage; refuses malformed ones
  ▼
Root (conversations.py, supervisor_process.py, services.py)
  │  memory on and an account present: account -> user_id in users.json
  │  binds user_id to the conversation's SupervisorProcess
  │  refuses a later message in it with a different identity
  │  records (chat_server, chat) -> user_id for passes an event starts
  │  register_gateway_session:
  │    • interactive task of a bound conversation -> memory grant for that user
  │    • dream task of that user's dream run      -> memory grant for that user
  │    • anything else                            -> no memory grant
  ▼
Gateway (worker.py, gateway/memory.py)
  │  describe: the memory tools
  │  memory_context: the # User memory section, with the schema and the
  │    framed profile (no account, no email)
  │  invoke: reads and writes only that user's folder
  ▼
Interactive task's sandbox (runtime/server.py)
  • adds the advertised memory tools to its allowed tools
  • fetches the # User memory section once per session, for the system prompt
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
- The bubble (`static/semagentic-chat.js`) reads `data-identity`, sends it on
  each request, and asks the visitor to reload when the note is refused.

### Relay (`relay/message.py`, `relay/plugins/chat_server.py`)

- `user_account` and `user_email` on `InboundMessage` (`to_wire`, `from_wire`).
- `chat_server_message` checks both (bounded length, no control characters)
  and refuses a message with a malformed one.

### Workflow and channel settings (`graph/spec.py`, `relay/spec.py`, `supervisor/channel_store.py`)

- `MemorySchemaSpec` on `NodeSpec.memory_schema`. `GraphSpec.problems` refuses
  a schema on a task that is not interactive.
- `memory_problems(graph)` in `supervisor/workspace.py`, beside
  `source_problems` and `channel_problems`: with memory on, an empty schema on
  the interactive task refuses Start server (`memory_schema_missing`).
- `MemoryConfig` on `ChannelSpec`, valid only for `chat_server`: `enabled`
  (default off), `embedding` (a model id, or empty for keyword search only),
  `max_profile_chars` (4,000), `max_facts` (200), and `dream` (`enabled`,
  `schedule`, `model`, `instructions`).
- `set_channel_memory(...)` in `channel_store.py`.
- Tool names: `MEMORY_SEARCH_TOOL`, `MEMORY_SAVE_TOOL`, `MEMORY_FORGET_TOOL`,
  `MEMORY_UPDATE_PROFILE_TOOL`, `MEMORY_LIST_RECENT_TOOL` (dream only), and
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
- `grant.py`: `MemoryGrant`, the one user's folder, schema and caps that root
  sends the gateway.
- In `index/store.py`, `build_index` leaves out a file that is deleted while
  the build reads it, instead of failing.

### Root

- On Chat server messages, resolve the account to a `user_id`, bind it to the
  `SupervisorProcess`, and refuse a later message with a different identity.
  Record `(chat_server, chat) → user_id`, and look it up on passes an event
  starts.
- In `RootServices.register_gateway_session`, give a memory grant only to the
  interactive task of a bound conversation, or to the dream task of that
  user's dream run.
- `root/dream.py`: the dream pass of §5, armed through `Scheduler` under its
  reserved name. One supervisor per user. Stop a user's dream when their chat
  opens. Rebuild the index after each user. Record the outcome.
- **Forget user** ends the user's conversations and dream before deleting the
  folder.
- `delete_project_files()` includes `memory/`.

### Gateway (`mcp/tools.py`, `gateway/memory.py`, `gateway/worker.py`)

- `MemoryGrant` on `SessionGrant`, set only through `register_session` on the
  control pipe.
- `gateway/memory.py`: `describe(grant)` (the tool schemas),
  `session_context(grant)` (the `# User memory` section: the schema, the
  framed profile, and how to use the tools), and `invoke(grant, name, input,
  post)` (the tools, against that user's folder only).
- `worker.py` advertises and serves them, answers the `memory_context` frame
  with `session_context`, and refuses a call from a session with no memory
  grant.

### Runtime (`runtime/server.py`)

- `start_session` adds the advertised memory tools to `cfg.allowed_tools`, as
  `_include_code_grant` does. It fetches the `# User memory` section once with
  `GatewayLink.memory_context` and passes it to `build_system_prompt`.
- `build_system_prompt` puts the task's system prompt first, then that
  section.

### Editor (`root/server.py`, `web/workflow.js`, `web/app.js`)

- Root requests: `get_channel` returns the memory settings, the embedding
  models from `known_models.yaml`, and whether their keys are present.
  `set_channel_memory`. `check_graph` and `start_server` include
  `memory_problems`. For the users list: `list_memory_users`,
  `get_user_memory`, `set_user_memory_profile`, `delete_user_memory_fact` and
  `forget_user_memory`.
- The interactive task's **Memory** tab (§2), with `memoryMark(task)` and
  `memoryFlag(task)` beside `sourcesMark`, `sourcesFlag` and
  `codeRegistrationMark`.
- On an interactive task's **Agent** tab, the memory tools show as fixed pills
  that are never written to `allowed_tools`. They are active when the channel
  is Chat server with memory on. Otherwise they are grayed out, with a tooltip
  saying where to turn memory on. Tasks that are not interactive do not show
  them.
- **Workflow > Channels > Chat server** gains an **Enable memory** switch, off
  by default. When it is on, the page shows **Channel** and **Memory**
  sub-tabs (`fileTabBar`). **Memory** holds the embedding model, the caps, the
  dream settings with the last pass's outcome and **Run now**, and the users
  list. For each user, the list shows the email, the profile (editable), the
  facts (searchable and deletable), and **Forget user**, which asks for
  confirmation. The last pass's outcome comes from `list_schedules`, under the
  dream's reserved name `:dream`.
- Replies to the users-list requests carry emails, profiles and facts, so they
  are unlogged and kept out of the transcript. So is a profile the page saves.
- Errors go through `errorText` and `ProtocolError.fromReply`.

---

## 10. Tests

- **Store and search** (`tests/test_memory_store.py`): front matter round
  trip, caps, `replaces_id`, forget deletes the file, ids outside the user's
  folder refused. Search drops a hit whose file changed or was deleted after
  the build, finds a file added after the build by keyword, and works with no
  index. A build survives a fact deleted while it runs.
- **Identity** (`tests/test_chat_server_identity.py`): a good note is
  accepted. A bad signature or an expired note is refused. Logging in, logging
  out and switching accounts each start a new chat. No note means an anonymous
  chat. `account` and `email` appear on relay items, and the relay refuses a
  malformed one.
- **Flow** (`tests/test_memory_flow.py`): memory lasts across ended
  conversations. A pass an event starts finds the user. Root refuses a message
  with a different identity. Anonymous chats get no memory, and other channels
  never do. Export and import round-trip the settings and carry no user data.
  Reset and **Forget user** delete the folder.
- **Dream** (`tests/test_memory_dream.py`): armed through the Scheduler under
  the reserved name. Picks only users whose index is out of date. Skips a user
  with an open conversation. Stops a user's dream when their chat opens.
  Rebuilds the index after each user. A failed dream fails the pass.
- **Security suite (§8.2)** (`tests/test_memory_isolation.py`): user A cannot
  reach user B's folder. A supervisor or sandbox cannot name a `user_id` or a
  path. A worker task gets no memory tools and is refused on a direct gateway
  call. The account and email never reach a prompt, a tool result or a mount.
  Each dream supervisor holds one user's grant and no egress or publish tool.
- **Rename**: the existing tests of a conversation's history, updated for
  `history.json`.
- `tests/test_process_boundaries.py`, `tests/test_error_codes.py` and
  `tests/test_messages_ui.js` still pass.

---

## 11. Documentation (part of the work)

1. **[semagentic-architecture.md](semagentic-architecture.md)**, with no
   section renumbered. The design is already in place in §1.2, §1.9, §1.10,
   §2.1, §3.4, §7.8 and §9.1. When the code lands:
   - remove the *not built* marks on §1.10 and §7.8, and the memory row in
     §9.1;
   - add the isolation tests to §8.2.
2. **[users.md](../user/users.md)**: a **Memory** section covering how to turn
   it on, the **Memory** tab, the signed note for the store's developer,
   anonymous visitors, the memory tools under **Actions allowed**, the users
   list, **Forget user**, and dreaming. Links to it from **Chat server**,
   **Actions allowed**, **The project file** and **Project files on disk**.
   "History" where it means a conversation's messages.
3. **[designs.md](designs.md)**: the mechanisms as built: `memory_schema` and
   `memory_problems`, Root's per-supervisor binding, the memory grant on
   `SessionGrant`, the gateway's file writes, search and its hash check, the
   dream pass on the Scheduler, the runtime's prompt and tools, and the editor
   requests and marks. "History" where it means a conversation's messages.
4. **[chat-server.md](chat-server.md)**: the identity secret and note,
   `data-identity`, one identity per chat, and the new fields on
   `GET /api/relay/messages`.
5. **[relay.md](relay.md)**: "history" where it means a conversation's
   messages.
