# Semagentic public API

**The first stable API is v1.0.0.** This catalog tracks the production
API during development. Releases in the 0.x series may introduce breaking
changes, including between minor versions. Record those changes here
so admins can assess their impact before upgrading.

Starting with v1.0.0, an admin must be able to upgrade within a major
version, for example from v1.2.0 to v1.3.0, without breaking an existing
deployment or having to retest everything. Semagentic maintainers own
that compatibility check.

A change is breaking if it makes a working deployment fail, requires the
admin to change it, or alters behavior the deployment relies on. This
includes silent changes to defaults, permissions, routing, timing, data
retention and recovery. A new opt-in feature is compatible when existing
deployments continue to work unchanged.

The scope includes deployment automation, saved workflows and data, task
code, monitoring and website integrations. Editor presentation, isolated
task tests, demos, build tools and private process protocols carry no
independent compatibility promise. A change to any of them still matters
if it affects what runs in production.

- [Commands and configuration](#commands-and-configuration)
- [Workflow YAML](#workflow-yaml)
- [Task interfaces](#task-interfaces)
- [Project exchange](#project-exchange)
- [Admin protocol](#admin-protocol)
- [Admin operations](#admin-operations)
- [Admin events](#admin-events)
- [Chat server](#chat-server)
- [Visitor API](#visitor-api)
- [Relay API](#relay-api)
- [Compatibility checks](#compatibility-checks)

In signatures, `?` marks an optional field, `=` gives its default, `[]`
denotes a list and braces enclose object fields. Names and enum values are
case-sensitive unless stated otherwise. Times described as timestamps are
Unix seconds. Treat opaque identifiers as strings unless a type is given.

| Version boundary | Value | Compatibility check |
| --- | --- | --- |
| Python package `semagentic` | [`__version__`](../../semagentic/__init__.py) | Wheel and release images ship together. |
| Chat protocol | `CHAT_PROTOCOL_VERSION = __version__` | Built-in and external hosting require a matching major version. |
| `semagentic.workflow` | Full `__version__` string | The major number must match Semagentic, including in execution snapshots and project files. |
| `semagentic.project` | Full `__version__` string in both YAML and ZIP | The project and its embedded workflow must each match Semagentic's major version. |
| Task message | `semagentic.envelope/1` | Exact `marker` on disk. |

Workflow files, project manifests and chat use the same version rule.
Writers emit the running release's full `MAJOR.MINOR.PATCH` string,
including any prerelease or build suffix, without the Git tag's `v`.
Readers compare only the major number. For example, Semagentic `1.2.0`
accepts `1.0.4` and `1.3.0` and rejects `2.0.0`. The rule applies during
0.x development even though the API can still change.

**Breaking change during 0.x development.** Numeric file versions are
rejected. See [updating an existing deployment](../user/users.md#updating).

## Commands and configuration

The [supported host](../user/users.md#requirements) has Python 3.10+
and a Docker-compatible runtime for Linux containers. Supported platforms
are Linux on x86-64 or arm64, Apple silicon macOS and Windows through
WSL 2. `serve` downloads the release images. Existing containers keep
their original images.

The [console entry point](../../pyproject.toml) and
[`python -m semagentic`](../../semagentic/root/server.py) take the same
arguments. Optional `DIR` defaults to the current directory. Diagnostics
and the editor URL go to stderr.
Exit status is 0 for success, 1 for a handled application error, 2 for
argument errors or a fatal session failure.

| Invocation | Effect |
| --- | --- |
| `semagentic init DIR` | Create a project. Refuse to overwrite a non-project's `workflow.yaml`. **Deletes everything inside an existing project** (identified by `.semagentic/instance.json`), including unrelated files, and assigns a new instance ID. |
| `semagentic init DIR --from FILE` | Import a [project export](#project-exchange). Replaces managed project data, preserving an existing instance ID and unrelated files. |
| `semagentic export [DIR] --to FILE` | Write a ZIP, appending `.zip` if needed. Creates parent folders and replaces an existing destination. |
| `semagentic export [DIR] --to FILE --light` | Alias `-l`. Write configuration only, appending `.yaml` unless the suffix is `.yaml` or `.yml`. |
| `semagentic serve [DIR]` | Lock one project, start the editor and print `http://HOST:PORT/?token=TOKEN`. Closing the editor leaves the server running. Stop with Ctrl-C, SIGTERM or interactive `q` when offered. |

| `serve` option | Contract |
| --- | --- |
| `--listen ADDRESS` | Loopback `host[:port]`, optionally prefixed with `tcp://`. Bracket IPv6. Port 0 requests an ephemeral port. Default is `127.0.0.1` and the remembered port (initially 8080), selecting a free port if busy. |
| `--allow-origin ORIGIN` | Repeatable additional HTTP(S) origin, compared by scheme, host and port. |
| `--token-file FILE` | Fixed editor token matching `[A-Za-z0-9._~-]{32,}`. Otherwise generated on each launch. |
| `--passphrase-file FILE` | Unlock a passphrase-taking credential store at launch and on restart. |
| `--start` | Resume only if recorded running at shutdown, subject to startup checks and saved Bash confirmations. Explicit stop clears this state. |
| `--status-file FILE` | Write JSON at startup and every 5 seconds by atomic replacement, remove on orderly exit. |

Both credential files take one nonempty UTF-8 line with trailing CR/LF
stripped. On POSIX, group and other permission bits must be zero.
The [status file](../../semagentic/root/unattended.py) has `version` (string),
`updated` (timestamp), `server_running` and `workflow_running` (the same
boolean for the workflow), `input` (channel or empty), `conversations_running`
(integer) and `next_schedule` (timestamp or null).

### Project settings and models

[`system/settings.yaml`](../../semagentic/system_settings.py) is a mapping.
Missing, null or unknown fields leave defaults in effect. The table covers
the settings that affect deployment.

| Field | Default | Meaning |
| --- | --- | --- |
| `log_path` | `logs` | Absolute or relative to `.semagentic/`, with home expansion. |
| `channel_message_max_chars` | 8000 | Positive integer inbound message limit. |
| `audit_mode` | false | Write per-execution JSON Lines audit logs. Conversation History is independent. |
| `history_policy` | `compaction` | `compaction` or `default`. Aliases `auto` and `off` respectively. The editor copies this to task configuration on workflow save. |
| `egress_proxy_url` | empty string | Empty selects the managed proxy. An external proxy disables the managed network and workflow host allowlist. Restart `serve` to switch. |

Audit settings apply when a conversation starts or resumes and when a
scheduled run starts. Logs use `<log_path>/<conversation-id>_log.jsonl`.
When trimming history, audit mode keeps the removed conversation's files
on disk. The managed proxy logs connections to
`.semagentic/logs/proxy/access.log` in either mode.

[`system/known_models.yaml`](../../semagentic/supervisor/models.py) holds
`models: [...]`. Entries use nonempty `provider` and `model` strings and
optional `label` (defaults to ID). IDs resolve before labels. A known model's
context window affects the history budget. A hand-entered ID can run
without a catalog entry.

| Entry | Deployment fields |
| --- | --- |
| No `kind` | Positive integers `context_window`, `max_output_tokens`, `default_output_tokens`. Optional `thinking`, `supports_temperature` (boolean). |
| `kind: embedding` | A supported provider-qualified ID for indexing. |
| `kind: unlisted` | Capabilities for an ID typed manually. |
| `thinking` | `{mode, can_disable, supports_budget, levels?, default_level?, off_mode?}`. Mode `adaptive` or `manual`, two booleans, ordered level strings and optional member as default. Off mode `disabled` or `between_tools`. Null clears inherited controls. |

| [Model prefix](../../semagentic/runtime/providers/__init__.py) | Provider | [Default base URL](../../semagentic/constants.py) |
| --- | --- | --- |
| `claude-` | Anthropic | `https://api.anthropic.com` |
| `gemini-` | Google | `https://generativelanguage.googleapis.com/v1` |
| `accounts/` | Fireworks | `https://api.fireworks.ai/inference/v1` |
| `mistral/` | Mistral | `https://api.mistral.ai/v1` |
| `gpt-`, `o1-`, `o3`, `o4-`, `oai/` | OpenAI | `https://api.openai.com/v1` |
| `vllm/` | OpenAI-compatible | `http://localhost:8000/v1` |
| `ollama/` and unmatched IDs | Ollama | `http://localhost:11434` |

For text models, OpenAI-compatible tasks (including OpenAI) and Ollama
can override `base_url`. The former use `/responses`, the latter
`/api/chat`. Semagentic strips `ollama/`, `oai/`, `vllm/` and `mistral/`
before sending the ID to the provider.

### Credential names

[Secret names](../../semagentic/secrets.py) identify entries in the
OS user's shared store. The CLI does not read these from shell variables.
Changing or clearing them affects every project under that account.
Project reset, init and export leave the store intact.

| Group | Names |
| --- | --- |
| Models | `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `FIREWORKS_API_KEY`, `MISTRAL_API_KEY` |
| Tools | `PARALLEL_API_KEY`, `TAVILY_API_KEY`, `BRAVE_SEARCH_API_KEY` |
| Channels | `TELEGRAM_BOT_TOKEN`, `DISCORD_BOT_TOKEN`, `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `CHAT_SERVER_TOKEN` |
| Custom | `[A-Z][A-Z0-9_]{0,47}`, excluding built-ins. Alternate channel names append `_` and one or more uppercase letters, digits or underscores to the corresponding role, within 48 characters. |

## Workflow YAML

The [reader and writer](../../semagentic/graph/workflow_config.py) use a
UTF-8 YAML mapping at `workflow.yaml`. This example uses Semagentic
`1.2.0`. When writing a workflow by hand, use your release's full version.

```yaml
format: semagentic.workflow
version: "1.2.0"
defaults:
  allowed_tools: [Emit]
settings:
  input: chat_server
nodes:
  - name: concierge
    kind: agent
    can_interact: true
    prompt: "Answer the visitor using Emit on output."
edges: []
```

| Top-level field | Type and default |
| --- | --- |
| `format` | Required string `semagentic.workflow`. |
| `version` | Required full Semagentic version string. A missing, malformed or incompatible value raises `graph.workflow_config.unsupported_workflow_version_expected`. |
| `defaults` | Agent configuration mapping, default `{}`. |
| `settings` | Workflow settings mapping, default `{}`. |
| `nodes` | List of task mappings, default `[]`. Saved in task-name order. |
| `edges` | List of connection mappings, default `[]`. |

An empty graph is a valid draft. Loading, saving and running have separate
checks. For example, saving can preserve an unfinished agent prompt,
while running requires a nonblank one. Unrecognized top-level fields
are discarded on serialization. Execution snapshots have private fields
such as `code_tasks`.

### Workflow settings

| [Field](../../semagentic/graph/workflow_settings.py) | Default | Accepted values and effect |
| --- | --- | --- |
| `name` | empty | Trimmed string. |
| `input` | `chat_server` | Channel name. Available channels are `chat_server`, `telegram`, `discord`, `slack`. |
| `max_parallel` | 4 | Integer, clamped to at least 1. Concurrent tasks per pass, at most one turn per task at once. |
| `idle_timeout_minutes` | 5 | Whole number 1–60 before suspension. |
| `suspended_timeout_minutes` | 90 | Whole number 60–300 in suspension before ending. |
| `max_saved_conversations` | 64 | Whole number 1–256. Trim least recently active suspended or ended records first. |
| `egress_allowlist` | `[]` | Additional host patterns for managed egress. Lowercase, strip scheme, port and path, omit blanks. ASCII labels up to 63 characters, 253 total, `*` and `?` wildcards. A plain host also covers its `www.` form. |

[Managed egress](../../semagentic/egress.py) always includes
`api.anthropic.com`, `api.openai.com`, `api.parallel.ai`, `api.tavily.com`
and `api.search.brave.com`, plus required model hosts. An empty workflow
list adds no hosts. `*.example.com` excludes the bare domain. With managed
egress each task run has an isolated network. Direct connections through
Docker host aliases are blocked. Gateway calls to localhost or literal
loopback addresses bypass the proxy. Include external MCP hosts in the
allowlist before reviewing their tools.

### Nodes and edges

| [Node field](../../semagentic/graph/spec.py) | Type, default and constraints |
| --- | --- |
| `name` | Required unique task identifier. Task, port, schedule and source names match `[a-z0-9][a-z0-9_-]{0,63}`. |
| `kind` | `agent` (default) or `function`. |
| `description` | String, empty by default. |
| `prompt` | Inline string, empty by default. Required for a runnable agent. `prompt_file` is rejected. |
| `entrypoint` | Empty by default. Function tasks require `path/to/module.py:callable`, relative to the task workspace. |
| `config` | Agent overrides, default `{}`. |
| `can_interact` | Boolean, false. Opens `input` and `output` for the visitor. |
| `voice` | Optional mapping with only `voice_name` and `prompt` strings, both default empty. Voice is selected by the agent's own `config.model` prefix `gpt-live-` or `gemini-3.8-live`. Requires interaction, built-in chat and at most one outgoing edge. |
| `memory_instructions` | Text, empty by default. Only interactive tasks can supply nonblank instructions. Memory is enabled on the channel. |
| `memory_schema` | Accepted input converted to instructions. Optional single-line string lists `profile_sections`, `fact_categories` and text `capture_rules`, `exclusions`. Cannot combine substantive values with nonblank instructions. |
| `sources` | List of `{name, index?}`, default `[]`. Names unique within a task. Absent/null index means files only, `{}` keyword index, `{embedding: ID}` adds vector search. |
| `code` | Optional [agent code bundle](#agent-code-bundles). |
| `schedules` | List of zero or one [schedule](#schedules), default `[]`. Nonempty `settings.schedules` is rejected. |
| `uses_files_from` | List of other publishing task names, default `[]`. Grants read-only access to published files. |
| `listens_to` | List of `<other-task>:finish_turn` strings, default `[]`. Subscribes independently of file access. |

Each edge is `{name, from, to}`, all three required. For example,
`{name: question, from: concierge, to: researcher}` connects the
`question` port on both tasks. Endpoints are existing task names without
a port suffix. Duplicate triples are invalid. Shared port names allow
fan-out and shared queues. Feedback edges are allowed. Ports are derived.
An interactive task cannot have a wired input called `input` or a wired
output called `output`. Conversation tasks require an interactive task,
and channel routing requires exactly one open input.

A visitor message, schedule or event can start work. Otherwise a task
waits for every wired input, consuming one message per occupied port per
turn. A task with no inputs can start once per pass. The pass ends when
no task is running or ready. Queued inputs can survive to the next pass
in that conversation.

### Agent configuration

[Settable fields](../../semagentic/config.py) resolve in order from
built-in defaults through workflow `defaults`, node `config` and run
overrides. Later values replace earlier ones, including lists. Unrecognized
keys and host-owned paths, rendering and model capabilities cannot override
the runtime configuration.

| Field | Default | Type or interpretation |
| --- | --- | --- |
| `model` | `gpt-5.6-luna` | Model ID or known label. |
| `base_url` | null | Provider endpoint string. |
| `max_tokens` | 32768 | Integer reply budget. |
| `thinking_budget` | null | Integer reasoning budget, 0 requests off where supported. |
| `thinking_level` | null | Provider-supported level string. Mutually exclusive with a numeric `thinking_budget`. |
| `temperature` | null | Number where supported. |
| `max_iterations` | 200 | Integer limit on model iterations. |
| `context_management` | `compaction` | `compaction` or `default`, with the same aliases as `history_policy`. |
| `max_history_messages` | 80 | Integer message budget. |
| `max_history_chars` | null | Integer character budget, derived for known models when unset. |
| `context_overflow_retries` | 2 | Integer retry count. |
| `stream_chunk_timeout_secs` | 120 | Integer stream timeout in seconds. |
| `allowed_tools` | null | String list. Null selects the default tools below. An explicit empty list selects none of them. |
| `disallowed_tools` | null | String list, removes grants. |

[Default tools](../../semagentic/supervisor/session.py) are `Emit`,
`DocumentSearch`, `ReadFiles`, `ListFiles`, `Glob`, `Grep`, `TodoWrite`,
`WebSearch` and `WebFetch`. An agent with outputs must allow `Emit`.
Indexed sources require `DocumentSearch`. Publication requires an explicit
`PublishFiles` grant on the agent itself. Code registrations, visitor
memory and remote MCP tools have additional grant rules below.

### Schedules

A schedule takes a workflow-unique `name`, `repeat` and IANA `timezone`.
Optional fields are `every` (integer 1–10, default 1), `message` (string,
default empty) and `enabled` (boolean, default true). Use `starting`
(ISO date) exactly when `every > 1`. Use quoted `"HH:MM"` local time for
`at`. The reader also normalizes one-digit hours and minutes since midnight
(0–1439). Quote the key `"on"` to keep YAML from interpreting it as a
boolean. `cron` is rejected.

| `repeat` | `every` | Required `at` | Required `"on"` |
| --- | --- | --- | --- |
| `quarter-hour` | 1 | Omit | Omit |
| `hour` | 1–10 | Only when `every > 1` | Omit |
| `day` | 1–10 | Yes | Omit |
| `weekday` | 1 | Yes | Omit |
| `week` | 1–10 | Yes | Weekday name, Monday through Sunday, case-insensitive |
| `month` | 1–10 | Yes | Integer 1–28 |

A scheduled task has no incoming edges. Its entire connected component
in either direction is a background chain, even for a disabled schedule.
It can have no interactive task or second scheduled task. Background
tasks cannot read published files or subscribe to events within their
own chain. Only conversation tasks receive event turns.

The [scheduler](../../semagentic/root/scheduler.py) starts a fresh run,
skips overlapping occurrences of the same chain and pauses after three
consecutive failures or timeouts. On restart a previously armed schedule
can catch up once if due in the last hour. Older occurrences are missed.
New or re-enabled schedules count from startup.
Scheduled runs have a one-hour limit. The task receives the schedule
name and local start time (ISO 8601 to the minute with UTC offset),
then a blank line and the trimmed `message` if supplied.

[Recurrence](../../semagentic/root/recurrence.py) follows local wall time.
Quarter hours start at minute 00, 15, 30 or 45. Single hours start at 00.
Count weeks from Monday. Skip nonexistent local times and run repeated
times once at their first occurrence.

## Task interfaces

Each task runs in its own [Linux container](../../Dockerfile) with Python
3.12 and its standard library. The root filesystem is read-only. The task
can write to its workspace and `/tmp`. Shell commands run with the task's
mounts and network access. Model and service credentials stay outside the
container. The gateway uses them on the task's behalf.

### Function tasks and messages

A [function task](../../semagentic/runtime/nodes.py) loads its Python file
from its own workspace and calls `callable(inputs)` synchronously. The one
argument maps input port names to lists of `{id, node, port, content_type,
text}` messages. `node` and `port` identify the sender. Return one of the
following shapes.

| Return | Delivery |
| --- | --- |
| `None` | No output. |
| Mapping from output port to value | Emit each value on its named port. Unknown ports fail. A list sends each element separately. |
| Other value | Allowed only for a single output port. Lists have the same multiple-message behavior. |

Strings produce `text/plain`. Other items use `application/json`.
To send one JSON object use a port mapping such as
`return {"answer": {"total": 3}}`. A module load failure, missing callable
or raised exception fails the turn.

The [task workspace](../../semagentic/graph/layout.py) is `/workspace`.
It contains `spec/node.json` (derived ports, no code bundle),
`spec/prompt.md`, `spec/workflow.json`, `scratch/`, `inbox/<port>/` and
`outbox/<port>/`. File tools reserve `spec/` against writes. The supervisor
refreshes the mailboxes between turns. The
[envelope](../../semagentic/graph/envelope.py) file name is
`<seq padded to at least four digits>-<id>.json`.

| Envelope field | Meaning |
| --- | --- |
| `marker`, `id`, `seq`, `created_at` | `semagentic.envelope/1`, message identifier, integer sequence, UTC ISO time with `Z`. |
| `from` | `{node, port}`. |
| `content_type`, `text?`, `file?` | Media type (default `text/plain`), inline text or sibling payload file. Inline text wins. |
| `meta?`, `attachments?`, `media?` | Metadata object, list of outgoing paths/references, list of delivered image descriptors. |

[Mailbox collection](../../semagentic/graph/mailbox.py) also wraps
non-hidden regular files left on declared outbox ports as file messages.
It skips links and files already referenced by envelopes.

### Agent code bundles

[`code`](../../semagentic/graph/task_code.py) is agent-only. Unknown bundle,
registration and input fields are rejected.

| Field | Contract |
| --- | --- |
| `folder` | Required visible folder name, 1–128 characters. |
| `files` | Required mapping of 1–128 relative `.py` or `.md` paths to UTF-8 text. Up to 16 components and 512 KiB total after LF normalization. Python must compile. |
| `entrypoint` | Uploaded Python file path. Leave empty with no tools to retain unregistered files. |
| `description` | Optional text, at most 500 characters. |
| `tools` | 1–32 registrations with an entrypoint, otherwise empty. Generated descriptors together fit 128 KiB of serialized JSON. |

Use slash-separated paths. Like the folder, each component must be trimmed,
nonempty, at most 128 characters and cannot start or end with a dot or
contain control characters, backslash, colon, asterisk, question mark,
double quote, angle brackets or vertical bar.

Each registration requires a Python `function` identifier and nonblank
`description`. Optional unique `name` defaults to the function name and
matches `[A-Za-z_][A-Za-z0-9_-]{0,47}`. Optional `inputs` is a list of
`{name, type, description?, required=true}`. Names are unique Python
parameter identifiers, excluding keywords. Types are `string`, `integer`,
`number`, `boolean`, `array` or `object`. Extra arguments fail validation.

The [runtime](../../semagentic/runtime/code_server.py) mounts registered
code read-only at `/code`. Registration adds the `CodeTool` grant and
exposes `CodeTool__<name>`. Default `callStyle: keywords` invokes
`function(**arguments)`. Use `dictionary` for `function(arguments)`.
Return text or a JSON-serializable value. Dictionaries also supply
`structuredContent`. Optional `outputSchema` must declare an object.
The runtime checks types, enum, required and additional fields, properties
and array items. A validation failure is a tool error.

[Code tools](../../semagentic/runtime/code_tool.py) run with the task
workspace as the current directory. Only `PATH` and HTTP(S) proxy variables
are passed from the environment. Calls time out after 30 seconds. Requests
and replies must each fit in 256 KiB. Text shown to the model is truncated
after 24000 characters.

### Tool calls

These are the names used in tool grants and the model's argument object.
[Workspace tools](../../semagentic/runtime/tools/) use paths in the task's
mounts. [Gateway tools](../../semagentic/gateway/) additionally require
the corresponding service, credentials or data grant.

| Tool | Arguments | Effect or result |
| --- | --- | --- |
| `Emit` | `port, content, content_type="text/plain", attachments?[]` | Send on a declared output. Ends the typed turn after calls in that response. |
| `ReadFiles` | `path, offset?, limit?` | Text (one-based line offset and line count) or image. File limits 100 MiB text, 5 MiB image. |
| `WriteFiles` | `path, content` | Write text, replacing existing contents. |
| `Edit` | `path, old_string, new_string, replace_all=false` | Replace a unique exact match or all matches. |
| `ListFiles` | `path="."` | Directory listing. |
| `Glob` | `pattern, path?` | Matching paths. |
| `Grep` | `pattern, path?, glob?, -i?, output_mode?` | Regex search. Modes `files_with_matches` (default), `content`, `count`. |
| `Bash` | `command, timeout=120, shell="auto"` | Execute in the sandbox. Timeout in seconds. Shell choices `auto`, `bash`, `sh`, `powershell`, `cmd` subject to availability. |
| `TodoWrite` | `todos: [{content, status}]` | Replace the list. Status `pending`, `in_progress` or `completed`. |
| `PublishFiles` | `path` | Stage a file under its basename in `/publish`, replacing a same-named file. |
| `WebSearch` | `query, max_results=5, engine="auto"` | Up to 10 results. Engines `auto`, `parallel`, `brave`, `tavily`. |
| `WebFetch` | `url, max_bytes=102400` | Fetch HTTP(S) text, capped at 2 MiB. |
| `DocumentSearch` | `query, folder?, max_results=5` | Search one or all granted indexes, up to 10 passages with paths and line ranges. |
| `MemorySearch` | `query, max_results=5` | Up to 20 facts for the bound visitor. |
| `MemorySave` | `text, category, tags?[], occurred_at?, valid_until?, replaces_id?` | Save or replace a fact. Text up to 2000 characters, category 100, up to 10 tags of 50 characters. Dates/times use ISO 8601. |
| `MemoryForget` | `id` | Delete one fact. Profile and transcripts remain. |
| `MemoryUpdateProfile` | `profile` | Replace the complete profile within its configured limit. |
| `MemoryListRecent` | `offset=0, limit=50` | Compaction only. Most recently changed facts first, up to 100 per page. |

`Emit` accepts up to 10 [images](../../semagentic/graph/media.py), each
at most 10 MiB, PNG/JPEG/WebP/GIF. List workspace paths or authorized
`media:<64 lowercase hex digits>` references. Markdown alone does not
attach a file. Matching paths in the text become references. A delivered
image is `{id, content_type, size, alt}`, with byte size and SHA-256 ID.
The supervisor can omit invalid attachments with a warning.

On a successful pass, each changed publisher replaces its own current
version. Readers see `/published/<task>/current/`. Concurrent writes
are last-publisher-wins. A failed task prevents publication for that pass.
After successful publication, each task that ran raises one `finish_turn`
even if files were unchanged. Listeners in eligible chats on the active
channel receive source, event and time. Event-triggered and compaction
passes produce no further completion events.

## Project exchange

[Project files](../../semagentic/root/project_file.py) use these keys only.
The `.zip` suffix selects the archive reader. Other paths use standalone
YAML. Both readers validate the manifest and embedded workflow before
initializing the project.

| Field | Value |
| --- | --- |
| `format`, `version` | Required `semagentic.project` and full Semagentic version string. A missing, malformed or incompatible version raises `root.project_file.unsupported_project_file_version`. |
| `workflow` | Required complete workflow document, including its own format and version. |
| `channels` | Optional mapping from channel name to settings. Export writes the selected channel. |
| `mcp_servers` | Optional mapping from server name to settings, without a nested `name`. |

Light YAML exports omit documents, code bundles and the associated explicit
`CodeTool` grants. A ZIP contains `project.yaml`, `code/<task>/<path>`
and `docs/<task>/<source>/<path>`. In this manifest only, `code.files`
is a **list of paths**. Import restores the text mapping. Entries must be
unique, relative and regular files or directories. Repeated, missing or
unexpected files and traversal paths fail. Document files follow the
[source API](#documents-and-indexes) path and size rules.

Exports omit system settings, local model catalogs, credentials, channel
token overrides, admitted senders, invitations, sharing setup, MCP
approvals, generated indexes, histories, published state and visitor data.
Secret names attached to MCP servers travel with the configuration.
Rebuild indexes and review tools on the destination.

### Channel and memory settings

| [Channel field](../../semagentic/relay/spec.py) | Contract |
| --- | --- |
| `admission` | Required in each manifest channel. `invited` checks the sender allowlist, `anyone` accepts any sender. Fresh Telegram defaults to invited, Discord, Slack and Chat server to anyone. |
| `rendering` | `static` (default) or `html`. External Chat server requires static. |
| `max_open_chats` | Integer 1–1000, default 100. Stored 0 reads as 100. |
| `builtin` | Boolean. True only for `chat_server`. A fresh Chat server uses built-in hosting. An imported channel entry omitting this flag defaults to false. |
| `service_url` | External Chat server base URL. Non-loopback HTTPS on port 443, at most 2048 characters, no whitespace, user info, query or fragment. Trailing slashes removed. |
| `memory` | Chat server only. Settings below. |

| Memory field | Default | Constraint |
| --- | --- | --- |
| `enabled` | false | Boolean. Requires verified identity and interactive task memory instructions when enabled. |
| `consent_message` | Built-in visitor prompt | Plain text up to 2000 characters. Surrounding whitespace is trimmed. Missing or blank uses the default. Only overrides are exported. |
| `embedding` | empty | Supported embedding model ID or keyword-only search. |
| `max_profile_chars` | 4000 | Integer 500–20000. |
| `max_facts` | 200 | Integer 10–100000. |
| `compaction.schedule` | Daily at 03:00 UTC | Schedule timing fields only, `repeat`, `timezone`, `every`, `on`, `at`, `starting`. |
| `compaction.model` | empty | Defaults to the interactive task model. |
| `compaction.instructions` | empty | Text up to 8000 characters. |

The reader accepts `dream` in place of `compaction` and a legacy boolean
`compaction.enabled`. Memory activation controls compaction. A visitor's
ordinary memory grant is limited to the interactive task. Built-in and
external accounts have separate identities. Ending a chat preserves memory.

**Breaking change for memory-enabled deployments.** A verified sign-in
alone no longer grants memory. Upgrade the chat server and client together
with the relay. Existing visitors choose before their next chat. Saved
profiles and facts stay on disk. Until the visitor opts in to the current
message, the workflow cannot read or write them or run compaction for that
visitor. Project exports exclude choices and consent revisions.

### Remote MCP servers

A [server definition](../../semagentic/mcp/spec.py) uses a name matching
`[a-z0-9][a-z0-9-]{0,23}` and required ASCII `url` (up to 2048 characters,
HTTPS or loopback HTTP, no credentials or fragment). Optional `secret`
names a custom credential. It is sent as a bearer token unless one of
`header` or `query` is specified. Both require a secret and are mutually
exclusive. Header names allow ASCII letters, digits and hyphens, 1–64
characters. Reserved names are `Accept`, `Connection`, `Content-Length`,
`Content-Type`, `Host`, `MCP-Protocol-Version`, `MCP-Session-Id`,
`Proxy-Authorization`, `Transfer-Encoding` and `User-Agent`, ignoring case.
Query parameter names also allow underscores and dots and must be absent
from the URL.

The [client](../../semagentic/mcp/client.py) uses HTTP POST JSON-RPC 2.0,
accepts JSON or server-sent events and negotiates `2025-06-18` or
`2025-03-26`. Methods include `initialize`, `notifications/initialized`,
`tools/list`, `tools/call` and `resources/read`. Limits are 20 list pages,
256 tools and 16 MiB per reply. Offered names are
`mcp__<server>__<tool>` with ASCII letters, digits, underscores or hyphens,
64 characters total. Descriptions are limited to 4096 characters and
serialized input schemas to 16384. Approval covers names, descriptions,
schemas and supported UI metadata. Changes detected at first use in a
session require fresh review. Each task needs the individual tool grant.

## Admin protocol

The [editor listener](../../semagentic/supervisor/transport.py) serves one
project. A production admin client can manage the saved project, control
the running workflow and monitor jobs. A new admin connection displaces
the previous connection. Detaching leaves the workflow running.
Use `list_jobs` to recover the current state on reconnect.

| Transport or route | Contract |
| --- | --- |
| `GET /`, `GET /index.html` | Editor HTML. The printed `?token=TOKEN` supplies the WebSocket credential. Static assets do not require it. |
| `WS /?token=TOKEN` | Editor admin connection. One JSON object per text message, 16 MiB incoming WebSocket limit. Wrong token or forbidden Origin returns HTTP 403. |
| TCP on the same loopback listener | One UTF-8 JSON object per line, same admin methods. **No WebSocket token or Origin check on this transport.** Access to the raw port conveys admin access. |
| `/chat/…` | Separate built-in visitor routing. Visitor hosts cannot load editor assets or attach an admin WebSocket. |

The WebSocket accepts an absent Origin, local HTTP origins
(`localhost`, `127.0.0.1`, `[::1]`, any port) and configured
`--allow-origin` entries, excluding the visitor host. The editor uses
`ws` for HTTP and `wss` behind HTTPS. The browser makes admin calls
over this socket. There is no separate REST route for each method.

### Request and reply frames

Send `{id, method, params?, unlogged?}`. Choose an ID unique among
outstanding requests. `params` defaults to an empty object. Root assigns
a project-wide integer `rid` for tracing. Match replies by the client
`id`. For example, the following two lines show a request and one possible
reply.

```jsonl
{"id":7,"method":"needs_unlock","params":{}}
{"id":7,"rid":42,"type":"result","ok":true,"result":{"needed":false},"now":"2026-12-01T12:00:00.000000"}
```

| Frame | Fields and behavior |
| --- | --- |
| Success | `{type:"result", id, rid, now, ok:true, result}`. Result shape depends on the method. |
| Failure | `{type:"result", id, rid, now, ok:false, code, error, fatal?, problems?, problem_details?}`. A decode failure can have null `rid` and no `id`. Fatal errors end the session. |
| Stream | `{type:"event", id?, rid, event}`. Zero or more events can precede the terminal result. Unsolicited updates can interleave. |
| Logging | `unlogged:true` suppresses logging of that frame. Set it on sensitive requests. It does not change authorization or guarantee exclusion from replay. |

`now` is UTC `YYYY-MM-DDTHH:MM:SS.ffffff`. [Audit entries](../../semagentic/logger.py)
are JSON Lines with `{time, status, from, to, message, tag?}`. Status is
`send`, `receive` or `fatal`. A fatal entry can have `message.rid = null`.
Treat logged content and admin transcripts as private.

Use `code` for decisions. `error` is display text. Unknown methods return
`dispatcher.unknown_method`. Invalid JSON uses
`supervisor.transport.invalid_json`. Startup validation can return
`workflow.refused` with parallel `problems` (strings) and `problem_details`
(`{code, params, text}`, string-valued parameters, empty code for plain
text). A successful graph check or save can also report problems.

| Problem category | [Structured codes](../../semagentic/graph/spec.py) |
| --- | --- |
| Task | `task_name_invalid`, `prompt_missing`, `entrypoint_missing`, `entrypoint_no_callable`, `emit_not_allowed`, `emit_withheld`, `source_search_not_allowed` |
| Graph | `connection_duplicate`, `connection_name_invalid`, `connection_no_task`, `port_clash`, `no_interactive_task`, `input_not_open` |
| Schedules | `schedule_name_duplicate`, `schedule_too_many`, `scheduled_has_senders`, `scheduled_tasks_connected`, `scheduled_interactive`, `interactive_in_scheduled_run` |
| Publications and events | `files_no_task`, `files_own`, `files_not_published`, `files_within_run`, `listens_no_task`, `listens_own_event`, `listens_unknown_event`, `listens_within_run` |
| Voice and memory | `voice_not_interactive`, `voice_not_local`, `voice_too_many_workers`, `voice_external`, `voice_input`, `memory_instructions_not_interactive`, `memory_instructions_missing` |
| Startup and sources | `source_missing`, `source_index_not_built`, `bash_unconfirmed`, `mcp_unapproved` |

## Admin operations

The production operations below are served by the [root handlers](../../semagentic/root/server.py)
and the [dispatcher](../../semagentic/supervisor/dispatcher.py) reachable
through `serve`. The middle column lists fields inside `params`.
A dash means no fields. The last column describes the value of `result`.

### Settings and credentials

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `attach` | — | Identify the deployment by `semagentic_version, project, home, system_settings`. Use `list_jobs` for production state. Editor replay fields are outside this contract. |
| `get_system_settings` | — | [System settings](#project-settings-and-models) with resolved message limit, history policy and read-only `secrets_stored` flag. |
| `save_system_settings` | `settings` | Merge known writable keys, save and return settings. |
| `needs_unlock` | — | `{needed}` boolean for the gateway or relay. |
| `unlock` | `passphrase` | `{unlocked:true}`. Unlock gateway and relay. |
| `secrets_status` | — | `{groups:[{label, fields}], takes_passphrase, has_stored}`. |
| `get_secrets` | — | Direct name-to-value mapping including actual stored secrets. Unlock first. |
| `set_secrets` | `values, passphrase?` | **Replace the complete shared set. Blank or omitted secrets are deleted.** An encrypted store requires a nonempty passphrase and is recreated under it. Returns system settings. |

### Workflow authoring and lifecycle

The [authored graph](../../semagentic/supervisor/workspace.py) returned by
`load_graph` and sent directly as `save_graph.params` has workflow settings
**at the top level**, plus `defaults?`, `edges` and `nodes`. Omit `format`,
`version` and the `settings` wrapper. Nodes use `{name, prompt, spec}`.
The outer name identifies the task. The remaining YAML fields go in
`spec`, which may repeat `name`. Supplying `inputs`, `outputs`,
`open_inputs` or `open_outputs` in `spec` fails. For example, the minimal
workflow above has this save request.

```json
{
  "id": 8,
  "method": "save_graph",
  "params": {
    "input": "chat_server",
    "defaults": {"allowed_tools": ["Emit"]},
    "nodes": [{
      "name": "concierge",
      "prompt": "Answer the visitor using Emit on output.",
      "spec": {"kind": "agent", "can_interact": true}
    }],
    "edges": []
  }
}
```

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `load_graph` | — | Authored graph. |
| `check_graph` | — | `{nodes, edges, problems, problem_details, open_inputs, outputs}` for the saved graph including source and chat checks. Global endpoints use `task:port`. |
| `save_graph` | Entire authored graph | Replace the workflow and create task source directories. Returns `{path, nodes, sources, problems, problem_details}` with node names and paths. |
| `rename_node` | `from, to` | Rewrite references and move task data. `{from, to, renamed, workspace?, source?}`. Same name returns false. |
| `delete_node` | `name` | Remove task, incident edges, file/event references and associated data. `{name, removed, edges_removed, workspace, source, published, cleanup_errors?}`. Refused during an index build for this task. |
| `reset_project` | — | `{project, removed}`. Stop the workflow and end task sessions first. Clears managed project data, keeping identity, unrelated files and shared credentials. |
| `start_server` | `confirmed_bash?[]` | `{active:true}`. Start channels and schedules. Idempotent if already running. |
| `start_workflow` | `confirmed_bash?[]` | Alias of `start_server`. |
| `stop_server` | — | `{active:false}`. Disarm schedules, suspend chats, stop scheduled work, compaction and sharing. Editor stays available. |
| `stop_workflow` | — | Alias of `stop_server`. |
| `list_jobs` | — | `{active, revision, jobs}` including saved transcripts. See [Admin events](#admin-events). |
| `end_workflow` | `job_id="operator"` | `{closed:true}`. End one conversation or stop one scheduled job. |
| `run_graph` | — | Refused by `serve` with `root.server.channel_input_required`. Send visitor input through the channel. |
| `get_media` | `job_id, id` | `{content_type, data}` with base64 bytes for a media ID in that job's output. |
| `get_mcp_app` | `job_id, call_id, node` | `{html}` for an approved MCP app referenced by a tool result in that job. |

`check_graph.nodes[]` contains `name, kind, description, inputs, outputs,
open_inputs, open_outputs, can_interact, scheduled, background, publishes,
uses_files_from, listens_to`. Port lists contain names.

Startup requires unlocked credentials, confirmation by task name for
effective Bash grants and approval for MCP grants. Editor startup checks
source files and indexes, channel and Chat server requirements. Unattended
resume omits the source checks. While running, changes to task code or
new Bash/MCP grants fail. Conversations use execution snapshots.
A suspended chat resumes against the current workflow, retaining workspace
and history by task name.

### Documents and indexes

The [source operations](../../semagentic/root/sources.py) require a saved
`node`. Files live in `docs/<node>/<source>/`. Paths are relative,
slash-separated, with 1–16 trimmed, nonempty components of up to 128
characters each. No leading dots, backslashes, colons or NUL. Supported
extensions are `.md`, `.markdown`, `.txt`. Maximum size is 4 MiB per file.

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `list_sources` | `node` | Source listing below. |
| `add_source_file` | `node, source, path, text` | Write UTF-8 text. Returns `{source, path, bytes}`. |
| `read_source_file` | `node, source, path` | `{text}`. |
| `build_source_index` | `node, source, embedding=""` | Start an asynchronous build and return the listing. Empty selects keyword search. Vector builds require a configured `openai/<model>` and key. |
| `remove_source_index` | `node, source` | Delete the index and return the listing. Source files remain. |
| `delete_source` | `node, source` | Delete the folder and index and return the listing. |

The listing is `{sources, embedding_models, file_suffixes, max_file_bytes}`.
Each source has `{name, files, bytes, file_paths, index, build}`, where
`files` is a count. An index is null or `{chunks, files, embedding,
vector_strategy, built_at, oversized, stale}`. Poll until `build` changes
from `{state:"building"}` to null on success or
`{state:"failed", code, error}`. Concurrent builds and removal during
a build fail with `root.sources.build_in_progress`. Changes on disk
are separate from saving the node's `sources` grants.

### MCP approval

[Server operations](../../semagentic/mcp/admin.py) use the
[remote definitions](#remote-mcp-servers). Saving, reviewing or approving
while running fails with `root.server.mcp_review_locked`.

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `list_mcp_servers` | — | `{servers:[entry]}`. |
| `save_mcp_server` | `name, url, secret?, header?, query?` | Store the definition with a lowercase name. Returns the entry. |
| `review_mcp_server` | `name` | Contact the configured server using its credential. Returns `{name, hash, tools, skipped, approved}`. Skips carry `{name, reason}`. |
| `approve_mcp_server` | `name, hash` | Approve only the last review of the same definition with the matching hash. Returns the entry. |
| `remove_mcp_server` | `name` | Remove the server and withdraw its task grants. Returns `{removed, nodes}`. |

An entry adds `host, approved, secret_present, tools` to the definition.
`secret_present` is null without a secret. Tool records are
`{name, description, input_schema, _meta?}` with qualified names.
The entry contains approved tools. Review returns candidate tools.

### Channels and visitor access

All calls in this table take `channel`. See the
[channel settings](#channel-and-memory-settings) for accepted values.
Channel changes apply to subsequent messages unless a stop is required.

| Method | Additional parameters | Result and side effects |
| --- | --- | --- |
| `get_channel` | — | Channel status below. |
| `set_channel_admission` | `admission` | Update admission, return channel status. |
| `create_channel_invite` | `label?` | `{code, expires_at}`. Label up to 120 characters. One use within seven days. |
| `set_channel_rendering` | `rendering` | Return channel status. Stop Chat server before changing its mode. |
| `set_channel_max_open_chats` | `max_open_chats` | Return channel status. Existing chats continue at the cap. |
| `set_channel_credential` | `role, name` | Stopped channel. Empty name restores the role's default. Changing it clears the prior cursor. Return channel status. |
| `set_channel_service_url` | `service_url` | Stopped Chat server. Select external hosting and static rendering. A changed address resets external channel state. Return channel status. |
| `set_chat_hosting` | `builtin` | Stopped Chat server. Switching to external stops sharing and selects static rendering. Return channel status. |

Channel status contains `configured, token_present, credentials, admission,
rendering, service_url, max_open_chats, allow_from, running, state, detail`.
`credentials` maps roles to secret names. Chat server adds `builtin,
sharing, memory, default_consent_message, embedding_models`. A built-in channel needs no token.

Redeem `/invite CODE` or `/start CODE` to admit the sender. The invite
label does not restrict who can redeem it. Duplicate messages are ignored.
The [channel driver](../../semagentic/supervisor/channel_driver.py)
routes by channel and conversation ID. A chat is counted against the
concurrent limit until suspended or ended.

| Channel | Production routing and outbound destinations |
| --- | --- |
| `telegram` | One conversation per chat, including groups. Bot token, polling at `api.telegram.org`. |
| `discord` | Direct messages and server mentions. One conversation per channel. Bot token, `discord.com`, `gateway.discord.gg`, `*.discord.gg`. |
| `slack` | Direct messages and app mentions. One conversation per channel, replies preserve thread routing. Bot and app tokens, `slack.com`, `*.slack.com`. |
| `chat_server` | Chat ID identifies sender and conversation. External uses the configured API host. Built-in and external admissions are separate. |

### Built-in sharing and sign-in

These [hosting operations](../../semagentic/root/chat/hosting.py) require
`channel:"chat_server"` and built-in hosting. A sharing status is
`{public_url, port, provider, client, hostname, install_version, temporary,
expires_at}`. `port` and `expires_at` can be null. An empty public URL
means sharing is off. Configuring a hostname alone does not publish it.

| Method | Additional parameters | Result and side effects |
| --- | --- | --- |
| `install_chat_client` | `client, version, confirmed:true` | Match the offered client and install version. Returns `{}`. |
| `configure_chat` | `hostname` | Begin permanent address setup while unshared. Returns `{url, setup_id, hostname}`. |
| `finish_chat_setup` | `setup_id` | Complete setup while unshared. Returns channel status. |
| `cancel_chat_setup` | `setup_id` | Cancel pending setup. Returns channel status. |
| `disconnect_chat` | `hostname` | Disconnect while unshared. Returns channel status. |
| `publish_chat` | `mode, hostname?, link_hours=24` | `temporary` omits hostname, `permanent` requires the connected hostname. Returns channel status. |
| `unpublish_chat` | — | Stop remote access, retain local access. Returns channel status. |
| `open_chat` | — | `{url}` for the running local visitor service. |
| `chat_signin` | `account, connection?, link_hours=24` | `{url}` with `#signin=<code>`. Choose `local` or `remote`, otherwise follow current sharing. |
| `revoke_chat_signin` | `account` | Invalidate the account's links and sessions. Returns `{}`. |

`account` is a stable nonblank identifier of at most 120 characters
without control characters. A new link replaces the previous link for
that account while existing sessions continue. Local and remote codes
are scoped to the corresponding connection. Allowed lifetimes are 24,
48 or 72 hours. With memory enabled the personal links expire individually.
Without memory the temporary public address itself expires.

### Visitor memory

[Memory operations](../../semagentic/root/memory.py) use the Chat server
channel. The opaque `user_id` comes from the memory listing.

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `set_channel_memory` | `memory` | Replace [memory settings](#channel-and-memory-settings). Returns `{active}`. Changing `enabled` or `consent_message` requires a stopped workflow. Changing `enabled` turns off sharing. |
| `has_visitor_memory` | — | `{has_memory}`. |
| `list_memory_users` | — | `{active, users}`. Each user includes counts `facts` and `profile_chars`. |
| `get_user_memory` | `user_id` | `{user, profile, profile_revision, facts, unreadable}`. |
| `read_user_memory_fact` | `user_id, fact_id` | `{text}` containing the fact's Markdown. |
| `set_user_memory_profile` | `user_id, profile, profile_revision` | Replace profile, reject a stale revision. Returns the updated memory record. |
| `forget_user_memory` | `user_id` | End the visitor's chats, stop their compaction, delete their memory and return the updated user listing. |

User fields are `user_id, email, account_label?, created_at, chats` with
a chat count. Fact fields are `id, text, category, tags, occurred_at,
valid_until, created_at, updated_at, source_conv`. Forgetting memory
does not erase transcripts or the website's database.

### Schedule control

| Method | Parameters | Result and side effects |
| --- | --- | --- |
| `list_schedules` | — | `{active, schedules}` including `:compaction` when applicable. |
| `run_schedule_now` | `name` | Requires an active workflow. `{started}` reports whether a run began. Can run an unarmed schedule. Preserves the next regular occurrence. |
| `resume_schedule` | `name` | Clear failure pause and return the schedule listing. |

Each schedule row has `name, task, armed, next, last_started, outcome,
detail, at, failures, disabled`. Times are timestamps or null. `disabled`
is a reason string. Outcomes are empty before a run, then `running`,
`published`, `unchanged`, `failed`, `timed_out`, `stopped`, `skipped`,
`missed` or `done`.

## Admin events

Production monitoring uses these top-level `type` values. Updates can
arrive between a request and its result.

| Type | Payload and interpretation |
| --- | --- |
| `job` | `{job_id, seq, revision, channel, sender_label, conversation_label, status, started, ended, last_active, event?}`. A removal sends only `job_id, seq, revision, removed:true` in addition to the type. |
| `schedules` | `{active, schedules}` as in `list_schedules`. |
| `channel_state` | `{channel, state, detail?}`. States include `connecting`, `connected`, `degraded`, `failed`. |
| `detached` | `{reason}`. Another admin client took the connection. |
| `shutdown` | `{reason, rid?}`. The service is stopping. |

[Job snapshots](../../semagentic/root/conversations.py) include `prompt,
events, suspended` in addition to the job fields. `seq` orders updates
within a job and `revision` across jobs during service. Restored jobs
can start at sequence zero without a revision. Refresh from `list_jobs`
on reconnect. `started, last_active, suspended, ended` are timestamps
or null. States are `running`, `waiting_for_input`, `frozen` (suspended)
and `ended`.

| Job event `type` | Additional fields, with `node` on task events |
| --- | --- |
| `workflow_prompt`, `channel_notice` | `text`, optional `origin` with channel and sender label on a prompt. |
| `agent_started`, `agent_finished` | Finish gives `status` (`ok` or `failed`), `detail?`, `code?`. |
| `work_transitioned` | `to_node`. |
| `text_chunk`, `thinking_chunk`, `notice` | `text`. |
| `tool_call` | `id, name, input`. |
| `tool_result` | `id, name, output, is_error, app?`. |
| `turn_done` | `stop_reason, usage`. Usage contains `input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens, reasoning_output_tokens, summary`. |
| `output` | `output:{node, port, id, content_type, text, attachments?}`. Attachments use the delivered image shape. |
| `call_requested`, `call_started`, `call_ended` | Voice lifecycle. |
| `call_said` | `role` (`user` or `model`), `text, interrupted?`. |
| `pass_complete` | `result:{run_id, nodes, outputs}`. Each node outcome has `node, status, detail, turns, produced`, with counts per port. Outputs are in emission order. |

## Chat server

The [website service](../../chat_serv/README.md) is distributed as
`semagentic-chat-server-<version>.zip`. Deploy the `chat_serv/` package
with Python 3.10+ and SQLite. Keep the database directory across upgrades.
The service listens on HTTP behind the site's HTTPS origin. Forward the
configured prefix, headers and cookies, allow long polling and exclude
API replies from shared caching. The external page and API share an origin.

### External service commands

Run [`python -m chat_serv`](../../chat_serv/external/server.py) with one
of these subcommands. All require `--database FILE`.

| Subcommand | Contract |
| --- | --- |
| `serve` | Create or reopen the database. Generate the relay token only when absent and print it once to stderr. |
| `make-token` | Replace the relay token and print it to stdout. The old token stops working. Optional `--prefix` and `--public-url` determine the address shown. |
| `make-identity-secret` | Replace the website identity signing secret and print it to stdout. Notes signed with the previous secret stop working. |

| Production `serve` option | Default | Meaning |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address. |
| `--port` | 8080 | HTTP port. |
| `--prefix` | `/chat` | Path prefix, normalized without trailing slash. |
| `--public-url` | empty | Non-loopback HTTPS origin on port 443, without credentials, path, query or fragment. API address is `<origin><prefix>/api`. |
| `--max-wait` | 25 | Integer 0–25 seconds. Zero disables long polling. |
| `--retention-days` | 30 | Integer ≥1. Prune older messages and unreferenced old visitors. |
| `--messages-per-minute` | 10 | Integer ≥1 per chat. |
| `--trust-forwarded-for` | off | Use the last nonempty `X-Forwarded-For` address when a trusted proxy supplies it. |

For WSGI deployment, `chat_serv.external.server.make_app(config)` returns
the callable application. `Config(database, prefix="/chat", max_wait=25,
retention_days=30, messages_per_minute=10, new_chats_per_hour=30,
trust_forwarded_for=False, demo=False, public_url="")` accepts the same
production settings plus a per-address new-chat limit. Provision the
token with `make-token` when serving through WSGI.

### Website embed

`GET <prefix>/semagentic-chat.js` serves the installed browser integration.
The default embed is

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

| Attribute | Contract |
| --- | --- |
| `data-api` | Required same-origin API base including `/api`. |
| `data-title` | Panel title, default `Chat with us`. |
| `data-greeting` | Optional initial text. |
| `data-color` | Optional CSS color. |
| `data-side` | `left` or `right` (default). |
| `data-identity` | Signed identity note from the website backend. Omit for guests. |

The [supplied script](../../chat_serv/shared/semagentic-chat.js) consumes
`?chat_invite=CODE` on the host page, removes the parameter and submits
`/invite CODE`. A custom website client can call the visitor API directly.

### HTTP conventions

All routes below are relative to the API base, by default `/chat/api` on
an external site. Send the caller's full version on JSON requests, for
example `Semagentic-Chat-Server: 1.2.0`. The [server](../../chat_serv/core/app.py)
checks this header. The [relay](../../semagentic/relay/plugins/chat_server.py)
checks the server's `version` on successful polls and reply acknowledgments.

Both compare only the major number. A bare `1` is malformed.

Use UTF-8 JSON objects and `Content-Type: application/json` for JSON bodies.
Ordinary body limit is 256 KiB. Shared endpoints return HTTP 200 with
`version` alongside the result fields below. Errors return
`{version, code, error}`. Images and WebSocket upgrades have their own
response formats. Built-in extensions specify their own success bodies.

Message IDs are decimal strings of 1–20 digits. Compare numerically.
IDs increase across **all** chats and both directions. They can have
gaps. Send `after` at most once to request IDs strictly greater than
that cursor. With `after`, optional `wait` is nonnegative whole seconds,
default 0, capped at 25 and the server's configured maximum. A poll may
return early with no rows. Process rows oldest first.

## Visitor API

| Method and path | Input | Success fields and behavior |
| --- | --- | --- |
| `POST /visitor/messages` | `{text}`, nonblank, at most 8000 characters | `{id}` acknowledges storage. Creates a chat cookie if needed. Workflow admission and reply happen later. |
| `POST /visitor/memory` | Verified visitor, `{token, allowed, forget?}`. Strict booleans. `forget:true` requires `allowed:false`. | `{memory}` with the updated choice. |
| `GET /visitor/chat` | Query `after?, wait?` | `{items, memory?}`. No cursor returns the last 50 rows. With a cursor, up to 100 new rows. No chat returns an empty list. |
| `POST /visitor/end` | No body | `{id}` for the end marker or null if no chat to end. Repeating before a new message returns the existing end ID. |
| `GET /visitor/images/<id>` | Message ID and chat cookie. No version header required. | Image bytes with the corresponding media type, or 404 if absent or outside this chat. |

`semagentic_chat` is an opaque Secure, HttpOnly, SameSite=Lax cookie scoped
to the prefix, with lifetime based on retention. The visitor supplies
neither a chat ID nor relay credentials. Items are
`{id, from, text, at, image?}` with `from` equal to `visitor` or `agent`,
UTC ISO time `at` and optional `image:{alt}`. Use the item's ID to load
image bytes. `{id, type:"end"}` separates conversations. Clear earlier
items at the marker. The next message starts fresh with the same admission.
Ending a chat leaves earlier stored rows subject to retention.

### Memory consent

When memory is enabled for a signed-in visitor, `memory` contains
`{message, allowed, token}`. The supplied clients turn the literal words
`Chat settings` into a link to the local settings dialog and display the
rest as plain text. Opening the link leaves `allowed` unchanged. An
`allowed` value of null requires an explicit choice before sending text
or starting a call (409 `memory_choice_required`). Both true and false
persist across sessions for that account and workflow. Use the returned
opaque token when setting a choice. A stale token returns 409
`memory_changed`, invalid input returns 400 `invalid_memory_choice` and
anonymous requests return 403 `signin_required`. Fetch the choice again
after changes. Changing the notice requires a fresh choice. Changing a
decision ends that account's open chats. Withdrawal stops memory access.
Optional deletion requests removal of the saved profile and facts when
the relay processes the change. Chat retention is independent.

### External visitor identity

A signed-in client sends `Semagentic-Identity` on visitor messages, chat
polls, memory choices and end requests. Without a note the visitor is anonymous. Changing
the signed account, including sign-out, ends the prior chat and clears
its cookie. Visitor memory requires a verified account.

The [identity note](../../chat_serv/core/app.py) is
`base64url(payload).base64url(signature)`, at most 2048 characters.
Encode the JSON payload in UTF-8. Its required fields are `sub` (stable
nonempty account ID, ≤256 characters), `email` (string, ≤254 characters,
may be empty) and `exp` (numeric Unix seconds strictly in the future).
Account and email exclude control characters. The website backend signs
the ASCII **encoded payload segment** with HMAC-SHA256 using the identity
secret's UTF-8 bytes. Use URL-safe base64, padding optional. Only the
resulting note belongs in the page.

### Built-in visitor extensions

Use the URL from [sharing and sign-in](#built-in-sharing-and-sign-in).
`GET /chat/<project>/` serves the visitor page on the shared host.
The viewer loads its browser tab icon from `chat.svg` under the same path.
The project identifier in this path is an opaque, stable 20-digit
hexadecimal string. A permanent host also redirects `GET /` there with
303. Use the page's `api/` base. The [public listener](../../chat_serv/builtin/server.py)
requires the configured HTTPS host, rejects foreign origins and requires
a matching Origin for POST and WebSocket upgrades. Sharing exposes only
the viewer and its visitor routes. Relay and admin routes remain private.

[Local links](../../semagentic/root/chat/preview.py) use
`GET /chat/<key>/open/<access>` for the current workflow start. The key
is the project identifier with an optional `-local` suffix for anonymous
access. Follow the 303 redirects to the visitor host
`chat-<key>.localhost` and the viewer. The launch sets a path-scoped
`semagentic_access` cookie. The built-in service retains messages for
30 days and limits the main SQLite file to 1 GiB.

| Method and path | Contract |
| --- | --- |
| `GET /visitor/session` | `{account, task_name, semagentic_version, capabilities}`. Capabilities include `images, interactive_maps, voice?`. |
| `POST /visitor/session` | `{code}` within 512 bytes. Exchange the sign-in fragment for a `semagentic_session` cookie or use an empty string to sign out. Returns the session shape. Cookie is Secure, HttpOnly, SameSite=Strict, lifetime 86400 seconds. |
| `GET /visitor/chat` | Optional `activity` cursor requests `activity_id, activity` for an existing chat. Poll can return on activity changes. Items may carry `content:{type:"mapbox", id}`. |
| `GET /visitor/content/<id>` | `{map}` for a map published to the current chat. IDs match `m_[0-9a-f]{32}`. Requires interactive rendering and continuing approval. Ending the chat revokes access. |
| `GET /visitor/content/<id>/tiles/<style>/<z>/<x>/<y>` | `{image}` as a data URL. Styles `streets`, `dark`, `satellite`. |
| `POST /visitor/call` | Prepare the chat cookie for a voice-capable session, returning `{}`. A second active call conflicts. |
| `WS /visitor/call` | Same-origin upgrade using the chat cookies after preparation. One live call per chat. |

Interactive [maps](../../semagentic/mcp/mapbox.py) require the approved
`render_map_tool` from `https://mcp.mapbox.com/mcp` with a credential.
`map` contains `layers, markers, camera?, baseStyle?, summary?`. Layers
carry `type, data` and optional `paint, route, distance, duration`.
Markers can include longitude/latitude `coordinates`, `style` and `popup`.
Each [snapshot](../../semagentic/mcp/apps.py) is limited to 16 referenced
resources and 4 MiB.

`capabilities.voice` gives `{input_rate, output_rate}` in Hz. The
[voice client](../../semagentic/relay/voice.py) sends base64 mono PCM16
as WebSocket text, one 40 ms frame at a time, 25 frames per second.
Input is 16000 Hz for Gemini and 24000 Hz for OpenAI. Output is 24000 Hz.
Server text frames carry JSON `{data}` with base64 audio, `{clear:true}`
to discard queued playback or `{ended:true}` to finish. Invalid frame
sizes, 30 seconds without audio, lost access and visitor disconnects end
the call. Hanging up preserves the chat. Typed messages use the ordinary
visitor endpoint. A voice task responds only during calls. Its voice
prompt supplements the task prompt. Calls use the same tool grants.
GPT-Live delegates tool decisions to `gpt-6-luna` on the same OpenAI key.

## Relay API

The external server requires `Authorization: Bearer <CHAT_SERVER_TOKEN>`
in addition to the version header. A custom server must implement messages and
replies. Memory also requires the policy route. A 404 there is accepted
only with memory disabled. See the [protocol walkthrough](../design/chat-server.md#the-protocol).

| Method and path | Input | Success fields |
| --- | --- | --- |
| `POST /relay/memory` | `{revision, message}` on connection. Revision is 32 lowercase hex digits. Both fields are empty when memory is off. | Acknowledge with the protocol version. Reject invalid settings with 400 `invalid_memory_policy`. |
| `GET /relay/messages` | Query `after?, wait?` | `{latest, messages}`. Without `after`, return the highest ID issued (initially `"0"`) and an empty list. With `after`, up to 100 visitor rows across chats in ascending ID order. |
| `POST /relay/replies` | `{reply_id, chat, in_reply_to?, text? or image?}`, at most 16 MiB | `{id}`. Retries with the same `reply_id` return the saved ID. |

On first connection, initialize the cursor from `latest`, skipping older
messages. Resume from the saved cursor after restart. Once initialized,
advance through individual rows. Jumping to `latest` can skip unread
pages. A decreasing `latest`, missing ID for `latest` or incompatible
version stops polling. The relay accepts responses up to 1 MiB.

| Field | Contract |
| --- | --- |
| Visitor row | `{id, chat, text, name?, account?, email?, memory_consent?}` or `{id, chat, type:"end"}`. No agent replies in this feed. |
| `memory_consent` | Current policy revision stamped by the server only for an opted-in account. Omit for guests and declined choices. |
| Withdrawal row | `{id, chat, type, account, revision}` after the affected chat end markers. Type is `memory_off` or `memory_forget`. A separate chat ID keeps this control out of visitor transcripts. |
| `chat` | Stable sender and conversation ID matching `[A-Za-z0-9_:-]{1,128}`. |
| `name` | Display name, stripped of controls and capped at 120 characters by the relay. |
| `account`, `email` | Verified website identity or empty strings. Same limits as the signed note. An email requires an account. |
| `reply_id` | Unique across the service, `[A-Za-z0-9_-]{1,64}`. Reuse only when retrying the same reply. |
| `in_reply_to` | Original visitor message ID. An intervening end marker prevents late delivery into a new conversation. |
| `text` | Nonblank, at most 32000 characters. The Semagentic relay splits at 16000. |
| `image` | One `{type, data, alt?}` per POST, separate from text. Base64 data must match `image/png`, `image/jpeg`, `image/webp` or `image/gif`, at most 10 MiB decoded. Alt text at most 2000 characters, relay sends up to 1000. |

The relay sends text pieces before images. It retries once with the same
ID after an uncertain delivery or a 429 with `Retry-After` of at most
10 seconds. A 404 or 409 ends that delivery.

### HTTP errors

| Status | Codes and headers |
| --- | --- |
| 400 | `version`, `incompatible_version`, `bad_length`, `bad_json`, `bad_after`, `bad_wait`, `empty_text`, `bad_reply_id`, `bad_chat`, `bad_in_reply_to`, `bad_content`, `text_and_image`, `bad_image`, `bad_image_type`, `signin_code` |
| 401 | `token_refused`, with `WWW-Authenticate: Bearer`. |
| 403 | `no_identity_secret`, `identity_refused`, `identity_expired`, `invalid_signin`, `signin_required`. Host and Origin refusals can have an empty body. |
| 404 | `not_found`, `unknown_chat`, `map_unavailable`. |
| 405 | `method_not_allowed` with `Allow`. |
| 409 | `chat_ended`, `call_open`. |
| 413 | `body_too_large`, `text_too_long`, `alt_too_long`, `image_too_large`. |
| 429 | `too_many_messages` or `too_many_chats` with `Retry-After` seconds, or `map_limit`. |
| 500 | `internal`. |
| 503 | `map_access`, `map_read`, `map_timeout`. |

## Compatibility checks

These checks identify breaking changes during 0.x development and enforce
compatibility within each major version starting with v1.0.0.
Compare an upgrade with **stopping and restarting the old release**
on the same host, under the same OS account, with the same project,
arguments and integrations. `init`, resetting the project and importing
an export all discard state. None is an upgrade procedure.

### State that must survive

The [project files](../user/users.md#project-files-on-disk) and external
stores below must remain usable in place. Semagentic can migrate private
storage automatically as long as the observable behavior is preserved.

| Deployment dependency | What to check after restart |
| --- | --- |
| Project and startup | Same instance identity, remembered port selection, settings, model resolution, workflow, source documents, indexes and registered code. `--start` respects the saved running state and Bash confirmations. |
| Credentials and permissions | The same secrets unlock and resolve to the same roles. Linux and WSL 2 use the encrypted store normally at `~/.local/share/python_keyring/semagentic.cfg`. macOS normally uses the login Keychain service `semagentic`. Preserve MCP approvals for unchanged definitions, task grants, denials and network restrictions. |
| Channels and visitor access | Keep admissions, outstanding invites, message cursors and duplicate suppression. Preserve visitor identity, memory, expiry and revocation. Permanent hostnames and credentials under `~/.cloudflared/semagentic/` remain usable when sharing resumes. |
| Conversations | Restore saved history, media and workspaces within the configured limits. Shutdown cancels queued and in-flight work. Suspended chats resume on the next message unless expired. Time offline counts toward expiry. Ended chats stay ended. |
| Schedules and publication | Preserve timing, last outcomes, failure counts, pauses and current published files. Interrupted scheduled runs end. Apply the existing catch-up rules without replaying completed occurrences. |
| Website | Keep the same database, secrets, cookies, visitor history, message IDs and reply deduplication within retention limits. Existing URLs, embeds, custom clients and relay connections must keep working. |

### Reviewing a change

1. Diff this file against the last release tag, for example
   `git diff v1.0.0 -- docs/dev/api.md` once tagged. Check the implementation
   for missing entries. Record each change beside the affected field,
   method or behavior so the diff shows both the old and new contract.
2. Exercise affected paths with inputs and saved state produced by the
   previous release. Include omitted optional fields, denied actions,
   error responses and existing automation that consumes the results.
3. For a protocol change, run the candidate against unchanged deployed
   peers, including the external website and custom visitor clients.
   Check a new installation separately from an in-place upgrade.
4. If an existing deployment would need edits, new permissions, manual
   data conversion or a coordinated client rollout, the change is breaking.
   From v1.0.0 onward, preserve compatibility or reserve that change for
   a new major release. Passing tests against only the new version cannot
   establish upgrade compatibility.
