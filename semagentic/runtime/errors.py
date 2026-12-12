"""Error types, mirroring the original ``Error`` enum's variants that
matter for the core engine.

Every error in the system is one of exactly two things:

* **Known** — declared below. Each one is either ``recoverable`` (the hosting
  process carries on) or not (the process is torn down in an orderly fashion).
* **Unknown** — anything not declared below. Always treated as unrecoverable,
  because a process that raised something nobody anticipated is, by
  definition, in a state nobody has reasoned about.

Both unrecoverable cases end the same way: log ``fatal: True`` via
:func:`semagentic.logger.log_fatal`, tear down any child process this one
created, report upward, and let the creating process terminate us. A process
must never destroy itself and leave its creator holding a dangling handle.
"""

from __future__ import annotations


# Process exit codes. Kept here with the errors so the meaning of a status code
# and the meaning of an exception are defined in one place.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_FATAL = 2


class EigenError(Exception):
    """Base error.

    ``recoverable`` decides the fate of the hosting process. It defaults to
    ``False`` so a newly added error type is unrecoverable until someone
    deliberately decides otherwise — forgetting to classify one costs an
    orderly shutdown, not a process continuing in a state it cannot describe.

    ``code`` names the place the error was raised, such as
    ``secrets.keychain_locked``. Every error reply carries it beside the
    message, and an error rebuilt from a reply keeps the code it arrived with,
    so the browser can tell which error it was shown however many processes it
    crossed. A tool's error goes to the model rather than to a person and
    carries none.
    """

    recoverable: bool = False

    def __init__(self, *args, code: str = ""):
        super().__init__(*args)
        self.code = code


def error_code(error: BaseException) -> str:
    """The code an error reply carries for ``error``. An error this package did not raise has none."""
    if not isinstance(error, EigenError):
        return ""
    return error.code or ""


def reply_code(reply: dict) -> str:
    """The code an error reply arrived with, for the error rebuilt from it to keep."""
    code = reply.get("code") if isinstance(reply, dict) else ""
    return code if isinstance(code, str) else ""


class ConfigError(EigenError):
    """Bad or missing configuration. Nothing downstream can run."""


class ProviderError(EigenError):
    """A provider (LLM backend) failed — network, auth, or bad response.

    Recoverable: the agent loop retries context overflow, and the client can
    start another turn after a transient network failure."""

    recoverable = True


class ProviderStatusError(ProviderError):
    """A provider answered a request with an HTTP error status.

    Carries the status, and the seconds the provider's ``Retry-After`` header
    asked for when it sent one, for a caller that waits out a rate limit
    rather than treating it like any other failure."""

    def __init__(self, message: str, *, status: int, retry_after: float | None = None, code: str = ""):
        super().__init__(message, code=code)
        self.status = status
        self.retry_after = retry_after


class ProviderRefused(ProviderError):
    """A provider answered in a way that retrying cannot fix.

    A refused credential, an address with nothing at it, or a protocol the
    provider does not speak. A channel plugin that polls stops on one and
    reports the channel failed, saying why, rather than asking again."""


class ProviderReplyError(ProviderError):
    """A provider answered a request with a success status and a failure in its body.

    Carries the provider's own name for the failure, for a caller that treats
    some failures differently from others. Slack's Web API answers this way."""

    def __init__(self, message: str, *, reason: str, code: str = ""):
        super().__init__(message, code=code)
        self.reason = reason


class ChannelRefusedError(ProviderError):
    """A chat service refused a channel in a way that connecting again cannot fix.

    A rejected token, say. The channel plugin reports itself failed and stops
    rather than retrying, until the operator changes something."""


class ToolError(EigenError):
    """A tool failed to execute. The message is surfaced back to the model
    as an ``is_error`` tool_result so it can recover."""

    recoverable = True


class SandboxError(EigenError):
    """A file path escaped the working-directory sandbox.

    Recoverable: the guardrail did its job. The model is told no and picks a
    different path."""

    recoverable = True


class GraphError(EigenError):
    """A graph, a node spec, or something travelling an edge is not usable.

    Covers the authored files — a spec that is not JSON, an edge naming a port
    no node has, a cycle — and the messages that move between nodes at run time.

    Recoverable: these are the user's files, reported so they can be fixed and
    the command run again. A supervisor that died on a mistyped port name would
    make every authoring error a restart."""

    recoverable = True


class WorkflowRefused(GraphError):
    """The workflow has problems that prevent starting the server.

    ``problems`` names each thing wrong, so a client can list them one by one
    rather than show the message as one block of text."""

    def __init__(self, problems):
        super().__init__("this workflow cannot run:\n  " + "\n  ".join(problems), code="workflow.refused")
        self.problems = list(problems)


class SourceIndexError(EigenError):
    """A source folder's files could not be stored, or its index built or read.

    Recoverable: one request about one folder failed. The author is told, and
    the server and every other index carry on."""

    recoverable = True


class MemoryStoreError(EigenError):
    """A memory file could not be read or written, or a request to change one is not allowed.

    Recoverable: it fails one request, and the user's other files are intact.
    """

    recoverable = True


class MemoryIdentityError(EigenError):
    """A message's identity differs from the one its chat started with.

    Recoverable: the message is refused, and the conversation goes on.
    """

    recoverable = True


class SecretStoreError(EigenError):
    """Raised when the OS keychain cannot be accessed.

    Unrecoverable: every credentialed capability depends on it, and retrying
    a broken keychain just produces the same failure once per tool call."""


class TransportError(EigenError):
    """A frame could not be parsed off the wire.

    Recoverable: one malformed frame does not invalidate the connection, so the
    reader reports it and waits for the next one. A connection that cannot be
    opened at all is a different thing and stays unrecoverable."""

    recoverable = True


class WebSocketError(EigenError):
    """A frame off the WebSocket wire could not be read.

    Malformed, unmasked, or larger than the reader will assemble. Declared
    here with everything else the package raises on purpose, even though the
    wire it comes from is below the protocol: an error that lived in its own
    module would escape ``except EigenError`` and reach a caller as a
    traceback.

    Unrecoverable for the connection it arrived on rather than for the
    process. Unlike a JSON line there is no next frame to resynchronise to —
    the length that says where a frame ends is part of what was not understood
    — so the connection ends and the next client is served."""


class PeerGoneError(EigenError):
    """The process on the other end of a connection is no longer reachable.

    Raised when a frame cannot be written: the peer closed, crashed, or its
    connection was reset. Distinct from :class:`TransportError`, which is a
    frame that arrived and could not be parsed — here nothing arrived and
    nothing more will.

    Unrecoverable, because the conversation it belonged to is over. What a
    reader does about that depends on which end it is: a client has lost its
    supervisor, while a supervisor serving many clients in turn has lost only
    this one and can go on to the next."""


class ReportedError(EigenError):
    """A process we created reported a failure it can continue from.

    Carries that process's own message across the wire, like
    :class:`FatalError`, and is the recoverable half of the same pair: a frame
    saying ``fatal`` becomes one of those, and a frame that only says the
    request failed becomes one of these.

    It has to be its own type because recoverability is carried by the *class*,
    and the class the far end raised does not cross a pipe — only its message
    does. Raising a bare :class:`EigenError` here would silently reclassify
    every recoverable failure as unrecoverable and tear down a supervisor over
    a failed turn."""

    recoverable = True


class FatalError(EigenError):
    """A process we created reported an unrecoverable failure.

    Carries that process's own message across the wire. Distinct from the
    errors above because the failure happened somewhere else — this end has
    only the text, not the original type."""


class GatewayClientError(EigenError):
    """A request to the tool gateway could not be completed.

    Transport-level: the gateway would not start, died mid-request, or answered
    with something unparseable. A tool that runs and fails is not this — that
    comes back as an ordinary ``is_error`` tool_result.

    Recoverable: one failed call does not condemn the session. Note that the
    caller does *not* recover by restarting the gateway — the supervisor owns
    that process and is the only thing allowed to start or stop it."""

    recoverable = True


class GatewaySessionError(EigenError):
    """A call reached the tool gateway without a valid session.

    Raised inside the gateway, not by its callers. Recoverable there: refusing
    one unauthorized call is the gateway working, and a process that died each
    time it said no would be trivial to take down. The caller sees an ordinary
    failed tool call."""

    recoverable = True


class GatewayLinkError(EigenError):
    """The runtime has no link to the tool gateway.

    Distinct from :class:`GatewayClientError`, which is a call that failed:
    this is a process that was never told where its gateway is, so there is no
    call to fail. Unrecoverable, because no retry supplies one — only correct
    startup wiring does."""


class RequesterError(EigenError):
    """A provider's outbound HTTP call through the gateway proxy failed.

    Recoverable for the same reason as :class:`GatewayClientError`; callers
    translate it into a :class:`ProviderError`."""

    recoverable = True


class GatewayCatalogError(EigenError):
    """The runtime could not obtain the gateway's credentialed-tool catalog.

    Always fatal to session startup. An absent or empty catalog is not a
    degraded mode to run in: the model would simply never be told the
    credentialed tools exist, and the session would look healthy while
    silently missing half its capability."""
