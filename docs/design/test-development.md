# Test development guide

A good Semagentic test fails when a promise is broken and keeps passing
when an unrelated feature ships. Before writing or changing a test, answer
two questions.

1. **What regression would this catch?** Name the caller, the operation
   and the outcome or side effect the caller depends on.
2. **What should be free to change?** Imagine a different implementation,
   another provider, an extra event or revised UI copy. If the promise
   still holds, the same assertions should pass.

Start with the [architecture](semagentic-architecture.md#8-testing-the-boundaries)
and the [design guide's map of existing tests](designs.md#boundaries-that-are-tested-not-just-documented).
Read nearby tests before editing. Distinguish the release's guarantees
from proposals in [open design issues](open_issues.cmd).

## Decide what to do with an existing test

Treat a failing test as evidence to investigate. Establish the intended
behavior independently of the new implementation.

| Finding | Action |
| --- | --- |
| An existing guarantee still applies and the code violates it | Keep the assertion. Fix the implementation. |
| A feature adds behavior while existing callers keep their guarantees | Add a focused case for the new behavior. Keep existing expectations intact. |
| The test depends on an incidental detail | Move the assertion to the observable outcome. Preserve the failure case it was meant to catch. |
| The requested change deliberately revises a contract | Identify the old and new guarantees. Update the affected cases and relevant documentation together. Cover compatibility for callers that still depend on the old behavior. |
| The test checks only incidental presentation, duplicates equivalent coverage or protects a retired feature | Remove it after checking for unique coverage, including refusal paths, platforms and cleanup. Retain any distinct guarantee in a focused test. |

If a small feature requires edits across many unrelated tests, stop and
find the shared assumption. A fixture may prescribe every optional field,
or the implementation may have leaked a deployment detail to callers.
Fix the cause once. Explain changed or removed expectations in the handoff
and identify where the original protection remains or why it ended.

## Choose where to test

Use the smallest test that can actually observe the guarantee. Follow the
layers in [architecture §8](semagentic-architecture.md#81-testing-strategy).

- **Unit tests** exercise pure decisions such as graph validation, grant
  evaluation and routing. Supply small inputs, including edge cases.
- **Session and protocol tests** drive the real boundary with scripted
  peers. Run the same contract across supported transports and deployment
  shapes. Vary the setup and keep the assertions shared.
- **Security tests** exercise the component that enforces the restriction.
  Use real processes, sockets or containers for claims about isolation.
  A static import check is appropriate when the import itself would grant
  forbidden access. Pair it with a runtime check for claims about live processes.
- **End-to-end tests** exercise a complete user path when the interactions
  matter. Use Playwright for browser behavior such as cookie isolation,
  focus or revocation after reload. Keep live provider checks separate
  from the routine suite, which uses scripted providers.

Give each new boundary a test. For an isolation rule, show a permitted
operation succeeds, an unauthorized one fails for the intended reason,
and protected state remains intact. A broken service that refuses everyone
must fail the test too.

## Assert the promise

| Boundary | Evidence worth keeping | Incidental details to avoid |
| --- | --- | --- |
| Visitor identity | Revoking Ana's link invalidates her sessions while Ben retains access. | SQL layout, private helper calls, confirmation copy. |
| Gateway and sandbox | A session has only its grants. A failed start leaves no live grant. Provider keys stay out of runtime input and logs. | Constructor order beyond required sequencing, complete log snapshots. |
| Chat sharing | Configuration alone exposes nothing. Publishing exposes only the visitor service. Stopping preserves local access. | Generated hostnames, port numbers, provider CLI wording. |
| Workflow execution | Dependencies finish before consumers run. Independent work may overlap. | A fixed order among independent tasks or a specific thread count. |
| Editor and Chat viewer | An action submits the correct request, a disabled action cannot send one, and untrusted HTML stays inert. | Button prose, CSS classes, DOM nesting, whole-page snapshots. |
| Model catalog | Each supported entry routes to the right provider and valid additions are accepted. | Today's complete list, row count or display order unless explicitly promised. |

Assert exact values when consumers rely on them. Examples include protocol
verbs, stable error codes, required fields, forbidden data and an accessible
name that is itself a requirement. A label can help locate a control.
Exercise it and check what the user can do or what crosses the wire.

For example, a local sign-in code must be refused remotely and remain
usable locally. This case from [the built-in chat tests](../../tests/test_builtin_chat.py)
checks both sides of the rule.

```python
store.issue("ana", "local")
with pytest.raises(HttpError) as refused:
    store.redeem("local", remote=True)
assert refused.value.code == "invalid_signin"
session = store.redeem("local")
assert store.account(session) == "ana"
```

Redeeming the code locally catches a handler that rejects remote use
but consumes the code in the process. The last assertion verifies whose
account the session grants access to.

## Make failures reproducible

- Use the temporary project supplied by [conftest.py](../../tests/conftest.py),
  synthetic credentials and isolated files. Clean up processes, listeners
  and browser sessions even when an assertion fails.
- Fake dependencies beyond the boundary under test. Keep the policy or
  mechanism being checked real. Assert a call count only when the effect
  matters, such as issuing one credential or avoiding a duplicate charge.
- Control time at the relevant clock. Check the instant before expiry and
  the deadline itself. Wait for observable events with a bounded timeout.
  Avoid sleeps as proof that work completed.
- Match replies by request ID and check success before reading success-only
  fields. Preserve required event ordering while allowing unrelated updates.
  Report error codes without printing tokens, credentials or private URLs.
- For intermittent failures, capture the failing boundary and force that
  condition in a small regression test. Docker can deliver `ready` and its
  newline separately. Force the split, accept the complete acknowledgement
  and reject a malformed ending. Keep the browser test's `unlogged` check.
  Retries or a longer sleep would hide the defect.

## Verify the change

For a bug fix, reproduce the defect before the fix where practical, then
run the same case after it. For a new test, identify a plausible incorrect
implementation that would fail it. Run the narrowest relevant check first,
then widen to the affected suites. After [test setup](../../README.md#running-tests),
run commands like these from the repository root.

```sh
python -m pytest -q tests/test_builtin_chat.py -k visitor_signin
node --test tests/test_chat_page.js
python -m pytest -q -rs
node --test tests/*.js
```

Review the test diff for weakened assertions, broadened exceptions, new
skips or missing negative cases. Report what ran and which boundaries
remain unverified. A skipped Docker or browser test leaves its guarantee
untested on that machine.
