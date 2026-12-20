"""GPT-Live, over its WebSocket API.

Three things differ from an API that calls tools and marks its turns, and each shapes
this adapter:

* **A second model calls its tools.** It delegates work to a model on the Responses API,
  over the same connection, and that model's function calls are read as :class:`ToolCall`.
  Every tool is offered as a function and none as a hosted tool, so each one runs here,
  under the task's grants.
* **It marks no turns.** It is full duplex, and neither speaking side is said to have
  finished. So :attr:`turn_gap_seconds` says how a turn ends, and no interruption is
  reported.
* **Text arrives as context of at most 500 tokens** (``session.commentary.append``), so
  a long message is sent in pieces.

It cannot carry a session over to a new connection, so a call ends with its connection.
"""

from __future__ import annotations

import json
from typing import List

from ..types import Message, Role, ToolDef
from . import Audio, Failed, Heard, LiveEvent, LiveProvider, Ready, Said, ToolCall, WorkFailed

# The API's limits on history, which is at most 128 messages and 8,192 tokens. Measured
# in UTF-8 bytes, which is at least as many as tokens in any language this is likely to meet.
_SEED_MESSAGES = 128
_SEED_BYTES = 8_192
# The most of a message sent in one append, whose limit is 500 tokens. Bytes, for the same reason.
_APPEND_BYTES = 500

# The reason a session gives for closing when this end asked it to. Any other is worth reporting.
_CLOSE_REQUESTED = "close_requested"

# The model that delegated work goes to, and that calls the task's tools.
_RESPONSES_MODEL = "gpt-6-luna"

# The errors after the start that say delegated work cannot go on. The session stays open.
_WORK_ERRORS = {"responses_validation_failed", "tool_outputs_required", "function_call_outputs_required"}

# What each model is told about the other, after what the task's own prompt and tools say.
_TO_RESPONSES_MODEL = (
    "Another model is talking with the user, and delegates work to you. Use your tools to do it. "
    "What you write goes back to that model, which tells the user, so keep it short."
)


def _delegation_policy(model: str, memory: bool) -> str:
    # GPT-Live 1 uses an explicit handoff token. Later versions use plain language.
    first_version = model == "gpt-live-1" or model.startswith("gpt-live-1-")
    handoff = "Generate <|SpawnThinking|>" if first_version else "Delegate to the backend"
    policy = [
        "Delegation policy",
        f"{handoff} when you need a tool. The backend executes your tools and returns the results.",
    ]
    if memory:
        policy.append(
            f"{handoff} immediately when the caller introduces themselves, gives a preferred name, "
            "shares a detail covered by the memory instructions, corrects it or asks you to forget it. "
            "Do this even when you can answer without help. Also hand off a memory lookup before "
            "saying you don't remember something missing from the profile."
        )
    return "\n".join(policy)


def _function(tool: ToolDef) -> dict:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.input_schema or {"type": "object", "properties": {}},
    }


def _error_text(error) -> str:
    said = (error.get("message") or error.get("code")) if isinstance(error, dict) else None
    return str(said or "no reason given")


def seed_items(history: List[Message]) -> List[dict]:
    """The latest of ``history`` as this API's ``input``: text only, one text part each."""
    kept: List[dict] = []
    used = 0
    for message in reversed(history):
        text = message.text()
        if not text:
            continue
        used += len(text.encode("utf-8"))
        if used > _SEED_BYTES or len(kept) >= _SEED_MESSAGES:
            break
        user = message.role is Role.USER
        kept.append({
            "type": "message",
            "role": "user" if user else "assistant",
            "content": [{"type": "input_text" if user else "output_text", "text": text}],
        })
    kept.reverse()
    return kept


def _arguments(raw) -> dict:
    """A function call's arguments, which arrive as JSON text. Anything else is no arguments."""
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def split_for_append(text: str) -> List[str]:
    """``text`` in pieces an append can take, broken at spaces where there are any."""
    pieces: List[str] = []
    rest = text.strip()
    while len(rest.encode("utf-8")) > _APPEND_BYTES:
        fits = rest.encode("utf-8")[:_APPEND_BYTES].decode("utf-8", "ignore")
        cut = fits.rfind(" ")
        cut = cut if cut > 0 else len(fits)
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


class OpenAILive(LiveProvider):
    name = "openai"
    label = "OpenAI's API"
    prefixes = ("gpt-live-",)
    input_rate = 24000
    output_rate = 24000
    turn_gap_seconds = 1.5

    def __init__(self, model, voice):
        super().__init__(model, voice)
        self._started = False

    def opening(self, system: str, tools: List[ToolDef], history: List[Message]) -> List[dict]:
        # The graph uses this adapter registry to identify voice tasks.
        from ...graph.spec import MEMORY_UPDATE_PROFILE_TOOL

        instructions = system
        responses: dict = {"model": _RESPONSES_MODEL, "instructions": f"{system}\n\n---\n\n{_TO_RESPONSES_MODEL}"}
        if tools:
            memory = any(tool.name == MEMORY_UPDATE_PROFILE_TOOL for tool in tools)
            instructions += "\n\n---\n\n" + _delegation_policy(self.model, memory)
            if memory:
                responses["instructions"] += (
                    f" For a new preferred name allowed by the memory instructions, call {MEMORY_UPDATE_PROFILE_TOOL} "
                    "and preserve the other profile details. Report whether the update succeeded."
                )
            # One call at a time, which is how a call runs them.
            responses.update(tools=[_function(tool) for tool in tools], tool_choice="auto", parallel_tool_calls=False)
        session: dict = {
            "model": self.model,
            "instructions": instructions,
            "delegation": {"type": "responses", "responses": responses},
        }
        if self.voice.voice_name:
            session["audio"] = {"output": {"voice": self.voice.voice_name}}
        seed = seed_items(history)
        if seed:
            session["input"] = seed
        return [{"type": "session.start", "session": session}]

    def audio(self, data: str) -> dict:
        return {"type": "session.input_audio.append", "audio": data}

    def text(self, text: str) -> List[dict]:
        return [
            {"type": "session.commentary.append", "content": piece, "delegation_id": None}
            for piece in split_for_append(text)
        ]

    def tool_result(self, call_id: str, name: str, text: str, is_error: bool, speak: bool) -> List[dict]:
        # The second message is what resumes the model. A result alone leaves it waiting.
        return [
            {"type": "response.item.create", "item": {"type": "function_call_output", "call_id": call_id, "output": text}},
            {"type": "response.create"},
        ]

    def closing(self) -> List[dict]:
        return [{"type": "session.close"}]

    def read(self, message: dict) -> List[LiveEvent]:
        kind = message.get("type")
        if kind == "session.started":
            self._started = True
            return [Ready()]
        if kind == "session.output_audio.delta":
            return [Audio(message["delta"])] if message.get("delta") else []
        if kind == "session.input_transcript.delta":
            return [Heard(str(message["delta"]))] if message.get("delta") else []
        if kind == "session.output_transcript.delta":
            return [Said(str(message["delta"]))] if message.get("delta") else []
        if kind == "response.event":
            return self._read_response(message.get("event"))
        # An error after the start is one command refused, or speech cut off by moderation,
        # and the session goes on. Before it, there is no session and none will come.
        if kind == "error":
            error = message.get("error")
            if not self._started:
                return [Failed(_error_text(error))]
            if isinstance(error, dict) and error.get("code") in _WORK_ERRORS:
                return [WorkFailed(_error_text(error))]
            return []
        if kind == "session.closed" and message.get("reason") != _CLOSE_REQUESTED:
            return [Failed(f"the session closed: {message.get('reason')}")]
        return []

    def _read_response(self, event: dict) -> List[LiveEvent]:
        """One event of the model that does delegated work."""
        kind = event.get("type")
        if kind == "response.output_item.done":
            item = event.get("item")
            if item.get("type") == "function_call":
                return [ToolCall(str(item.get("call_id")), str(item.get("name")), _arguments(item.get("arguments")))]
            return []
        if kind == "response.failed":
            return [WorkFailed(_error_text(event.get("response").get("error")))]
        if kind == "error":
            return [WorkFailed(_error_text(event))]
        return []
