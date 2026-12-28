# Semagentic open design issues

This review covers Semagentic v0.1.0. Section numbers refer to
[the architecture](semagentic-architecture.md). Paths start at the
repository root. The first section identifies differences between the
intended design and the release. The second collects unfinished proposals.

## Where the implementation differs from the intended boundaries

### 1. Decide who can share credentials (§1.8, §4.2)

The original project boundary included an independent credential store.
The release intentionally uses one store per OS user. A separate project
isolates workflow data and Docker names, but both gateways can spend the
same provider keys. Changing a stored key from one editor affects other
projects using that entry.

Decide whether the OS account is the permanent unit of trust. If projects
need independent credentials, specify how existing keys are assigned and
how resets, imports and key rotation affect other running projects.

See `semagentic/secrets.py` (`default_secret_backend`),
`semagentic/root/project.py` and `tests/test_secrets.py`.

### 2. Decide whether the editor needs stored values (§2.1, §4.1–§4.2)

The design limited stored values to the processes that spend them.
Manage secrets reads existing values from the gateway through root into
the admin browser, including channel credentials used by the relay. The
import boundary around the keychain does not prevent values from being
forwarded.

Decide whether administrators need to retrieve existing values. A
presence-only view with explicit replace and clear operations would
reduce exposure. Preserve the distinction between an untouched field
and a request to delete a credential. Test what actually crosses the
admin connection as well as which modules import the store.

See `semagentic/web/app.js`, `semagentic/supervisor/dispatcher.py`
and `semagentic/gateway/worker.py` (`get_secrets`, `set_secrets`).

### 3. Define the isolation contract with an external proxy (§1.3–§1.5, §7.3)

The design relies on a separate internal network per task. Configuring
an external proxy removes that network as well as the managed allowlist.
The launcher supplies proxy environment variables and a direct route
to the gateway. The deployment must supply network isolation separately.

Decide which external deployments to support. Specify how to verify
task separation and outbound restrictions before claiming the same
guarantees as managed mode. Keep the two deployment modes distinct in
isolation tests.

See `semagentic/supervisor/proxy_process.py` (`network_for`),
`semagentic/supervisor/launcher.py` (`_argv`) and
`tests/test_egress_container.py`.

### 4. Scope model requests and local destinations (§4.4, §7.5–§7.6)

The design describes direct access to a local model server. In the
release the gateway's loopback exception applies to HTTP requests
generally. General model HTTP operations select provider credentials
by destination. The session's selected model is not a spending limit.
Voice sessions and index builds have narrower operation-specific grants.

Define the permitted model endpoints and accounts for each task,
including explicitly configured local services. Decide which other
gateway operations may use loopback. Test the permitted cases and
refusals independently of the runtime's tool list.

See `semagentic/gateway/worker.py` (`_serve_tool_frame`),
`semagentic/gateway/request_preparer.py`, `semagentic/gateway/egress_opener.py`
and `semagentic/gateway/live.py`.

### 5. Keep simultaneous passes from changing each other's host policy (§7.6)

An ordinary graph pass replaces the project's managed host list and
adds model endpoints. Another active conversation, scheduled chain or
memory compaction can require a different list. A task's own network
and proxy login do not give it a fixed copy of that list. Editor tests
and channel sessions already support separate host lists.

Decide whether ordinary tasks should also receive a snapshot, or
whether the project should maintain a stable policy for all active
runs. Verify that overlapping runs preserve the intended permissions
and that ending a run releases its grants.

See `semagentic/supervisor/session.py`, `semagentic/root/services.py`,
`semagentic/supervisor/proxy_process.py` and `semagentic/proxy/sessions.py`.

### 6. Keep privileged host work small (§2.2, §3.4)

Root and child supervisors control Docker. They also process runtime
events, transcripts and files containing model or visitor data. The
original goal was to separate Docker authority from content handling.
The task containers themselves receive no Docker socket.

Evaluate a separate launcher or restricted Docker socket proxy.
Specify the operations needed for task, proxy and chat containers,
network management, mount selection and crash cleanup. Preserve the
host's checks on workspace paths and file types.

See `semagentic/root/conversations.py`, `semagentic/root/chat/hosting.py`,
`semagentic/supervisor/launcher.py` and `semagentic/supervisor/runner.py`.

### 7. Decide whether publication must be atomic across tasks (§1.9)

A failed task prevents publication for its pass. Once publication
begins, each task's current version changes separately. Readers can
observe mixed versions. A filesystem error partway through leaves
earlier changes in place. This is weaker than the intended guarantee
that a pass becomes visible as one unit.

Decide whether related publishers need a shared snapshot. Specify
what readers should see after an interrupted publication and test
that case. Separately, overlapping conversations that update the same
publisher currently use last-writer-wins behavior.

See `semagentic/root/published.py` (`publish`),
`semagentic/root/conversations.py` (`_finish_pass`, `_close_scheduled`)
and `tests/test_published.py`.

### 8. Apply the same source checks on unattended startup (§1.8, §5.3, §7.1)

The editor's Start server path calls `source_problems`. The
`serve --start` resume path checks tool reviews and channel settings
without repeating the source check. A workflow can therefore resume
after a required document folder or index has disappeared.

Decide whether both paths should refuse to start with missing sources.
Exercise a restart with a missing folder, a missing index and intact
sources. Verify that any refusal names the affected task and source.

See `semagentic/root/server.py` (`start_server`, `resume_server`) and
`semagentic/supervisor/workspace.py` (`source_problems`).

### 9. Make the non-root assumption explicit (§7.3)

The launcher uses the invoking user's UID and GID for writable bind
mounts. This yields a non-root task when the admin runs Semagentic as
an ordinary user. Invoking it as root passes UID 0 to Docker, overriding
the image's non-root default. The live test observes the current user's
launch, so it cannot establish this property for every invocation.

Decide whether to reject a root launch or specify a separate non-root
identity for container processes. Cover workspace ownership and the
proxy and chat containers in that decision.

See `semagentic/supervisor/launcher.py` (`_invoking_user`),
`semagentic/supervisor/proxy_process.py`, `semagentic/root/chat/hosting.py`
and `tests/test_container_launcher.py`.

## Remaining proposals

### Task authority and collaboration

- **Workspace rollback (§1.1, §2.2).** Define what a turn can restore,
  what the admin can inspect and how to handle external side effects
  that a workspace snapshot cannot undo.
- **Per-call approval (§5.2, §7.5).** Decide which granted operations
  need confirmation at use time. Specify cancellation, timeouts and
  unattended behavior. Any chat-based approval needs a verified admin
  identity separate from ordinary visitor admission.
- **Scoped service credentials (§4.5).** For services that support it,
  bind an account and scope to the task and tool. Exchange the durable
  credential in the gateway for a short-lived token. Define expiry,
  revocation and failure behavior. Existing MCP credentials are static.
- **Constrained edges (§1.6).** Evaluate typed payloads, validation at
  delivery and approval before first use. Define who can authorize
  disclosure to the final recipient.
- **Dynamic delegation (§1.6).** If tasks can select collaborators at
  runtime, require declared targets, supervisor-mediated delivery,
  cycle detection and a shared budget across the delegation chain.
- **Image inspection across an edge (§7.7).** Forwarding and display
  already work. Decide whether a recipient may request a local copy of
  the pixels, who grants it and how to limit size and lifetime.

### Execution and deployment

- **Task resource budgets (§1.5, §7.3).** Define per-task CPU, memory
  and elapsed-time limits and report exhausted budgets. The built-in
  chat container has its own limits. Scheduled and compaction timeouts
  do not cover arbitrary conversation tasks.
- **Isolation runtime selection (§1.4, §5.1).** Evaluate a stronger
  isolation runtime such as gVisor while retaining the ordinary Docker
  path. Reuse the same boundary tests for each supported runtime.
- **Direct TLS for the editor (§3.3, §5.1).** Decide whether root should
  terminate TLS in addition to supporting SSH and a trusted front end.
  Specify authentication, certificate management and origin checks.
  Fixed editor tokens already work.
- **Channel plugin isolation (§1.7, §6.1).** Revisit the relay's process
  boundary before accepting third-party plugin code. Decide which
  credentials and destinations each plugin could use.
- **Installation without Desktop (§6.1–§6.3).** Multi-platform images,
  wheels and local test bundles ship today. Evaluate automated host
  setup for alternative engines on Windows and macOS. Verify internal
  networks, bind mounts, socket forwarding and cleanup before claiming
  support.

### Compatibility and operations

- **Internal compatibility checks (§6.4).** The chat protocol already
  checks versions and released wheels pin image digests. Decide how to
  detect incompatible editor, root, supervisor, gateway, relay or
  runtime combinations, especially with locally built images. Define
  which mismatches must block startup.
- **List served projects (§1.8, §5.3).** Decide how to discover active
  projects across folders, discard stale records and keep editor tokens
  private. The current status file covers one serving process.
- **Support bundle (§6.5).** Specify a `semagentic diagnose` report
  covering versions, backend and runtime, selected container settings,
  proxy policy, recent tool names and a sandbox self-test. Omit tool
  arguments, credentials and visitor data. Test redaction before sharing
  a bundle, including values embedded in container environment fields.
